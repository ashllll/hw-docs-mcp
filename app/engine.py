"""
Hardware Documentation Auto-Classifier & 3-Layer Index Engine (L1 YAML, L2 Card, L3 SQLite FTS5).
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.parse
import zipfile

import httpx
import pymupdf as fitz  # PyMuPDF
import yaml

DOCS_DIR = os.environ.get("DOCS_DIR", "/docs")
DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "pages.db")
CATALOG_DATA_PATH = os.path.join(DATA_DIR, "catalog.yaml")
CATALOG_DOCS_PATH = os.path.join(DOCS_DIR, "_index", "catalog.yaml")

LLM_API_BASE = os.environ.get("LLM_API_BASE", "").strip().rstrip("/")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "").strip()
LLM_MODEL = os.environ.get("LLM_MODEL", "").strip()
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "").strip()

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

SUPPORTED_EXTS = {".pdf", ".md", ".txt", ".png", ".jpg", ".jpeg", ".webp", ".csv"}
ZIP_EXT = ".zip"
MAX_ZIP_FILES = 200
MAX_ZIP_UNCOMPRESSED = 250 * 1024 * 1024  # 250 MB

# Built-in hardware regex rules (treat '_' as delimiter, not word char)
MCU_MODEL_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"esp32(?:[scch]\d)?(?:-[a-z0-9]+){0,4}|esp8266(?:-[a-z0-9]+){0,2}|"
    r"stm32[a-z][0-9][a-z0-9]{1,8}|"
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
    ("schematic", re.compile(r"(schematic|sch\b|原理图)", re.IGNORECASE)),
    ("pinout", re.compile(r"(pinout|pin[\s_-]*map|引脚)", re.IGNORECASE)),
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

# Strip trailing doc-type/version tokens from generic filenames when deriving a device slug
STRIP_NOISE_RE = re.compile(
    r"[\s_-]+(datasheet|data[\s_-]*sheet|trm|technical[\s_-]*reference|reference[\s_-]*manual|"
    r"schematic|pinout|errata|appnote|application[\s_-]*note|user[\s_-]*guide|manual|guide|"
    r"v\d+(?:\.\d+){0,2}[a-z]?|rev\.?\d+(?:\.\d+){0,2}[a-z]?|en|cn|zh|chinese|english|web).*$",
    re.IGNORECASE,
)


def now_iso() -> str:
    """Return current timestamp respecting container/system TZ (defaults to UTC)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(text: str, fallback: str = "general") -> str:
    s = (text or "").strip().lower()
    s = s.replace("_", "-").replace(" ", "-").replace(".", "-")
    s = SLUG_CLEAN_RE.sub("-", s)
    s = MULTI_DASH_RE.sub("-", s).strip("-")
    if not s:
        return fallback
    return s[:64].strip("-") or fallback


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

    def _send():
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


class HardwareDocsEngine:
    def __init__(self, docs_dir: str = DOCS_DIR, data_dir: str = DATA_DIR):
        self.docs_dir = docs_dir
        self.data_dir = data_dir
        self.db_path = os.path.join(data_dir, "pages.db")
        self.catalog_data_path = os.path.join(data_dir, "catalog.yaml")
        self.catalog_docs_path = os.path.join(docs_dir, "_index", "catalog.yaml")
        self._lock = threading.RLock()
        self._ensure_dirs()
        self._init_db()

    def _ensure_dirs(self) -> None:
        os.makedirs(self.data_dir, exist_ok=True)
        for sub in CATEGORIES + ["99-inbox", "_index"]:
            os.makedirs(os.path.join(self.docs_dir, sub), exist_ok=True)

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA synchronous=NORMAL;")
        return con

    def _init_db(self) -> None:
        with self._lock:
            con = self._conn()
            try:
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
                    CREATE TABLE IF NOT EXISTS pages_meta (
                        doc_id TEXT NOT NULL,
                        page INTEGER NOT NULL,
                        content TEXT NOT NULL,
                        PRIMARY KEY (doc_id, page)
                    );
                    CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                        doc_id UNINDEXED,
                        device,
                        category,
                        filename,
                        page UNINDEXED,
                        content,
                        tokenize='unicode61 remove_diacritics 2'
                    );
                    """
                )
                con.commit()
            finally:
                con.close()

    # ---------- Extraction ----------

    def _extract_document(self, path: str, orig_filename: str) -> dict:
        ext = os.path.splitext(path)[1].lower()
        pages: list[tuple[int, str]] = []
        toc: list[dict] = []
        title = ""

        if ext == ".pdf":
            with fitz.open(path) as doc:
                meta = doc.metadata or {}
                title = (meta.get("title") or "").strip()
                raw_toc = doc.get_toc(simple=True) or []
                for lvl, ttl, pg in raw_toc[:200]:
                    toc.append({"level": int(lvl), "title": str(ttl).strip(), "page": int(pg)})
                for idx in range(len(doc)):
                    txt = doc[idx].get_text("text") or ""
                    pages.append((idx + 1, txt.strip()))
        elif ext in {".md", ".txt", ".csv"}:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                raw = f.read()
            if ext == ".md":
                for ln in raw.splitlines():
                    if ln.startswith("# "):
                        title = ln[2:].strip()
                        break
            # Split large text files into ~4000-char virtual pages for clean retrieval
            chunk_size = 4000
            if not raw.strip():
                pages.append((1, ""))
            else:
                for i in range(0, len(raw), chunk_size):
                    pages.append((i // chunk_size + 1, raw[i : i + chunk_size].strip()))
        else:
            # Images (.png, .jpg, .jpeg, .webp)
            stem = os.path.splitext(orig_filename)[0]
            title = stem
            pages.append((1, f"[Image Asset] {orig_filename}"))

        total_pages = max(1, len(pages))
        front_text = "\n".join(txt for _, txt in pages[:3])
        summary = _llm_enrich_summary(orig_filename, front_text) or self._build_summary(
            pages, title, orig_filename
        )
        return {
            "ext": ext,
            "title": title or os.path.splitext(orig_filename)[0],
            "toc": toc,
            "pages": pages,
            "total_pages": total_pages,
            "front_text": front_text,
            "summary": summary,
        }

    def _build_summary(self, pages: list[tuple[int, str]], title: str, orig_filename: str) -> str:
        first = pages[0][1] if pages else ""
        lines = [ln.strip() for ln in first.splitlines() if len(ln.strip()) >= 4]
        picked = []
        total = 0
        for ln in lines[:12]:
            picked.append(ln)
            total += len(ln)
            if total >= 260:
                break
        if picked:
            return " | ".join(picked)[:320]
        return title or orig_filename

    # ---------- Classification ----------

    def _classify(
        self,
        orig_filename: str,
        title: str,
        front_text: str,
        toc: list[dict],
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> dict:
        stem = os.path.splitext(orig_filename)[0]
        toc_text = " ".join(t["title"] for t in toc[:20])
        header_blob = f"{stem}\n{title}\n{toc_text}"
        full_blob = f"{header_blob}\n{front_text[:4000]}"

        # 1. Doc type & version
        doc_type = "doc"
        for dtype, pat in DOC_TYPE_RULES:
            if pat.search(header_blob) or pat.search(front_text[:1200]):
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
        is_board_h = bool(BOARD_KW_RE.search(header_blob))
        is_eda_h = bool(EDA_KW_RE.search(header_blob))
        proto_h = PROTO_KW_RE.search(header_blob)

        if hint_category and hint_category in CATEGORIES:
            category = hint_category
        elif is_eda_h and doc_type not in {"datasheet", "trm"}:
            category = "05-eda-assets"
        elif is_board_h and not (mcu_h and doc_type in {"datasheet", "trm", "errata"}):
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

        # 3. Canonical device slug + aliases
        aliases: list[str] = []
        if hint_device and hint_device.strip():
            device = slugify(hint_device)
        else:
            device = ""
            if category == "01-mcu-soc" and mcu_f:
                device = slugify(mcu_f.group(1))
                aliases.append(mcu_f.group(1).upper())
            elif category == "03-sensors-ic" and ic_f:
                device = slugify(ic_f.group(1))
                aliases.append(ic_f.group(1).upper())
            elif category == "02-boards":
                cleaned = STRIP_NOISE_RE.sub("", stem).strip()
                if cleaned:
                    device = slugify(cleaned)
                elif mcu_f:
                    device = slugify(f"{mcu_f.group(1)}-board")
            elif category == "04-protocols-std" and proto_h:
                device = slugify(proto_h.group(1))
                aliases.append(proto_h.group(1).upper())
            if not device:
                cleaned = re.sub(r"^C\d{4,9}[_-]+", "", stem, flags=re.IGNORECASE)
                cleaned = STRIP_NOISE_RE.sub("", cleaned).strip()
                device = slugify(cleaned or stem, fallback="general")

        # Add extra detected model aliases
        for pat in (MCU_MODEL_RE, IC_MODEL_RE):
            for m in pat.finditer(header_blob):
                tok = m.group(1).upper()
                if tok not in aliases and len(aliases) < 8:
                    aliases.append(tok)

        # 4. Canonical filename
        ext = os.path.splitext(orig_filename)[1].lower()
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
            "aliases": aliases,
        }

    # ---------- Ingestion ----------

    def _safe_extract_zip(self, zip_path: str, dest_dir: str) -> list[tuple[str, str]]:
        extracted: list[tuple[str, str]] = []
        total_uncompressed = 0
        count = 0
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                if name.startswith("/") or name.startswith("\\") or ".." in name.replace("\\", "/").split("/"):
                    continue
                if os.path.basename(name).startswith(".") or "__MACOSX" in name:
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext not in SUPPORTED_EXTS:
                    continue
                count += 1
                total_uncompressed += info.file_size
                if count > MAX_ZIP_FILES or total_uncompressed > MAX_ZIP_UNCOMPRESSED:
                    break
                safe_fname = os.path.basename(name)
                target = os.path.join(dest_dir, f"{count:03d}_{safe_fname}")
                with zf.open(info, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted.append((safe_fname, target))
        return extracted

    def _unique_dest_path(self, dev_dir: str, filename: str) -> tuple[str, str]:
        base, ext = os.path.splitext(filename)
        cand = filename
        idx = 2
        while os.path.exists(os.path.join(dev_dir, cand)):
            cand = f"{base}-{idx}{ext}"
            idx += 1
        return cand, os.path.join(dev_dir, cand)

    def _index_single_file(
        self,
        src_path: str,
        orig_filename: str,
        in_place: bool = False,
        existing_category: str | None = None,
        existing_device: str | None = None,
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> dict:
        sha = file_sha256(src_path)
        doc_id = sha[:12]
        size = os.path.getsize(src_path)

        with self._lock:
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

            con = self._conn()
            try:
                con.execute(
                    """
                    INSERT OR REPLACE INTO documents (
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
                        extracted["total_pages"],
                        extracted["title"],
                        extracted["summary"],
                        json.dumps(extracted["toc"], ensure_ascii=False),
                        json.dumps(cls["aliases"], ensure_ascii=False),
                        ingested_at,
                        mtime,
                    ),
                )
                con.execute("DELETE FROM pages_meta WHERE doc_id = ?", (doc_id,))
                con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
                for pg, txt in extracted["pages"]:
                    con.execute(
                        "INSERT INTO pages_meta (doc_id, page, content) VALUES (?, ?, ?)",
                        (doc_id, pg, txt),
                    )
                    con.execute(
                        "INSERT INTO pages_fts (doc_id, device, category, filename, page, content) VALUES (?, ?, ?, ?, ?, ?)",
                        (doc_id, device, category, final_name, pg, txt),
                    )
                con.commit()
            finally:
                con.close()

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
            "total_pages": extracted["total_pages"],
        }

    def ingest_file(
        self,
        src_path: str,
        orig_filename: str,
        hint_category: str | None = None,
        hint_device: str | None = None,
    ) -> list[dict]:
        ext = os.path.splitext(orig_filename)[1].lower()
        results: list[dict] = []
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

    def scan_inbox(self, min_age_seconds: float = 0.0) -> list[dict]:
        inbox_dir = os.path.join(self.docs_dir, "99-inbox")
        if not os.path.isdir(inbox_dir):
            return []
        now = time.time()
        results: list[dict] = []
        entries = sorted(os.listdir(inbox_dir))
        for name in entries:
            if name.startswith(".") or name.endswith(".tmp") or name.endswith(".part"):
                continue
            p = os.path.join(inbox_dir, name)
            if not os.path.isfile(p):
                continue
            try:
                if min_age_seconds > 0 and (now - os.path.getmtime(p)) < min_age_seconds:
                    continue
                res = self.ingest_file(p, name)
                results.extend(res)
            except Exception as e:
                results.append({"status": "error", "orig_filename": name, "error": str(e)})
        ingested = [r for r in results if r.get("status") == "ingested"]
        if ingested and SERVERCHAN_KEY:
            lines = [
                f"- `{r['category']}/{r['device']}/{r['filename']}` ({r['total_pages']}p)"
                for r in ingested[:12]
            ]
            notify_serverchan_async(
                f"HW-Docs Ingested ({len(ingested)})",
                "\n".join(lines),
            )
        return results

    def sync_all(self, rescan_all: bool = True) -> dict:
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
                            con.execute("DELETE FROM documents WHERE doc_id = ?", (r["doc_id"],))
                            con.execute("DELETE FROM pages_meta WHERE doc_id = ?", (r["doc_id"],))
                            con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (r["doc_id"],))
                            pruned.append(r["rel_path"])
                            touched_devices.add((r["category"], r["device"]))
                    con.commit()
                    existing_paths = {
                        row["rel_path"]
                        for row in con.execute("SELECT rel_path FROM documents").fetchall()
                    }
                finally:
                    con.close()

            # Walk 01-*..06-* for manually placed files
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
                        if rel in existing_paths:
                            continue
                        rel_parts = rel.split("/")
                        dev_slug = slugify(rel_parts[1]) if len(rel_parts) >= 3 else None
                        res = self._index_single_file(
                            full,
                            fn,
                            in_place=True,
                            existing_category=cat,
                            existing_device=dev_slug,
                        )
                        added.append(res)

            with self._lock:
                for cat, dev in touched_devices:
                    self._rebuild_device_card(cat, dev)
                self._rebuild_catalog()

        return {
            "inbox_processed": inbox_results,
            "library_added": added,
            "pruned": pruned,
        }

    # ---------- L1 & L2 Rebuild ----------

    def _rebuild_device_card(self, category: str, device: str) -> None:
        dev_dir = os.path.join(self.docs_dir, category, device)
        card_path = os.path.join(dev_dir, "README.md")

        con = self._conn()
        try:
            docs = con.execute(
                "SELECT * FROM documents WHERE category = ? AND device = ? ORDER BY ingested_at DESC",
                (category, device),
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
        for d in docs:
            for a in json.loads(d["aliases_json"] or "[]"):
                if a not in aliases:
                    aliases.append(a)

        fm = {
            "device": device,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, category),
            "aliases": aliases,
            "doc_count": len(docs),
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
            f"- 文档数：{len(docs)}",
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

        toc_blocks = []
        for d in docs:
            toc = json.loads(d["toc_json"] or "[]")
            if toc:
                toc_blocks.append(f"### `{d['filename']}` (`{d['doc_id']}`)")
                for item in toc[:40]:
                    indent = "  " * max(0, min(item.get("level", 1) - 1, 3))
                    toc_blocks.append(f"{indent}- p.{item.get('page', 1)} {item.get('title', '')}")
        if toc_blocks:
            lines.extend(["", "## 章节页码地图（PDF 书签）", ""] + toc_blocks)

        lines.append("")
        if manual_notes:
            lines.append(manual_notes)
        else:
            lines.extend([
                "## 手工笔记",
                "",
                "<!-- Add custom hardware notes/errata here; preserved automatically on card refresh -->",
            ])
        lines.append("")

        os.makedirs(dev_dir, exist_ok=True)
        atomic_write_text(card_path, "\n".join(lines))

    def _rebuild_catalog(self) -> dict:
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
            for d in dlist:
                for a in json.loads(d["aliases_json"] or "[]"):
                    if a not in aliases:
                        aliases.append(a)
                docs_out.append({
                    "doc_id": d["doc_id"],
                    "filename": d["filename"],
                    "doc_type": d["doc_type"],
                    "version": d["version"],
                    "total_pages": d["total_pages"],
                    "size": d["size"],
                    "sha256_short": d["sha256"][:12],
                    "rel_path": d["rel_path"],
                    "ingested_at": d["ingested_at"],
                })
            devices_list.append({
                "device": dev,
                "category": cat,
                "category_label": CATEGORY_LABELS.get(cat, cat),
                "aliases": aliases,
                "summary": dlist[0]["summary"],
                "doc_count": len(docs_out),
                "docs": docs_out,
            })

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

    # ---------- Queries ----------

    def get_catalog(self, category: str | None = None) -> dict:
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

    def get_card(self, device: str) -> dict | None:
        dev_slug = slugify(device)
        con = self._conn()
        try:
            docs = con.execute(
                "SELECT * FROM documents WHERE device = ? ORDER BY ingested_at DESC",
                (dev_slug,),
            ).fetchall()
            if not docs:
                # Fallback partial / alias match
                docs = con.execute(
                    "SELECT * FROM documents WHERE device LIKE ? OR aliases_json LIKE ? ORDER BY ingested_at DESC",
                    (f"%{dev_slug}%", f"%{device}%"),
                ).fetchall()
        finally:
            con.close()
        if not docs:
            return None
        cat = docs[0]["category"]
        dev = docs[0]["device"]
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

    def _build_fts_query(self, raw_q: str) -> str:
        tokens = [t for t in re.split(r"\s+", raw_q.strip()) if t]
        if not tokens:
            return ""
        safe = []
        for t in tokens:
            clean = t.replace('"', "")
            if clean:
                safe.append(f'"{clean}"')
        return " AND ".join(safe)

    def search(
        self,
        query: str,
        category: str | None = None,
        device: str | None = None,
        limit: int = 10,
        base_url: str = "",
    ) -> list[dict]:
        q = (query or "").strip()
        if not q:
            return []
        limit = max(1, min(limit, 50))
        fts_q = self._build_fts_query(q)

        con = self._conn()
        try:
            where_extra = []
            params: list = [fts_q]
            if category:
                where_extra.append("p.category = ?")
                params.append(category)
            if device:
                where_extra.append("p.device = ?")
                params.append(slugify(device))
            where_sql = (" AND " + " AND ".join(where_extra)) if where_extra else ""
            params.append(limit)

            rows = []
            if fts_q:
                try:
                    rows = con.execute(
                        f"""
                        SELECT p.doc_id, p.device, p.category, p.filename, p.page,
                               d.total_pages, d.ext,
                               snippet(pages_fts, 5, '【', '】', ' … ', 28) AS snippet
                        FROM pages_fts p
                        JOIN documents d ON d.doc_id = p.doc_id
                        WHERE pages_fts MATCH ? {where_sql}
                        ORDER BY bm25(pages_fts)
                        LIMIT ?
                        """,
                        params,
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []

            # Fallback LIKE search (handles CJK substrings / partial hex tokens cleanly)
            if not rows:
                terms = [t for t in re.split(r"\s+", q) if t]
                like_clauses = ["(pm.content LIKE ? OR d.filename LIKE ? OR d.device LIKE ?)" for _ in terms]
                lparams: list = []
                for t in terms:
                    pat = f"%{t}%"
                    lparams.extend([pat, pat, pat])
                if category:
                    like_clauses.append("d.category = ?")
                    lparams.append(category)
                if device:
                    like_clauses.append("d.device = ?")
                    lparams.append(slugify(device))
                lparams.append(limit)
                raw_rows = con.execute(
                    f"""
                    SELECT pm.doc_id, d.device, d.category, d.filename, pm.page,
                           d.total_pages, d.ext, pm.content
                    FROM pages_meta pm
                    JOIN documents d ON d.doc_id = pm.doc_id
                    WHERE {' AND '.join(like_clauses)}
                    ORDER BY d.device, pm.page
                    LIMIT ?
                    """,
                    lparams,
                ).fetchall()
                results = []
                for r in raw_rows:
                    txt = r["content"] or ""
                    idx = txt.lower().find(terms[0].lower())
                    if idx >= 0:
                        s0 = max(0, idx - 80)
                        s1 = min(len(txt), idx + 160)
                        snip = txt[s0:s1].replace("\n", " ")
                    else:
                        snip = txt[:220].replace("\n", " ")
                    img_url = f"{base_url}/api/doc/{r['doc_id']}/page/{r['page']}.png" if r["ext"] == ".pdf" else None
                    results.append({
                        "doc_id": r["doc_id"],
                        "device": r["device"],
                        "category": r["category"],
                        "filename": r["filename"],
                        "page": int(r["page"]),
                        "total_pages": int(r["total_pages"]),
                        "snippet": snip,
                        "page_image_url": img_url,
                    })
                return results

            results = []
            for r in rows:
                img_url = f"{base_url}/api/doc/{r['doc_id']}/page/{r['page']}.png" if r["ext"] == ".pdf" else None
                results.append({
                    "doc_id": r["doc_id"],
                    "device": r["device"],
                    "category": r["category"],
                    "filename": r["filename"],
                    "page": int(r["page"]),
                    "total_pages": int(r["total_pages"]),
                    "snippet": (r["snippet"] or "").replace("\n", " "),
                    "page_image_url": img_url,
                })
            return results
        finally:
            con.close()

    def read_pages(
        self,
        doc_id: str,
        start_page: int = 1,
        end_page: int | None = None,
        base_url: str = "",
    ) -> dict | None:
        con = self._conn()
        try:
            doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
            if not doc:
                return None
            total = int(doc["total_pages"])
            start = max(1, min(int(start_page), total))
            end = start if end_page is None else max(start, min(int(end_page), total))
            # Guard context size: max 8 pages per request
            if (end - start + 1) > 8:
                end = start + 7
            rows = con.execute(
                "SELECT page, content FROM pages_meta WHERE doc_id = ? AND page BETWEEN ? AND ? ORDER BY page ASC",
                (doc_id, start, end),
            ).fetchall()
        finally:
            con.close()

        pages_out = []
        for r in rows:
            pg = int(r["page"])
            pages_out.append({
                "page": pg,
                "content": r["content"],
                "page_image_url": f"{base_url}/api/doc/{doc_id}/page/{pg}.png" if doc["ext"] == ".pdf" else None,
            })
        return {
            "doc_id": doc["doc_id"],
            "device": doc["device"],
            "category": doc["category"],
            "filename": doc["filename"],
            "total_pages": total,
            "start_page": start,
            "end_page": end,
            "pages": pages_out,
        }

    def render_page_png(self, doc_id: str, page: int, dpi: int = 150) -> bytes | None:
        con = self._conn()
        try:
            doc = con.execute("SELECT rel_path, ext, total_pages FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        finally:
            con.close()
        if not doc:
            return None
        full = os.path.join(self.docs_dir, doc["rel_path"])
        if not os.path.isfile(full):
            return None
        if doc["ext"] != ".pdf":
            if doc["ext"] in {".png", ".jpg", ".jpeg", ".webp"}:
                with open(full, "rb") as f:
                    return f.read()
            return None
        if page < 1 or page > int(doc["total_pages"]):
            return None
        with fitz.open(full) as pdf:
            pix = pdf[page - 1].get_pixmap(dpi=dpi)
            return pix.tobytes("png")

    def reclassify(self, doc_id: str, new_category: str, new_device: str) -> dict | None:
        if new_category not in CATEGORIES:
            raise ValueError(f"Invalid category: {new_category}")
        new_dev = slugify(new_device)
        with self._lock:
            con = self._conn()
            try:
                doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
                if not doc:
                    return None
                old_cat, old_dev = doc["category"], doc["device"]
                old_path = os.path.join(self.docs_dir, doc["rel_path"])
                if not os.path.isfile(old_path):
                    raise FileNotFoundError("Source document missing on disk")
                dest_dir = os.path.join(self.docs_dir, new_category, new_dev)
                os.makedirs(dest_dir, exist_ok=True)
                if old_cat == new_category and old_dev == new_dev:
                    return dict(doc)
                new_fname, new_path = self._unique_dest_path(dest_dir, doc["filename"])
                shutil.move(old_path, new_path)
                new_rel = os.path.relpath(new_path, self.docs_dir).replace("\\", "/")
                con.execute(
                    "UPDATE documents SET category = ?, device = ?, filename = ?, rel_path = ? WHERE doc_id = ?",
                    (new_category, new_dev, new_fname, new_rel, doc_id),
                )
                # Rebuild FTS rows for this doc
                pages = con.execute("SELECT page, content FROM pages_meta WHERE doc_id = ?", (doc_id,)).fetchall()
                con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
                for p in pages:
                    con.execute(
                        "INSERT INTO pages_fts (doc_id, device, category, filename, page, content) VALUES (?, ?, ?, ?, ?, ?)",
                        (doc_id, new_dev, new_category, new_fname, p["page"], p["content"]),
                    )
                con.commit()
            finally:
                con.close()

            self._rebuild_device_card(old_cat, old_dev)
            self._rebuild_device_card(new_category, new_dev)
            self._rebuild_catalog()

        return {
            "ok": True,
            "doc_id": doc_id,
            "old": f"{old_cat}/{old_dev}",
            "new": f"{new_category}/{new_dev}/{new_fname}",
        }

    def delete_doc(self, doc_id: str) -> dict | None:
        with self._lock:
            con = self._conn()
            try:
                doc = con.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
                if not doc:
                    return None
                full = os.path.join(self.docs_dir, doc["rel_path"])
                if os.path.isfile(full):
                    os.remove(full)
                con.execute("DELETE FROM documents WHERE doc_id = ?", (doc_id,))
                con.execute("DELETE FROM pages_meta WHERE doc_id = ?", (doc_id,))
                con.execute("DELETE FROM pages_fts WHERE doc_id = ?", (doc_id,))
                con.commit()
            finally:
                con.close()
            self._rebuild_device_card(doc["category"], doc["device"])
            self._rebuild_catalog()
            return {"ok": True, "deleted": doc_id, "rel_path": doc["rel_path"]}
