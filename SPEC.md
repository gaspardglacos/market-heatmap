# Spec: Obscura Market Heatmap Scanner

## Capability Map

| Module id | Responsibility | Depends on |
|---|---|---|
| `te-data-engine` | Persistent Obscura (`--stealth`) CDP tab pool scraping `/shares/treemap`, `/stocks/treemap`, `/crypto/treemap`, and `/bonds` every 5–10s with blue-green renewal & rate-limit backoff | — |
| `treemap-layout` | Pure-Python squarified treemap geometry engine with balanced per-category partitioning, Sector/Industry hierarchy, and Market Cap / Equal sizing | — |
| `desktop-ui` | PySide6 dark Finviz-style window: collapsible filter sidebar, top search/filter bar, Always-on-Top pin, QPainter treemap canvas, instant hover tooltip, color scale legend | `te-data-engine`, `treemap-layout` |

Build order: `te-data-engine` + `treemap-layout` (parallel) → `desktop-ui`

---

## Objective

Build a pure-Python desktop heatmap scanner styled after the Finviz S&P 500 map, powered by Obscura (`--stealth`) reading live market data from Trading Economics (`Stocks`, `Indexes`, `Cryptos`, `Bonds`).

### Core User Requirements
- **Standalone Python Desktop Window:** Launch a single script (`python market_scanner.py`) that opens a dark desktop window designed to sit cleanly in a corner of the screen or expand full-width.
- **Zero-Rate-Limit Live Refresh (5–10s):** Keep only the 4 Trading Economics overview/treemap tabs open inside a single `obscura serve --stealth --quiet` instance (`/shares/treemap`, `/stocks/treemap`, `/crypto/treemap`, `/bonds`), reading live Socket.IO-updated DOM/D3 values every 5–10s (configurable `5s` / `10s` / `30s`) rather than hammering hundreds of individual ticker URLs.
- **Polite Resilience:** Reuse the blue-green background tab renewal (`--refresh-minutes`), HTTP `403`/`429`/`503` detection with exponential backoff + jitter, and periodic browser process recycling (`--recycle-hours`).
- **Category & Sector Filtering:** Show/hide asset classes (`Stocks`, `Indexes`, `Cryptos`, `Bonds`), filter by sector/region/sub-group, and filter in real time via a top ticker/name search bar.
- **Balanced Box Sizing:** Partition the treemap across enabled asset classes proportionally so `$65T` Indexes do not crush `$5T` Stocks, `$1.4T` Cryptos, or `Bonds`; size boxes inside each group by Market Cap (`value`) or Equal size (`Size By: Market Cap | Equal` toggle), with Bonds sized equally within the Bonds group.
- **Finviz Color Nuances & Timeframes:** Dark-neutral (`0%`) scaling smoothly to bright green (`+3%`) and bright red (`-3%`) for Stocks/Indexes/Cryptos, plus tighter basis-point/percentage scaling (`±0.5%` / yield change) for Bonds so bond moves remain visually distinct. Includes timeframe selector (`1D`, `1W`, `1M`, `YTD`, `YoY`).
- **No Click Popups / Zero Animations:** Clicking a box does **not** open modals, charts, or animations; hovering displays an instant static tooltip (Ticker, Name, Sector/Class, Price/Yield, Change, % Change, Market Cap).
- **Corner Ergonomics:** Collapsible left sidebar (toggle button so the map fills a small corner window cleanly) + `Pin On Top` (Always-on-Top) toggle in the top bar.

---

## Tech Stack

- **Language:** Python 3.14 (`PySide6` 6.12.0, `websockets` 16.0 — both already installed)
- **Browser Engine:** Local `obscura.exe` (`v0.2.6`, `serve --stealth --quiet --ready-file`)
- **Testing:** `pytest` 9.1.1 + `pytest-asyncio` 1.4.0

---

## Commands

```powershell
# Run the desktop scanner
python market_scanner.py

# Run with custom poll interval (seconds) or verbose status logging
python market_scanner.py --interval 5 --verbose

# Install pinned dependencies
pip install -r requirements.txt

# Run automated unit & integration tests
python -m pytest tests/ -v
```

---

## Project Structure

```text
C:\Users\gaspa\Desktop\obscura_test\
├── SPEC.md                 → Approved specification
├── crypto_stream.py        → Existing standalone CLI crypto ticker streamer
├── market_scanner.py       → Entry point launching QApplication + main window
├── scanner/
│   ├── __init__.py
│   ├── models.py           → AssetItem dataclass, AssetCategory enum, FilterState, ColorScale
│   ├── te_client.py        → ObscuraInstance + multi-tab Trading Economics live DOM/D3 extractor
│   ├── treemap.py          → Squarified treemap layout algorithm + hierarchical group packer
│   └── ui.py               → PySide6 Finviz-style dark UI, collapsible sidebar, QPainter canvas
└── tests/
    ├── test_treemap.py     → Unit tests for squarify geometry, Market Cap vs Equal, empty/tiny rects
    ├── test_models.py      → Unit tests for color gradient mapping, Bond scaling, filtering
    └── test_te_parser.py   → Live/fixture tests for Trading Economics data parsing
```

---

## Code Style

- Typed Python (`from __future__ import annotations`, `@dataclass`, `Enum`), small pure functions for geometry/color/filtering separated cleanly from Qt widgets and CDP async I/O.
- Background Obscura polling runs in a dedicated `QThread` running an `asyncio` event loop; thread-safe Qt signals (`snapshot_ready`, `status_changed`) push immutable lists of `AssetItem` to the UI thread with zero blocking on paint.

```python
@dataclass(frozen=True)
class AssetItem:
    id: str
    ticker: str
    name: str
    category: AssetCategory  # STOCKS | INDEXES | CRYPTOS | BONDS
    group: str               # Sector / Region / "Sovereign Bonds"
    subgroup: str            # Industry / Country / ""
    price: float | None
    change: float | None
    pct_1d: float | None
    pct_1w: float | None
    pct_1m: float | None
    pct_ytd: float | None
    pct_yoy: float | None
    market_cap: float | None
```

---

## Testing Strategy

1. **Unit tests (`tests/test_treemap.py`, `tests/test_models.py`):**
   - Squarified treemap fills 100% of bounding box with non-overlapping positive rects and handles zero/missing market caps gracefully.
   - Balanced category partitioning prevents `$65T` Indexes from starving `$1T` Cryptos or `Bonds`.
   - Color interpolation produces dark neutral at `0%`, saturated bright green at `>= +3%`, saturated bright red at `<= -3%`, and tighter Bond scaling.
   - Filtering by category, sector, and ticker/name substring works deterministically.
2. **Parser & Obscura integration test (`tests/test_te_parser.py`):**
   - Verifies live extraction from all 4 Trading Economics pages via Obscura CDP returns valid `AssetItem` records across Stocks, Indexes, Cryptos, and Bonds.
3. **GUI smoke test:**
   - Instantiates `MainWindow` offscreen/visible in PySide6, feeds snapshot data, verifies paint, filter toggles, sidebar collapse, resize, and clean shutdown with zero leftover `obscura` processes.

---

## Boundaries

- **Always:** Keep `obscura` process cleanup guaranteed on window close / `Ctrl+C`; ignore unrelated third-party ad/CDN 403s; render without animations or modal popups on box click.
- **Ask first:** Adding new external Python package dependencies or scraping non–Trading Economics sites.
- **Never:** Poll individual ticker pages in loops; block the Qt UI thread on network/CDP I/O; leave orphaned `obscura.exe` worker processes behind.

---

## Success Criteria

1. Running `python market_scanner.py` opens a dark Finviz-style treemap window showing live Stocks, Indexes, Cryptos, and Bonds from Trading Economics.
2. Boxes update smoothly every 5–10s via persistent Obscura `--stealth` tabs without triggering rate limits (`403`/`429`).
3. Users can toggle Stocks / Bonds / Cryptos / Indexes (and specific sectors), search by ticker/name, switch `Market Cap` vs `Equal` box sizing, switch timeframe (`1D`/`1W`/`1M`/`YTD`/`YoY`), collapse the sidebar, and pin Always-on-Top for corner-of-screen use.
4. Clicking a box triggers no popup or animation; hovering shows an instant static tooltip with exact metrics; colors scale smoothly from bright red through neutral dark to bright green.
5. All unit tests (`pytest tests/`) pass and window close terminates all child `obscura` processes cleanly.

---

## Open Questions

None remaining — ready for user approval to begin planning and implementation.
