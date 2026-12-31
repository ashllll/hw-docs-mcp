"""
Hardware Documentation Auto-Classifier & 3-Layer Hybrid Index Engine v2.0
(L1 YAML Catalog, L2 Device Quick-Reference Card, L3 SQLite Dual-FTS5 + Optional Vector RRF + SVD/KiCad/Errata/ROI).

Upgrades over v1.0 (Phases 1–4 integrated, 100% backward-compatible with existing UI/CLI/API):
- Phase 1: PyMuPDF block-level double-column reordering & odd/even parity running header/footer stripping,
           untruncated hierarchical `doc_toc` table, header-preserving CSV/Markdown structured chunking,
           deterministic Contextual Retrieval headers (`ctx_header`), and dual FTS5 (`unicode61`/`simple` + `trigram`) RRF.
- Phase 2: High-DPI schematic/pinout ROI cropping (`render_region_png`, bbox/quadrant/focus_query + highlight overlay),
           filesystem-backed PNG render cache, automatic same-device Silicon Errata cross-linking (`errata_warnings`),
           and lock-free concurrent WAL reads (write lock scoped strictly to mutations).
- Phase 3: Lazy ONNX CPU OCR (`RapidOCR`) for pinout images & scanned PDFs, CMSIS-SVD `.svd` structured register/bitfield
           indexing (`svd_registers` + `lookup_register`), and KiCad `.kicad_sch`/`.kicad_sym` S-expression netlist/pin parser.
- Phase 4: Optional single-file vector hybrid RRF (`sqlite-vec` `vec0` or pure-SQLite float32 BLOB fallback) with pluggable
           `EMBEDDING_PROVIDER` (`none` | `model2vec` | `fastembed` | `openai`), plus optional LAN `VISUAL_RETRIEVER_URL` hook.
"""

from __future__ import annotations

from collections import defaultdict
import csv
from datetime import datetime
import hashlib
import io
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import struct
import tempfile
import threading
import time
from typing import Any
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile

import httpx
import yaml

try:
    import pymupdf as fitz  # PyMuPDF >= 1.24
except ImportError:  # pragma: no cover
    fitz = None  # type: ignore[assignment]

try:
    import pdfplumber
except ImportError:  # pragma: no cover
    pdfplumber = None  # type: ignore[assignment]

try:
    import sqlite_vec
except ImportError:  # pragma: no cover
    sqlite_vec = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Environment & Path Configuration
# ---------------------------------------------------------------------------

DOCS_DIR = os.environ.get("DOCS_DIR", "/docs")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "pages.db")
CATALOG_DATA_PATH = os.path.join(DATA_DIR, "catalog.yaml")
CATALOG_DOCS_PATH = os.path.join(DOCS_DIR, "_index", "catalog.yaml")

LLM_API_BASE = os.environ.get("LLM_API_BASE", "").strip().rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "").strip()

# Phase 2–4 Feature Toggles (safe offline defaults)
RENDER_CACHE_MAX_MB = int(os.environ.get("RENDER_CACHE_MAX_MB", "256"))
MAX_RENDER_SIDE_PX = int(os.environ.get("MAX_RENDER_SIDE_PX", "2400"))
RENDER_MAX_CONCURRENCY = max(1, int(os.environ.get("RENDER_MAX_CONCURRENCY", "4")))
RENDER_TIMEOUT_SECONDS = max(1.0, float(os.environ.get("RENDER_TIMEOUT_SECONDS", "30")))
_RENDER_SEMAPHORE = threading.BoundedSemaphore(RENDER_MAX_CONCURRENCY)
logger = logging.getLogger("hw_docs.engine")
ENABLE_OCR = os.environ.get("ENABLE_OCR", "1").strip().lower() not in {"0", "false", "no", "off"}
ENABLE_PDFPLUMBER_TABLES = os.environ.get("ENABLE_PDFPLUMBER_TABLES", "0").strip().lower() in {"1", "true", "yes", "on"}
USE_JIEBA_TOKENIZER = os.environ.get("USE_JIEBA_TOKENIZER", "1").strip().lower() not in {"0", "false", "no", "off"}
SIMPLE_EXT_PATH = os.environ.get("SIMPLE_EXT_PATH", "/usr/local/lib/libsimple").strip()
USE_SIMPLE_TOKENIZER = os.environ.get("USE_SIMPLE_TOKENIZER", "0").strip().lower() in {"1", "true", "yes", "on"}

# Embedding & External Visual Sidecar (Phase 4, opt-in)
EMBEDDING_PROVIDER = os.environ.get("EMBEDDING_PROVIDER", "none").strip().lower()  # none | model2vec | fastembed | openai
EMBEDDING_MODEL = os.environ.get("EMBEDDING_MODEL", "").strip()
EMBEDDING_API_BASE = (os.environ.get("EMBEDDING_API_BASE", "").strip() or LLM_API_BASE).rstrip("/")
EMBEDDING_API_KEY = os.environ.get("EMBEDDING_API_KEY", "").strip() or LLM_API_KEY
VISUAL_RETRIEVER_URL = os.environ.get("VISUAL_RETRIEVER_URL", "").strip().rstrip("/")

SCHEMA_VERSION = 4

CATEGORIES = [
    "01-mcu-soc",
    "02-boards",
    "03-sensors-ic",
    "04-protocols-std",
    "05-eda-assets",
    "06-misc",
]
CATEGORY_LABELS = {
    "01-mcu-soc": "MCU / SoC / Wireless Modules",
    "02-boards": "Dev Boards / Schematics / EVB",
    "03-sensors-ic": "Sensors / Power / Interface / Driver / Memory ICs",
    "04-protocols-std": "Bus Protocols & Standards",
    "05-eda-assets": "EDA Footprints / BOM / Fab Assets",
    "06-misc": "Misc Hardware Docs",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SUPPORTED_EXTS = {".pdf", ".md", ".txt", ".csv", ".svd", ".kicad_sch", ".kicad_sym"} | IMAGE_EXTS
ZIP_EXT = ".zip"
MAX_ZIP_FILES = 200
MAX_ZIP_UNCOMPRESSED = 250 * 1024 * 1024  # 250 MB


# ---------------------------------------------------------------------------
# Hardware Classification Regexes & Bilingual Synonym Dictionary
# ---------------------------------------------------------------------------

MCU_MODEL_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"esp32(?:[scch]\d)?(?:-[a-z0-9]+){0,4}|esp8266(?:-[a-z0-9]+){0,2}|"
    r"stm32[a-z][0-9][a-z0-9]{1,8}(?:/(?:x[a-z0-9]{1,3}|[0-9]{2,4}[a-z]{0,2}))?|"
    r"rp2040|rp2350[a-z]?|"
    r"nrf5[0-9][0-9a-z]{1,6}|"
    r"ch32[a-z0-9]{2,8}|gd32[a-z0-9]{2,8}|"
    r"atmega[0-9]{2,4}[a-z0-9]*|attiny[0-9]{2,4}[a-z0-9]*|"
    r"samd[0-9]{2}[a-z0-9]*|lpc[0-9]{4}[a-z0-9]*|"
    r"rk35[0-9]{2}[a-z]?|imx[0-9][a-z0-9]*|h618|"
    r"bl6[0-9]{2}|bl7[0-9]{2}|bl8[0-9]{2}|bk72[0-9]{2}[a-z]?|"
    r"rtl87[0-9a-z]{2,6}|cc26[0-9]{2}[a-z0-9]*|efr32[a-z0-9]+|"
    r"msp430[a-z0-9]+|pic1[68][a-z0-9]+"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

IC_MODEL_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"ina\d{3,4}[a-z]?|tps\d{4,6}[a-z0-9]*|tlv\d{3,4}[a-z0-9]*|tpd\d[a-z0-9]+|tpa\d{3,4}[a-z0-9]*|"
    r"ucc\d{4,5}[a-z0-9]*|dp838\d{2}[a-z0-9]*|mp\d{4}[a-z0-9]*|lm\d{3,4}[a-z0-9]*|"
    r"ams1117|me6211|xc6206|rt9013|sy8\d{3}[a-z]?|eta\d{4}[a-z]?|"
    r"ch34[0-9][a-z0-9]*|ch9102[a-z]?|ch224[a-z]?|cp210\d[a-z]?|ft232[a-z0-9]*|"
    r"sht[234][0-9x]|bme\d{3}|bmp\d{3}|aht\d{2}|dht\d{2}|ds18b20|ntc\d+k|"
    r"mpu\d{4}|icm-?\d{5}[a-z]?|bmi\d{3}|lsm6[a-z0-9]+|vl53l\d[a-z0-9]*|"
    r"sx126\d|sx127\d|max\d{4,5}[a-z0-9]*|ads\d{4}|pcf\d{4}[a-z]?|"
    r"mcp\d{4,5}[a-z]?|pca\d{4}[a-z]?|tca\d{4}[a-z]?|"
    r"w25q\d{2,3}[a-z0-9]*|at24c\d{2,3}[a-z]?|"
    r"drv\d{3,4}[a-z]?|tmc\d{4}[a-z]?|uln2003|tb6612[a-z]?|"
    r"cst\d{3,4}[a-z]?|ws2812[a-z]?|sk6812|ssd1306|st7789[a-z]?|ili9341|"
    r"tp4056|ip5306|bq\d{4,5}[a-z0-9]*|fusb302|sn65hvd\d+|sp3485|tja105\d|"
    r"ao\d{4}[a-z]?|csd\d{5}[a-z0-9]*|usblc6(?:-[a-z0-9]+)?|bat54[a-z0-9]*|mmbt\d{4}|"
    r"smbj\d+[a-z]*|bzt52c\d+|pec11[a-z]?"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

BOARD_KW_RE = re.compile(
    r"(devkit|evb|evk|nucleo|discovery|raspberry[\s_-]*pi|rpi[\s_-]?[345]|"
    r"orangepi|t[\s_-]*display|xiao[\s_-]*esp32|weact|arduino[\s_-]?(?:uno|nano|mega)|"
    r"carrier[\s_-]?board|schematic|\bsch\b|开发板|原理图|评估板|核心板|主板|breakout)",
    re.IGNORECASE,
)

EDA_KW_RE = re.compile(
    r"(footprint|gerber|lcsc|jlcpcb|立创|kicad|easyeda|封装库|封装尺寸|\bbom\b|pick[\s_-]*and[\s_-]*place)",
    re.IGNORECASE,
)

PROTO_KW_RE = re.compile(
    r"\b(i2c|i²c|smbus|spi|uart|rs-?485|rs-?232|can-?fd|canbus|usb-?pd|usb[\s_-]*type-?c|"
    r"ble|bluetooth|matter|zigbee|thread|modbus|lorawan|ieee[\s_-]*802)\b",
    re.IGNORECASE,
)

DOC_TYPE_RULES = [
    ("errata", re.compile(r"(errata|勘误)", re.IGNORECASE)),
    ("svd", re.compile(r"(\.svd\b|cmsis[\s_-]*svd)", re.IGNORECASE)),
    ("schematic", re.compile(r"(schematic|sch\b|\.kicad_sch\b|原理图)", re.IGNORECASE)),
    ("pinout", re.compile(r"(pinout|pin[\s_-]*map|\.kicad_sym\b|引脚)", re.IGNORECASE)),
    ("trm", re.compile(r"(technical[\s_-]*reference|reference[\s_-]*manual|\btrm\b|参考手册)", re.IGNORECASE)),
    ("appnote", re.compile(r"(app[\s_-]*note|application[\s_-]*note|\ban\d{2,5}\b|应用笔记)", re.IGNORECASE)),
    ("datasheet", re.compile(r"(data[\s_-]*sheet|\bds\b|数据手册|规格书)", re.IGNORECASE)),
    ("guide", re.compile(r"(user[\s_-]*guide|user[\s_-]*manual|getting[\s_-]*started|handbook|指南|说明书|手册)", re.IGNORECASE)),
]

VERSION_RE = re.compile(
    r"(?:^|[\s_.-])(v\d+(?:\.\d+){0,2}[a-z]?|rev\.?\s*\d+(?:\.\d+){0,2}[a-z]?)(?:$|[\s_.-])",
    re.IGNORECASE,
)
SLUG_CLEAN_RE = re.compile(r"[^a-z0-9-]+")
MULTI_DASH_RE = re.compile(r"-{2,}")

STRIP_NOISE_RE = re.compile(
    r"[\s_-]+(datasheet|data[\s_-]*sheet|trm|technical[\s_-]*reference|reference[\s_-]*manual|"
    r"schematic|pinout|errata|appnote|application[\s_-]*note|user[\s_-]*guide|manual|guide|svd|"
    r"v\d+(?:\.\d+){0,2}[a-z]?|rev\.?\d+(?:\.\d+){0,2}[a-z]?|en|cn|zh|chinese|english|web).*$",
    re.IGNORECASE,
)

# Peripheral tokens watched for automatic Silicon Errata cross-linking (Phase 2)
ERRATA_PERIPHERAL_RE = re.compile(
    r"\b("
    r"I2C\d*|SMBUS|SPI\d*|QSPI|OSPI|OCTOSPI|UART\d*|USART\d*|LPUART\d*|"
    r"ADC\d*|DAC\d*|DMA\d*|BDMA|MDMA|GDMA|USB|OTG|CAN\d*|FDCAN\d*|TWAI|"
    r"RTC|TIM\d*|LPTIM\d*|HRTIM|PWM|MCPWM|LEDC|RMT|PCNT|PARLIO|"
    r"GPIO[A-Z0-9]*|IOMUX|IO_MUX|EXTI|NVIC|SYSCFG|"
    r"FLASH|PSRAM|SPIRAM|FMC|FSMC|SDMMC|SDIO|EMAC|ETH|"
    r"WIFI|BLE|BT|PLL|HSE|LSE|HSI|LSI|BOR|POR|PVD|BOD|SLEEP|DEEPSLEEP|ULP|WDT|IWDG|WWDG|JTAG|SWD"
    r")\b",
    re.IGNORECASE,
)

HARDWARE_SYNONYMS_ZH_EN: dict[str, tuple[str, ...]] = {
    "引脚": ("pin", "pins", "pinout", "gpio", "pad"),
    "管脚": ("pin", "pins", "pinout", "gpio"),
    "功耗": ("power", "current", "consumption", "sleep", "idd"),
    "电流": ("current", "idd", "ma", "ua", "sink", "source"),
    "电压": ("voltage", "vdd", "vcc", "supply", "vih", "vil"),
    "复位": ("reset", "nrst", "rst", "por", "bor"),
    "时钟": ("clock", "clk", "oscillator", "pll", "xtal", "hse", "lsi"),
    "中断": ("interrupt", "irq", "nvic", "exti", "isr"),
    "寄存器": ("register", "registers", "offset", "bitfield"),
    "地址": ("address", "memory", "map", "offset", "slave"),
    "启动": ("boot", "strapping", "startup"),
    "启动引脚": ("strapping", "boot"),
    "上下拉": ("pull-up", "pull-down", "pullup", "pulldown", "weak"),
    "上拉": ("pull-up", "pullup"),
    "下拉": ("pull-down", "pulldown"),
    "封装": ("package", "footprint", "mechanical", "dimension", "qfn", "lqfp", "bga"),
    "勘误": ("errata", "workaround", "limitation", "silicon"),
    "原理图": ("schematic", "circuit", "reference"),
    "时序": ("timing", "waveform", "setup", "hold"),
    "串口": ("uart", "usart", "serial", "baud"),
    "看门狗": ("watchdog", "wdt", "iwdg", "wwdg"),
    "采样": ("adc", "sampling", "sar", "conversion"),
}

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_PAGE_NUM_ONLY_RE = re.compile(
    r"^(?:page\s*)?(?:-\s*)?\d{1,5}(?:\s*(?:/|of)\s*\d{1,5})?(?:\s*-)?$",
    re.IGNORECASE,
)
_DIGIT_NORM_RE = re.compile(r"\d+")
_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
_ANCHOR_TOKEN_RE = re.compile(r"(?:^0x[0-9a-f]+$)|[0-9_./-]", re.IGNORECASE)

QUADRANT_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "TL": (0.0, 0.0, 0.56, 0.56),
    "TR": (0.44, 0.0, 1.0, 0.56),
    "BL": (0.0, 0.44, 0.56, 1.0),
    "BR": (0.44, 0.44, 1.0, 1.0),
    "TOP": (0.0, 0.0, 1.0, 0.56),
    "BOTTOM": (0.0, 0.44, 1.0, 1.0),
    "LEFT": (0.0, 0.0, 0.56, 1.0),
    "RIGHT": (0.44, 0.0, 1.0, 1.0),
    "CENTER": (0.20, 0.20, 0.80, 0.80),
}


# ---------------------------------------------------------------------------
# General Utilities
# ---------------------------------------------------------------------------

def now_iso() -> str:
    """Return current timestamp respecting container/system TZ (defaults to UTC)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(text: str, fallback: str = "general") -> str:
    s = (text or "").replace("\x00", "").strip().lower()
    s = s.replace("_", "-").replace(" ", "-").replace(".", "-").replace("/", "-")
    s = SLUG_CLEAN_RE.sub("-", s)
    s = MULTI_DASH_RE.sub("-", s).strip("-")
    if not s:
        return fallback
    return s[:64].strip("-") or fallback


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def atomic_write_text(path: str, content: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{threading.get_ident()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def notify_serverchan_async(title: str, desp: str) -> None:
    if not SERVERCHAN_KEY:
        return

    def _send() -> None:
        try:
            url = f"https://sctapi.ftqq.com/{urllib.parse.quote(SERVERCHAN_KEY, safe='')}.send"
            resp = httpx.post(
                url,
                data={"title": title[:32], "desp": desp, "noip": "1"},
                timeout=12.0,
            )
            sc_code = None
            try:
                sc_code = resp.json().get("code")
            except Exception:
                pass
            print(f"[{now_iso()}] [ServerChan] push HTTP {resp.status_code} code={sc_code}", flush=True)
        except Exception as e:
            print(f"[{now_iso()}] [ServerChan] push failed: {type(e).__name__}", flush=True)

    threading.Thread(target=_send, daemon=True).start()


def _llm_enrich_summary(orig_filename: str, front_text: str) -> str | None:
    """Optional OpenAI-compatible LLM summary enrichment when env vars are configured."""
    if not (LLM_API_BASE and LLM_API_KEY and LLM_MODEL):
        return None
    snippet = (front_text or "").strip()[:3000]
    if not snippet:
        return None
    try:
        endpoint = LLM_API_BASE
        if not endpoint.endswith("/chat/completions"):
            endpoint = f"{endpoint}/chat/completions"
        resp = httpx.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {LLM_API_KEY}",
                "Content-Type": "application/json",
            },
            json={
                "model": LLM_MODEL,
                "temperature": 0.1,
                "max_tokens": 160,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Summarize the hardware datasheet/document in one concise technical line "
                            "(<=260 chars): key chip/board, voltage range, interfaces, and standout specs."
                        ),
                    },
                    {
                        "role": "user",
                        "content": f"Filename: {orig_filename}\n\n{snippet}",
                    },
                ],
            },
            timeout=15.0,
        )
        if resp.status_code == 200:
            content = (
                resp.json()
                .get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
                .strip()
            )
            if content:
                return " ".join(content.splitlines())[:320]
    except Exception as e:
        print(f"[{now_iso()}] [LLM] enrichment skipped ({type(e).__name__})", flush=True)
    return None


def _expand_part_variants(token: str) -> list[str]:
    """Expand datasheet slash/wildcard family titles such as 'STM32G071x8/xB' or 'INA226/230'."""
    tok = token.strip().upper()
    if "/" not in tok:
        return [tok]
    parts = [p for p in tok.split("/") if p]
    if len(parts) < 2:
        return [tok]
    base = parts[0]
    expanded = [base]
    for suffix in parts[1:]:
        if len(suffix) < len(base):
            expanded.append(base[: len(base) - len(suffix)] + suffix)
        else:
            expanded.append(suffix)
    return list(dict.fromkeys(expanded))


# ---------------------------------------------------------------------------
# Phase 1: Layout Cleanup, TOC Hierarchy, Structured Chunking & Hybrid FTS Plan
# ---------------------------------------------------------------------------

def _normalize_furniture_sig(text: str) -> str:
    s = " ".join(text.strip().lower().split())
    return _DIGIT_NORM_RE.sub("#", s)


def _looks_like_table_text(blocks_text: list[str], drawing_count: int) -> bool:
    if drawing_count >= 12:
        joined = "\n".join(blocks_text)
        if re.search(r"(?:0x[0-9A-Fa-f]{2,}|\bBit\s+\d+|\bR/W\b|\bMin\.?\b.*\bMax\.?\b)", joined):
            return True
    tab_or_pipe_lines = sum(
        1 for b in blocks_text for ln in b.splitlines() if ("\t" in ln or ln.count(" | ") >= 2)
    )
    return tab_or_pipe_lines >= 3


def _order_band_blocks(
    blocks: list[tuple[float, float, float, float, str]],
    page_width: float,
) -> list[str]:
    if len(blocks) <= 1 or page_width <= 0:
        return [b[4] for b in sorted(blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))]

    mid_x = page_width * 0.5
    gutter_tol = page_width * 0.03
    left_blocks: list[tuple[float, float, float, float, str]] = []
    right_blocks: list[tuple[float, float, float, float, str]] = []

    for b in blocks:
        x0, y0, x1, y1, txt = b
        if x1 <= mid_x + gutter_tol:
            left_blocks.append(b)
        elif x0 >= mid_x - gutter_tol:
            right_blocks.append(b)
        else:
            cx = 0.5 * (x0 + x1)
            (left_blocks if cx < mid_x else right_blocks).append(b)

    if len(left_blocks) < 2 or len(right_blocks) < 2:
        return [b[4] for b in sorted(blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))]

    l_min_y, l_max_y = min(b[1] for b in left_blocks), max(b[3] for b in left_blocks)
    r_min_y, r_max_y = min(b[1] for b in right_blocks), max(b[3] for b in right_blocks)
    if (min(l_max_y, r_max_y) - max(l_min_y, r_min_y)) < 24.0:
        return [b[4] for b in sorted(blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))]

    # Detect borderless 2-column key-value spec tables (horizontally aligned single/two-line cells)
    aligned_right = sum(1 for rb in right_blocks if any(abs(rb[1] - lb[1]) <= 4.5 for lb in left_blocks))
    short_right = sum(1 for rb in right_blocks if rb[4].count("\n") <= 1)
    if aligned_right >= 0.6 * len(right_blocks) and short_right >= 0.6 * len(right_blocks):
        sorted_all = sorted(blocks, key=lambda x: (x[1], x[0]))
        rows: list[list[tuple[float, float, float, float, str]]] = []
        for b in sorted_all:
            if rows and abs(b[1] - rows[-1][0][1]) <= 4.5:
                rows[-1].append(b)
            else:
                rows.append([b])
        out_lines = []
        for row in rows:
            cells = [" ".join(c[4].splitlines()).strip() for c in sorted(row, key=lambda x: x[0])]
            out_lines.append(" | ".join(c for c in cells if c))
        return ["\n".join(out_lines)]

    left_sorted = [b[4] for b in sorted(left_blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))]
    right_sorted = [b[4] for b in sorted(right_blocks, key=lambda x: (round(x[1], 1), round(x[0], 1)))]
    return left_sorted + right_sorted


def strip_running_furniture_and_order_blocks(
    pages_raw_blocks: list[tuple[float, float, list[tuple[Any, ...]], int]],
) -> list[tuple[int, str, bool]]:
    total_pages = len(pages_raw_blocks)
    if total_pages == 0:
        return []

    odd_counts: dict[tuple[str, str], set[int]] = defaultdict(set)
    even_counts: dict[tuple[str, str], set[int]] = defaultdict(set)
    parsed_pages: list[tuple[int, float, float, list[tuple[float, float, float, float, str]], int]] = []

    for idx, (pw, ph, raw_blocks, draw_cnt) in enumerate(pages_raw_blocks):
        pg = idx + 1
        clean_blocks: list[tuple[float, float, float, float, str]] = []
        top_limit = ph * 0.15 if ph > 0 else 0.0
        bot_limit = ph * 0.85 if ph > 0 else 0.0

        for blk in raw_blocks:
            if len(blk) >= 7 and int(blk[6]) != 0:
                continue
            x0, y0, x1, y1, txt = float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]), str(blk[4] or "").strip()
            if not txt:
                continue
            clean_blocks.append((x0, y0, x1, y1, txt))

            if total_pages >= 4 and len(txt) <= 220 and ph > 0:
                zone = "top" if y1 <= top_limit else ("bot" if y0 >= bot_limit else "")
                if zone:
                    sig = _normalize_furniture_sig(txt)
                    if sig:
                        (odd_counts if (pg % 2 == 1) else even_counts)[(zone, sig)].add(pg)

        parsed_pages.append((pg, pw, ph, clean_blocks, draw_cnt))

    furniture_sigs: set[tuple[str, str]] = set()
    if total_pages >= 4:
        n_odd = (total_pages + 1) // 2
        n_even = total_pages // 2
        for key in set(odd_counts.keys()) | set(even_counts.keys()):
            c_odd = len(odd_counts.get(key, set()))
            c_even = len(even_counts.get(key, set()))
            if (c_odd + c_even) >= max(3, int(total_pages * 0.5)):
                furniture_sigs.add(key)
            elif total_pages >= 8:
                if (c_odd >= max(4, int(n_odd * 0.6)) and c_even <= 0.2 * c_odd) or (
                    c_even >= max(4, int(n_even * 0.6)) and c_odd <= 0.2 * c_even
                ):
                    furniture_sigs.add(key)

    results: list[tuple[int, str, bool]] = []
    for pg, pw, ph, blocks, draw_cnt in parsed_pages:
        top_limit = ph * 0.15 if ph > 0 else 0.0
        bot_limit = ph * 0.85 if ph > 0 else 0.0
        kept: list[tuple[float, float, float, float, str]] = []

        for x0, y0, x1, y1, txt in blocks:
            zone = ""
            if ph > 0 and len(txt) <= 220:
                if y1 <= top_limit:
                    zone = "top"
                elif y0 >= bot_limit:
                    zone = "bot"
            if zone:
                if zone == "bot" and _PAGE_NUM_ONLY_RE.match(txt.strip()):
                    continue
                sig = _normalize_furniture_sig(txt)
                if (zone, sig) in furniture_sigs and not (pg == 1 and zone == "top"):
                    continue
            kept.append((x0, y0, x1, y1, txt))

        kept.sort(key=lambda b: (round(b[1], 1), round(b[0], 1)))
        mid_x = pw * 0.5
        gutter_tol = pw * 0.03
        ordered_texts: list[str] = []
        band_buffer: list[tuple[float, float, float, float, str]] = []

        for b in kept:
            x0, y0, x1, y1, txt = b
            is_span = (pw <= 0) or ((x1 - x0) >= 0.58 * pw) or (x0 < mid_x - gutter_tol and x1 > mid_x + gutter_tol)
            if is_span:
                if band_buffer:
                    ordered_texts.extend(_order_band_blocks(band_buffer, pw))
                    band_buffer = []
                ordered_texts.append(txt)
            else:
                band_buffer.append(b)

        if band_buffer:
            ordered_texts.extend(_order_band_blocks(band_buffer, pw))

        has_tbl = _looks_like_table_text(ordered_texts, draw_cnt)
        page_text = "\n\n".join(t.strip() for t in ordered_texts if t.strip())
        results.append((pg, page_text, has_tbl))

    return results


def build_toc_hierarchy(
    raw_toc: list[tuple[int, str, int]] | list[dict[str, Any]],
    total_pages: int,
    page_table_flags: dict[int, bool] | None = None,
) -> list[dict[str, Any]]:
    if not raw_toc:
        return []
    total_pages = max(1, int(total_pages))
    norm_items: list[tuple[int, str, int]] = []
    for item in raw_toc:
        if isinstance(item, dict):
            lvl = int(item.get("level", 1))
            ttl = " ".join(str(item.get("title", "")).split())
            pg = int(item.get("page", item.get("start_page", 1)))
        else:
            lvl, ttl, pg = int(item[0]), " ".join(str(item[1]).split()), int(item[2])
        if ttl:
            norm_items.append((max(1, lvl), ttl, max(1, min(pg, total_pages))))

    if not norm_items:
        return []

    nodes: list[dict[str, Any]] = []
    stack: list[dict[str, Any]] = []
    counters: dict[int, int] = defaultdict(int)

    for seq, (raw_lvl, ttl, pg) in enumerate(norm_items, start=1):
        while stack and stack[-1]["raw_level"] >= raw_lvl:
            popped_lvl = stack.pop()["level"]
            for k in [k for k in counters if k > popped_lvl]:
                del counters[k]

        eff_lvl = (stack[-1]["level"] + 1) if stack else 1
        for k in [k for k in counters if k > eff_lvl]:
            del counters[k]
        counters[eff_lvl] += 1

        node_id = "n" + ".".join(str(counters[l]) for l in range(1, eff_lvl + 1))
        parent_id = stack[-1]["node_id"] if stack else None
        breadcrumb = " > ".join([s["title"] for s in stack] + [ttl])

        node = {
            "node_id": node_id,
            "parent_id": parent_id,
            "seq": seq,
            "level": eff_lvl,
            "raw_level": raw_lvl,
            "title": ttl,
            "breadcrumb": breadcrumb,
            "page": pg,
            "start_page": pg,
            "end_page": total_pages,
            "has_tables": 0,
        }
        nodes.append(node)
        stack.append(node)

    n = len(nodes)
    for i in range(n):
        cur_lvl = nodes[i]["level"]
        cur_start = nodes[i]["start_page"]
        end_pg = total_pages
        for j in range(i + 1, n):
            if nodes[j]["level"] <= cur_lvl:
                nxt_start = nodes[j]["start_page"]
                end_pg = max(cur_start, nxt_start - 1) if nxt_start > cur_start else cur_start
                break
        nodes[i]["end_page"] = min(total_pages, max(cur_start, end_pg))
        if page_table_flags:
            nodes[i]["has_tables"] = (
                1
                if any(page_table_flags.get(p, False) for p in range(nodes[i]["start_page"], nodes[i]["end_page"] + 1))
                else 0
            )

    for nd in nodes:
        nd.pop("raw_level", None)
    return nodes


def build_page_section_map(toc_nodes: list[dict[str, Any]], total_pages: int) -> dict[int, str]:
    page_map: dict[int, str] = {}
    if not toc_nodes:
        return page_map
    for nd in toc_nodes:
        crumb = nd.get("breadcrumb") or nd.get("title") or ""
        s_pg = int(nd.get("start_page", nd.get("page", 1)))
        e_pg = int(nd.get("end_page", total_pages))
        for p in range(max(1, s_pg), min(total_pages, e_pg) + 1):
            page_map[p] = crumb

    starts_on_page: dict[int, list[str]] = defaultdict(list)
    for nd in toc_nodes:
        s_pg = int(nd.get("start_page", nd.get("page", 1)))
        starts_on_page[s_pg].append(nd.get("breadcrumb") or nd.get("title") or "")

    for p, crumbs in starts_on_page.items():
        if len(crumbs) > 1:
            extra = [c.split(" > ")[-1] for c in crumbs[1:4]]
            suffix = " / ".join(extra) + (f" (+{len(crumbs) - 4})" if len(crumbs) > 4 else "")
            page_map[p] = f"{crumbs[0]} ; {suffix}"
    return page_map


def _is_md_table_row(line: str) -> bool:
    s = line.strip()
    return "|" in s and not s.startswith("```")


def chunk_structured_text(
    raw: str,
    ext: str,
    chunk_size: int = 3800,
    overlap_chars: int = 300,
) -> tuple[list[tuple[int, str, bool]], list[dict[str, Any]], str]:
    ext = ext.lower()
    if not raw or not raw.strip():
        return [(1, "", False)], [], ""

    if ext == ".csv":
        try:
            rows = [r for r in csv.reader(io.StringIO(raw)) if any(cell.strip() for cell in r)]
        except csv.Error:
            rows = [[ln] for ln in raw.splitlines() if ln.strip()]
        if not rows:
            return [(1, "", False)], [], ""

        def _fmt_csv_row(r: list[str]) -> str:
            sio = io.StringIO()
            csv.writer(sio, lineterminator="").writerow(r)
            return sio.getvalue()

        header = _fmt_csv_row(rows[0])
        body_rows = rows[1:]
        if not body_rows:
            return [(1, header, True)], [], ""
        pages: list[tuple[int, str, bool]] = []
        buf = [header]
        cur_len = len(header) + 1
        for row in body_rows:
            ln = _fmt_csv_row(row)
            if len(buf) > 1 and (cur_len + len(ln) + 1) > chunk_size:
                pages.append((len(pages) + 1, "\n".join(buf), True))
                buf = [header, ln]
                cur_len = len(header) + len(ln) + 2
            else:
                buf.append(ln)
                cur_len += len(ln) + 1
        if len(buf) > 1 or not pages:
            pages.append((len(pages) + 1, "\n".join(buf), True))
        return pages, [], ""

    if ext == ".md":
        lines = raw.splitlines()
        detected_title = ""
        heading_stack: list[tuple[int, str]] = []
        raw_md_toc: list[tuple[int, str, int]] = []
        pages = []
        cur_lines: list[str] = []
        cur_len = 0
        cur_has_table = False
        in_fence = False
        active_tbl_header: tuple[str, str] | None = None

        def flush_page(next_seed: list[str], next_tbl: bool = False) -> None:
            nonlocal cur_lines, cur_len, cur_has_table
            txt = "\n".join(cur_lines).strip()
            if txt:
                pages.append((len(pages) + 1, txt, cur_has_table))
            cur_lines = list(next_seed)
            cur_len = sum(len(x) + 1 for x in cur_lines)
            cur_has_table = next_tbl

        for i, ln in enumerate(lines):
            stripped = ln.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                active_tbl_header = None

            if not in_fence:
                m_head = _MD_HEADING_RE.match(ln)
                if m_head:
                    lvl = len(m_head.group(1))
                    ttl = m_head.group(2).strip()
                    if lvl == 1 and not detected_title:
                        detected_title = ttl
                    while heading_stack and heading_stack[-1][0] >= lvl:
                        heading_stack.pop()
                    heading_stack.append((lvl, ttl))
                    active_tbl_header = None
                    if cur_len >= int(chunk_size * 0.65) and lvl <= 2:
                        flush_page([])
                    raw_md_toc.append((lvl, ttl, len(pages) + 1))
                elif (
                    active_tbl_header is None
                    and (i + 1) < len(lines)
                    and _is_md_table_row(ln)
                    and _MD_TABLE_SEP_RE.match(lines[i + 1])
                ):
                    active_tbl_header = (ln, lines[i + 1])
                    cur_has_table = True
                elif active_tbl_header is not None and not _is_md_table_row(ln):
                    active_tbl_header = None

            if cur_lines and (cur_len + len(ln) + 1) > chunk_size:
                crumb = " > ".join(h[1] for h in heading_stack)
                seed: list[str] = []
                next_tbl_flag = False
                if active_tbl_header is not None and not in_fence:
                    if crumb:
                        seed.append(f"<!-- Section: {crumb} (table continued) -->")
                    seed.extend([active_tbl_header[0], active_tbl_header[1]])
                    next_tbl_flag = True
                else:
                    if crumb:
                        seed.append(f"<!-- Section: {crumb} (continued) -->")
                    ov_buf: list[str] = []
                    ov_len = 0
                    for prev_ln in reversed(cur_lines):
                        if prev_ln.startswith("<!-- Section:"):
                            continue
                        if ov_len + len(prev_ln) + 1 > overlap_chars and ov_buf:
                            break
                        ov_buf.append(prev_ln)
                        ov_len += len(prev_ln) + 1
                    seed.extend(reversed(ov_buf))
                flush_page(seed, next_tbl=next_tbl_flag)
                if active_tbl_header is not None:
                    cur_has_table = True

            cur_lines.append(ln)
            cur_len += len(ln) + 1

        if cur_lines:
            txt = "\n".join(cur_lines).strip()
            if txt or not pages:
                pages.append((len(pages) + 1, txt, cur_has_table))

        toc_nodes = build_toc_hierarchy(raw_md_toc, len(pages), {pg: ht for pg, _, ht in pages})
        return pages, toc_nodes, detected_title

    lines = raw.splitlines()
    pages = []
    cur_lines = []
    cur_len = 0
    for ln in lines:
        if cur_lines and (cur_len + len(ln) + 1) > chunk_size:
            pages.append((len(pages) + 1, "\n".join(cur_lines).strip(), False))
            ov_buf = []
            ov_len = 0
            for prev_ln in reversed(cur_lines):
                if ov_len + len(prev_ln) + 1 > overlap_chars and ov_buf:
                    break
                ov_buf.append(prev_ln)
                ov_len += len(prev_ln) + 1
            cur_lines = list(reversed(ov_buf))
            cur_len = sum(len(x) + 1 for x in cur_lines)
        cur_lines.append(ln)
        cur_len += len(ln) + 1
    if cur_lines or not pages:
        pages.append((len(pages) + 1, "\n".join(cur_lines).strip(), False))
    return pages, [], ""


def compose_ctx_header(
    device: str,
    category: str,
    doc_type: str,
    version: str,
    filename: str,
    aliases: list[str] | None,
    section_path: str,
    page: int,
    total_pages: int,
) -> str:
    parts = [f"Device: {device}"]
    if aliases:
        parts.append("Aliases: " + ", ".join(aliases[:16]))
    parts.append(f"Category: {category}")
    ver_str = f" {version}" if version else ""
    parts.append(f"Doc: {doc_type}{ver_str} ({filename})")
    if section_path:
        parts.append(f"Section: {section_path}")
    parts.append(f"Page: {page}/{total_pages}")
    return "[" + " | ".join(parts) + "]"


_JIEBA_LOCK = threading.Lock()
_JIEBA_MOD: Any = None
_JIEBA_CHECKED = False
_CJK_SPACE_RE = re.compile(r"(?<=[\u4e00-\u9fff\u3010\u3011])\s+(?=[\u4e00-\u9fff\u3010\u3011])")


def _get_jieba() -> Any:
    """Lazy-load pure-Python `jieba` CJK segmenter (zero C++ extension lock-in)."""
    global _JIEBA_MOD, _JIEBA_CHECKED
    if not USE_JIEBA_TOKENIZER:
        return None
    if not _JIEBA_CHECKED:
        with _JIEBA_LOCK:
            if not _JIEBA_CHECKED:
                try:
                    import jieba  # type: ignore[import-not-found]

                    if hasattr(jieba, "setLogLevel"):
                        jieba.setLogLevel(60)
                    _JIEBA_MOD = jieba
                except Exception:
                    _JIEBA_MOD = None
                _JIEBA_CHECKED = True
    return _JIEBA_MOD


def prepare_fts_text(text: str, use_jieba: bool = True) -> str:
    """Segment CJK runs with `jieba.cut_for_search` while preserving ASCII part/register tokens intact."""
    if not text or not use_jieba or not _CJK_RE.search(text):
        return text
    jb = _get_jieba()
    if jb is None:
        return text

    def _seg_cjk(match: re.Match[str]) -> str:
        run = match.group(0)
        if len(run) <= 1:
            return run
        parts = [p.strip() for p in jb.cut_for_search(run) if p.strip()]
        return " " + " ".join(parts) + " " if parts else run

    return _CJK_RE.sub(_seg_cjk, text)


def _clean_cjk_snippet(snip: str, used_jieba: bool) -> str:
    if not snip or not used_jieba:
        return snip
    return _CJK_SPACE_RE.sub("", snip)


def _quote_fts_term(term: str) -> str:
    clean = term.replace('"', "").strip()
    return f'"{clean}"' if clean else ""


def build_hybrid_fts_queries(raw_query: str, use_jieba: bool = False) -> dict[str, Any]:
    q = (raw_query or "").replace("\x00", "").strip()
    if not q:
        return {"fts_strict": "", "fts_relaxed": "", "tri_query": "", "short_cjk_terms": [], "raw_terms": []}

    jb = _get_jieba() if use_jieba else None
    tokens = [
        (m.group(1) or m.group(2) or "").strip()
        for m in re.finditer(r'"([^"]+)"|(\S+)', q)
        if (m.group(1) or m.group(2) or "").strip()
    ]
    short_cjk_terms: list[str] = []
    tri_tokens: list[str] = []
    anchor_clauses: list[str] = []
    desc_clauses: list[str] = []
    strict_clauses: list[str] = []

    for tok in tokens:
        clean = tok.replace('"', "").strip()
        if not clean:
            continue
        cjk_runs = _CJK_RE.findall(clean)
        is_pure_cjk = bool(cjk_runs) and clean == "".join(cjk_runs)
        is_pure_short_cjk = is_pure_cjk and len(clean) <= 2

        if jb is not None and is_pure_cjk:
            segs = [s.strip() for s in jb.cut(clean) if s.strip()] or [clean]
            if len(clean) <= 2:
                short_cjk_terms.append(clean)
            if len(segs) == 1:
                strict_clauses.append(_quote_fts_term(segs[0]))
            else:
                strict_clauses.append("(" + " AND ".join(_quote_fts_term(s) for s in segs) + ")")
        elif is_pure_short_cjk:
            short_cjk_terms.append(clean)
        else:
            strict_clauses.append(_quote_fts_term(clean))

        if len(clean) >= 3:
            tri_tokens.append(_quote_fts_term(clean))

        synonyms: list[str] = []
        if clean in HARDWARE_SYNONYMS_ZH_EN:
            synonyms.extend(HARDWARE_SYNONYMS_ZH_EN[clean])
        else:
            for seg in cjk_runs:
                if seg in HARDWARE_SYNONYMS_ZH_EN:
                    synonyms.extend(HARDWARE_SYNONYMS_ZH_EN[seg])
                else:
                    for zh_k, en_v in HARDWARE_SYNONYMS_ZH_EN.items():
                        if len(zh_k) >= 2 and zh_k in seg:
                            synonyms.extend(en_v)

        if synonyms:
            base_terms = ([s.strip() for s in jb.cut(clean) if s.strip()] if (jb is not None and is_pure_cjk) else [clean])
            dedup = list(dict.fromkeys(base_terms + list(synonyms)))
            desc_clauses.append("(" + " OR ".join(_quote_fts_term(s) for s in dedup if _quote_fts_term(s)) + ")")
        elif not is_pure_short_cjk or jb is not None:
            if _ANCHOR_TOKEN_RE.search(clean):
                anchor_clauses.append(_quote_fts_term(clean))
            elif jb is not None and is_pure_cjk:
                segs = [s.strip() for s in jb.cut(clean) if s.strip()] or [clean]
                desc_clauses.append(" OR ".join(_quote_fts_term(s) for s in segs))
            else:
                desc_clauses.append(_quote_fts_term(clean))

    fts_strict = " AND ".join(c for c in strict_clauses if c)
    tri_query = " AND ".join(c for c in tri_tokens if c)
    if anchor_clauses and desc_clauses:
        fts_relaxed = " AND ".join(anchor_clauses) + " AND (" + " OR ".join(desc_clauses) + ")"
    elif desc_clauses:
        fts_relaxed = " OR ".join(desc_clauses)
    else:
        fts_relaxed = " AND ".join(anchor_clauses)

    return {
        "fts_strict": fts_strict,
        "fts_relaxed": fts_relaxed,
        "tri_query": tri_query,
        "short_cjk_terms": short_cjk_terms,
        "raw_terms": tokens,
    }


# ---------------------------------------------------------------------------
# Phase 3: Lazy Offline OCR (RapidOCR), CMSIS-SVD Parser & KiCad S-Expr Parser
# ---------------------------------------------------------------------------

_OCR_LOCK = threading.Lock()
_OCR_ENGINE: Any = None
_OCR_UNAVAILABLE = False


def run_lightweight_ocr(image_input: str | bytes) -> str:
    """Lazy-init RapidOCR (ONNX Runtime CPU) only when an image or scanned page is ingested."""
    global _OCR_ENGINE, _OCR_UNAVAILABLE
    if not ENABLE_OCR or _OCR_UNAVAILABLE:
        return ""
    with _OCR_LOCK:
        if _OCR_ENGINE is None and not _OCR_UNAVAILABLE:
            try:
                from rapidocr import RapidOCR  # RapidAI/RapidOCR >= 2.0/3.x (Apache-2.0)

                _OCR_ENGINE = RapidOCR()
            except Exception:
                try:
                    from rapidocr_onnxruntime import RapidOCR as LegacyRapidOCR  # type: ignore[import-not-found]

                    _OCR_ENGINE = LegacyRapidOCR()
                except Exception:
                    _OCR_UNAVAILABLE = True
                    return ""

    try:
        out = _OCR_ENGINE(image_input)
        # RapidOCR v3 returns RapidOCROutput (.txts), older v1/v2 returns (result_list, elapse)
        if hasattr(out, "txts") and out.txts:
            return "\n".join(str(t).strip() for t in out.txts if str(t).strip())
        if isinstance(out, tuple) and out[0]:
            return "\n".join(str(item[1]).strip() for item in out[0] if len(item) >= 2 and str(item[1]).strip())
    except Exception:
        return ""
    return ""


def _parse_svd_int(val: str | None, default: int = 0) -> int:
    if not val:
        return default
    s = val.strip().lower()
    try:
        if s.startswith("0x"):
            return int(s, 16)
        if s.startswith("#") or s.startswith("0b"):
            return int(s.lstrip("#").replace("0b", ""), 2)
        return int(s, 10)
    except ValueError:
        return default


def _norm_svd_access(acc: Any, default: str = "") -> str:
    if acc is None:
        return default
    val = getattr(acc, "value", acc)
    s = str(val).strip() if val is not None else ""
    return s or default


def get_svd_parser_name() -> str:
    try:
        import cmsis_svd.parser  # type: ignore[import-not-found]
        _ = cmsis_svd.parser
        return "cmsis-svd"
    except Exception:
        pass
    try:
        import svdsuite  # type: ignore[import-not-found]
        _ = svdsuite
        return "svdsuite"
    except Exception:
        pass
    return "builtin-xml"


def _reject_xml_dtd_or_entities(path: str) -> None:
    """Stream-scan the full XML/SVD file with expat and reject any DTD/entity declaration (HD-05/HD-R2-01)."""
    import xml.parsers.expat

    parser = xml.parsers.expat.ParserCreate()

    def _reject(*_args, **_kwargs) -> None:
        raise ValueError("Rejected XML/SVD file containing DTD or ENTITY declaration")

    parser.StartDoctypeDeclHandler = _reject
    parser.EntityDeclHandler = _reject
    parser.ElementDeclHandler = _reject
    parser.AttlistDeclHandler = _reject
    parser.NotationDeclHandler = _reject
    parser.ExternalEntityRefHandler = _reject

    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            try:
                parser.Parse(chunk, False)
            except xml.parsers.expat.ExpatError as exc:
                raise ValueError("Malformed XML/SVD file") from exc
        try:
            parser.Parse(b"", True)
        except xml.parsers.expat.ExpatError as exc:
            raise ValueError("Malformed XML/SVD file") from exc


def parse_cmsis_svd_file(path: str) -> tuple[str, list[dict[str, Any]], str]:
    """
    Parse ARM CMSIS-SVD (.svd) into structured registers + Markdown peripheral pages.
    Priority:
      1) `cmsis-svd` (official Apache-2.0 CMSIS-SVD parser)
      2) `svdsuite` (handles 170+ vendor SVD quirks)
      3) Built-in zero-dependency XML fallback (derivedFrom + dim arrays + bitfields)
    Returns: (device_name, register_records, markdown_representation)
    """
    _reject_xml_dtd_or_entities(path)
    registers: list[dict[str, Any]] = []
    chip_name = ""

    # 1. Try official `cmsis-svd` package first
    try:
        from cmsis_svd.parser import SVDParser  # type: ignore[import-not-found]

        parser = SVDParser.for_xml_file(path)
        dev = parser.get_device()
        chip_name = getattr(dev, "name", "") or ""
        for periph in getattr(dev, "peripherals", []) or []:
            p_name = getattr(periph, "name", "") or ""
            p_base = int(getattr(periph, "base_address", 0) or 0)
            for reg in getattr(periph, "registers", []) or []:
                r_name = getattr(reg, "name", "") or ""
                r_off = int(getattr(reg, "address_offset", 0) or 0)
                r_size = int(getattr(reg, "size", 32) or 32)
                r_acc = _norm_svd_access(getattr(reg, "access", None))
                r_rst = int(getattr(reg, "reset_value", 0) or 0)
                r_desc = " ".join(str(getattr(reg, "description", "") or "").split())
                fields_out = []
                for fld in getattr(reg, "fields", []) or []:
                    lsb = int(getattr(fld, "bit_offset", 0) or 0)
                    width = max(1, int(getattr(fld, "bit_width", 1) or 1))
                    msb = lsb + width - 1
                    fields_out.append(
                        {
                            "name": getattr(fld, "name", "") or "",
                            "bits": f"[{msb}:{lsb}]" if msb != lsb else f"[{lsb}]",
                            "lsb": lsb,
                            "msb": msb,
                            "access": _norm_svd_access(getattr(fld, "access", None), default=r_acc),
                            "description": " ".join(str(getattr(fld, "description", "") or "").split()),
                        }
                    )
                fields_out.sort(key=lambda x: x["lsb"], reverse=True)
                registers.append(
                    {
                        "peripheral": p_name,
                        "base_address": f"0x{p_base:08X}",
                        "reg_name": r_name,
                        "address_offset": f"0x{r_off:04X}",
                        "abs_address": f"0x{(p_base + r_off):08X}",
                        "size_bits": r_size,
                        "access": r_acc,
                        "reset_value": f"0x{r_rst:08X}",
                        "description": r_desc,
                        "fields": fields_out,
                    }
                )
    except Exception:
        registers = []

    # 2. Try ARMify-Project/SVDSuite if cmsis-svd was unavailable or failed
    if not registers:
            try:
                import svdsuite  # type: ignore[import-not-found]

                if hasattr(svdsuite, "Process"):
                    proc = svdsuite.Process.from_svd_file(path)
                    dev = proc.get_processed_device()
                    chip_name = getattr(dev, "name", "") or ""
                    for periph in getattr(dev, "peripherals", []) or []:
                        p_name = getattr(periph, "name", "")
                        p_base = int(getattr(periph, "base_address", 0) or 0)
                        for reg in getattr(periph, "registers", []) or []:
                            r_name = getattr(reg, "name", "")
                            r_off = int(getattr(reg, "address_offset", 0) or 0)
                            r_size = int(getattr(reg, "size", 32) or 32)
                            r_acc = _norm_svd_access(getattr(reg, "access", None))
                            r_rst = int(getattr(reg, "reset_value", 0) or 0)
                            r_desc = " ".join(str(getattr(reg, "description", "") or "").split())
                            fields_out = []
                            for fld in getattr(reg, "fields", []) or []:
                                lsb = int(getattr(fld, "lsb", 0) or 0)
                                msb = int(getattr(fld, "msb", lsb) or lsb)
                                fields_out.append(
                                    {
                                        "name": getattr(fld, "name", ""),
                                        "bits": f"[{msb}:{lsb}]" if msb != lsb else f"[{lsb}]",
                                        "lsb": lsb,
                                        "msb": msb,
                                        "access": _norm_svd_access(getattr(fld, "access", None), default=r_acc),
                                        "description": " ".join(str(getattr(fld, "description", "") or "").split()),
                                    }
                                )
                            registers.append(
                                {
                                    "peripheral": p_name,
                                    "base_address": f"0x{p_base:08X}",
                                    "reg_name": r_name,
                                    "address_offset": f"0x{r_off:04X}",
                                    "abs_address": f"0x{(p_base + r_off):08X}",
                                    "size_bits": r_size,
                                    "access": r_acc,
                                    "reset_value": f"0x{r_rst:08X}",
                                    "description": r_desc,
                                    "fields": fields_out,
                                }
                            )
            except Exception:
                registers = []


    # 2. Built-in zero-dependency XML fallback (supports derivedFrom, dim arrays, & default inheritance)
    if not registers:
        tree = ET.parse(path)
        root = tree.getroot()
        chip_name = (root.findtext("name") or "").strip()
        dev_size = _parse_svd_int(root.findtext("size"), 32)
        dev_access = (root.findtext("access") or "read-write").strip()
        dev_reset = _parse_svd_int(root.findtext("resetValue"), 0)

        periph_elems: dict[str, ET.Element] = {}
        periph_list: list[ET.Element] = []
        peripherals_node = root.find("peripherals")
        if peripherals_node is not None:
            for p_el in peripherals_node.findall("peripheral"):
                pname = (p_el.findtext("name") or "").strip()
                if pname:
                    periph_elems[pname] = p_el
                    periph_list.append(p_el)

        def parse_fields(reg_el: ET.Element, default_acc: str) -> list[dict[str, Any]]:
            f_list: list[dict[str, Any]] = []
            fields_el = reg_el.find("fields")
            if fields_el is None:
                return f_list
            for f_el in fields_el.findall("field"):
                fname = (f_el.findtext("name") or "").strip()
                fdesc = " ".join((f_el.findtext("description") or "").split())
                facc = (f_el.findtext("access") or default_acc).strip()
                if f_el.find("bitOffset") is not None:
                    lsb = _parse_svd_int(f_el.findtext("bitOffset"), 0)
                    width = max(1, _parse_svd_int(f_el.findtext("bitWidth"), 1))
                    msb = lsb + width - 1
                elif f_el.find("lsb") is not None:
                    lsb = _parse_svd_int(f_el.findtext("lsb"), 0)
                    msb = _parse_svd_int(f_el.findtext("msb"), lsb)
                elif f_el.find("bitRange") is not None:
                    br = (f_el.findtext("bitRange") or "").strip("[] ")
                    parts = br.split(":")
                    msb = _parse_svd_int(parts[0], 0)
                    lsb = _parse_svd_int(parts[1], msb) if len(parts) > 1 else msb
                else:
                    lsb = msb = 0
                f_list.append(
                    {
                        "name": fname,
                        "bits": f"[{msb}:{lsb}]" if msb != lsb else f"[{lsb}]",
                        "lsb": lsb,
                        "msb": msb,
                        "access": facc,
                        "description": fdesc,
                    }
                )
            f_list.sort(key=lambda x: x["lsb"], reverse=True)
            return f_list

        def walk_reg_container(
            container: ET.Element,
            p_name: str,
            p_base: int,
            base_offset: int,
            prefix: str,
            inh_size: int,
            inh_acc: str,
            inh_rst: int,
        ) -> None:
            for r_el in container.findall("register"):
                raw_rname = (r_el.findtext("name") or "").strip()
                if not raw_rname:
                    continue
                off = base_offset + _parse_svd_int(r_el.findtext("addressOffset"), 0)
                r_size = _parse_svd_int(r_el.findtext("size"), inh_size)
                r_acc = (r_el.findtext("access") or inh_acc).strip()
                r_rst = _parse_svd_int(r_el.findtext("resetValue"), inh_rst)
                r_desc = " ".join((r_el.findtext("description") or "").split())
                flds = parse_fields(r_el, r_acc)

                dim = _parse_svd_int(r_el.findtext("dim"), 0)
                if dim > 0 and "%s" in raw_rname:
                    dim_inc = _parse_svd_int(r_el.findtext("dimIncrement"), r_size // 8)
                    dim_idx_raw = (r_el.findtext("dimIndex") or "").strip()
                    if "-" in dim_idx_raw:
                        a, b = dim_idx_raw.split("-", 1)
                        indices = [str(x) for x in range(_parse_svd_int(a, 0), _parse_svd_int(b, dim - 1) + 1)]
                    elif "," in dim_idx_raw:
                        indices = [x.strip() for x in dim_idx_raw.split(",") if x.strip()]
                    else:
                        indices = [str(x) for x in range(dim)]
                    for idx_pos, idx_label in enumerate(indices[:dim]):
                        inst_off = off + idx_pos * dim_inc
                        registers.append(
                            {
                                "peripheral": p_name,
                                "base_address": f"0x{p_base:08X}",
                                "reg_name": prefix + raw_rname.replace("%s", idx_label),
                                "address_offset": f"0x{inst_off:04X}",
                                "abs_address": f"0x{(p_base + inst_off):08X}",
                                "size_bits": r_size,
                                "access": r_acc,
                                "reset_value": f"0x{r_rst:08X}",
                                "description": r_desc,
                                "fields": flds,
                            }
                        )
                else:
                    registers.append(
                        {
                            "peripheral": p_name,
                            "base_address": f"0x{p_base:08X}",
                            "reg_name": prefix + raw_rname,
                            "address_offset": f"0x{off:04X}",
                            "abs_address": f"0x{(p_base + off):08X}",
                            "size_bits": r_size,
                            "access": r_acc,
                            "reset_value": f"0x{r_rst:08X}",
                            "description": r_desc,
                            "fields": flds,
                        }
                    )

            for c_el in container.findall("cluster"):
                cname = (c_el.findtext("name") or "").strip().replace("%s", "0")
                c_off = base_offset + _parse_svd_int(c_el.findtext("addressOffset"), 0)
                c_pref = f"{prefix}{cname}_" if cname else prefix
                walk_reg_container(c_el, p_name, p_base, c_off, c_pref, inh_size, inh_acc, inh_rst)

        for p_el in periph_list:
            p_name = (p_el.findtext("name") or "").strip()
            p_base = _parse_svd_int(p_el.findtext("baseAddress"), 0)
            derived = p_el.attrib.get("derivedFrom")
            src_el = periph_elems.get(derived, p_el) if derived else p_el
            p_size = _parse_svd_int(p_el.findtext("size") or src_el.findtext("size"), dev_size)
            p_acc = (p_el.findtext("access") or src_el.findtext("access") or dev_access).strip()
            p_rst = _parse_svd_int(p_el.findtext("resetValue") or src_el.findtext("resetValue"), dev_reset)
            regs_node = p_el.find("registers")
            if regs_node is None and src_el is not p_el:
                regs_node = src_el.find("registers")
            if regs_node is not None:
                walk_reg_container(regs_node, p_name, p_base, 0, "", p_size, p_acc, p_rst)

    # Render clean Markdown representation grouped by peripheral so FTS5 + chunk_structured_text index it too
    by_p: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in registers:
        by_p[r["peripheral"]].append(r)

    md_lines = [f"# {chip_name or os.path.basename(path)} CMSIS-SVD Register Map", ""]
    for p_name, rlist in by_p.items():
        base_addr = rlist[0]["base_address"] if rlist else "0x00000000"
        md_lines.extend(
            [
                f"## Peripheral {p_name} (Base {base_addr})",
                "",
                "| Offset | Abs Address | Register | Access | Reset | Bitfields & Description |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for r in rlist:
            fld_summary = "; ".join(f"{f['name']}{f['bits']}" for f in r["fields"][:16])
            if len(r["fields"]) > 16:
                fld_summary += f" (+{len(r['fields']) - 16} fields)"
            desc = f"{r['description']} — Fields: {fld_summary}" if fld_summary else r["description"]
            desc = desc.replace("|", "/")
            md_lines.append(
                f"| {r['address_offset']} | {r['abs_address']} | `{r['reg_name']}` | {r['access']} | {r['reset_value']} | {desc} |"
            )
        md_lines.append("")

    return chip_name, registers, "\n".join(md_lines)


def _tokenize_sexpr(text: str) -> list[str]:
    tokens: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif c in ("(", ")"):
            tokens.append(c)
            i += 1
        elif c == '"':
            j = i + 1
            buf = []
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif text[j] == '"':
                    j += 1
                    break
                else:
                    buf.append(text[j])
                    j += 1
            tokens.append("".join(buf))
            i = j
        else:
            j = i
            while j < n and (not text[j].isspace()) and text[j] not in ("(", ")"):
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def _parse_sexpr_tree(tokens: list[str]) -> list[Any]:
    stack: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            new_list: list[Any] = []
            stack[-1].append(new_list)
            stack.append(new_list)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(tok)
    return stack[0]


def get_kicad_parser_name() -> str:
    try:
        import kiutils.schematic  # type: ignore[import-not-found]
        _ = kiutils.schematic
        return "kiutils"
    except Exception:
        pass
    return "builtin-sexpr"


def parse_kicad_sexpr_to_markdown(
    raw: str,
    orig_filename: str,
    ext: str,
    file_path: str | None = None,
) -> tuple[str, str]:
    """
    Parse KiCad 6–10 `.kicad_sch` (schematic) or `.kicad_sym` (symbol library) files
    into deterministic Markdown component/BOM, net-label, pin-table, and conflict summaries.
    Tries mature `kiutils` first; falls back cleanly to built-in S-expression parser for
    KiCad 9/10 edge tokens or partial files.
    """
    stem = os.path.splitext(orig_filename)[0]
    components: list[dict[str, str]] = []
    net_labels: dict[str, set[str]] = defaultdict(set)
    lib_symbols: dict[str, list[tuple[str, str, str]]] = defaultdict(list)  # sym_name -> [(num, name, etype)]

    parsed_via_kiutils = False
    try:
        ext_l = ext.lower()
        if ext_l == ".kicad_sch" and file_path and os.path.exists(file_path):
            from kiutils.schematic import Schematic  # type: ignore[import-not-found]

            sch = Schematic.from_file(file_path)
            for sym in getattr(sch, "schematicSymbols", []) or []:
                props = {getattr(p, "key", ""): getattr(p, "value", "") for p in (getattr(sym, "properties", []) or [])}
                ref = props.get("Reference", "")
                if ref and not ref.startswith("#PWR") and not ref.startswith("#FLG"):
                    components.append(
                        {
                            "ref": ref,
                            "value": props.get("Value", ""),
                            "lib_id": str(getattr(sym, "libId", "") or ""),
                            "footprint": props.get("Footprint", ""),
                            "lcsc": props.get("LCSC", props.get("LCSC Part", props.get("JLCPCB Part", ""))),
                        }
                    )
            for lb in getattr(sch, "labels", []) or []:
                txt = str(getattr(lb, "text", "") or "").strip()
                if txt:
                    net_labels["label"].add(txt)
            for lb in getattr(sch, "globalLabels", []) or []:
                txt = str(getattr(lb, "text", "") or "").strip()
                if txt:
                    net_labels["global_label"].add(txt)
            for lb in getattr(sch, "hierarchicalLabels", []) or []:
                txt = str(getattr(lb, "text", "") or "").strip()
                if txt:
                    net_labels["hierarchical_label"].add(txt)
            for lsym in getattr(sch, "libSymbols", []) or []:
                sname = str(getattr(lsym, "entryName", "") or getattr(lsym, "libId", "") or "Symbol")
                for unit in [lsym] + list(getattr(lsym, "units", []) or []):
                    for pin in getattr(unit, "pins", []) or []:
                        lib_symbols[sname].append(
                            (
                                str(getattr(pin, "number", "") or ""),
                                str(getattr(pin, "name", "") or ""),
                                str(getattr(pin, "electricalType", "") or ""),
                            )
                        )
            parsed_via_kiutils = bool(components or net_labels or lib_symbols)
        elif ext_l == ".kicad_sym" and file_path and os.path.exists(file_path):
            from kiutils.symbol import SymbolLib  # type: ignore[import-not-found]

            slib = SymbolLib.from_file(file_path)
            for lsym in getattr(slib, "symbols", []) or []:
                sname = str(getattr(lsym, "entryName", "") or "Symbol")
                for unit in [lsym] + list(getattr(lsym, "units", []) or []):
                    for pin in getattr(unit, "pins", []) or []:
                        lib_symbols[sname].append(
                            (
                                str(getattr(pin, "number", "") or ""),
                                str(getattr(pin, "name", "") or ""),
                                str(getattr(pin, "electricalType", "") or ""),
                            )
                        )
            parsed_via_kiutils = bool(lib_symbols)
    except Exception:
        parsed_via_kiutils = False

    root: list[Any] = []
    if not parsed_via_kiutils:
        trees = _parse_sexpr_tree(_tokenize_sexpr(raw))
        root = trees[0] if trees and isinstance(trees[0], list) else []

    def walk(node: Any) -> None:
        if not isinstance(node, list) or not node:
            return
        head = node[0] if isinstance(node[0], str) else ""

        if head == "symbol" and len(node) > 1:
            # Distinguish library symbol definition `(symbol "NAME" ... (pin ...))` vs placed instance `(symbol (lib_id ...))`
            has_lib_id = any(isinstance(ch, list) and ch and ch[0] == "lib_id" for ch in node[1:])
            if has_lib_id:
                props: dict[str, str] = {}
                lib_id = ""
                for ch in node[1:]:
                    if isinstance(ch, list) and ch:
                        if ch[0] == "lib_id" and len(ch) >= 2:
                            lib_id = str(ch[1])
                        elif ch[0] == "property" and len(ch) >= 3:
                            props[str(ch[1])] = str(ch[2])
                ref = props.get("Reference", "")
                if ref and not ref.startswith("#PWR") and not ref.startswith("#FLG"):
                    components.append(
                        {
                            "ref": ref,
                            "value": props.get("Value", ""),
                            "lib_id": lib_id,
                            "footprint": props.get("Footprint", ""),
                            "lcsc": props.get("LCSC", props.get("LCSC Part", props.get("JLCPCB Part", ""))),
                        }
                    )
            else:
                sym_name = str(node[1]) if isinstance(node[1], str) else "Symbol"
                for ch in node[2:]:
                    if isinstance(ch, list) and ch:
                        if ch[0] == "pin" and len(ch) >= 3:
                            etype = str(ch[1])
                            p_name = ""
                            p_num = ""
                            for sub in ch[2:]:
                                if isinstance(sub, list) and len(sub) >= 2:
                                    if sub[0] == "name":
                                        p_name = str(sub[1])
                                    elif sub[0] == "number":
                                        p_num = str(sub[1])
                            if p_num or p_name:
                                lib_symbols[sym_name].append((p_num, p_name, etype))
                        elif ch[0] == "symbol":
                            # Sub-unit inside symbol definition: merge pins into parent base name
                            base_sym = re.sub(r"_\d+_\d+$", "", sym_name)
                            for sub in ch[2:]:
                                if isinstance(sub, list) and sub and sub[0] == "pin" and len(sub) >= 3:
                                    etype = str(sub[1])
                                    p_name, p_num = "", ""
                                    for psub in sub[2:]:
                                        if isinstance(psub, list) and len(psub) >= 2:
                                            if psub[0] == "name":
                                                p_name = str(psub[1])
                                            elif psub[0] == "number":
                                                p_num = str(psub[1])
                                    if p_num or p_name:
                                        lib_symbols[base_sym].append((p_num, p_name, etype))
                return

        elif head in {"label", "global_label", "hierarchical_label"} and len(node) >= 2:
            net_labels[head].add(str(node[1]))

        for ch in node[1:]:
            if isinstance(ch, list):
                walk(ch)

    if not parsed_via_kiutils:
        walk(root)

    title = f"{stem} ({'KiCad Schematic' if ext == '.kicad_sch' else 'KiCad Symbol Library'})"
    md: list[str] = [f"# {title}", ""]

    if components:
        components.sort(key=lambda c: c["ref"])
        md.extend(
            [
                f"## Placed Components ({len(components)})",
                "",
                "| Reference | Value | Library Symbol | Footprint | LCSC / Part # |",
                "| :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for c in components:
            md.append(
                f"| `{c['ref']}` | `{c['value']}` | `{c['lib_id']}` | `{c['footprint']}` | {c['lcsc'] or '-'} |"
            )
        md.append("")

    if net_labels:
        md.extend(["## Schematic Net Labels", ""])
        for ltype in ("global_label", "hierarchical_label", "label"):
            vals = sorted(net_labels.get(ltype, set()))
            if vals:
                md.append(f"### {ltype} ({len(vals)})")
                md.append(", ".join(f"`{v}`" for v in vals))
                md.append("")

    if lib_symbols:
        md.extend(["## Symbol Pinout Definitions & Electrical Types", ""])
        for sname, pins in sorted(lib_symbols.items()):
            # Deduplicate multi-unit pins and check duplicate pin numbers
            seen_nums: dict[str, list[tuple[str, str]]] = defaultdict(list)
            dedup_pins = list(dict.fromkeys(pins))
            for pnum, pname, etype in dedup_pins:
                if pnum:
                    seen_nums[pnum].append((pname, etype))

            md.extend(
                [
                    f"### Symbol `{sname}` ({len(dedup_pins)} pins)",
                    "",
                    "| Pin # | Pin Name | Electrical Type | Conflict Check |",
                    "| :--- | :--- | :--- | :--- |",
                ]
            )
            for pnum, pname, etype in sorted(dedup_pins, key=lambda x: (len(x[0]), x[0])):
                conflict = "OK"
                if pnum and len(seen_nums[pnum]) > 1:
                    conflict = f"WARNING: Duplicate Pin #{pnum} mapped to {seen_nums[pnum]}"
                md.append(f"| `{pnum}` | `{pname}` | `{etype}` | {conflict} |")
            md.append("")

    return title, "\n".join(md)


# ---------------------------------------------------------------------------
# Phase 4: Pluggable Embeddings (model2vec / fastembed / openai-compatible)
# ---------------------------------------------------------------------------

class PluggableEmbedder:
    """Lazy-initialized embedding client supporting CPU-static model2vec, ONNX fastembed, or OpenAI API."""

    def __init__(self) -> None:
        self.provider = EMBEDDING_PROVIDER
        self._lock = threading.Lock()
        self._model: Any = None
        self._dim: int | None = None
        self._failed = False

    @property
    def enabled(self) -> bool:
        return self.provider in {"model2vec", "fastembed", "openai"} and not self._failed

    def _ensure_loaded(self) -> bool:
        if not self.enabled:
            return False
        if self._model is not None or self.provider == "openai":
            return True
        with self._lock:
            if self._model is not None:
                return True
            try:
                if self.provider == "model2vec":
                    from model2vec import StaticModel  # type: ignore[import-not-found]

                    mname = EMBEDDING_MODEL or "minishlab/potion-multilingual-128M"
                    self._model = StaticModel.from_pretrained(mname)
                elif self.provider == "fastembed":
                    from fastembed import TextEmbedding  # type: ignore[import-not-found]

                    mname = EMBEDDING_MODEL or "intfloat/multilingual-e5-small"
                    cache_dir = os.environ.get("FASTEMBED_CACHE_PATH") or os.path.join(DATA_DIR, "models")
                    self._model = TextEmbedding(model_name=mname, cache_dir=cache_dir)
            except Exception as e:
                print(f"[{now_iso()}] [Embedder] disabled ({self.provider} load error: {e})", flush=True)
                self._failed = True
                return False
        return True

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts or not self._ensure_loaded():
            return []
        try:
            if self.provider == "model2vec":
                arr = self._model.encode(texts)
                vecs = [list(map(float, row)) for row in arr]
            elif self.provider == "fastembed":
                vecs = [list(map(float, row)) for row in self._model.embed(texts)]
            elif self.provider == "openai":
                if not EMBEDDING_API_BASE:
                    return []
                ep = EMBEDDING_API_BASE if EMBEDDING_API_BASE.endswith("/embeddings") else f"{EMBEDDING_API_BASE}/embeddings"
                mname = EMBEDDING_MODEL or "text-embedding-3-small"
                headers = {"Content-Type": "application/json"}
                if EMBEDDING_API_KEY:
                    headers["Authorization"] = f"Bearer {EMBEDDING_API_KEY}"
                resp = httpx.post(
                    ep,
                    headers=headers,
                    json={"model": mname, "input": [t[:4000] for t in texts]},
                    timeout=30.0,
                )
                if resp.status_code != 200:
                    return []
                items = sorted(resp.json().get("data", []), key=lambda x: x.get("index", 0))
                vecs = [list(map(float, it["embedding"])) for it in items]
            else:
                return []

            normed: list[list[float]] = []
            for v in vecs:
                norm = math.sqrt(sum(x * x for x in v)) or 1.0
                normed.append([x / norm for x in v])
            if normed and self._dim is None:
                self._dim = len(normed[0])
            return normed
        except Exception as e:
            print(f"[{now_iso()}] [Embedder] encode skipped ({type(e).__name__}: {e})", flush=True)
            return []


def _pack_f32(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_f32(blob: bytes) -> tuple[float, ...]:
    n = len(blob) // 4
    return struct.unpack(f"<{n}f", blob)


# ---------------------------------------------------------------------------
# Core Engine Class (v2.0)
# ---------------------------------------------------------------------------

class HardwareDocsEngine:
    def __init__(self, docs_dir: str = DOCS_DIR, data_dir: str = DATA_DIR):
        self.docs_dir = docs_dir
        self.data_dir = data_dir
        self.db_path = os.path.join(data_dir, "pages.db")
        self.render_cache_dir = os.path.join(data_dir, "cache", "renders")
        self.catalog_data_path = os.path.join(data_dir, "catalog.yaml")
        self.catalog_docs_path = os.path.join(docs_dir, "_index", "catalog.yaml")
        # Write lock protects mutations only; WAL read queries run concurrently lock-free!
        self._lock = threading.RLock()
        self._simple_fts_available = False
        self._jieba_available = _get_jieba() is not None
        self._sqlite_vec_available = False
        self._embedder = PluggableEmbedder()
        self._last_write_ts = 0.0
        self._ensure_dirs()
        self._init_db()

    def _ensure_dirs(self) -> None:
        for cat in CATEGORIES:
            os.makedirs(os.path.join(self.docs_dir, cat), exist_ok=True)
        os.makedirs(os.path.join(self.docs_dir, "99-inbox"), exist_ok=True)
        os.makedirs(os.path.join(self.docs_dir, "_index"), exist_ok=True)
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.render_cache_dir, exist_ok=True)

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=30000;")
        con.execute("PRAGMA synchronous=NORMAL;")
        con.execute("PRAGMA temp_store=MEMORY;")

        # Load optional native extensions only when probed available in _init_db() (HD-06)
        want_simple = getattr(self, "_simple_ext_loadable", None)
        want_vec = getattr(self, "_vec_ext_loadable", None)
        if (want_simple is True or want_vec is True) and hasattr(con, "enable_load_extension"):
            try:
                con.enable_load_extension(True)
                if want_simple is True and SIMPLE_EXT_PATH:
                    try:
                        con.load_extension(SIMPLE_EXT_PATH, "sqlite3_simple_init")
                    except Exception:
                        con.load_extension(SIMPLE_EXT_PATH)
                if want_vec is True and sqlite_vec is not None:
                    sqlite_vec.load(con)
            except Exception as exc:
                logger.warning("Optional SQLite extension load failed: %s", exc)
            finally:
                try:
                    con.enable_load_extension(False)
                except Exception:
                    pass
        return con

    def _probe_sqlite_extensions_locked(self) -> None:
        self._simple_ext_loadable = False
        self._vec_ext_loadable = False
        self._simple_fts_available = False
        self._sqlite_vec_available = False
        con = sqlite3.connect(":memory:")
        try:
            if not hasattr(con, "enable_load_extension"):
                return
            con.enable_load_extension(True)
            if USE_SIMPLE_TOKENIZER and SIMPLE_EXT_PATH:
                so_candidates = [SIMPLE_EXT_PATH, f"{SIMPLE_EXT_PATH}.so", f"{SIMPLE_EXT_PATH}.dylib"]
                if any(os.path.exists(p) for p in so_candidates):
                    try:
                        try:
                            con.load_extension(SIMPLE_EXT_PATH, "sqlite3_simple_init")
                        except Exception:
                            con.load_extension(SIMPLE_EXT_PATH)
                        con.execute("SELECT simple_query('测试')").fetchone()
                        self._simple_ext_loadable = True
                        self._simple_fts_available = True
                    except Exception as exc:
                        logger.warning("Optional simple FTS extension unavailable: %s", exc)
            if sqlite_vec is not None:
                try:
                    sqlite_vec.load(con)
                    self._vec_ext_loadable = True
                    self._sqlite_vec_available = True
                except Exception as exc:
                    logger.warning("Optional sqlite-vec extension unavailable: %s", exc)
        finally:
            try:
                con.enable_load_extension(False)
            except Exception:
                pass
            con.close()

    def _fts_tokenize_clause(self) -> str:
        if self._simple_fts_available:
            return "tokenize='simple'"
        return "tokenize=\"unicode61 remove_diacritics 2 tokenchars '_-./'\""

    def _init_db(self) -> None:
        with self._lock:
            self._probe_sqlite_extensions_locked()
            con = self._conn()
            try:
                con.execute("PRAGMA journal_mode=WAL;")
                con.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS documents (
                        doc_id TEXT PRIMARY KEY,
                        sha256 TEXT UNIQUE NOT NULL,
                        category TEXT NOT NULL,
                        device TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        rel_path TEXT NOT NULL,
                        orig_filename TEXT NOT NULL,
                        ext TEXT NOT NULL,
                        doc_type TEXT NOT NULL,
                        version TEXT NOT NULL,
                        size INTEGER NOT NULL,
                        total_pages INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        toc_json TEXT NOT NULL,
                        aliases_json TEXT NOT NULL,
                        ingested_at TEXT NOT NULL,
                        mtime REAL NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_documents_cat_dev ON documents(category, device);
                    CREATE INDEX IF NOT EXISTS idx_documents_doctype ON documents(device, doc_type);

                    CREATE TABLE IF NOT EXISTS pages_meta (
                        doc_id TEXT NOT NULL,
                        page INTEGER NOT NULL,
                        content TEXT NOT NULL,
                        ctx_header TEXT NOT NULL DEFAULT '',
                        section_path TEXT NOT NULL DEFAULT '',
                        has_tables INTEGER NOT NULL DEFAULT 0,
                        extraction_source TEXT NOT NULL DEFAULT 'text',
                        PRIMARY KEY (doc_id, page)
                    );

                    CREATE TABLE IF NOT EXISTS doc_toc (
                        doc_id TEXT NOT NULL,
                        node_id TEXT NOT NULL,
                        parent_id TEXT,
                        seq INTEGER NOT NULL,
                        level INTEGER NOT NULL,
                        title TEXT NOT NULL,
                        breadcrumb TEXT NOT NULL,
                        start_page INTEGER NOT NULL,
                        end_page INTEGER NOT NULL,
                        has_tables INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (doc_id, node_id)
                    );
                    CREATE INDEX IF NOT EXISTS idx_doc_toc_pages ON doc_toc(doc_id, start_page, end_page);
                    CREATE INDEX IF NOT EXISTS idx_doc_toc_parent ON doc_toc(doc_id, parent_id, seq);

                    CREATE TABLE IF NOT EXISTS svd_registers (
                        doc_id TEXT NOT NULL,
                        device TEXT NOT NULL,
                        peripheral TEXT NOT NULL,
                        base_address TEXT NOT NULL,
                        reg_name TEXT NOT NULL,
                        address_offset TEXT NOT NULL,
                        abs_address TEXT NOT NULL,
                        size_bits INTEGER NOT NULL,
                        access TEXT NOT NULL,
                        reset_value TEXT NOT NULL,
                        description TEXT NOT NULL,
                        fields_json TEXT NOT NULL,
                        PRIMARY KEY (doc_id, peripheral, reg_name)
                    );
                    CREATE INDEX IF NOT EXISTS idx_svd_dev_periph ON svd_registers(device, peripheral);
                    CREATE INDEX IF NOT EXISTS idx_svd_reg_name ON svd_registers(reg_name);

                    CREATE TABLE IF NOT EXISTS pages_vec_blob (
                        doc_id TEXT NOT NULL,
                        page INTEGER NOT NULL,
                        device TEXT NOT NULL,
                        category TEXT NOT NULL,
                        dim INTEGER NOT NULL,
                        embedding BLOB NOT NULL,
                        PRIMARY KEY (doc_id, page)
                    );
                    CREATE INDEX IF NOT EXISTS idx_vec_blob_scope ON pages_vec_blob(category, device);

                    CREATE TABLE IF NOT EXISTS engine_meta (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL
                    );
                    """
                )

                user_ver = int(con.execute("PRAGMA user_version").fetchone()[0])
                pm_cols = {r[1] for r in con.execute("PRAGMA table_info(pages_meta)").fetchall()}
                if "ctx_header" not in pm_cols:
                    con.execute("ALTER TABLE pages_meta ADD COLUMN ctx_header TEXT NOT NULL DEFAULT ''")
                if "section_path" not in pm_cols:
                    con.execute("ALTER TABLE pages_meta ADD COLUMN section_path TEXT NOT NULL DEFAULT ''")
                if "has_tables" not in pm_cols:
                    con.execute("ALTER TABLE pages_meta ADD COLUMN has_tables INTEGER NOT NULL DEFAULT 0")
                if "extraction_source" not in pm_cols:
                    con.execute("ALTER TABLE pages_meta ADD COLUMN extraction_source TEXT NOT NULL DEFAULT 'text'")

                tok_clause = self._fts_tokenize_clause()
                use_jieba_idx = (not self._simple_fts_available) and self._jieba_available
                tok_sig = f"{tok_clause}|jieba={int(use_jieba_idx)}"
                prev_tok_row = con.execute("SELECT value FROM engine_meta WHERE key='fts_tokenizer'").fetchone()
                prev_tok = prev_tok_row["value"] if prev_tok_row else ""

                fts_broken_tokenizer = False
                try:
                    fts_cols = {r[1] for r in con.execute("PRAGMA table_info(pages_fts)").fetchall()}
                except sqlite3.OperationalError:
                    fts_cols = set()
                    fts_broken_tokenizer = True

                tri_exists = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages_fts_tri'"
                ).fetchone()

                need_fts_rebuild = (
                    fts_broken_tokenizer
                    or (user_ver < SCHEMA_VERSION)
                    or ("ctx_header" not in fts_cols)
                    or (not tri_exists)
                    or (prev_tok != tok_sig)
                )

                if need_fts_rebuild:
                    try:
                        con.execute("DROP TABLE IF EXISTS pages_fts")
                    except sqlite3.OperationalError:
                        # Recover cleanly when pages_fts was built with a custom tokenizer not loaded in this env
                        con.execute("PRAGMA writable_schema = ON")
                        con.execute("DELETE FROM sqlite_master WHERE name = 'pages_fts' OR name LIKE 'pages_fts_%'")
                        con.execute("PRAGMA writable_schema = OFF")
                        con.commit()
                        con.close()
                        con = self._conn()

                    con.executescript(
                        f"""
                        DROP TABLE IF EXISTS pages_fts_tri;

                        CREATE VIRTUAL TABLE pages_fts USING fts5(
                            doc_id UNINDEXED,
                            device,
                            category,
                            filename,
                            page UNINDEXED,
                            ctx_header,
                            content,
                            {tok_clause}
                        );

                        CREATE VIRTUAL TABLE pages_fts_tri USING fts5(
                            doc_id UNINDEXED,
                            device,
                            category UNINDEXED,
                            filename,
                            page UNINDEXED,
                            ctx_header,
                            content,
                            tokenize='trigram'
                        );
                        """
                    )

                    existing_docs = con.execute("SELECT * FROM documents").fetchall()
                    for d in existing_docs:
                        doc_id = d["doc_id"]
                        total_pages = max(1, int(d["total_pages"]))
                        raw_toc = json.loads(d["toc_json"] or "[]")
                        aliases = json.loads(d["aliases_json"] or "[]")
                        toc_nodes = build_toc_hierarchy(raw_toc, total_pages)

                        con.execute("DELETE FROM doc_toc WHERE doc_id = ?", (doc_id,))
                        if toc_nodes:
                            con.executemany(
                                """
                                INSERT INTO doc_toc (
                                    doc_id, node_id, parent_id, seq, level, title,
                                    breadcrumb, start_page, end_page, has_tables
                                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                                """,
                                [
                                    (
                                        doc_id,
                                        nd["node_id"],
                                        nd["parent_id"],
                                        nd["seq"],
                                        nd["level"],
                                        nd["title"],
                                        nd["breadcrumb"],
                                        nd["start_page"],
                                        nd["end_page"],
                                        nd["has_tables"],
                                    )
                                    for nd in toc_nodes
                                ],
                            )

                        sec_map = build_page_section_map(toc_nodes, total_pages)
                        pm_rows = con.execute(
                            "SELECT page, content FROM pages_meta WHERE doc_id = ? ORDER BY page ASC",
                            (doc_id,),
                        ).fetchall()
                        fts_batch = []
                        tri_batch = []
                        for pm in pm_rows:
                            pg = int(pm["page"])
                            txt = pm["content"] or ""
                            sec = sec_map.get(pg, "")
                            ctx_hdr = compose_ctx_header(
                                device=d["device"],
                                category=d["category"],
                                doc_type=d["doc_type"],
                                version=d["version"],
                                filename=d["filename"],
                                aliases=aliases,
                                section_path=sec,
                                page=pg,
                                total_pages=total_pages,
                            )
                            con.execute(
                                "UPDATE pages_meta SET ctx_header = ?, section_path = ? WHERE doc_id = ? AND page = ?",
                                (ctx_hdr, sec, doc_id, pg),
                            )
                            fts_ctx = prepare_fts_text(ctx_hdr, use_jieba=use_jieba_idx)
                            fts_txt = prepare_fts_text(txt, use_jieba=use_jieba_idx)
                            fts_batch.append((doc_id, d["device"], d["category"], d["filename"], pg, fts_ctx, fts_txt))
                            tri_batch.append((doc_id, d["device"], d["category"], d["filename"], pg, ctx_hdr, txt))

                        if fts_batch:
                            con.executemany(
                                "INSERT INTO pages_fts (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                fts_batch,
                            )
                            con.executemany(
                                "INSERT INTO pages_fts_tri (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                tri_batch,
                            )

                    con.execute(
                        "INSERT OR REPLACE INTO engine_meta (key, value) VALUES ('fts_tokenizer', ?)",
                        (tok_sig,),
                    )
                    con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

                con.commit()
            finally:
                con.close()

    def _ensure_vec0_table(self, con: sqlite3.Connection, dim: int) -> bool:
        """Lazily create or verify `sqlite-vec` `pages_vec` virtual table matching embedding dimension."""
        if not self._sqlite_vec_available or dim <= 0:
            return False
        row = con.execute("SELECT value FROM engine_meta WHERE key='vec_dim'").fetchone()
        cur_dim = int(row["value"]) if row else 0
        exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages_vec'").fetchone()
        if exists and cur_dim == dim:
            return True
        try:
            con.execute("DROP TABLE IF EXISTS pages_vec")
            con.execute(
                f"""
                CREATE VIRTUAL TABLE pages_vec USING vec0(
                    doc_id TEXT,
                    page INTEGER,
                    device TEXT,
                    category TEXT,
                    doc_type TEXT,
                    embedding float[{dim}] distance_metric=cosine
                )
                """
            )
            con.execute("INSERT OR REPLACE INTO engine_meta (key, value) VALUES ('vec_dim', ?)", (str(dim),))
            return True
        except Exception:
            return False

    # ---------- Extraction & Classification ----------

    def _build_summary(self, pages: list[tuple[int, str]], title: str, orig_filename: str) -> str:
        first_txt = pages[0][1] if pages else ""
        acc: list[str] = []
        total_len = 0
        for ln in first_txt.splitlines():
            s = " ".join(ln.strip().split())
            if len(s) < 4 or s.startswith("<!--"):
                continue
            acc.append(s)
            total_len += len(s)
            if total_len >= 260:
                break
        summary = " · ".join(acc) if acc else (title or os.path.splitext(orig_filename)[0])
        return summary[:320]

    def _extract_document(self, path: str, orig_filename: str) -> dict[str, Any]:
        ext = os.path.splitext(path)[1].lower()
        pages: list[tuple[int, str]] = []
        page_table_flags: dict[int, bool] = {}
        page_sources: dict[int, str] = {}
        toc_nodes: list[dict[str, Any]] = []
        svd_records: list[dict[str, Any]] = []
        title = ""

        if ext == ".pdf":
            if fitz is None:
                raise RuntimeError("PyMuPDF (pymupdf) is required to extract PDF files.")
            with fitz.open(path) as doc:
                meta = doc.metadata or {}
                title = (meta.get("title") or "").strip()
                raw_toc = doc.get_toc(simple=True) or []

                pages_raw_blocks: list[tuple[float, float, list[tuple[Any, ...]], int]] = []
                for idx in range(len(doc)):
                    p_obj = doc[idx]
                    rect = p_obj.rect
                    blks = p_obj.get_text("blocks") or []
                    try:
                        draw_cnt = len(p_obj.get_drawings())
                    except Exception:
                        draw_cnt = 0
                    pages_raw_blocks.append((float(rect.width), float(rect.height), blks, draw_cnt))

                cleaned = strip_running_furniture_and_order_blocks(pages_raw_blocks)

                # Optional selective bordered-table enrichment & scanned-page OCR fallback
                plum_doc = None
                if ENABLE_PDFPLUMBER_TABLES and pdfplumber is not None:
                    try:
                        plum_doc = pdfplumber.open(path)
                    except Exception:
                        plum_doc = None

                try:
                    for pg, txt, has_tbl in cleaned:
                        src_tag = "text"
                        final_txt = txt

                        # Scanned page fallback: almost no vector text but contains raster image(s)
                        if len(final_txt.strip()) < 30 and ENABLE_OCR:
                            try:
                                p_obj = doc[pg - 1]
                                if p_obj.get_images():
                                    pix = p_obj.get_pixmap(dpi=200)
                                    ocr_txt = run_lightweight_ocr(pix.tobytes("png"))
                                    if ocr_txt:
                                        final_txt = f"[OCR]\n{ocr_txt}"
                                        src_tag = "ocr"
                            except Exception as exc:
                                logger.warning("OCR extraction failed on %s p%d: %s", orig_filename, pg, exc)

                        # Optional pdfplumber Markdown table supplement on table-flagged pages
                        if plum_doc is not None and has_tbl and (pg - 1) < len(plum_doc.pages):
                            try:
                                tbls = plum_doc.pages[pg - 1].extract_tables() or []
                                md_tbls = []
                                for tb in tbls[:4]:
                                    clean_rows = [
                                        [" ".join(str(c or "").split()).replace("|", "/") for c in row]
                                        for row in tb
                                        if row and any(c for c in row)
                                    ]
                                    if len(clean_rows) >= 2:
                                        hdr = "| " + " | ".join(clean_rows[0]) + " |"
                                        sep = "| " + " | ".join("---" for _ in clean_rows[0]) + " |"
                                        bdy = ["| " + " | ".join(r) + " |" for r in clean_rows[1:]]
                                        md_tbls.append("\n".join([hdr, sep] + bdy))
                                if md_tbls:
                                    final_txt = final_txt + "\n\n[Structured Tables]\n" + "\n\n".join(md_tbls)
                            except Exception as exc:
                                logger.warning("pdfplumber table extract failed on %s p%d: %s", orig_filename, pg, exc)

                        pages.append((pg, final_txt.strip()))
                        page_table_flags[pg] = has_tbl
                        page_sources[pg] = src_tag
                finally:
                    if plum_doc is not None:
                        try:
                            plum_doc.close()
                        except Exception:
                            pass

                toc_nodes = build_toc_hierarchy(raw_toc, max(1, len(pages)), page_table_flags)

        elif ext == ".svd":
            chip_name, svd_records, md_repr = parse_cmsis_svd_file(path)
            title = f"{chip_name or os.path.splitext(orig_filename)[0]} CMSIS-SVD"
            structured_pages, toc_nodes, _ = chunk_structured_text(md_repr, ext=".md", chunk_size=3800, overlap_chars=250)
            for pg, txt, has_tbl in structured_pages:
                pages.append((pg, txt))
                page_table_flags[pg] = has_tbl
                page_sources[pg] = "structured"

        elif ext in {".kicad_sch", ".kicad_sym"}:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            title, md_repr = parse_kicad_sexpr_to_markdown(raw, orig_filename, ext, file_path=path)
            structured_pages, toc_nodes, _ = chunk_structured_text(md_repr, ext=".md", chunk_size=3800, overlap_chars=250)
            for pg, txt, has_tbl in structured_pages:
                pages.append((pg, txt))
                page_table_flags[pg] = has_tbl
                page_sources[pg] = "structured"

        elif ext in {".md", ".txt", ".csv"}:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            structured_pages, toc_nodes, md_title = chunk_structured_text(
                raw, ext=ext, chunk_size=3800, overlap_chars=300
            )
            if md_title:
                title = md_title
            for pg, txt, has_tbl in structured_pages:
                pages.append((pg, txt))
                page_table_flags[pg] = has_tbl
                page_sources[pg] = "structured"

        else:
            # Images (.png, .jpg, .jpeg, .webp) -> Run lightweight offline OCR if available
            stem = os.path.splitext(orig_filename)[0]
            title = stem
            ocr_txt = run_lightweight_ocr(path)
            if ocr_txt:
                pages.append((1, f"[Image Asset OCR: {orig_filename}]\n{ocr_txt}"))
                page_sources[1] = "ocr"
            else:
                pages.append((1, f"[Image Asset] {orig_filename}"))
                page_sources[1] = "text"
            page_table_flags[1] = False

        if not pages:
            pages.append((1, ""))
            page_table_flags[1] = False
            page_sources[1] = "text"

        total_pages = max(1, len(pages))
        front_text = "\n".join(txt for _, txt in pages[:3])
        summary = _llm_enrich_summary(orig_filename, front_text) or self._build_summary(
            pages, title, orig_filename
        )
        return {
            "ext": ext,
            "title": title or os.path.splitext(orig_filename)[0],
            "toc": toc_nodes,
            "pages": pages,
            "page_table_flags": page_table_flags,
            "page_sources": page_sources,
            "svd_records": svd_records,
            "total_pages": total_pages,
            "front_text": front_text,
            "summary": summary,
        }

    def _classify(
        self,
        orig_filename: str,
        title: str,
        front_text: str,
        toc: list[dict],
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> dict[str, Any]:
        ext = os.path.splitext(orig_filename)[1].lower()
        stem = os.path.splitext(orig_filename)[0]
        toc_text = " ".join(t["title"] for t in toc[:30])
        name_title_blob = f"{orig_filename}\n{stem}\n{title}"
        header_blob = f"{name_title_blob}\n{toc_text}"
        full_blob = f"{header_blob}\n{front_text[:4000]}"

        # 1. Doc type & version (check filename/title first so chapter words like '引脚' don't hijack a Datasheet)
        if ext == ".svd":
            doc_type = "svd"
        elif ext == ".kicad_sch":
            doc_type = "schematic"
        elif ext == ".kicad_sym":
            doc_type = "pinout"
        else:
            doc_type = "doc"
            for dtype, pat in DOC_TYPE_RULES:
                if pat.search(name_title_blob):
                    doc_type = dtype
                    break
            if doc_type == "doc":
                body_probe = f"{toc_text}\n{front_text[:1200]}"
                for dtype, pat in DOC_TYPE_RULES:
                    if pat.search(body_probe):
                        doc_type = dtype
                        break

        vm = VERSION_RE.search(stem) or VERSION_RE.search(title) or VERSION_RE.search(front_text[:800])
        version = ""
        if vm:
            vraw = vm.group(1).lower().replace(" ", "").replace("rev.", "rev")
            version = vraw if vraw.startswith(("v", "rev")) else f"v{vraw}"

        # 2. Category
        mcu_h = MCU_MODEL_RE.search(header_blob)
        mcu_f = mcu_h or MCU_MODEL_RE.search(full_blob)
        ic_h = IC_MODEL_RE.search(header_blob)
        ic_f = ic_h or IC_MODEL_RE.search(full_blob)
        is_board_h = bool(BOARD_KW_RE.search(header_blob)) or ext == ".kicad_sch"
        is_eda_h = bool(EDA_KW_RE.search(header_blob)) or ext == ".kicad_sym"
        proto_h = PROTO_KW_RE.search(header_blob)

        if hint_category and hint_category in CATEGORIES:
            category = hint_category
        elif ext == ".svd":
            category = "01-mcu-soc"
        elif is_eda_h and doc_type not in {"datasheet", "trm", "schematic"}:
            category = "05-eda-assets"
        elif is_board_h and not (mcu_h and doc_type in {"datasheet", "trm", "errata", "svd"}):
            category = "02-boards"
        elif mcu_h:
            category = "01-mcu-soc"
        elif ic_h:
            category = "03-sensors-ic"
        elif proto_h and not (mcu_f or ic_f):
            category = "04-protocols-std"
        elif mcu_f:
            category = "01-mcu-soc"
        elif ic_f:
            category = "03-sensors-ic"
        elif BOARD_KW_RE.search(full_blob):
            category = "02-boards"
        elif EDA_KW_RE.search(full_blob):
            category = "05-eda-assets"
        elif PROTO_KW_RE.search(full_blob):
            category = "04-protocols-std"
        else:
            category = "06-misc"

        # 3. Canonical device slug + multi-variant family aliases
        aliases: list[str] = []
        if hint_device and hint_device.strip():
            device = slugify(hint_device)
        else:
            device = ""
            if category == "01-mcu-soc" and mcu_f:
                variants = _expand_part_variants(mcu_f.group(1))
                device = slugify(variants[0])
                aliases.extend(variants)
            elif category == "03-sensors-ic" and ic_f:
                variants = _expand_part_variants(ic_f.group(1))
                device = slugify(variants[0])
                aliases.extend(variants)
            elif category == "02-boards":
                cleaned = STRIP_NOISE_RE.sub("", stem).strip()
                if cleaned:
                    device = slugify(cleaned)
                elif mcu_f:
                    device = slugify(f"{_expand_part_variants(mcu_f.group(1))[0]}-board")
            elif category == "04-protocols-std" and proto_h:
                device = slugify(proto_h.group(1))
                aliases.append(proto_h.group(1).upper())
            if not device:
                cleaned = re.sub(r"^C\d{4,9}[_-]+", "", stem, flags=re.IGNORECASE)
                cleaned = STRIP_NOISE_RE.sub("", cleaned).strip()
                device = slugify(cleaned or stem, fallback="general")

        for pat in (MCU_MODEL_RE, IC_MODEL_RE):
            for m in pat.finditer(header_blob):
                for tok in _expand_part_variants(m.group(1)):
                    if tok not in aliases and len(aliases) < 16:
                        aliases.append(tok)

        # 4. Canonical filename
        parts = [device]
        if doc_type != "doc" and doc_type not in device:
            parts.append(doc_type)
        canonical_base = slugify("-".join(parts), fallback=slugify(stem))
        if version and version not in canonical_base:
            ver_clean = re.sub(r"[^a-z0-9.]", "", version.lower())
            canonical_base = f"{canonical_base}-{ver_clean}"
        canonical_name = f"{canonical_base}{ext}"

        return {
            "category": category,
            "device": device,
            "doc_type": doc_type,
            "version": version,
            "canonical_name": canonical_name,
            "aliases": list(dict.fromkeys(aliases)),
        }

    # ---------- Safe ZIP & File Helpers ----------

    def _safe_extract_zip(self, zip_path: str, dest_dir: str) -> list[tuple[str, str]]:
        extracted: list[tuple[str, str]] = []
        count = 0
        total_bytes = 0
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                orig_name = info.filename
                if orig_name.startswith("/") or orig_name.startswith("\\"):
                    continue
                raw_name = orig_name.replace("\\", "/")
                if ".." in raw_name.split("/") or "__MACOSX" in raw_name:
                    continue
                base = os.path.basename(raw_name)
                if not base or base.startswith("."):
                    continue
                ext = os.path.splitext(base)[1].lower()
                if ext not in SUPPORTED_EXTS:
                    continue
                if (count + 1) > MAX_ZIP_FILES or total_bytes >= MAX_ZIP_UNCOMPRESSED:
                    break
                count += 1
                out_path = os.path.join(dest_dir, f"{count:03d}_{base}")
                try:
                    with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                        while True:
                            chunk = src.read(65536)
                            if not chunk:
                                break
                            total_bytes += len(chunk)
                            if total_bytes > MAX_ZIP_UNCOMPRESSED:
                                raise ValueError(
                                    f"ZIP uncompressed payload exceeds limit ({MAX_ZIP_UNCOMPRESSED} bytes)"
                                )
                            dst.write(chunk)
                except BaseException:
                    if os.path.exists(out_path):
                        try:
                            os.remove(out_path)
                        except OSError:
                            pass
                    raise
                extracted.append((base, out_path))
        return extracted

    def _unique_dest_path(self, dev_dir: str, filename: str) -> tuple[str, str]:
        base, ext = os.path.splitext(filename)
        cand = filename
        full = os.path.join(dev_dir, cand)
        idx = 2
        while os.path.exists(full):
            cand = f"{base}-{idx}{ext}"
            full = os.path.join(dev_dir, cand)
            idx += 1
        return cand, full

    # ---------- Ingestion & Index Persistence ----------

    def _index_vectors_for_doc(
        self,
        con: sqlite3.Connection,
        doc_id: str,
        device: str,
        category: str,
        doc_type: str,
        pages_with_ctx: list[tuple[int, str, str]],
    ) -> None:
        con.execute("DELETE FROM pages_vec_blob WHERE doc_id = ?", (doc_id,))
        if self._sqlite_vec_available:
            try:
                con.execute("DELETE FROM pages_vec WHERE rowid IN (SELECT rowid FROM pages_vec WHERE doc_id = ?)", (doc_id,))
            except Exception as exc:
                logger.warning("Failed deleting pages_vec for %s: %s", doc_id, exc)

        if not self._embedder.enabled or not pages_with_ctx:
            return

        inputs = [f"{ctx}\n{txt[:2400]}" for _, ctx, txt in pages_with_ctx]
        vecs = self._embedder.embed_texts(inputs)
        if len(vecs) != len(pages_with_ctx) or not vecs:
            return

        dim = len(vecs[0])
        use_vec0 = self._ensure_vec0_table(con, dim)
        for (pg, _, _), vec in zip(pages_with_ctx, vecs):
            blob = _pack_f32(vec)
            con.execute(
                "INSERT OR REPLACE INTO pages_vec_blob (doc_id, page, device, category, dim, embedding) VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, pg, device, category, dim, blob),
            )
            if use_vec0:
                try:
                    con.execute(
                        "INSERT INTO pages_vec (doc_id, page, device, category, doc_type, embedding) VALUES (?, ?, ?, ?, ?, ?)",
                        (doc_id, pg, device, category, doc_type, blob),
                    )
                except Exception as exc:
                    logger.warning("Failed inserting pages_vec for %s p%d: %s", doc_id, pg, exc)

    def _purge_doc_records(self, con: sqlite3.Connection, doc_id: str) -> None:
        con.execute("DELETE FROM doc_toc WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM svd_registers WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM pages_meta WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM pages_fts_tri WHERE doc_id = ?", (doc_id,))
        con.execute("DELETE FROM pages_vec_blob WHERE doc_id = ?", (doc_id,))
        if self._sqlite_vec_available:
            try:
                con.execute("DELETE FROM pages_vec WHERE rowid IN (SELECT rowid FROM pages_vec WHERE doc_id = ?)", (doc_id,))
            except Exception:
                pass
        con.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))

    def _invalidate_render_cache(self, doc_id: str | None = None) -> None:
        if not os.path.isdir(self.render_cache_dir):
            return
        for fn in os.listdir(self.render_cache_dir):
            if doc_id is None or fn.startswith(f"{doc_id}_"):
                try:
                    os.remove(os.path.join(self.render_cache_dir, fn))
                except OSError:
                    pass

    def _prune_render_cache_if_needed(self) -> None:
        if not os.path.isdir(self.render_cache_dir):
            return
        max_bytes = max(16, RENDER_CACHE_MAX_MB) * 1024 * 1024
        entries: list[tuple[float, int, str]] = []
        total = 0
        for fn in os.listdir(self.render_cache_dir):
            p = os.path.join(self.render_cache_dir, fn)
            try:
                st = os.stat(p)
                entries.append((st.st_atime, st.st_size, p))
                total += st.st_size
            except OSError:
                pass
        if total <= max_bytes:
            return
        entries.sort(key=lambda x: x[0])  # oldest access first
        target = int(max_bytes * 0.75)
        for _, sz, p in entries:
            if total <= target:
                break
            try:
                os.remove(p)
                total -= sz
                companion = (p[:-4] + ".json") if p.endswith(".png") else ((p[:-5] + ".png") if p.endswith(".json") else "")
                if companion and os.path.exists(companion):
                    total -= os.path.getsize(companion)
                    os.remove(companion)
            except OSError:
                pass

    def _index_single_file(
        self,
        src_path: str,
        orig_filename: str,
        in_place: bool = False,
        existing_category: str | None = None,
        existing_device: str | None = None,
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> dict[str, Any]:
        sha = file_sha256(src_path)
        doc_id = sha[:12]
        size = os.path.getsize(src_path)

        con = self._conn()
        try:
            dup = con.execute("SELECT * FROM documents WHERE sha256 = ?", (sha,)).fetchone()
            if dup:
                if not in_place and os.path.exists(src_path):
                    os.remove(src_path)
                return {
                    "status": "duplicate",
                    "duplicate": True,
                    "doc_id": dup["doc_id"],
                    "sha256": sha,
                    "category": dup["category"],
                    "device": dup["device"],
                    "filename": dup["filename"],
                    "rel_path": dup["rel_path"],
                    "orig_filename": orig_filename,
                }
        finally:
            con.close()

        extracted = self._extract_document(src_path, orig_filename)
        cls = self._classify(
            orig_filename=orig_filename,
            title=extracted["title"],
            front_text=extracted["front_text"],
            toc=extracted["toc"],
            hint_category=existing_category if in_place else hint_category,
            hint_device=existing_device if in_place else hint_device,
        )

        category = existing_category if (in_place and existing_category in CATEGORIES) else cls["category"]
        device = existing_device if (in_place and existing_device) else cls["device"]

        with self._lock:
            self._last_write_ts = time.time()
            if in_place:
                final_path = src_path
                final_name = os.path.basename(src_path)
            else:
                dev_dir = os.path.join(self.docs_dir, category, device)
                os.makedirs(dev_dir, exist_ok=True)
                final_name, final_path = self._unique_dest_path(dev_dir, cls["canonical_name"])
                shutil.move(src_path, final_path)

            rel_path = os.path.relpath(final_path, self.docs_dir).replace("\\", "/")
            mtime = os.path.getmtime(final_path)
            ingested_at = now_iso()
            total_pages = int(extracted["total_pages"])
            toc_nodes: list[dict[str, Any]] = extracted["toc"]
            page_table_flags: dict[int, bool] = extracted.get("page_table_flags", {})
            page_sources: dict[int, str] = extracted.get("page_sources", {})
            svd_records: list[dict[str, Any]] = extracted.get("svd_records", [])
            sec_map = build_page_section_map(toc_nodes, total_pages)
            aliases: list[str] = cls.get("aliases") or []

            con = self._conn()
            stale_ids: list[str] = []
            try:
                stale_rows = con.execute(
                    "SELECT doc_id FROM documents WHERE rel_path = ? AND doc_id != ?",
                    (rel_path, doc_id),
                ).fetchall()
                for st in stale_rows:
                    stale_ids.append(st["doc_id"])
                    self._purge_doc_records(con, st["doc_id"])
                self._purge_doc_records(con, doc_id)
                con.execute(
                    """
                    INSERT INTO documents (
                        doc_id, sha256, category, device, filename, rel_path, orig_filename,
                        ext, doc_type, version, size, total_pages, title, summary,
                        toc_json, aliases_json, ingested_at, mtime
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        doc_id,
                        sha,
                        category,
                        device,
                        final_name,
                        rel_path,
                        orig_filename,
                        extracted["ext"],
                        cls["doc_type"],
                        cls["version"],
                        size,
                        total_pages,
                        extracted["title"],
                        extracted["summary"],
                        json.dumps(toc_nodes, ensure_ascii=False),
                        json.dumps(aliases, ensure_ascii=False),
                        ingested_at,
                        mtime,
                    ),
                )

                if toc_nodes:
                    con.executemany(
                        """
                        INSERT INTO doc_toc (
                            doc_id, node_id, parent_id, seq, level, title,
                            breadcrumb, start_page, end_page, has_tables
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                doc_id,
                                nd["node_id"],
                                nd["parent_id"],
                                nd["seq"],
                                nd["level"],
                                nd["title"],
                                nd["breadcrumb"],
                                nd["start_page"],
                                nd["end_page"],
                                nd["has_tables"],
                            )
                            for nd in toc_nodes
                        ],
                    )

                if svd_records:
                    con.executemany(
                        """
                        INSERT OR REPLACE INTO svd_registers (
                            doc_id, device, peripheral, base_address, reg_name,
                            address_offset, abs_address, size_bits, access,
                            reset_value, description, fields_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            (
                                doc_id,
                                device,
                                r["peripheral"],
                                r["base_address"],
                                r["reg_name"],
                                r["address_offset"],
                                r["abs_address"],
                                r["size_bits"],
                                r["access"],
                                r["reset_value"],
                                r["description"],
                                json.dumps(r["fields"], ensure_ascii=False),
                            )
                            for r in svd_records
                        ],
                    )

                use_jieba_idx = (not self._simple_fts_available) and self._jieba_available
                pm_batch = []
                fts_batch = []
                tri_batch = []
                vec_inputs: list[tuple[int, str, str]] = []
                for pg, txt in extracted["pages"]:
                    sec = sec_map.get(pg, "")
                    has_tbl = 1 if page_table_flags.get(pg, False) else 0
                    src_tag = page_sources.get(pg, "text")
                    ctx_hdr = compose_ctx_header(
                        device=device,
                        category=category,
                        doc_type=cls["doc_type"],
                        version=cls["version"],
                        filename=final_name,
                        aliases=aliases,
                        section_path=sec,
                        page=pg,
                        total_pages=total_pages,
                    )
                    pm_batch.append((doc_id, pg, txt, ctx_hdr, sec, has_tbl, src_tag))
                    fts_ctx = prepare_fts_text(ctx_hdr, use_jieba=use_jieba_idx)
                    fts_txt = prepare_fts_text(txt, use_jieba=use_jieba_idx)
                    fts_batch.append((doc_id, device, category, final_name, pg, fts_ctx, fts_txt))
                    tri_batch.append((doc_id, device, category, final_name, pg, ctx_hdr, txt))
                    vec_inputs.append((pg, ctx_hdr, txt))

                con.executemany(
                    """
                    INSERT INTO pages_meta (doc_id, page, content, ctx_header, section_path, has_tables, extraction_source)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    pm_batch,
                )
                con.executemany(
                    "INSERT INTO pages_fts (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    fts_batch,
                )
                con.executemany(
                    "INSERT INTO pages_fts_tri (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    tri_batch,
                )
                self._index_vectors_for_doc(con, doc_id, device, category, cls["doc_type"], vec_inputs)
                con.commit()
            finally:
                con.close()

            for sid in stale_ids:
                self._invalidate_render_cache(sid)
            self._invalidate_render_cache(doc_id)
            self._rebuild_device_card(category, device)
            self._rebuild_catalog()

        return {
            "status": "ingested",
            "duplicate": False,
            "doc_id": doc_id,
            "sha256": sha,
            "category": category,
            "device": device,
            "filename": final_name,
            "rel_path": rel_path,
            "orig_filename": orig_filename,
            "doc_type": cls["doc_type"],
            "version": cls["version"],
            "total_pages": total_pages,
            "svd_registers_indexed": len(svd_records),
        }

    def ingest_file(
        self,
        src_path: str,
        orig_filename: str,
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> list[dict[str, Any]]:
        ext = os.path.splitext(orig_filename)[1].lower()
        results: list[dict[str, Any]] = []
        if ext == ZIP_EXT:
            tmp_dir = tempfile.mkdtemp(prefix="hwzip_")
            try:
                items = self._safe_extract_zip(src_path, tmp_dir)
                for member_name, member_path in items:
                    results.append(
                        self._index_single_file(
                            member_path,
                            member_name,
                            in_place=False,
                            hint_category=hint_category,
                            hint_device=hint_device,
                        )
                    )
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                if os.path.exists(src_path):
                    os.remove(src_path)
            return results
        if ext not in SUPPORTED_EXTS:
            return [{"status": "skipped", "reason": f"unsupported ext {ext}", "orig_filename": orig_filename}]
        return [
            self._index_single_file(
                src_path,
                orig_filename,
                in_place=False,
                hint_category=hint_category,
                hint_device=hint_device,
            )
        ]

    def scan_inbox(self, min_age_seconds: float = 0.0) -> list[dict[str, Any]]:
        inbox_dir = os.path.join(self.docs_dir, "99-inbox")
        if not os.path.isdir(inbox_dir):
            return []
        now = time.time()
        results: list[dict[str, Any]] = []
        for name in sorted(os.listdir(inbox_dir)):
            if name.startswith(".") or name.endswith(".tmp") or name.endswith(".part"):
                continue
            p = os.path.join(inbox_dir, name)
            if not os.path.isfile(p):
                continue
            try:
                if min_age_seconds > 0 and (now - os.path.getmtime(p)) < min_age_seconds:
                    continue
                results.extend(self.ingest_file(p, name))
            except Exception as e:
                results.append({"status": "error", "orig_filename": name, "error": str(e)})
        ingested = [r for r in results if r.get("status") == "ingested"]
        if ingested and SERVERCHAN_KEY:
            lines = [
                f"- `{r['category']}/{r['device']}/{r['filename']}` ({r['total_pages']}p)"
                for r in ingested[:12]
            ]
            notify_serverchan_async(f"HW-Docs Ingested ({len(ingested)})", "\n".join(lines))
        return results

    def sync_all(self, rescan_all: bool = True) -> dict[str, Any]:
        inbox_results = self.scan_inbox(min_age_seconds=0.0)
        added = []
        pruned = []
        if rescan_all:
            with self._lock:
                con = self._conn()
                try:
                    rows = con.execute("SELECT doc_id, rel_path, category, device FROM documents").fetchall()
                    touched_devices: set[tuple[str, str]] = set()
                    for r in rows:
                        full = os.path.join(self.docs_dir, r["rel_path"])
                        if not os.path.isfile(full):
                            self._purge_doc_records(con, r["doc_id"])
                            self._invalidate_render_cache(r["doc_id"])
                            pruned.append(r["rel_path"])
                            touched_devices.add((r["category"], r["device"]))
                    con.commit()
                    existing_mtimes = {
                        row["rel_path"]: float(row["mtime"])
                        for row in con.execute("SELECT rel_path, mtime FROM documents").fetchall()
                    }
                finally:
                    con.close()

            for cat in CATEGORIES:
                cdir = os.path.join(self.docs_dir, cat)
                if not os.path.isdir(cdir):
                    continue
                for dp, _, fns in os.walk(cdir):
                    for fn in sorted(fns):
                        if fn.startswith(".") or fn == "README.md":
                            continue
                        ext = os.path.splitext(fn)[1].lower()
                        if ext not in SUPPORTED_EXTS:
                            continue
                        full = os.path.join(dp, fn)
                        rel = os.path.relpath(full, self.docs_dir).replace("\\", "/")
                        if rel in existing_mtimes:
                            try:
                                if abs(os.path.getmtime(full) - existing_mtimes[rel]) <= 1.0:
                                    continue
                            except OSError:
                                continue
                        rel_parts = rel.split("/")
                        dev_slug = slugify(rel_parts[1]) if len(rel_parts) >= 3 else None
                        added.append(
                            self._index_single_file(
                                full,
                                fn,
                                in_place=True,
                                existing_category=cat,
                                existing_device=dev_slug,
                            )
                        )

            with self._lock:
                for cat, dev in touched_devices:
                    self._rebuild_device_card(cat, dev)
                self._rebuild_catalog()

        return {"inbox_processed": inbox_results, "library_added": added, "pruned": pruned}

    # ---------- L1 Catalog & L2 Device Card ----------

    def _rebuild_device_card(self, category: str, device: str) -> None:
        dev_dir = os.path.join(self.docs_dir, category, device)
        card_path = os.path.join(dev_dir, "README.md")

        con = self._conn()
        try:
            docs = con.execute(
                "SELECT * FROM documents WHERE category = ? AND device = ? ORDER BY ingested_at DESC",
                (category, device),
            ).fetchall()
            toc_by_doc: dict[str, list[sqlite3.Row]] = {}
            for d in docs:
                toc_by_doc[d["doc_id"]] = con.execute(
                    "SELECT node_id, level, title, start_page, end_page, has_tables FROM doc_toc WHERE doc_id = ? ORDER BY seq ASC",
                    (d["doc_id"],),
                ).fetchall()
            svd_periphs = con.execute(
                "SELECT peripheral, base_address, COUNT(*) AS reg_cnt FROM svd_registers WHERE device = ? GROUP BY peripheral ORDER BY peripheral ASC",
                (device,),
            ).fetchall()
        finally:
            con.close()

        if not docs:
            if os.path.isfile(card_path):
                os.remove(card_path)
            if os.path.isdir(dev_dir) and not os.listdir(dev_dir):
                os.rmdir(dev_dir)
            return

        manual_notes = ""
        if os.path.isfile(card_path):
            try:
                with open(card_path, "r", encoding="utf-8") as f:
                    old = f.read()
                m = re.search(r"(^## (?:手工笔记|Manual Notes)[\s\S]*$)", old, re.MULTILINE)
                if m:
                    manual_notes = m.group(1).strip()
            except Exception:
                pass

        aliases: list[str] = []
        has_errata = False
        for d in docs:
            if d["doc_type"] == "errata":
                has_errata = True
            for a in json.loads(d["aliases_json"] or "[]"):
                if a not in aliases:
                    aliases.append(a)

        fm = {
            "device": device,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, category),
            "aliases": aliases,
            "doc_count": len(docs),
            "has_errata": has_errata,
            "svd_peripherals": len(svd_periphs),
            "updated_at": now_iso(),
        }
        fm_yaml = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False).strip()

        lines = [
            "---",
            fm_yaml,
            "---",
            "",
            f"# {device}",
            "",
            f"- 分类：`{category}`（{CATEGORY_LABELS.get(category, category)}）",
            f"- 别名：{', '.join(aliases) if aliases else '-'}",
            f"- 文档数：{len(docs)}" + ("（含芯片勘误表 Errata，检索外设时自动联动告警）" if has_errata else ""),
            "",
            "## 文档清单",
            "",
            "| doc_id | 文件名 | 类型 | 版本 | 页数 | SHA256 |",
            "| :--- | :--- | :--- | :--- | ---: | :--- |",
        ]
        for d in docs:
            lines.append(
                f"| `{d['doc_id']}` | `{d['filename']}` | {d['doc_type']} | {d['version'] or '-'} | {d['total_pages']} | `{d['sha256'][:12]}` |"
            )

        lines.extend(["", "## 核心摘要", ""])
        for d in docs:
            lines.append(f"- **`{d['filename']}`**：{d['summary']}")

        if svd_periphs:
            lines.extend(["", f"## 已索引 CMSIS-SVD 外设寄存器（共 {len(svd_periphs)} 个外设）", ""])
            p_chips = [f"`{r['peripheral']}` ({r['base_address']}, {r['reg_cnt']} regs)" for r in svd_periphs[:40]]
            lines.append(", ".join(p_chips))

        toc_blocks: list[str] = []
        for d in docs:
            all_nodes = toc_by_doc.get(d["doc_id"], [])
            if not all_nodes:
                continue
            if len(all_nodes) <= 60:
                chosen = all_nodes
            else:
                lvl2 = [n for n in all_nodes if int(n["level"]) <= 2]
                chosen = lvl2 if len(lvl2) <= 80 else [n for n in all_nodes if int(n["level"]) == 1][:80]

            toc_blocks.append(f"### `{d['filename']}` (`{d['doc_id']}`，共索引 {len(all_nodes)} 个章节节点)")
            for item in chosen:
                indent = "  " * max(0, min(int(item["level"]) - 1, 3))
                sp, ep = int(item["start_page"]), int(item["end_page"])
                pg_span = f"p.{sp}" if sp == ep else f"p.{sp}-{ep}"
                tbl_tag = " [含表]" if item["has_tables"] else ""
                toc_blocks.append(f"{indent}- `{item['node_id']}` {pg_span} {item['title']}{tbl_tag}")
            if len(chosen) < len(all_nodes):
                toc_blocks.append(
                    f"  - *(已折叠 {len(all_nodes) - len(chosen)} 个深层子节，可通过 `hw_get_toc(doc_id=\"{d['doc_id']}\")` 按需展开)*"
                )

        if toc_blocks:
            lines.extend(["", "## 章节页码地图（层级骨架）", ""] + toc_blocks)

        lines.append("")
        if manual_notes:
            lines.append(manual_notes)
        else:
            lines.extend(
                [
                    "## 手工笔记",
                    "",
                    "<!-- Add custom hardware notes/errata here; preserved automatically on card refresh -->",
                ]
            )
        lines.append("")

        os.makedirs(dev_dir, exist_ok=True)
        atomic_write_text(card_path, "\n".join(lines))

    def _rebuild_catalog(self) -> dict[str, Any]:
        con = self._conn()
        try:
            rows = con.execute(
                "SELECT * FROM documents ORDER BY category ASC, device ASC, ingested_at DESC"
            ).fetchall()
        finally:
            con.close()

        by_dev: dict[tuple[str, str], list[sqlite3.Row]] = {}
        for r in rows:
            by_dev.setdefault((r["category"], r["device"]), []).append(r)

        devices_list = []
        for (cat, dev), dlist in sorted(by_dev.items()):
            aliases: list[str] = []
            docs_out = []
            has_errata = False
            has_svd = False
            for d in dlist:
                if d["doc_type"] == "errata":
                    has_errata = True
                if d["doc_type"] == "svd":
                    has_svd = True
                for a in json.loads(d["aliases_json"] or "[]"):
                    if a not in aliases:
                        aliases.append(a)
                docs_out.append(
                    {
                        "doc_id": d["doc_id"],
                        "filename": d["filename"],
                        "ext": d["ext"],
                        "doc_type": d["doc_type"],
                        "version": d["version"],
                        "total_pages": d["total_pages"],
                        "size": d["size"],
                        "sha256_short": d["sha256"][:12],
                        "rel_path": d["rel_path"],
                        "ingested_at": d["ingested_at"],
                    }
                )
            devices_list.append(
                {
                    "device": dev,
                    "category": cat,
                    "category_label": CATEGORY_LABELS.get(cat, cat),
                    "aliases": aliases,
                    "has_errata": has_errata,
                    "has_svd": has_svd,
                    "summary": dlist[0]["summary"],
                    "doc_count": len(docs_out),
                    "docs": docs_out,
                }
            )

        catalog = {
            "updated_at": now_iso(),
            "total_devices": len(devices_list),
            "total_docs": len(rows),
            "categories": CATEGORY_LABELS,
            "devices": devices_list,
        }
        yaml_text = yaml.safe_dump(catalog, allow_unicode=True, sort_keys=False)
        atomic_write_text(self.catalog_data_path, yaml_text)
        atomic_write_text(self.catalog_docs_path, yaml_text)
        return catalog

    # ---------- Read-Only Lock-Free Queries (WAL) ----------

    def get_catalog(self, category: str | None = None) -> dict[str, Any]:
        if os.path.isfile(self.catalog_data_path):
            with open(self.catalog_data_path, "r", encoding="utf-8") as f:
                cat = yaml.safe_load(f) or {}
        else:
            cat = self._rebuild_catalog()
        if category:
            devs = [d for d in cat.get("devices", []) if d.get("category") == category]
            cat = dict(cat)
            cat["devices"] = devs
            cat["filtered_category"] = category
            cat["total_devices"] = len(devs)
            cat["total_docs"] = sum(d.get("doc_count", 0) for d in devs)
        return cat

    def get_card(self, device: str) -> dict[str, Any] | None:
        clean_dev = (device or "").replace("\x00", "").strip()
        if not clean_dev:
            return None
        dev_slug = slugify(clean_dev, fallback="")
        con = self._conn()
        try:
            docs = (
                con.execute(
                    "SELECT * FROM documents WHERE device = ? ORDER BY ingested_at DESC",
                    (dev_slug,),
                ).fetchall()
                if dev_slug
                else []
            )
            if not docs:
                slug_pat = f"%{_escape_like(dev_slug or clean_dev)}%"
                raw_pat = f"%{_escape_like(clean_dev)}%"
                docs = con.execute(
                    "SELECT * FROM documents WHERE device LIKE ? ESCAPE '\\' OR aliases_json LIKE ? ESCAPE '\\' ORDER BY ingested_at DESC",
                    (slug_pat, raw_pat),
                ).fetchall()
        finally:
            con.close()
        if not docs:
            return None
        cat, dev = docs[0]["category"], docs[0]["device"]
        card_path = os.path.join(self.docs_dir, cat, dev, "README.md")
        if not os.path.isfile(card_path):
            self._rebuild_device_card(cat, dev)
        readme = ""
        if os.path.isfile(card_path):
            with open(card_path, "r", encoding="utf-8") as f:
                readme = f.read()
        return {
            "device": dev,
            "category": cat,
            "category_label": CATEGORY_LABELS.get(cat, cat),
            "readme_md": readme,
            "docs": [
                {
                    "doc_id": d["doc_id"],
                    "filename": d["filename"],
                    "ext": d["ext"],
                    "doc_type": d["doc_type"],
                    "version": d["version"],
                    "total_pages": d["total_pages"],
                    "size": d["size"],
                    "sha256": d["sha256"],
                    "rel_path": d["rel_path"],
                    "ingested_at": d["ingested_at"],
                }
                for d in docs
            ],
        }

    def get_toc(
        self,
        doc_id: str,
        max_level: int | None = None,
        parent_id: str | None = None,
    ) -> dict[str, Any] | None:
        con = self._conn()
        try:
            doc = con.execute(
                "SELECT doc_id, device, category, filename, doc_type, version, total_pages FROM documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
            if not doc:
                return None
            clauses = ["doc_id = ?"]
            params: list[Any] = [doc_id]
            if parent_id:
                clauses.append("(node_id = ? OR node_id LIKE ?)")
                params.extend([parent_id, f"{parent_id}.%"])
            if max_level is not None and int(max_level) >= 1:
                clauses.append("level <= ?")
                params.append(int(max_level))
            rows = con.execute(
                f"""
                SELECT node_id, parent_id, level, title, breadcrumb, start_page, end_page, has_tables
                FROM doc_toc
                WHERE {' AND '.join(clauses)}
                ORDER BY seq ASC
                """,
                params,
            ).fetchall()
            total_nodes = int(
                con.execute("SELECT COUNT(*) FROM doc_toc WHERE doc_id = ?", (doc_id,)).fetchone()[0]
            )
        finally:
            con.close()

        return {
            "doc_id": doc["doc_id"],
            "device": doc["device"],
            "category": doc["category"],
            "filename": doc["filename"],
            "doc_type": doc["doc_type"],
            "version": doc["version"],
            "total_pages": int(doc["total_pages"]),
            "total_toc_nodes": total_nodes,
            "returned_nodes": len(rows),
            "nodes": [
                {
                    "node_id": r["node_id"],
                    "parent_id": r["parent_id"],
                    "level": int(r["level"]),
                    "title": r["title"],
                    "breadcrumb": r["breadcrumb"],
                    "start_page": int(r["start_page"]),
                    "end_page": int(r["end_page"]),
                    "has_tables": bool(r["has_tables"]),
                }
                for r in rows
            ],
        }

    def lookup_register(
        self,
        device: str,
        peripheral: str | None = None,
        register: str | None = None,
        query: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Deterministic CMSIS-SVD register & bitfield lookup (zero hallucination on bit offsets/reset values)."""
        dev_slug = slugify(device, fallback="")
        if not dev_slug:
            return {"device": "", "count": 0, "peripherals": [], "registers": []}
        limit = max(1, min(int(limit), 100))
        con = self._conn()
        try:
            dev_pat = f"%{_escape_like(dev_slug)}%"
            clauses = ["(device = ? OR device LIKE ? ESCAPE '\\')"]
            params: list[Any] = [dev_slug, dev_pat]
            if peripheral and peripheral.replace("\x00", "").strip():
                clauses.append("UPPER(peripheral) = UPPER(?)")
                params.append(peripheral.replace("\x00", "").strip())
            if register and register.replace("\x00", "").strip():
                reg_clean = register.replace("\x00", "").strip()
                clauses.append("(UPPER(reg_name) = UPPER(?) OR UPPER(reg_name) LIKE UPPER(?) ESCAPE '\\')")
                params.extend([reg_clean, f"%{_escape_like(reg_clean)}%"])
            if query and query.replace("\x00", "").strip():
                q_clean = query.replace("\x00", "").strip()
                q_pat = f"%{_escape_like(q_clean)}%"
                clauses.append(
                    "(peripheral LIKE ? ESCAPE '\\' OR reg_name LIKE ? ESCAPE '\\' "
                    "OR description LIKE ? ESCAPE '\\' OR fields_json LIKE ? ESCAPE '\\' "
                    "OR abs_address LIKE ? ESCAPE '\\' OR address_offset LIKE ? ESCAPE '\\' "
                    "OR reset_value LIKE ? ESCAPE '\\' OR access LIKE ? ESCAPE '\\')"
                )
                params.extend([q_pat] * 8)

            params.append(limit)
            rows = con.execute(
                f"""
                SELECT doc_id, device, peripheral, base_address, reg_name, address_offset,
                       abs_address, size_bits, access, reset_value, description, fields_json
                FROM svd_registers
                WHERE {' AND '.join(clauses)}
                ORDER BY peripheral ASC, address_offset ASC
                LIMIT ?
                """,
                params,
            ).fetchall()

            periph_summary = []
            if not rows and not (peripheral and peripheral.strip()) and not (register and register.strip()) and not (query and query.strip()):
                periph_summary = [
                    dict(r)
                    for r in con.execute(
                        "SELECT peripheral, base_address, COUNT(*) AS register_count FROM svd_registers WHERE device LIKE ? ESCAPE '\\' GROUP BY peripheral ORDER BY peripheral",
                        (dev_pat,),
                    ).fetchall()
                ]
        finally:
            con.close()

        return {
            "device": dev_slug,
            "count": len(rows),
            "peripherals": periph_summary,
            "registers": [
                {
                    "doc_id": r["doc_id"],
                    "device": r["device"],
                    "peripheral": r["peripheral"],
                    "base_address": r["base_address"],
                    "reg_name": r["reg_name"],
                    "address_offset": r["address_offset"],
                    "abs_address": r["abs_address"],
                    "size_bits": int(r["size_bits"]),
                    "access": r["access"],
                    "reset_value": r["reset_value"],
                    "description": r["description"],
                    "fields": json.loads(r["fields_json"] or "[]"),
                }
                for r in rows
            ],
        }

    # ---------- Phase 2: Automatic Silicon Errata Cross-Linking ----------

    def _collect_errata_warnings(
        self,
        con: sqlite3.Connection,
        devices: set[str],
        context_text: str,
        exclude_doc_ids: set[str] | None = None,
        max_warnings: int = 5,
    ) -> list[dict[str, Any]]:
        """
        Automatically check same-device `errata` documents whenever datasheet/TRM pages or queries
        mention peripherals (I2C, SPI, ADC, USB, RTC, GPIO, etc.).
        """
        if not devices or not context_text:
            return []
        exclude = exclude_doc_ids or set()
        periphs = list(dict.fromkeys(m.group(1).upper() for m in ERRATA_PERIPHERAL_RE.finditer(context_text)))
        if not periphs:
            return []

        placeholders = ",".join("?" for _ in devices)
        errata_docs = con.execute(
            f"SELECT doc_id, device, filename, version FROM documents WHERE doc_type = 'errata' AND device IN ({placeholders})",
            list(devices),
        ).fetchall()
        errata_docs = [d for d in errata_docs if d["doc_id"] not in exclude]
        if not errata_docs:
            return []

        errata_ids = [d["doc_id"] for d in errata_docs]
        doc_meta = {d["doc_id"]: d for d in errata_docs}
        or_expr = " OR ".join(_quote_fts_term(p) for p in periphs[:10])
        id_placeholders = ",".join("?" for _ in errata_ids)

        warnings: list[dict[str, Any]] = []
        try:
            rows = con.execute(
                f"""
                SELECT p.doc_id, p.page, pm.section_path,
                       snippet(pages_fts, 6, '【', '】', ' … ', 24) AS snip
                FROM pages_fts p
                JOIN pages_meta pm ON pm.doc_id = p.doc_id AND pm.page = p.page
                WHERE pages_fts MATCH ? AND p.doc_id IN ({id_placeholders})
                ORDER BY bm25(pages_fts, 0.0, 0.5, 0.2, 0.5, 0.0, 0.4, 1.0)
                LIMIT ?
                """,
                [or_expr, *errata_ids, max_warnings],
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []

        for r in rows:
            d = doc_meta[r["doc_id"]]
            snip = (r["snip"] or "").replace("\n", " ").strip()
            matched_p = [p for p in periphs if p.lower() in (snip + " " + (r["section_path"] or "")).lower()]
            warnings.append(
                {
                    "errata_doc_id": r["doc_id"],
                    "device": d["device"],
                    "filename": d["filename"],
                    "version": d["version"],
                    "page": int(r["page"]),
                    "section": r["section_path"] or "",
                    "matched_peripherals": matched_p or periphs[:3],
                    "warning_snippet": snip,
                }
            )
        return warnings

    # ---------- Hybrid Search (Dual FTS5 + Optional Vector & Visual Sidecar RRF) ----------

    @staticmethod
    def _fallback_highlight_snippet(txt: str, terms: list[str]) -> str:
        if not txt:
            return ""
        low = txt.lower()
        for t in terms:
            clean = t.replace('"', "").strip()
            if not clean:
                continue
            idx = low.find(clean.lower())
            if idx >= 0:
                s0 = max(0, idx - 70)
                s1 = min(len(txt), idx + len(clean) + 140)
                seg = txt[s0:idx] + "【" + txt[idx : idx + len(clean)] + "】" + txt[idx + len(clean) : s1]
                return seg.replace("\n", " ").strip()
        return txt[:220].replace("\n", " ").strip()

    def _run_vector_leg(
        self,
        con: sqlite3.Connection,
        query: str,
        category: str | None,
        dev_slug: str | None,
        doc_type: str | None,
        pool_k: int,
    ) -> list[tuple[str, int]]:
        if not self._embedder.enabled:
            return []
        q_vecs = self._embedder.embed_texts([query])
        if not q_vecs:
            return []
        q_vec = q_vecs[0]
        dim = len(q_vec)

        # Fast path: sqlite-vec C extension (`vec0`) — query directly without JOIN & with literal k=N
        if self._sqlite_vec_available:
            exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages_vec'").fetchone()
            if exists:
                try:
                    k_lit = max(1, min(int(pool_k), 4000))
                    clauses = ["embedding MATCH ?", f"k = {k_lit}"]
                    params: list[Any] = [_pack_f32(q_vec)]
                    if category:
                        clauses.append("category = ?")
                        params.append(category)
                    if dev_slug:
                        clauses.append("device = ?")
                        params.append(dev_slug)
                    if doc_type:
                        clauses.append("doc_type = ?")
                        params.append(doc_type)
                    rows = con.execute(
                        f"""
                        SELECT doc_id, page
                        FROM pages_vec
                        WHERE {' AND '.join(clauses)}
                        ORDER BY distance ASC
                        """,
                        params,
                    ).fetchall()
                    return [(r["doc_id"], int(r["page"])) for r in rows]
                except Exception:
                    pass

        # Pure-SQLite fallback: exact dot-product over L2-normalized float32 blobs
        clauses = ["vb.dim = ?"]
        params = [dim]
        if category:
            clauses.append("vb.category = ?")
            params.append(category)
        if dev_slug:
            clauses.append("vb.device = ?")
            params.append(dev_slug)
        if doc_type:
            clauses.append("d.doc_type = ?")
            params.append(doc_type)

        rows = con.execute(
            f"""
            SELECT vb.doc_id, vb.page, vb.embedding
            FROM pages_vec_blob vb
            JOIN documents d ON d.doc_id = vb.doc_id
            WHERE {' AND '.join(clauses)}
            """,
            params,
        ).fetchall()
        if not rows:
            return []
        if np is not None:
            q_arr = np.asarray(q_vec, dtype=np.float32)
            mat = np.vstack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
            sims = mat @ q_arr
            top_n = min(pool_k, len(rows))
            top_idx = np.argpartition(sims, -top_n)[-top_n:] if top_n < len(rows) else np.arange(len(rows))
            top_idx = top_idx[np.argsort(sims[top_idx])[::-1]]
            return [(rows[int(i)]["doc_id"], int(rows[int(i)]["page"])) for i in top_idx]
        scored: list[tuple[float, str, int]] = []
        for r in rows:
            vec = _unpack_f32(r["embedding"])
            sim = sum(a * b for a, b in zip(q_vec, vec))
            scored.append((sim, r["doc_id"], int(r["page"])))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [(doc_id, pg) for _, doc_id, pg in scored[:pool_k]]

    def _run_visual_sidecar_leg(
        self,
        query: str,
        category: str | None,
        dev_slug: str | None,
        pool_k: int,
    ) -> list[tuple[str, int]]:
        if not VISUAL_RETRIEVER_URL:
            return []
        try:
            resp = httpx.post(
                f"{VISUAL_RETRIEVER_URL}/search",
                json={"query": query, "category": category, "device": dev_slug, "limit": pool_k},
                timeout=1.8,
            )
            if resp.status_code == 200:
                items = resp.json().get("results", [])
                return [(str(it["doc_id"]), int(it["page"])) for it in items if "doc_id" in it and "page" in it]
        except Exception:
            pass
        return []

    def _build_fts_query(self, raw_q: str) -> str:
        terms = [t.replace('"', "").strip() for t in re.split(r"\s+", (raw_q or "").strip()) if t.strip()]
        return " AND ".join(f'"{t}"' for t in terms if t)

    def search(
        self,
        query: str,
        category: str | None = None,
        device: str | None = None,
        limit: int = 10,
        base_url: str = "",
        doc_type: str | None = None,
        version: str | None = None,
        include_errata: bool = True,
    ) -> list[dict[str, Any]]:
        q = (query or "").replace("\x00", "").strip()
        if not q:
            return []
        limit = max(1, min(int(limit), 50))
        dev_slug = slugify(device, fallback="") if device else None
        if device and not dev_slug:
            return []
        use_jieba_q = (not self._simple_fts_available) and self._jieba_available
        plan = build_hybrid_fts_queries(q, use_jieba=use_jieba_q)
        pool_k = min(max(limit * 4, 30), 120)
        rrf_k = 60.0

        rrf_scores: dict[tuple[str, int], float] = defaultdict(float)
        best_snippets: dict[tuple[str, int], str] = {}

        con = self._conn()
        try:
            def run_fts_leg(table: str, match_expr: str, bm25_expr: str, weight: float) -> None:
                if not match_expr:
                    return
                where_parts = [f"{table} MATCH ?"]
                params: list[Any] = [match_expr]
                if category:
                    where_parts.append("p.category = ?" if table == "pages_fts" else "d.category = ?")
                    params.append(category)
                if dev_slug:
                    where_parts.append("p.device = ?")
                    params.append(dev_slug)
                if doc_type:
                    where_parts.append("d.doc_type = ?")
                    params.append(doc_type)
                if version:
                    where_parts.append("LOWER(d.version) = LOWER(?)")
                    params.append(version.strip())
                params.append(pool_k)

                try:
                    snip_fn = f"snippet({table}, 6, '【', '】', ' … ', 28)"
                    q_val = match_expr
                    rows = con.execute(
                        f"""
                        SELECT p.doc_id, p.page, {snip_fn} AS snip
                        FROM {table} p
                        JOIN documents d ON d.doc_id = p.doc_id
                        WHERE {' AND '.join(where_parts)}
                        ORDER BY {bm25_expr}
                        LIMIT ?
                        """,
                        [q_val, *params[1:]],
                    ).fetchall()
                except sqlite3.OperationalError:
                    return

                for rank_idx, r in enumerate(rows, start=1):
                    key = (r["doc_id"], int(r["page"]))
                    rrf_scores[key] += weight / (rrf_k + rank_idx)
                    snip = (r["snip"] or "").replace("\n", " ").strip()
                    if table == "pages_fts" and use_jieba_q:
                        snip = _clean_cjk_snippet(snip, True)
                    if snip and (key not in best_snippets or ("【" in snip and "【" not in best_snippets[key])):
                        best_snippets[key] = snip

            run_fts_leg("pages_fts", plan["fts_strict"], "bm25(pages_fts, 0.0, 1.2, 0.4, 0.8, 0.0, 0.35, 1.0)", 1.25)
            run_fts_leg("pages_fts_tri", plan["tri_query"], "bm25(pages_fts_tri, 0.0, 1.2, 0.0, 0.8, 0.0, 0.35, 1.0)", 1.0)

            if plan["fts_relaxed"] and (plan["fts_relaxed"] != plan["fts_strict"] or len(rrf_scores) < limit):
                run_fts_leg("pages_fts", plan["fts_relaxed"], "bm25(pages_fts, 0.0, 1.2, 0.4, 0.8, 0.0, 0.35, 1.0)", 0.75)

            # Optional Phase 4 Vector & Visual Sidecar RRF legs
            for rank_idx, key in enumerate(self._run_vector_leg(con, q, category, dev_slug, doc_type, pool_k), start=1):
                rrf_scores[key] += 0.85 / (rrf_k + rank_idx)
            for rank_idx, key in enumerate(self._run_visual_sidecar_leg(q, category, dev_slug, pool_k), start=1):
                rrf_scores[key] += 0.90 / (rrf_k + rank_idx)

            short_cjk: list[str] = plan["short_cjk_terms"]
            if short_cjk and not self._simple_fts_available:
                # Native Chinese datasheets won't match 1-2 char CJK substrings in unicode61/trigram;
                # run a scoped LIKE leg so native Chinese hits rank alongside (and above) English synonym hits!
                cjk_clauses = ["(pm.content LIKE ? ESCAPE '\\' OR pm.ctx_header LIKE ? ESCAPE '\\')" for _ in short_cjk]
                cjk_params: list[Any] = []
                for t in short_cjk:
                    pat = f"%{_escape_like(t)}%"
                    cjk_params.extend([pat, pat])
                for raw_tok in plan["raw_terms"]:
                    clean_tok = raw_tok.replace('"', "").strip()
                    if clean_tok and clean_tok not in short_cjk and _ANCHOR_TOKEN_RE.search(clean_tok):
                        pat = f"%{_escape_like(clean_tok)}%"
                        cjk_clauses.append("(pm.content LIKE ? ESCAPE '\\' OR pm.ctx_header LIKE ? ESCAPE '\\' OR d.device LIKE ? ESCAPE '\\')")
                        cjk_params.extend([pat, pat, pat])
                if category:
                    cjk_clauses.append("d.category = ?")
                    cjk_params.append(category)
                if dev_slug:
                    cjk_clauses.append("d.device = ?")
                    cjk_params.append(dev_slug)
                if doc_type:
                    cjk_clauses.append("d.doc_type = ?")
                    cjk_params.append(doc_type)
                if version:
                    cjk_clauses.append("LOWER(d.version) = LOWER(?)")
                    cjk_params.append(version.strip())
                cjk_params.append(pool_k)

                cjk_rows = con.execute(
                    f"""
                    SELECT pm.doc_id, pm.page, pm.content
                    FROM pages_meta pm
                    JOIN documents d ON d.doc_id = pm.doc_id
                    WHERE {' AND '.join(cjk_clauses)}
                    ORDER BY d.device, pm.page
                    LIMIT ?
                    """,
                    cjk_params,
                ).fetchall()
                for rank_idx, r in enumerate(cjk_rows, start=1):
                    key = (r["doc_id"], int(r["page"]))
                    rrf_scores[key] += 1.20 / (rrf_k + rank_idx)
                    if key not in best_snippets:
                        best_snippets[key] = self._fallback_highlight_snippet(r["content"] or "", short_cjk)

            results: list[dict[str, Any]] = []
            hit_devices: set[str] = set()
            hit_doc_ids: set[str] = set()

            if rrf_scores:
                top_keys = sorted(rrf_scores.keys(), key=lambda k: rrf_scores[k], reverse=True)[:limit]
                for doc_id, pg in top_keys:
                    row = con.execute(
                        """
                        SELECT pm.doc_id, pm.page, pm.content, pm.section_path, pm.has_tables,
                               d.device, d.category, d.filename, d.doc_type, d.version, d.total_pages, d.ext
                        FROM pages_meta pm
                        JOIN documents d ON d.doc_id = pm.doc_id
                        WHERE pm.doc_id = ? AND pm.page = ?
                        """,
                        (doc_id, pg),
                    ).fetchone()
                    if not row:
                        continue
                    snip = best_snippets.get((doc_id, pg)) or self._fallback_highlight_snippet(
                        row["content"] or "", plan["raw_terms"]
                    )
                    if row["section_path"]:
                        snip = f"[{row['section_path']}] {snip}"
                    img_url = (
                        f"{base_url}/api/doc/{row['doc_id']}/page/{pg}.png"
                        if row["ext"] in ({".pdf"} | IMAGE_EXTS)
                        else None
                    )
                    hit_devices.add(row["device"])
                    hit_doc_ids.add(row["doc_id"])
                    results.append(
                        {
                            "doc_id": row["doc_id"],
                            "device": row["device"],
                            "category": row["category"],
                            "filename": row["filename"],
                            "doc_type": row["doc_type"],
                            "version": row["version"],
                            "page": pg,
                            "total_pages": int(row["total_pages"]),
                            "section": row["section_path"] or "",
                            "has_tables": bool(row["has_tables"]),
                            "snippet": snip,
                            "page_image_url": img_url,
                        }
                    )

            # Fallback LIKE search for pure 1–2 char tokens not covered by synonyms
            if not results:
                terms = [t.replace('"', "").strip() for t in plan["raw_terms"] if t.replace('"', "").strip()]
                if not terms:
                    return []
                like_clauses = [
                    "(pm.content LIKE ? ESCAPE '\\' OR pm.ctx_header LIKE ? ESCAPE '\\' OR d.filename LIKE ? ESCAPE '\\' OR d.device LIKE ? ESCAPE '\\')"
                    for _ in terms
                ]
                lparams: list[Any] = []
                for t in terms:
                    pat = f"%{_escape_like(t)}%"
                    lparams.extend([pat, pat, pat, pat])
                if category:
                    like_clauses.append("d.category = ?")
                    lparams.append(category)
                if dev_slug:
                    like_clauses.append("d.device = ?")
                    lparams.append(dev_slug)
                if doc_type:
                    like_clauses.append("d.doc_type = ?")
                    lparams.append(doc_type)
                if version:
                    like_clauses.append("LOWER(d.version) = LOWER(?)")
                    lparams.append(version.strip())
                lparams.append(limit)

                raw_rows = con.execute(
                    f"""
                    SELECT pm.doc_id, d.device, d.category, d.filename, d.doc_type, d.version,
                           pm.page, pm.section_path, pm.has_tables, d.total_pages, d.ext, pm.content
                    FROM pages_meta pm
                    JOIN documents d ON d.doc_id = pm.doc_id
                    WHERE {' AND '.join(like_clauses)}
                    ORDER BY d.device, pm.page
                    LIMIT ?
                    """,
                    lparams,
                ).fetchall()
                for r in raw_rows:
                    snip = self._fallback_highlight_snippet(r["content"] or "", terms)
                    if r["section_path"]:
                        snip = f"[{r['section_path']}] {snip}"
                    img_url = (
                        f"{base_url}/api/doc/{r['doc_id']}/page/{r['page']}.png"
                        if r["ext"] in ({".pdf"} | IMAGE_EXTS)
                        else None
                    )
                    hit_devices.add(r["device"])
                    hit_doc_ids.add(r["doc_id"])
                    results.append(
                        {
                            "doc_id": r["doc_id"],
                            "device": r["device"],
                            "category": r["category"],
                            "filename": r["filename"],
                            "doc_type": r["doc_type"],
                            "version": r["version"],
                            "page": int(r["page"]),
                            "total_pages": int(r["total_pages"]),
                            "section": r["section_path"] or "",
                            "has_tables": bool(r["has_tables"]),
                            "snippet": snip,
                            "page_image_url": img_url,
                        }
                    )

            # Attach automatic Silicon Errata warnings on top search hit when relevant
            if include_errata and results and doc_type != "errata":
                ctx_blob = q + "\n" + "\n".join(r["snippet"] for r in results[:5])
                ew = self._collect_errata_warnings(con, hit_devices, ctx_blob, exclude_doc_ids=hit_doc_ids)
                if ew:
                    results[0]["errata_warnings"] = ew

            return results
        finally:
            con.close()

    def read_pages(
        self,
        doc_id: str,
        start_page: int = 1,
        end_page: int | None = None,
        base_url: str = "",
        include_errata: bool = True,
    ) -> dict[str, Any] | None:
        con = self._conn()
        try:
            doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if not doc:
                return None
            total = int(doc["total_pages"])
            start = max(1, min(int(start_page), total))
            end = start if end_page is None else max(start, min(int(end_page), total))
            if (end - start + 1) > 8:
                end = start + 7
            rows = con.execute(
                """
                SELECT page, content, section_path, has_tables, extraction_source
                FROM pages_meta
                WHERE doc_id = ? AND page BETWEEN ? AND ?
                ORDER BY page ASC
                """,
                (doc_id, start, end),
            ).fetchall()

            errata_warnings: list[dict[str, Any]] = []
            if include_errata and doc["doc_type"] != "errata" and rows:
                combined_txt = "\n".join((r["section_path"] or "") + "\n" + (r["content"] or "")[:1500] for r in rows)
                errata_warnings = self._collect_errata_warnings(
                    con, {doc["device"]}, combined_txt, exclude_doc_ids={doc_id}
                )
        finally:
            con.close()

        pages_out = []
        for r in rows:
            pg = int(r["page"])
            pages_out.append(
                {
                    "page": pg,
                    "section": r["section_path"] or "",
                    "has_tables": bool(r["has_tables"]),
                    "source": r["extraction_source"] or "text",
                    "content": r["content"],
                    "page_image_url": (
                        f"{base_url}/api/doc/{doc_id}/page/{pg}.png"
                        if doc["ext"] in ({".pdf"} | IMAGE_EXTS)
                        else None
                    ),
                }
            )
        out: dict[str, Any] = {
            "doc_id": doc["doc_id"],
            "device": doc["device"],
            "category": doc["category"],
            "filename": doc["filename"],
            "doc_type": doc["doc_type"],
            "version": doc["version"],
            "total_pages": total,
            "start_page": start,
            "end_page": end,
            "pages": pages_out,
        }
        if errata_warnings:
            out["errata_warnings"] = errata_warnings
        return out

    # ---------- Phase 2: File-Cached Rendering & High-DPI Schematic ROI Cropping ----------

    def render_page_png(self, doc_id: str, page: int, dpi: int = 150) -> bytes | None:
        res = self.render_region_png(doc_id=doc_id, page=page, dpi=dpi)
        return res["png_bytes"] if res else None

    @staticmethod
    def _validate_roi_params(
        quadrant: str | None,
        bbox: list[float] | tuple[float, float, float, float] | None,
    ) -> tuple[str, list[float] | None]:
        q_key = ""
        if quadrant is not None and str(quadrant).strip() != "":
            q_key = str(quadrant).strip().upper()
            if q_key not in QUADRANT_BBOXES:
                raise ValueError(
                    f"Invalid quadrant '{quadrant}'; expected one of {list(QUADRANT_BBOXES)}"
                )

        b_key: list[float] | None = None
        if bbox is not None:
            if isinstance(bbox, (str, bytes, dict, bool)) or not hasattr(bbox, "__len__") or len(bbox) != 4:
                raise ValueError(
                    "Invalid bbox; expected 4 finite numbers [x0, y0, x1, y1] in [0.0, 1.0]"
                )
            vals: list[float] = []
            for item in bbox:
                if isinstance(item, bool):
                    raise ValueError("Invalid bbox element: boolean is not allowed")
                try:
                    fv = float(item)
                except (TypeError, ValueError) as exc:
                    raise ValueError("Invalid bbox; all 4 coordinates must be numbers") from exc
                if not math.isfinite(fv):
                    raise ValueError("Invalid bbox; all 4 coordinates must be finite numbers")
                vals.append(fv)
            x0, y0, x1, y1 = vals
            if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
                raise ValueError(
                    "Invalid bbox; required 0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0"
                )
            b_key = [round(v, 4) for v in vals]
            # Guard against rounding collapse on tiny sub-0.0001 intervals
            if b_key[2] <= b_key[0]:
                b_key[2] = min(1.0, round(x1, 6))
                b_key[0] = max(0.0, round(x0, 6))
            if b_key[3] <= b_key[1]:
                b_key[3] = min(1.0, round(y1, 6))
                b_key[1] = max(0.0, round(y0, 6))
        return q_key, b_key

    def render_region_png(
        self,
        doc_id: str,
        page: int = 1,
        bbox: list[float] | tuple[float, float, float, float] | None = None,
        quadrant: str | None = None,
        focus_query: str | None = None,
        highlight_query: str | None = None,
        dpi: int = 350,
        pad_ratio: float = 0.04,
    ) -> dict[str, Any] | None:
        """
        Render either a full page or a high-DPI Region-of-Interest (ROI) crop for schematics/pinouts:
        - `bbox`: normalized `[x0, y0, x1, y1]` with `0.0 <= x0 < x1 <= 1.0` and `0.0 <= y0 < y1 <= 1.0`
        - `quadrant`: `"TL"|"TR"|"BL"|"BR"|"TOP"|"BOTTOM"|"LEFT"|"RIGHT"|"CENTER"` (includes 6% border overlap)
        - `focus_query`: locates text on vector PDF page and auto-centers a 36%x36% high-DPI window around it
        - `highlight_query`: draws translucent amber highlight boxes over matched net/pin labels
        - Clamps effective DPI so neither pixel side exceeds `MAX_RENDER_SIDE_PX` (prevents 10MB Base64 API errors).
        """
        q_key, b_key = self._validate_roi_params(quadrant, bbox)
        if isinstance(page, bool):
            raise ValueError("Invalid page number")
        try:
            page_num = int(page)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid page '{page}'") from exc

        con = self._conn()
        try:
            doc = con.execute(
                "SELECT rel_path, ext, total_pages, mtime, device, filename FROM documents WHERE doc_id = ?",
                (doc_id,),
            ).fetchone()
        finally:
            con.close()
        if not doc:
            return None
        if page_num < 1 or page_num > int(doc["total_pages"]):
            return None
        full = os.path.join(self.docs_dir, doc["rel_path"])
        if not os.path.isfile(full):
            return None

        dpi = max(72, min(int(dpi), 600))
        ext = doc["ext"].lower()
        if ext in IMAGE_EXTS:
            if b_key is not None:
                norm_box = list(b_key)
            elif q_key in QUADRANT_BBOXES:
                norm_box = list(QUADRANT_BBOXES[q_key])
            else:
                norm_box = [0.0, 0.0, 1.0, 1.0]

            # Crop and normalize all image formats (.jpg/.webp/.png) to genuine PNG bytes
            png_out: bytes | None = None
            w_px: int | None = None
            h_px: int | None = None
            if fitz is not None:
                try:
                    with fitz.open(full) as img_doc:
                        p0 = img_doc[0]
                        iw, ih = float(p0.rect.width), float(p0.rect.height)
                        cx0, cy0 = norm_box[0] * iw, norm_box[1] * ih
                        cx1, cy1 = max(cx0 + 1.0, norm_box[2] * iw), max(cy0 + 1.0, norm_box[3] * ih)
                        clip_r = fitz.Rect(cx0, cy0, min(iw, cx1), min(ih, cy1))
                        scale = min(1.0, MAX_RENDER_SIDE_PX / max(clip_r.width, clip_r.height, 1.0))
                        pix = p0.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip_r)
                        png_out = pix.tobytes("png")
                        w_px, h_px = int(pix.width), int(pix.height)
                except Exception:
                    png_out = None
            if png_out is None:
                try:
                    import io as _io
                    from PIL import Image as _PILImage
                    with _PILImage.open(full) as im:
                        iw_i, ih_i = im.size
                        px0, py0 = int(norm_box[0] * iw_i), int(norm_box[1] * ih_i)
                        px1 = min(iw_i, max(px0 + 1, int(round(norm_box[2] * iw_i))))
                        py1 = min(ih_i, max(py0 + 1, int(round(norm_box[3] * ih_i))))
                        crop_im = im.crop((px0, py0, px1, py1))
                        if max(crop_im.size) > MAX_RENDER_SIDE_PX:
                            crop_im.thumbnail((MAX_RENDER_SIDE_PX, MAX_RENDER_SIDE_PX))
                        buf = _io.BytesIO()
                        crop_im.save(buf, format="PNG")
                        png_out = buf.getvalue()
                        w_px, h_px = crop_im.size
                except Exception:
                    with open(full, "rb") as f:
                        png_out = f.read()

            return {
                "doc_id": doc_id,
                "device": doc["device"],
                "filename": doc["filename"],
                "page": page_num,
                "requested_dpi": dpi,
                "effective_dpi": dpi,
                "normalized_bbox": [round(x, 4) for x in norm_box],
                "width_px": w_px,
                "height_px": h_px,
                "focus_matches": 0,
                "highlight_matches": 0,
                "mime_type": "image/png",
                "png_bytes": png_out,
            }

        if ext != ".pdf" or fitz is None:
            return None

        page = page_num
        f_key = (focus_query or "").strip()
        h_key = (highlight_query or f_key or "").strip()

        cache_sig = hashlib.sha256(
            json.dumps(
                [doc_id, round(float(doc["mtime"]), 3), page, dpi, b_key, q_key, f_key, h_key, round(pad_ratio, 3)]
            ).encode("utf-8")
        ).hexdigest()[:20]
        cache_png_path = os.path.join(self.render_cache_dir, f"{doc_id}_p{page}_{cache_sig}.png")
        cache_meta_path = os.path.join(self.render_cache_dir, f"{doc_id}_p{page}_{cache_sig}.json")

        if os.path.isfile(cache_png_path) and os.path.isfile(cache_meta_path):
            try:
                with open(cache_png_path, "rb") as f_img, open(cache_meta_path, "r", encoding="utf-8") as f_m:
                    meta_cached = json.load(f_m)
                    meta_cached["png_bytes"] = f_img.read()
                    return meta_cached
            except Exception:
                pass

        acquired = _RENDER_SEMAPHORE.acquire(timeout=RENDER_TIMEOUT_SECONDS)
        if not acquired:
            raise TimeoutError(f"PDF render concurrency busy (timeout={RENDER_TIMEOUT_SECONDS}s)")
        try:
            return self._render_pdf_region_locked(
                doc_id=doc_id,
                doc=doc,
                full=full,
                page=page,
                dpi=dpi,
                b_key=b_key,
                q_key=q_key,
                f_key=f_key,
                h_key=h_key,
                pad_ratio=pad_ratio,
                cache_png_path=cache_png_path,
                cache_meta_path=cache_meta_path,
            )
        finally:
            _RENDER_SEMAPHORE.release()

    def _render_pdf_region_locked(
        self,
        doc_id: str,
        doc: Any,
        full: str,
        page: int,
        dpi: int,
        b_key: list[float] | None,
        q_key: str,
        f_key: str,
        h_key: str,
        pad_ratio: float,
        cache_png_path: str,
        cache_meta_path: str,
    ) -> dict[str, Any] | None:
        with fitz.open(full) as pdf:
            p_obj = pdf[page - 1]
            pw, ph = float(p_obj.rect.width), float(p_obj.rect.height)
            if pw <= 0 or ph <= 0:
                return None

            focus_hits = p_obj.search_for(f_key) if f_key else []
            norm_box: list[float]

            if b_key is not None:
                nx0, ny0, nx1, ny1 = b_key
                pad = max(0.0, float(pad_ratio)) if (nx1 - nx0 < 0.99 or ny1 - ny0 < 0.99) else 0.0
                norm_box = [
                    max(0.0, nx0 - pad),
                    max(0.0, ny0 - pad),
                    min(1.0, nx1 + pad),
                    min(1.0, ny1 + pad),
                ]
            elif q_key in QUADRANT_BBOXES:
                norm_box = list(QUADRANT_BBOXES[q_key])
            elif focus_hits:
                # Union up to 6 nearby matches or center a readable 32%x32% window around primary hit
                r0 = focus_hits[0]
                cx, cy = 0.5 * (r0.x0 + r0.x1) / pw, 0.5 * (r0.y0 + r0.y1) / ph
                half_w, half_h = 0.18, 0.18
                norm_box = [
                    max(0.0, cx - half_w),
                    max(0.0, cy - half_h),
                    min(1.0, cx + half_w),
                    min(1.0, cy + half_h),
                ]
            else:
                norm_box = [0.0, 0.0, 1.0, 1.0]

            clip_rect = fitz.Rect(
                p_obj.rect.x0 + norm_box[0] * pw,
                p_obj.rect.y0 + norm_box[1] * ph,
                p_obj.rect.x0 + max(norm_box[0] + 0.05, norm_box[2]) * pw,
                p_obj.rect.y0 + max(norm_box[1] + 0.05, norm_box[3]) * ph,
            )

            # Optional visual attention highlight overlay (drawn in-memory without saving PDF)
            hl_hits = p_obj.search_for(h_key) if h_key else []
            for hr in hl_hits[:25]:
                if hr.intersects(clip_rect):
                    annot = p_obj.add_rect_annot(hr)
                    annot.set_colors(stroke=(0.95, 0.55, 0.05), fill=(1.0, 0.92, 0.35))
                    annot.set_opacity(0.32)
                    annot.set_border(width=1.2)
                    annot.update()

            # Clamp effective DPI so output image never exceeds MAX_RENDER_SIDE_PX
            est_w = (clip_rect.width / 72.0) * dpi
            est_h = (clip_rect.height / 72.0) * dpi
            max_est = max(est_w, est_h, 1.0)
            eff_dpi = int(dpi * (MAX_RENDER_SIDE_PX / max_est)) if max_est > MAX_RENDER_SIDE_PX else dpi
            eff_dpi = max(72, eff_dpi)

            is_full = norm_box == [0.0, 0.0, 1.0, 1.0]
            pix = p_obj.get_pixmap(dpi=eff_dpi) if is_full else p_obj.get_pixmap(dpi=eff_dpi, clip=clip_rect)
            png_bytes = pix.tobytes("png")
            w_px, h_px = int(pix.width), int(pix.height)

        meta_out: dict[str, Any] = {
            "doc_id": doc_id,
            "device": doc["device"],
            "filename": doc["filename"],
            "page": page,
            "requested_dpi": dpi,
            "effective_dpi": eff_dpi,
            "normalized_bbox": [round(x, 4) for x in norm_box],
            "width_px": w_px,
            "height_px": h_px,
            "focus_matches": len(focus_hits),
            "highlight_matches": len(hl_hits),
            "mime_type": "image/png",
            **(
                {"fallback_reason": "focus_query_not_found_in_text_layer"}
                if (f_key and not focus_hits and b_key is None and q_key not in QUADRANT_BBOXES)
                else {}
            ),
        }

        tmp_png = f"{cache_png_path}.tmp-{os.getpid()}-{threading.get_ident()}"
        try:
            os.makedirs(self.render_cache_dir, exist_ok=True)
            with open(tmp_png, "wb") as f_img:
                f_img.write(png_bytes)
            os.replace(tmp_png, cache_png_path)
            atomic_write_text(cache_meta_path, json.dumps(meta_out, ensure_ascii=False))
            self._prune_render_cache_if_needed()
        except Exception as exc:
            if os.path.exists(tmp_png):
                try:
                    os.remove(tmp_png)
                except OSError:
                    pass
            logger.warning("Render cache write failed for %s: %s", cache_png_path, exc)

        return {**meta_out, "png_bytes": png_bytes}

    # ---------- Mutations: Reclassify & Delete ----------

    def reclassify(self, doc_id: str, new_category: str, new_device: str) -> dict[str, Any] | None:
        if new_category not in CATEGORIES:
            raise ValueError(f"Invalid category '{new_category}', expected one of {CATEGORIES}")
        target_dev = slugify(new_device, fallback="")
        if not target_dev:
            raise ValueError("new_device cannot be empty")

        with self._lock:
            self._last_write_ts = time.time()
            con = self._conn()
            try:
                doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
                if not doc:
                    return None
                old_cat, old_dev, old_rel = doc["category"], doc["device"], doc["rel_path"]
                old_fname = doc["filename"]
                old_abs = os.path.join(self.docs_dir, old_rel)

                if not os.path.isfile(old_abs):
                    raise FileNotFoundError("Source document missing on disk")
                if old_cat == new_category and old_dev == target_dev:
                    return {
                        "ok": True,
                        "doc_id": doc_id,
                        "old": f"{old_cat}/{old_dev}",
                        "new": f"{old_cat}/{old_dev}/{old_fname}",
                        "unchanged": True,
                    }

                prefix = f"{old_dev}-"
                cand_name = f"{target_dev}-{old_fname[len(prefix):]}" if old_fname.startswith(prefix) else old_fname
                new_dev_dir = os.path.join(self.docs_dir, new_category, target_dev)
                os.makedirs(new_dev_dir, exist_ok=True)
                final_name, final_abs = self._unique_dest_path(new_dev_dir, cand_name)
                shutil.move(old_abs, final_abs)
                mtime = os.path.getmtime(final_abs)

                new_rel = os.path.relpath(final_abs, self.docs_dir).replace("\\", "/")
                con.execute(
                    "UPDATE documents SET category = ?, device = ?, filename = ?, rel_path = ?, mtime = ? WHERE doc_id = ?",
                    (new_category, target_dev, final_name, new_rel, mtime, doc_id),
                )
                con.execute("UPDATE svd_registers SET device = ? WHERE doc_id = ?", (target_dev, doc_id))

                aliases = json.loads(doc["aliases_json"] or "[]")
                total_pages = max(1, int(doc["total_pages"]))
                pm_rows = con.execute(
                    "SELECT page, content, section_path FROM pages_meta WHERE doc_id = ? ORDER BY page ASC",
                    (doc_id,),
                ).fetchall()

                use_jieba_idx = (not self._simple_fts_available) and self._jieba_available
                con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
                con.execute("DELETE FROM pages_fts_tri WHERE doc_id = ?", (doc_id,))
                fts_batch = []
                tri_batch = []
                vec_inputs = []
                for pm in pm_rows:
                    pg = int(pm["page"])
                    ctx_hdr = compose_ctx_header(
                        device=target_dev,
                        category=new_category,
                        doc_type=doc["doc_type"],
                        version=doc["version"],
                        filename=final_name,
                        aliases=aliases,
                        section_path=pm["section_path"] or "",
                        page=pg,
                        total_pages=total_pages,
                    )
                    con.execute(
                        "UPDATE pages_meta SET ctx_header = ? WHERE doc_id = ? AND page = ?",
                        (ctx_hdr, doc_id, pg),
                    )
                    fts_ctx = prepare_fts_text(ctx_hdr, use_jieba=use_jieba_idx)
                    fts_txt = prepare_fts_text(pm["content"], use_jieba=use_jieba_idx)
                    fts_batch.append((doc_id, target_dev, new_category, final_name, pg, fts_ctx, fts_txt))
                    tri_batch.append((doc_id, target_dev, new_category, final_name, pg, ctx_hdr, pm["content"]))
                    vec_inputs.append((pg, ctx_hdr, pm["content"]))

                con.executemany(
                    "INSERT INTO pages_fts (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    fts_batch,
                )
                con.executemany(
                    "INSERT INTO pages_fts_tri (doc_id, device, category, filename, page, ctx_header, content) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    tri_batch,
                )
                con.execute(
                    "UPDATE pages_vec_blob SET device = ?, category = ? WHERE doc_id = ?",
                    (target_dev, new_category, doc_id),
                )
                if self._sqlite_vec_available:
                    if self._embedder.enabled:
                        self._index_vectors_for_doc(con, doc_id, target_dev, new_category, doc["doc_type"], vec_inputs)
                    else:
                        try:
                            exists = con.execute(
                                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pages_vec'"
                            ).fetchone()
                            if exists:
                                con.execute(
                                    "DELETE FROM pages_vec WHERE rowid IN (SELECT rowid FROM pages_vec WHERE doc_id = ?)",
                                    (doc_id,),
                                )
                                blob_rows = con.execute(
                                    "SELECT page, embedding FROM pages_vec_blob WHERE doc_id = ?",
                                    (doc_id,),
                                ).fetchall()
                                for br in blob_rows:
                                    con.execute(
                                        "INSERT INTO pages_vec (doc_id, page, device, category, doc_type, embedding) VALUES (?, ?, ?, ?, ?, ?)",
                                        (doc_id, int(br["page"]), target_dev, new_category, doc["doc_type"], br["embedding"]),
                                    )
                        except Exception as exc:
                            logger.warning("Failed updating pages_vec during reclassify for %s: %s", doc_id, exc)
                con.commit()
            finally:
                con.close()

            self._invalidate_render_cache(doc_id)
            self._rebuild_device_card(old_cat, old_dev)
            self._rebuild_device_card(new_category, target_dev)
            self._rebuild_catalog()

        return {
            "ok": True,
            "doc_id": doc_id,
            "old": f"{old_cat}/{old_dev}",
            "new": f"{new_category}/{target_dev}/{final_name}",
        }

    def delete_doc(self, doc_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._last_write_ts = time.time()
            con = self._conn()
            try:
                doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
                if not doc:
                    return None
                cat, dev, rel_path = doc["category"], doc["device"], doc["rel_path"]
                abs_path = os.path.join(self.docs_dir, rel_path)
                if os.path.isfile(abs_path):
                    os.remove(abs_path)
                self._purge_doc_records(con, doc_id)
                con.commit()
            finally:
                con.close()

            self._invalidate_render_cache(doc_id)
            self._rebuild_device_card(cat, dev)
            self._rebuild_catalog()

        return {"ok": True, "deleted": doc_id, "rel_path": rel_path}
