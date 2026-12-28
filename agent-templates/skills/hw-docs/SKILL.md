---
name: hw-docs
description: Query, search, zoom schematics, inspect CMSIS-SVD registers, and archive hardware datasheets, TRMs, errata, dev-board schematics, KiCad files, and EDA docs via the self-hosted hw-docs-mcp v2.0 hub. Always verify hardware parameters against real datasheets before answering; never guess pinouts, register bitfields, or electrical ratings from memory.
---

# Hardware Datasheet, Schematic & Register Hub (`hw-docs` v2.0)

Self-hosted hardware documentation server configured via `HW_DOCS_URL` (or comma-separated `HW_DOCS_URLS`, plus optional `HW_DOCS_TOKEN`). It automatically deduplicates (SHA256), classifies files into 6 hardware categories, generates per-device `README.md` quick-reference cards, indexes untruncated hierarchical TOC trees, parses CMSIS-SVD `.svd` registers and KiCad `.kicad_sch`/`.kicad_sym` files, runs offline OCR on pinout images/scanned PDFs, cross-links Silicon Errata warnings, and renders 300–600 DPI ROI schematic/pinout crops.

## When to Trigger Automatically

Whenever a task involves embedded systems, MCUs, electronics, firmware drivers, or PCB design, **query `hw-docs` first instead of guessing from memory**:
- Chip pinouts, GPIO muxing, Strapping/Boot Pins, reset states, default ADC/SPI/I2C/UART/USB/CAN pins;
- Dev-board schematics (PDF or `.kicad_sch`), supply voltage ranges, current limits, absolute maximum ratings, logic-level tolerance;
- MCU/IC register offsets, reset values, access permissions, bitfields (`.svd` + TRM), I2C slave addresses, timing waveforms, and Silicon Errata workarounds;
- Symbol pin tables (`.kicad_sym`), footprint dimensions, BOM references, or saved manual notes (`## 手工笔记` / `## Manual Notes`).

## All 8 MCP Tools & Recommended Low-Token Retrieval Workflow

1. **Discover Devices & L2 Quick-Reference Card (`hw_catalog`, `hw_get_card`)**:
   - MCP: `hw_catalog(category?)` / `hw_get_card(device="<slug>")`
   - CLI: `hw-doc catalog [category]` / `hw-doc card <slug>`
   - Inspect available `doc_id`s, `has_errata` / `has_svd` flags, top-level chapter skeleton, and preserved manual notes.
2. **Navigate Large TRMs via Hierarchical TOC (`hw_get_toc`) or Hybrid Search (`hw_search`)**:
   - MCP: `hw_get_toc(doc_id="<id>", max_level=2, parent_id?)`
   - CLI: `hw-doc toc <doc_id> -l 2 [-p <node_id>]`
   - MCP: `hw_search(query="<pin/register/hex/keyword>", device?, category?, doc_type?, version?, limit?)`
   - CLI: `hw-doc search "<query>" [-d <device>] [-c <category>] [--type <doc_type>] [--version <ver>] [-n <limit>]`
   - Supports part substrings, hex addresses (`0x4001`), punctuation (`RDS(ON)`), and bilingual ZH/EN hardware terms; automatically attaches `errata_warnings` when peripheral errata exist.
3. **Read Exact Pages (`hw_read_pages`) & Check Errata Warnings**:
   - MCP: `hw_read_pages(doc_id="<id>", start_page=<n>, end_page=<m>, include_images=false)`
   - CLI: `hw-doc pages <doc_id> <start> [end]`
   - Read 1–8 pages per call with section breadcrumbs and automatic same-device Silicon Errata warnings (`errata_warnings`).
4. **Zoom Dense Schematics & Pinouts at 300–600 DPI (`hw_render_region`)**:
   - MCP: `hw_render_region(doc_id="<id>", page=1, focus_query?="U3", quadrant?="TL"|"TR"|"BL"|"BR"|"TOP"|"BOTTOM"|"LEFT"|"RIGHT"|"CENTER", bbox?=[x0,y0,x1,y1], highlight_query?="GPIO0", dpi=350)`
   - Use whenever 150 DPI full-page previews blur small schematic net names, resistor values, or pinout labels; returns native MCP `ImageContent` PNG.
5. **Deterministic CMSIS-SVD Register & Bitfield Lookup (`hw_lookup_register`)**:
   - MCP: `hw_lookup_register(device="<slug>", peripheral?="GPIOB", register?="MODER", query?="...", limit=20)`
   - CLI: `hw-doc registers <device> [-p <peripheral>] [-r <register>] [-q <kw>] [-n <limit>]` (alias: `hw-doc regs`)
   - Always prefer `hw_lookup_register` when `has_svd=true` for zero-hallucination register offsets, reset values, access types, and bit ranges.

## Ingesting & Archiving New Hardware Docs (`hw_ingest` / `hw-doc push`)

Supported formats: `.pdf`, `.md`, `.txt`, `.csv`, `.svd`, `.kicad_sch`, `.kicad_sym`, `.png`, `.jpg`, `.jpeg`, `.webp`, `.zip`.
- **CLI batch upload (macOS / Linux / Windows)**: `hw-doc push <file_or_dir...> [-c <category>] [-d <device>]`
- **Inbox folder**: drop files into `hardware-docs/99-inbox/` (picked up automatically by the hybrid background watcher)
- **Web UI**: open `${HW_DOCS_URL}/` and drag-and-drop files
- **Manual sync trigger**: call `hw_ingest(rescan_all=true)` or `hw-doc ingest [--all]`.
