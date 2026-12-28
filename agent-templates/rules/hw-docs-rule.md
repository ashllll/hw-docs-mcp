<!-- Add this snippet to your global GEMINI.md, CLAUDE.md, or AGENTS.md -->
<!-- hw-docs:start -->
## Hardware Datasheet, Schematic & Register Hub (Auto-Query)

- **Verify hardware specs from real datasheets — never guess from memory**: Whenever a task involves chip models (ESP32, STM32, RP2040, nRF52, etc.), pin definitions, Strapping Pins, dev-board schematics, supply voltages, absolute maximum ratings, I2C/SPI addresses, register bitfields, Silicon Errata, or EDA footprints, **automatically query the `hw-docs` MCP server (`hw_catalog` / `hw_get_card` / `hw_get_toc` / `hw_search` / `hw_read_pages` / `hw_render_region` / `hw_lookup_register` / `hw_ingest`) or the `hw-doc` CLI (`catalog` / `card` / `toc` / `search` / `pages` / `registers` / `push` / `ingest`) first**.
- Follow the low-token lookup order: check the L2 device card (`hw_get_card`) and TOC/search (`hw_get_toc` / `hw_search`) to pinpoint exact pages, read only the relevant 1–8 pages (`hw_read_pages`, checking any attached `errata_warnings`), use `hw_render_region` (300–600 DPI) for dense schematics/pinouts, and use `hw_lookup_register` when `.svd` data is indexed.
- Archive newly downloaded manuals, `.svd` files, or KiCad schematics via `hw-doc push <file_or_dir>` or by dropping them into `hardware-docs/99-inbox/`.
<!-- hw-docs:end -->
