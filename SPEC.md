# Spec: Obscura Market Heatmap Scanner

## Capability Map

| Module | Responsibility | Depends on |
|---|---|---|
| `scanner/models.py` | Immutable `AssetItem`, 8-class `AssetCategory`, `FilterState`, Finviz color ramp (`change_to_rgb`, `color_stops`), `compute_top_movers`, `compute_fx_strength`, group-filter predicate, formatters & TE URLs | — |
| `scanner/te_client.py` | Persistent Obscura (`--stealth`) CDP tab pool reading `/shares/treemap`, `/stocks/treemap`, `/crypto/treemap`, `/bonds`, `/currencies` (28 G8 pairs via triangular cross-rates), and `/commodities` (90 physical contracts) with concurrent staggered opens, staggered blue-green renewal & rate-limit backoff | `models` |
| `scanner/te_intl.py` | Per-market TE shares treemaps for EU & Asia stocks (one bounded, deadline-capped HTTP request per country, grouped by country, market caps verbatim-USD) | `models` |
| `scanner/intl_stocks.py` | Curated EU/Asia blue-chip specs, Yahoo Finance batch quotes for markets TE has no treemap for (South Korea), FX→USD conversion, multi-timeframe history anchors | `models` |
| `scanner/treemap.py` | Pure-Python squarified treemap layout with balanced `sqrt(count)` category partitioning, sector/group headers, Market Cap / Dollar Volume / Equal sizing, and FX/Commodity prominence weights | `models` |
| `scanner/session.py` | Pure US regular equity session clock (NYSE/Nasdaq hours & holidays) and in-memory close-state quote freezing for US Stocks only | `models` |
| `scanner/volume_client.py` | Optional `yfinance` batch fetchers: daily Dollar Volume for Stocks & Cryptos, and off-hours US stock session quotes (regular close + pre/post) | `models`, `intl_stocks` (logger helper) |
| `scanner/win_native.py` | Native Windows 11 DWM rounded corners, `#2c313d` border, and drop shadow via `ctypes` (graceful no-op off Windows / offscreen / maximized / fullscreen) | — |
| `scanner/theme.py` | Finviz graphite dark stylesheet, HiDPI SVG icon helpers, cached font/metrics pools, `_ChevronComboBox`, `_FxStrengthPill` | `models` |
| `scanner/workers.py` | Background `QThread` workers (`ScannerWorker`, `VolumeWorker`, `ExtendedHoursWorker`, `IntlStocksWorker`) bridging async Obscura CDP, TE intl HTTP, and yfinance into thread-safe Qt signals | `models`, `te_client`, `te_intl`, `intl_stocks`, `volume_client` |
| `scanner/canvas.py` | High-FPS `QPainter` `TreemapCanvas` with settled-pixmap & label caching, smooth scroll-zoom/pan, sector pin affordances, watchlist stars, alert rings, `Vs Sector` coloring, and hover tooltips | `models`, `treemap`, `theme` |
| `scanner/ui.py` | Frameless `MainWindow`: collapsible Finviz sidebar, native Windows 11 caption buttons, live 8-currency FX Strength Meter strip, pre-market/USD iOS switches, responsive top/bottom chrome, `F11` fullscreen, `Ctrl+S` PNG export, `QSettings` persistence | `models`, `session`, `theme`, `workers`, `canvas`, `win_native`, `intl_stocks`, `volume_client` |

---

## Objective

A standalone pure-Python desktop market heatmap scanner styled after the official Finviz S&P 500 heatmap, powered by local Obscura (`--stealth`) reading live Socket.IO-updated Trading Economics overview pages across **8 asset classes**: `US Stocks`, `EU Stocks`, `Asia Stocks`, `Indexes`, `Cryptos`, `Bonds`, `Currencies`, and `Commodities`.

### Core Capabilities
- **6 CDP Live Asset Classes (Single Persistent Obscura Instance):** Keeps at most 6 overview tabs open inside one `obscura serve --stealth --quiet` process:
  - **US Stocks** (`/shares/treemap`), **Indexes** (`/stocks/treemap`), **Cryptos** (`/crypto/treemap`, excluding pegged stablecoins `USDT`/`USDC`)
  - **Bonds** (`/bonds`, 10Y sovereign yields by region)
  - **Currencies** (`/currencies`, all **28 G8 major forex pairs** — 7 live USD majors + 21 exact triangular USD cross-rates across all 5 timeframes)
  - **Commodities** (`/commodities`, **90 physical commodities** across `Energy & Fuels`, `Metals`, `Agricultural`, `Industrial`, and `Livestock`, excluding composite indexes and day-ahead electricity auctions)
- **EU & Asia Stocks (TE-first, bounded HTTP):** One HTTP read per country of Trading Economics' per-market shares treemaps (30 markets), grouped by country, under a hard 1.5s deadline with 16 bounded workers; Yahoo Finance covers only markets TE has no treemap for (South Korea), tagged with a `Y!` source badge.
- **Zero-Rate-Limit Live Refresh & Resilience:** Reads live DOM/D3 values on a fixed cadence (default `5s`, configurable in topbar or `--interval`), with polite `0.08s`-staggered concurrent tab opens (startup, renewals, and recycles alike), blue-green background tab renewal (`--refresh-minutes`), HTTP `403`/`429`/`503` detection with exponential backoff + jitter, ad/tracker URL blocking, and periodic browser recycling (`--recycle-hours`).
- **8-Currency G8 FX Strength Meter:** Derives live relative strength across all 8 G8 currencies (`EUR`, `GBP`, `AUD`, `NZD`, `USD`, `CAD`, `CHF`, `JPY`) directly from the live `Currencies` pairs in memory for the active timeframe. Displayed as a ranked horizontal strip (`FX · <TF>`) above the canvas; clicking any currency pill isolates strictly its 7 forex pairs (click again or `Esc` to clear).
- **Sizing, Color & Screening:**
  - **Size By:** `Market Cap`, `Equal`, or `Dollar Volume` (enriched via `yfinance` for Stocks/Cryptos; BIS-style liquidity weights for FX and market prominence weights for Commodities).
  - **Color By:** `Percent` (timeframe-aware Finviz red → neutral charcoal → green ramp with tighter sensitivity for Bonds & FX) or `Vs Sector` (relative percentage-point spread vs unfiltered sector average).
  - **Timeframes:** `1D`, `1W`, `1M`, `YTD`, `YoY` in a permanently pinned sidebar footer dropdown.
  - **Screening Tools:** `MAP FILTER` group toggles & per-category sector pinning, `Watchlist` (`Ctrl+click` to star, `Watchlist only` toggle), `Alerts` (`±1%` / `±2%` / `±3%` / `±5%` tile rings), `Top Movers` gainers/losers strip, and real-time search (`Ctrl+F`).
  - **US Equity Session Freezing:** Automatically freezes US Stock quotes at the last observed US regular session close while NYSE/Nasdaq are closed, leaving the other 7 asset classes live. A topbar iOS-style switch toggles between the frozen previous close and **live pre-market / after-hours quotes** (04:00–20:00 ET, via optional `yfinance`); a second switch converts **EU & Asia stock prices to USD** using live FX rates.
- **Zero Click Popups & Native Ergonomics:**
  - Left-clicking a tile never opens modals or popups (hover for instant rich tooltip with exact price/yield/rate/unit and multi-timeframe returns; double-click to open on Trading Economics; `Ctrl+click` to star).
  - Frameless Finviz graphite chrome with 8-edge resize, native Windows 11 `46×38px` caption buttons, native Windows 11 DWM rounded corners & drop shadow, collapsible hover-peek sidebar, Always-on-Top corner pin, smooth scroll-zoom/pan (`Ctrl+0` reset), `F11` map fullscreen, and `Ctrl+S` PNG screenshot export.

---

## Tech Stack

- **Language:** Python 3.14 (`PySide6` 6.12.0, `websockets` 16.0, optional `yfinance` 1.5.1)
- **Browser Engine:** Local `obscura.exe` (`v0.2.6`, `serve --stealth --quiet --ready-file`)
- **Testing:** `pytest` 9.1.1 (all async tests via plain `asyncio.run`)

---

## Commands

```powershell
# Run the desktop scanner
python market_scanner.py

# Run with custom poll interval (seconds) or verbose status logging
python market_scanner.py --interval 5 --verbose

# Install pinned dependencies
pip install -r requirements.txt

# Run automated unit & UI tests (headless offscreen)
$env:QT_QPA_PLATFORM="offscreen"; python -m pytest tests/ -v
```

---

## Project Structure

```text
├── SPEC.md                 → Living project specification
├── market_scanner.py       → CLI entry point launching QApplication + MainWindow
├── requirements.txt        → Pinned runtime & test dependencies
├── scanner/
│   ├── __init__.py
│   ├── assets/             → Multi-resolution app_icon.ico (16–256px) & app_icon.png taskbar logo
│   ├── models.py           → AssetItem, AssetCategory, FilterState, color ramp, FX strength & movers
│   ├── session.py          → US regular session clock, holiday calendar & close-state freezer
│   ├── te_client.py        → Obscura CDP multi-tab Trading Economics live extractor & parsers
│   ├── te_intl.py          → Per-market TE shares treemaps for EU & Asia (one request per country)
│   ├── intl_stocks.py      → Yahoo quotes for markets TE has no treemap for (South Korea), FX rates
│   ├── treemap.py          → Squarified treemap geometry & category/group/tile weights
│   ├── volume_client.py    → Optional background yfinance dollar-volume enrichment
│   ├── win_native.py       → Windows 11 DWM rounded corners, dark border & drop shadow (ctypes)
│   ├── theme.py            → Finviz graphite QSS, SVG icons, font caches & compact widgets
│   ├── workers.py          → ScannerWorker, VolumeWorker, ExtendedHoursWorker & IntlStocksWorker QThreads
│   ├── canvas.py           → QPainter TreemapCanvas with zoom/pan, caching & hover tooltips
│   └── ui.py               → MainWindow chrome, sidebar, FX Strength Meter & settings persistence
└── tests/
    ├── test_cli.py         → CLI entry point smoke test
    ├── test_models.py      → Color scaling, filtering, pins, top movers, G8 FX strength math
    ├── test_session.py     → US session clock, holidays, close freezing
    ├── test_te_client.py   → Concurrent tab open/extract, health/staleness, backoff
    ├── test_te_parser.py   → Treemap, Bonds, 28-pair Currencies & Commodities parsers
    ├── test_te_intl.py     → TE market fetch/parse, parallel fetch bounds & USD coverage
    ├── test_intl_stocks.py → Yahoo intl quotes, pence handling, FX & USD conversion
    ├── test_treemap.py     → Squarify geometry, aspect-ratio quality, category balance, weights
    ├── test_ui.py          → Offscreen GUI, pixel regressions, responsive chrome, FX meter
    ├── test_volume.py      → yfinance symbol mapping & Dollar Volume sizing
    ├── test_workers.py     → Worker-thread failure paths & mid-fetch interleave survival
    └── test_win_native.py  → Win32 COLORREF & DWM frame calls / fallback behavior
```

The tree is rooted at the project folder but deliberately does not name it, so
the folder can be renamed without the spec going stale.

---

## Boundaries

- **Always:** Guarantee `obscura` child process cleanup on window close / `Ctrl+C`; ignore unrelated third-party ad/CDN 403s; keep plain tile left-click free of popups or modal charts; verify UI tests under both headless offscreen and Windows system fonts.
- **Ask first:** Adding new external Python package dependencies or scraping non–Trading Economics sites.
- **Never:** Poll individual asset pages in loops; block the Qt UI thread on network/CDP I/O; leave orphaned `obscura.exe` processes behind.
