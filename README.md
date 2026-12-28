# hw-docs-mcp v2.0

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%2B%20Stdio-22c55e.svg)](#mcp-integration-for-ai-agents)

轻量级自托管硬件数据手册、原理图与寄存器资料库：自动归类、SHA256 去重、三层混合检索索引（L1 总表 / L2 器件速查卡与章节目录树 / L3 SQLite 双路 FTS5 `jieba+unicode61` + `trigram` + 可选向量 RRF）、300–600 DPI 原理图/引脚图 ROI 局部高清裁剪、同器件 Silicon Errata 勘误自动联动告警、CMSIS-SVD 确定性寄存器解析、KiCad `.kicad_sch`/`.kicad_sym` 网表与引脚解析、离线 CPU OCR（RapidOCR）、零外链 Web UI、跨平台 CLI 以及面向 AI Agent 的通用 MCP Server。

Lightweight, self-hosted hardware datasheet, schematic & register hub featuring automatic categorization, SHA256 deduplication, a 3-tier hybrid index (L1 YAML catalog, L2 device `README.md` cards + untruncated TOC trees, L3 SQLite dual-FTS5 `jieba+unicode61` & `trigram` + optional vector RRF), 300–600 DPI schematic/pinout ROI zoom & highlight rendering, automatic Silicon Errata cross-linking, deterministic CMSIS-SVD `.svd` register lookup, KiCad `.kicad_sch`/`.kicad_sym` parsing, offline CPU OCR (`RapidOCR`), self-contained Web UI, cross-platform CLI, and a universal MCP server (8 tools) for AI coding agents.

---

## Why `hw-docs-mcp`?

- **Zero Hallucination on Hardware Specs / 杜绝硬件参数幻觉**：AI Agent 查引脚、Strapping Pin、I2C 地址、绝对最大额定值或寄存器位域时，直查原厂 Datasheet、TRM、Silicon Errata 与 `.svd` 寄存器表，绝不靠记忆猜测。
- **Token-Efficient Retrieval + High-DPI ROI / 极省 Token + 原理图微距放大**：无需把上千页 TRM 塞进上下文——先看 L1 总表、L2 `README.md` 速查卡与 `hw_get_toc` 目录树，再用 `hw_search` 精准定位页码，最后仅精读命中的 1~8 页正文；遇密集原理图或引脚图调用 `hw_render_region` 以 300–600 DPI 裁剪目标区域并自动高亮网络/引脚名。
- **Automatic Silicon Errata Warnings / 芯片勘误自动预警**：只要同器件已入库 Errata 勘误表，检索或阅读外设（如 `I2C`, `SPI`, `ADC`, `USB`, `GPIO`, `RTC`）时自动联动返回 `errata_warnings`。
- **Native CMSIS-SVD & KiCad Parsing / 原生解析 `.svd` 与 KiCad 文件**：`.svd` 自动解析外设基址、寄存器偏移、读写权限、复位值与位域（`hw_lookup_register`）；`.kicad_sch` / `.kicad_sym` 自动提取元器件 BOM、网络标签与符号引脚电气属性冲突检查。
- **Drop-and-Forget Auto-Organization & Human Notes / 拖入即整理并保留手工笔记**：把 PDF、原理图、图片、Markdown、CSV、SVD、KiCad 或 ZIP 丢进 `99-inbox/`、Web UI 或用 `hw-doc push` 批量上传，后台自动归档并原样保留器件 `README.md` 中的 `## 手工笔记`（及 `## Manual Notes`）区块。
- **100% Standard SQLite & Offline-First / 标准 SQLite 零外部依赖**：默认纯本地离线运行，无需任何外部 LLM API、外部数据库或 CDN（同时支持可选 Bearer 鉴权、可选本地/API 向量语义混合检索、可选 LLM 摘要增强与 ServerChan 推送）。

---

## Architecture / 架构概览

```mermaid
flowchart LR
    subgraph Sources["Document Sources / 资料来源"]
        Inbox["SMB / Local 99-inbox/"]
        WebUpload["Web UI Drag & Drop"]
        CLI["hw-doc push (macOS/Linux/Win)"]
    end

    subgraph Server["hw-docs-mcp v2.0 (Docker / FastAPI :8091)"]
        Watch["Hybrid Watcher (watchfiles + Poll) & Safe ZIP"]
        Parsers["PyMuPDF + RapidOCR + CMSIS-SVD + KiCad Parser"]
        L1["L1: _index/catalog.yaml"]
        L2["L2: <cat>/<device>/README.md + doc_toc"]
        L3["L3: Dual FTS5 (unicode61 + trigram) + svd_registers + ROI PNG Cache"]
        API["REST API + Web UI + Streamable HTTP /mcp"]
    end

    subgraph Clients["AI Agents & Humans"]
        Bridge["clients/mcp/hw-docs-mcp.mjs (Stdio Bridge)"]
        Agents["Antigravity / Claude Code / Cursor / Codex"]
        Browser["Browser Web Console"]
    end

    Inbox --> Watch
    WebUpload --> API
    CLI --> API
    Watch --> Parsers
    API --> Parsers
    Parsers --> L1
    Parsers --> L2
    Parsers --> L3
    L1 --> API
    L2 --> API
    L3 --> API
    API <--> Bridge
    Bridge <--> Agents
    API <--> Agents
    API <--> Browser
```

---

## Directory Taxonomy / 自动归类目录结构

挂载的 `DOCS_DIR`（默认 `./hardware-docs`）会自动初始化并维护如下目录：

| Folder | Scope |
| :--- | :--- |
| `01-mcu-soc/` | MCU / SoC / Wireless Modules & `.svd` (`ESP32*`, `STM32*`, `RP2040/2350`, `nRF5x`, `CH32*`, `GD32*`, `RK35*`, etc.) |
| `02-boards/` | Dev Boards / Schematics / EVB (`DevKit`, `Nucleo`, `Raspberry Pi`, `XIAO`, `.kicad_sch`, schematics) |
| `03-sensors-ic/` | Sensors / PMIC / Interface / Driver / Memory ICs (`INA226`, `TPS*`, `CH34x`, `SHT4x`, `BME280`, `W25Q*`, `TMC*`, etc.) |
| `04-protocols-std/` | Bus Protocols & Standards (`I2C`, `SPI`, `UART`, `RS-485`, `CAN-FD`, `USB-PD`, `BLE`, `Matter`, `Modbus`) |
| `05-eda-assets/` | EDA Footprints / Gerber / BOM / LCSC / `.kicad_sym` / EasyEDA assets |
| `06-misc/` | General / Uncategorized hardware documents |
| `99-inbox/` | Drop zone watched automatically in the background |
| `_index/catalog.yaml` | L1 master catalog (mirrored in `DATA_DIR/catalog.yaml`) |

支持的文件格式 / Supported file types: `.pdf`, `.md`, `.txt`, `.csv`, `.svd`, `.kicad_sch`, `.kicad_sym`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.zip`（ZIP 内自动防路径穿越并安全解包归类）。

---

## Quickstart (Docker Compose) / 快速部署

```bash
git clone https://github.com/ashllll/hw-docs-mcp.git
cd hw-docs-mcp
cp .env.example .env
# Edit .env if you want custom paths, port, timezone, auth token, or APT / PyPI mirrors
docker compose up -d --build
```

Verify the service is healthy:

```bash
curl http://127.0.0.1:8091/health
```

Open the Web Console at `http://127.0.0.1:8091/` (or `http://YOUR_SERVER_IP:8091/`).

### Tip for Linux / NAS Hosts with 10GbE NICs (`network_mode: host`)

`docker-compose.yml` uses standard `ports: ["${HW_DOCS_PORT:-8091}:${PORT:-8091}"]` by default so it works cleanly on macOS, Windows Docker Desktop, and Linux.

On **Linux NAS hosts with 10GbE NICs** (for example, Aquantia/Marvell `AQC113C`), Docker's default bridge networking can occasionally suffer TCP stalls or slow uploads caused by NIC GRO/LRO offload interactions. In that environment, comment out `ports:` and uncomment `network_mode: host` in [`docker-compose.yml`](docker-compose.yml):

```yaml
    # ports:
    #   - "${HW_DOCS_PORT:-8091}:${PORT:-8091}"
    network_mode: host
```

---

## CLI Usage / 命令行工具

### macOS / Linux (`clients/cli/hw-doc`)

Compatible with macOS `/bin/bash` (Bash 3.2+) and Linux Bash 4/5:

```bash
chmod +x clients/cli/hw-doc
mkdir -p ~/.local/bin
ln -sf "$(pwd)/clients/cli/hw-doc" ~/.local/bin/hw-doc

# Point to your server (defaults to http://127.0.0.1:8091)
export HW_DOCS_URL="http://YOUR_NAS_IP:8091"
# Optional comma-separated failover list (e.g. wired 10GbE + Wi-Fi):
# export HW_DOCS_URLS="http://YOUR_NAS_PRIMARY_IP:8091,http://YOUR_NAS_FALLBACK_IP:8091"
# Optional Bearer token when MCP_AUTH_TOKEN / PROTECT_REST_MUTATIONS=1 is set:
# export HW_DOCS_TOKEN="YOUR_OPTIONAL_BEARER_TOKEN"
```

### Windows (`clients/cli/hw-doc.ps1` + `clients/cli/hw-doc.cmd`)

Compatible with both Windows PowerShell 5.1 (`.NET Framework 4.x`) and PowerShell 7+. Add `clients/cli/` to your user `PATH` (or copy `hw-doc.ps1` and `hw-doc.cmd` to a folder already in `PATH`), then set:

```powershell
[Environment]::SetEnvironmentVariable("HW_DOCS_URL", "http://YOUR_NAS_IP:8091", "User")
```

### Common Commands

```bash
hw-doc health                                              # Check server status, capabilities & counts
hw-doc catalog [category]                                  # Inspect L1 catalog
hw-doc card esp32-s3-wroom-1                               # Print L2 README.md quick-ref card
hw-doc toc <doc_id> -l 2                                   # Inspect untruncated hierarchical TOC tree
hw-doc search "Strapping Pin" -d esp32-s3-wroom-1 -n 10    # Hybrid BM25 + Trigram + ZH/EN synonym search
hw-doc pages <doc_id> 12 14                                # Read pages 12..14 + automatic errata warnings
hw-doc registers stm32h743 -p GPIOB -r MODER               # Deterministic CMSIS-SVD register/bitfield lookup
hw-doc push ~/Downloads/datasheets_and_kicad/ -d esp32-s3  # Batch upload PDF/SVD/KiCad/images/ZIPs
hw-doc ingest --all                                        # Trigger inbox scan + full library sync
hw-doc -u http://YOUR_NAS_IP:8091 -t my-token health       # Override URL & Bearer token per command
```

---

## MCP Integration for AI Agents / 接入 AI Agent

`hw-docs-mcp` v2.0 exposes **8 MCP tools** (plus MCP resources & prompts) over Stateless Streamable HTTP (`POST /mcp`):

| Tool | Purpose |
| :--- | :--- |
| `hw_catalog` | List all indexed devices & documents (L1 catalog), including `has_errata` and `has_svd` flags |
| `hw_get_card` | Fetch the L2 `README.md` card (`doc_id` table, summary, top-level chapter skeleton, SVD overview, manual notes) |
| `hw_get_toc` | Retrieve untruncated hierarchical Table of Contents (`node_id`, `start_page`, `end_page`, `has_tables`, optional `max_level` / `parent_id`) |
| `hw_search` | Hybrid Contextual BM25 + Trigram (+ optional vector) page search with ZH/EN hardware synonyms and automatic `errata_warnings` |
| `hw_read_pages` | Read exact text for 1–8 pages with section breadcrumbs, automatic `errata_warnings`, and optional inline PNG `ImageContent` (`include_images`) |
| `hw_render_region` | High-DPI (300–600 DPI) ROI zoom/crop on dense schematics or pinouts via `focus_query`, `quadrant`, or normalized `bbox` (`[x0, y0, x1, y1]`), with amber highlight overlay |
| `hw_lookup_register` | Deterministic CMSIS-SVD register, address offset, access type, reset value, and bitfield lookup for indexed `.svd` devices |
| `hw_ingest` | Trigger immediate `99-inbox/` ingestion and optional full library incremental rescan |

### Option A: Universal Stdio Bridge (Recommended)

Works with **Antigravity, Cursor, Claude Code, Claude Desktop, Windsurf, Codex CLI, and any stdio MCP host** (requires Node.js >= 18, zero `npm install` needed):

- Script: [`clients/mcp/hw-docs-mcp.mjs`](clients/mcp/hw-docs-mcp.mjs)
- Supports `--url`, `--token`, automatic multi-URL failover via `HW_DOCS_URLS`, single endpoint via `HW_DOCS_URL` (default `http://127.0.0.1:8091`), and optional Bearer token via `HW_DOCS_TOKEN` / `MCP_AUTH_TOKEN`.
- Ready-to-copy templates:
  - JSON config: [`agent-templates/mcp/mcp-config.example.json`](agent-templates/mcp/mcp-config.example.json)
  - Codex TOML: [`agent-templates/mcp/codex-config.example.toml`](agent-templates/mcp/codex-config.example.toml)

### Option B: Direct Streamable HTTP

If your MCP client supports remote Streamable HTTP servers directly, point it to:

```text
http://YOUR_NAS_IP:8091/mcp
```

### Agent Skill & Global Auto-Query Rule

To make your AI agents automatically verify hardware specs before writing firmware or designing schematics:

- **Skill template**: copy [`agent-templates/skills/hw-docs/SKILL.md`](agent-templates/skills/hw-docs/SKILL.md) to your agent's skills directory (e.g. `~/.agents/skills/hw-docs/SKILL.md` or `~/.gemini/config/skills/hw-docs/SKILL.md`).
- **Global rule snippet**: append [`agent-templates/rules/hw-docs-rule.md`](agent-templates/rules/hw-docs-rule.md) to your `GEMINI.md`, `CLAUDE.md`, or `AGENTS.md`.

---

## REST API Reference

| Method & Path | Description |
| :--- | :--- |
| `GET /` | Self-contained Web Console (upload, search, TOC tree, SVD register browser, High-DPI ROI viewer) |
| `GET /health` | Health check + device/document totals + active runtime capabilities |
| `GET /api/catalog?category=...` | L1 catalog JSON |
| `GET /api/card/{device}` | L2 `README.md` card + document metadata |
| `GET /api/doc/{doc_id}/toc?max_level=...&parent_id=...` | Untruncated hierarchical Table of Contents JSON |
| `GET /api/registers?device=...&peripheral=...&register=...&q=...` | Deterministic CMSIS-SVD register & bitfield query |
| `GET /api/search?q=...&category=...&device=...&doc_type=...&version=...&limit=10` | L3 hybrid FTS5 (`unicode61` + `trigram` + ZH/EN synonyms + optional vector) search with `errata_warnings` |
| `GET /api/doc/{doc_id}/pages?start=1&end=3` | Exact page text + `section` + `errata_warnings` + `page_image_url` (max 8 pages/request) |
| `GET /api/doc/{doc_id}/page/{page}.png?dpi=150` | On-demand full-page PNG render of a PDF page or image |
| `GET /api/doc/{doc_id}/page/{page}/region.png?dpi=350&quadrant=TL&bbox=0,0,0.5,0.5&focus=U1&highlight=SDA` | High-DPI ROI crop & highlight PNG render (validates `page`, `quadrant`, and `bbox`) |
| `POST /api/upload` | Multipart upload (`file` / `files`, optional `hint_category`, `hint_device`) |
| `POST /api/ingest` | JSON `{"rescan_all": true}` to scan `99-inbox/` and sync library |
| `POST /api/reclassify` | JSON `{"doc_id", "category", "device"}` to move & reindex a document |
| `DELETE /api/doc/{doc_id}` | Delete document from disk, DB, and render cache, rebuilding cards & catalog |
| `GET /mcp` / `POST /mcp` | MCP server metadata & Stateless Streamable HTTP JSON-RPC 2.0 endpoint |

---

## Configuration / 环境变量

See [`.env.example`](.env.example) for the complete annotated list:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HW_DOCS_PORT` / `PORT` | `8091` | Host port mapped by Docker Compose / container listening port |
| `DOCS_DIR` / `DATA_DIR` | `./hardware-docs` / `./data` | Host paths mounted to `/docs` and `/data` (SQLite DB, catalog & render cache) |
| `TZ` | `UTC` | Container timezone (e.g. `Asia/Shanghai`, `UTC`) |
| `SCAN_INTERVAL_SECONDS` / `FALLBACK_POLL_SECONDS` | `20` / `180` | Event debounce fallback & SMB/NFS reconciliation polling interval for `99-inbox/` |
| `WATCHFILES_FORCE_POLLING` | *(empty)* | Set to `1` on NAS SMB/NFS Docker bind mounts |
| `PUBLIC_BASE_URL` | *(empty)* | Override base URL in `page_image_url` / `region_image_url` |
| `MCP_AUTH_TOKEN` | *(empty)* | Optional Bearer token required on `/mcp` (and REST mutations if `PROTECT_REST_MUTATIONS=1`) |
| `PROTECT_REST_MUTATIONS` | `0` | Require `MCP_AUTH_TOKEN` on `/api/upload`, `/api/ingest`, `/api/reclassify`, `DELETE /api/doc/{id}` |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | *(empty)* | Optional comma-separated Host / Origin allowlists (DNS-rebinding protection) |
| `RENDER_CACHE_MAX_MB` / `MAX_RENDER_SIDE_PX` | `256` / `2400` | Disk PNG render cache cap & max pixel side clamp for High-DPI ROI renders |
| `ENABLE_OCR` / `ENABLE_PDFPLUMBER_TABLES` | `1` / `0` | Lazy CPU `RapidOCR` for images/scanned pages & optional `pdfplumber` table enrichment |
| `USE_JIEBA_TOKENIZER` | `1` | Pure-Python `jieba` CJK segmentation paired with standard SQLite `unicode61` & `trigram` |
| `APT_MIRROR` | *(empty)* | Optional Debian mirror host for `docker compose build` (e.g. `mirrors.aliyun.com`) |
| `PYPI_INDEX_URL` | `https://pypi.org/simple` | PyPI index used during `docker compose build` |
| `EMBEDDING_PROVIDER` | `none` | Optional hybrid vector RRF (`none` \| `model2vec` \| `fastembed` \| `openai`) |
| `VISUAL_RETRIEVER_URL` | *(empty)* | Optional external visual retrieval sidecar endpoint |
| `LLM_API_BASE` / `LLM_API_KEY` / `LLM_MODEL` | *(empty)* | Optional OpenAI-compatible endpoint for enhanced one-line summaries |
| `SERVERCHAN_KEY` | *(empty)* | Optional ServerChan SendKey for push notifications on inbox ingestion |

---

## License

MIT © 2026 [ashllll](https://github.com/ashllll) — see [LICENSE](LICENSE).
