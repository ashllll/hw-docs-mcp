---
name: hw-docs
description: Query, search, and archive hardware datasheets, dev-board schematics, pinouts, registers, and EDA docs via the self-hosted hw-docs-mcp hub. Always verify hardware parameters against real datasheets before answering; never guess pinouts or electrical ratings from memory.
---

# Hardware Datasheet & Dev-Board Hub (`hw-docs`)

Self-hosted hardware documentation server configured via `HW_DOCS_URL` (or comma-separated `HW_DOCS_URLS`). It automatically deduplicates (SHA256), classifies files into hardware categories, generates per-device `README.md` quick-reference cards, and maintains a page-level SQLite FTS5 index with 150 DPI PNG page rendering.

## When to Trigger Automatically

Whenever a task involves embedded systems, MCUs, electronics, or PCB design, **query `hw-docs` first instead of guessing from memory**:
- Chip pinouts, GPIO muxing, Strapping Pins, default ADC/SPI/I2C/UART/USB pins;
- Dev-board schematics, supply voltage ranges, current limits, absolute maximum ratings, logic-level compatibility;
- Sensor, PMIC, interface, driver, or memory IC registers, I2C slave addresses, timing diagrams, and typical application circuits;
- Footprint dimensions, pad layouts, BOM references, or previously saved manual notes (`## 手工笔记` / `## Manual Notes`).

## 3-Step Low-Token Retrieval Workflow

1. **Check L1 Catalog or L2 Quick-Reference Card**:
   - MCP: `hw_catalog` / `hw_get_card(device="<slug>")`
   - CLI: `hw-doc catalog` / `hw-doc card <slug>`
   - Most overview, document ID, and bookmark-chapter questions are answered directly from the 1-page `README.md` card.
2. **Page-Level Full-Text Search (L3 SQLite FTS5)**:
   - MCP: `hw_search(query="<model/pin/register>", device?, category?)`
   - CLI: `hw-doc search "<query>"`
   - Locate exact `doc_id`, matching page number, and snippet.
3. **Read Only the Relevant 1–8 Pages**:
   - MCP: `hw_read_pages(doc_id="<id>", start_page=<n>, end_page=<m>)`
   - CLI: `hw-doc pages <doc_id> <start> [end]`
   - For diagrams, pinout tables, or schematics, open or inspect the returned `page_image_url` (`/api/doc/{doc_id}/page/{page}.png`).

## Ingesting New Datasheets

When new PDFs, schematics, pinout images, or ZIP bundles are downloaded:
- **CLI batch upload (macOS / Linux / Windows)**: `hw-doc push <file_or_dir...>`
- **Inbox folder**: drop files into `hardware-docs/99-inbox/` (picked up automatically by the background watcher)
- **Web UI**: open `${HW_DOCS_URL}/` and drag-and-drop files
- **Manual trigger**: call `hw_ingest` (or `hw-doc ingest`) to index immediately.
