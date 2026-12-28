# hw-docs-mcp

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%2B%20Stdio-22c55e.svg)](#mcp-integration-for-ai-agents)

轻量级自托管硬件数据手册与开发板资料库：自动归类、SHA256 去重、三层索引（L1 总表 / L2 器件速查卡 / L3 SQLite FTS5 页级全文检索）、150 DPI 单页 PNG 渲染、零外链 Web UI、跨平台 CLI 以及面向 AI Agent 的通用 MCP Server。

Lightweight, self-hosted hardware datasheet & dev-board hub featuring automatic categorization, SHA256 deduplication, a 3-tier index (L1 YAML catalog, L2 device `README.md` cards, L3 SQLite FTS5 page-level search), 150 DPI PNG page rendering, self-contained Web UI, cross-platform CLI, and a universal MCP server for AI coding agents.

---

## Why `hw-docs-mcp`?

- **Zero Hallucination on Hardware Specs / 杜绝硬件参数幻觉**：AI Agent 查引脚、Strapping Pin、I2C 地址、绝对最大额定值或寄存器位域时，先查真实数据手册，不靠记忆猜测。
- **Token-Efficient 3-Tier Retrieval / 极低 Token 消耗**：无需把几百页 PDF 塞进上下文——先看 L1 总表与 L2 器件 `README.md` 速查卡，再用 L3 SQLite FTS5 秒定位页码，最后仅精读命中的 1~8 页正文或 150 DPI PNG 图页。
- **Drop-and-Forget Auto-Organization / 拖入即自动整理**：把 PDF、原理图、图片、Markdown 或 ZIP 丢进 `99-inbox/`、Web UI 或用 `hw-doc push` 批量上传，后台自动识别芯片/开发板型号、规范命名、按 6 大硬件分类归档并维护索引。
- **Preserves Human Notes / 保留手工踩坑笔记**：每个器件目录下自动生成的 `README.md` 速查卡在重建时会自动原样保留 `## 手工笔记`（及 `## Manual Notes`）区块。
- **100% Offline & Self-Contained / 零外部依赖**：默认无需任何外部 LLM API、向量库或 CDN，单容器即可在 NAS、树莓派、Linux 服务器或个人电脑上运行（也支持可选 OpenAI 兼容 LLM 摘要增强与 ServerChan 入库推送）。

---

## Architecture / 架构概览

```mermaid
flowchart LR
    subgraph Sources["Document Sources / 资料来源"]
        Inbox["SMB / Local 99-inbox/"]
        WebUpload["Web UI Drag & Drop"]
        CLI["hw-doc push (macOS/Linux/Win)"]
    end

    subgraph Server["hw-docs-mcp (Docker / FastAPI :8091)"]
        Watch["Inbox Watcher + ZIP Extractor"]
        Engine["SHA256 Dedup + Regex Classifier"]
        L1["L1: _index/catalog.yaml"]
        L2["L2: <cat>/<device>/README.md"]
        L3["L3: SQLite FTS5 pages.db + PyMuPDF PNG"]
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
    Watch --> Engine
    API --> Engine
    Engine --> L1
    Engine --> L2
    Engine --> L3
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
| `01-mcu-soc/` | MCU / SoC / Wireless Modules (`ESP32*`, `STM32*`, `RP2040/2350`, `nRF5x`, `CH32*`, `GD32*`, `RK35*`, etc.) |
| `02-boards/` | Dev Boards / Schematics / EVB (`DevKit`, `Nucleo`, `Raspberry Pi`, `XIAO`, schematics) |
| `03-sensors-ic/` | Sensors / PMIC / Interface / Driver / Memory ICs (`INA226`, `TPS*`, `CH34x`, `SHT4x`, `BME280`, `W25Q*`, `TMC*`, etc.) |
| `04-protocols-std/` | Bus Protocols & Standards (`I2C`, `SPI`, `UART`, `RS-485`, `CAN-FD`, `USB-PD`, `BLE`, `Matter`, `Modbus`) |
| `05-eda-assets/` | EDA Footprints / Gerber / BOM / LCSC / KiCad / EasyEDA assets |
| `06-misc/` | General / Uncategorized hardware documents |
| `99-inbox/` | Drop zone watched automatically in the background |
| `_index/catalog.yaml` | L1 master catalog (mirrored in `DATA_DIR/catalog.yaml`) |

支持的文件格式 / Supported file types: `.pdf`, `.md`, `.txt`, `.csv`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.zip`（ZIP 内自动防路径穿越并安全解包归类）。

---

## Quickstart (Docker Compose) / 快速部署

```bash
git clone https://github.com/ashllll/hw-docs-mcp.git
cd hw-docs-mcp
cp .env.example .env
# Edit .env if you want custom paths, port, timezone, or PyPI mirror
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

```bash
chmod +x clients/cli/hw-doc
mkdir -p ~/.local/bin
ln -sf "$(pwd)/clients/cli/hw-doc" ~/.local/bin/hw-doc

# Point to your server (defaults to http://127.0.0.1:8091)
export HW_DOCS_URL="http://YOUR_NAS_IP:8091"
# Optional comma-separated failover list (e.g. wired 10GbE + Wi-Fi):
# export HW_DOCS_URLS="http://YOUR_NAS_PRIMARY_IP:8091,http://YOUR_NAS_FALLBACK_IP:8091"
```

### Windows (`clients/cli/hw-doc.ps1` + `clients/cli/hw-doc.cmd`)

Add `clients/cli/` to your user `PATH` (or copy `hw-doc.ps1` and `hw-doc.cmd` to a folder already in `PATH`), then set:

```powershell
[Environment]::SetEnvironmentVariable("HW_DOCS_URL", "http://YOUR_NAS_IP:8091", "User")
```

### Common Commands

```bash
hw-doc health                                    # Check server status & counts
hw-doc catalog [category]                        # Inspect L1 catalog
hw-doc card esp32-s3-wroom-1                     # Print L2 README.md quick-ref card
hw-doc search "Strapping Pin" -d esp32-s3-wroom-1 -n 10
hw-doc pages <doc_id> 12 14                      # Read pages 12..14 (max 8 pages/call)
hw-doc push ~/Downloads/datasheets/              # Batch upload files/folders/ZIPs
hw-doc ingest --all                              # Trigger inbox scan + full library sync
hw-doc -u http://YOUR_NAS_IP:8091 health         # Override URL for a single command
```

---

## MCP Integration for AI Agents / 接入 AI Agent

`hw-docs-mcp` exposes **5 MCP tools** over Streamable HTTP (`POST /mcp`):

| Tool | Purpose |
| :--- | :--- |
| `hw_catalog` | List all indexed devices & documents (L1 catalog), optional `category` filter |
| `hw_get_card` | Fetch the L2 `README.md` card (summary, `doc_id` table, PDF bookmarks, manual notes) |
| `hw_search` | Page-level SQLite FTS5 full-text search returning `doc_id`, page number, snippet, and PNG URL |
| `hw_read_pages` | Read exact text for 1–8 pages by `doc_id` + 150 DPI PNG preview URLs |
| `hw_ingest` | Trigger immediate `99-inbox/` ingestion and optional full library incremental rescan |

### Option A: Universal Stdio Bridge (Recommended)

Works with **Antigravity, Cursor, Claude Code, Claude Desktop, Windsurf, Codex CLI, and any stdio MCP host** (requires Node.js >= 18, zero `npm install` needed):

- Script: [`clients/mcp/hw-docs-mcp.mjs`](clients/mcp/hw-docs-mcp.mjs)
- Supports automatic multi-URL failover via `HW_DOCS_URLS` and single endpoint via `HW_DOCS_URL` (default `http://127.0.0.1:8091`).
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
| `GET /` | Self-contained Web Console |
| `GET /health` | Health check + device/document totals |
| `GET /api/catalog?category=...` | L1 catalog JSON |
| `GET /api/card/{device}` | L2 `README.md` card + document metadata |
| `GET /api/search?q=...&category=...&device=...&limit=10` | L3 SQLite FTS5 page search (with LIKE fallback for CJK/hex substrings) |
| `GET /api/doc/{doc_id}/pages?start=1&end=3` | Exact page text + `page_image_url` (max 8 pages/request) |
| `GET /api/doc/{doc_id}/page/{page}.png` | On-demand 150 DPI PNG render of a PDF page (or original image) |
| `POST /api/upload` | Multipart upload (`file` / `files`, optional `hint_category`, `hint_device`) |
| `POST /api/ingest` | JSON `{"rescan_all": true}` to scan `99-inbox/` and sync library |
| `POST /api/reclassify` | JSON `{"doc_id", "category", "device"}` to move & reindex a document |
| `DELETE /api/doc/{doc_id}` | Delete document from disk and index, rebuilding cards & catalog |
| `GET /mcp` / `POST /mcp` | MCP server metadata & Streamable HTTP JSON-RPC 2.0 endpoint |

---

## Configuration / 环境变量

See [`.env.example`](.env.example) for the complete annotated list:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HW_DOCS_PORT` | `8091` | Host port mapped by Docker Compose |
| `PORT` | `8091` | Listening port inside the container |
| `DOCS_DIR` | `./hardware-docs` | Host path mounted to `/docs` |
| `DATA_DIR` | `./data` | Host path mounted to `/data` (SQLite DB & catalog cache) |
| `TZ` | `UTC` | Container timezone (e.g. `Asia/Shanghai`, `UTC`) |
| `SCAN_INTERVAL_SECONDS` | `20` | Polling interval for `99-inbox/` |
| `PUBLIC_BASE_URL` | *(empty)* | Override base URL in `page_image_url` (useful behind reverse proxies) |
| `PYPI_INDEX_URL` | `https://pypi.org/simple` | PyPI index used during `docker compose build` |
| `LLM_API_BASE` / `LLM_API_KEY` / `LLM_MODEL` | *(empty)* | Optional OpenAI-compatible endpoint for enhanced one-line summaries |
| `SERVERCHAN_KEY` | *(empty)* | Optional ServerChan SendKey for push notifications on inbox ingestion |

---

## License

MIT © 2026 [ashllll](https://github.com/ashllll) — see [LICENSE](LICENSE).
