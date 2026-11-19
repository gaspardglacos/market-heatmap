# Implementation Plan: Obscura Market Heatmap Scanner

## Overview
Build a pure-Python PySide6 desktop heatmap scanner modeled on the Finviz treemap UI, powered by a persistent `obscura serve --stealth` CDP backend that reads live Socket.IO-updated market data from Trading Economics' four overview pages (`/shares/treemap`, `/stocks/treemap`, `/crypto/treemap`, `/bonds`) every 5–10 seconds without rate limiting.

## Architecture Decisions
- **4-Page Persistent CDP Pool (`te_client.py`):** Instead of scraping hundreds of individual asset URLs, open the 4 Trading Economics overview pages once (staggered politely), let `io.min.js` receive live Socket.IO updates inside V8, and extract live DOM + D3 `__data__` every 5–10s via `Runtime.evaluate`. Reuse blue-green tab renewal (~45m) and HTTP `403`/`429`/`503` backoff.
- **Balanced Hierarchical Squarified Treemap (`treemap.py`):** Partition the canvas proportionally across enabled top-level categories (`Stocks`, `Indexes`, `Cryptos`, `Bonds`) so `$65T` Indexes do not crush smaller asset classes; within each category, group by Sector/Region (`group`) and squarify tiles by Market Cap (or Equal weight).
- **Custom `QPainter` Canvas (`ui.py`):** Render tiles directly via Qt `QPainter` for crisp 1px dark borders, adaptive font sizing, instant hover tooltips, zero animations, and zero click modals/popups.
- **Background `QThread` Async Worker:** Isolate `asyncio` + `websockets` + `obscura serve` subprocess management in a dedicated `QThread` emitting immutable snapshot signals to the Qt UI thread, guaranteeing clean shutdown on window close.

## Task List

### Phase 1: Foundation (Models & Treemap Engine)
- [ ] Task 1: Core domain models, color scale, formatters, and filtering (`scanner/models.py`, `tests/test_models.py`)
- [ ] Task 2: Squarified treemap layout engine (`scanner/treemap.py`, `tests/test_treemap.py`)

### Checkpoint: Foundation
- [ ] `python -m pytest tests/test_models.py tests/test_treemap.py -v` passes

### Phase 2: Obscura Data Engine
- [ ] Task 3: Trading Economics parsers + Obscura CDP multi-tab poller (`scanner/te_client.py`, `tests/test_te_parser.py`)

### Checkpoint: Data Engine
- [ ] `python -m pytest tests/ -v` passes and live integration fetch returns Stocks, Indexes, Cryptos, and Bonds

### Phase 3: Desktop UI & Integration
- [ ] Task 4: PySide6 Finviz-style main window, collapsible sidebar, treemap canvas, and entry point (`scanner/ui.py`, `market_scanner.py`)
- [ ] Task 5: End-to-end GUI smoke test, visual screenshot check, and stray-process verification

### Checkpoint: Complete
- [ ] All tests pass, visual check confirms Finviz-style heatmap + color nuances + zero click popups, zero leaked `obscura` processes

## Risks and Mitigations
| Risk | Impact | Mitigation |
|---|---|---|
| `$65T` Indexes dwarf Stocks/Cryptos/Bonds | High | Balanced category area allocation; Market Cap sizing applied within each category |
| Trading Economics treemap updates `<text>`/`<title>` while leaving `g.__data__` stale | High | Extract live percentage & value from `<text>` / `<title>` first, falling back to `g.__data__.data` |
| Rapid tab opens at startup trigger AWS WAF 403 | Medium | Stagger initial tab opens (~0.5s), block ad/tracker URLs, apply exponential backoff on 403/429 |
| Orphaned `obscura.exe` on exit | Medium | Register `atexit`, `aboutToQuit`, and `closeEvent` termination |
