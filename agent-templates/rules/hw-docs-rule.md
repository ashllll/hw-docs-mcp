<!-- Add this snippet to your global GEMINI.md, CLAUDE.md, or AGENTS.md -->
<!-- hw-docs:start -->
## Hardware Datasheet & Dev-Board Hub (Auto-Query)

- **Verify hardware specs from real datasheets — never guess from memory**: Whenever a task involves chip models (ESP32, STM32, RP2040, nRF52, etc.), pin definitions, Strapping Pins, dev-board schematics, supply voltages, absolute maximum ratings, I2C/SPI addresses, register bitfields, or EDA footprints, **automatically query the `hw-docs` MCP server (`hw_catalog` / `hw_get_card` / `hw_search` / `hw_read_pages`) or the `hw-doc` CLI first**.
- Follow the 3-tier lookup order: check the L2 device card and L3 page-level search to pinpoint exact page numbers, then read only the relevant 1–8 pages instead of loading entire datasheets into context.
- Archive newly downloaded manuals via `hw-doc push <file_or_dir>` or by dropping them into `hardware-docs/99-inbox/`.
<!-- hw-docs:end -->
