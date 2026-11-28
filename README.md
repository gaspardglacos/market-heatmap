# Market Heatmap

**A complete, ready-to-run market heatmap — not a bring-your-own-data framework.** All 8 asset classes stream live market data the moment you launch it: **no API key, no subscription, no account, no data to plug in** — the data pipeline is the product, built in and working. The only prerequisites are Python and the free, open-source Obscura browser engine. Clone, install, run — free forever.

A **Finviz-style live market heatmap for the Windows desktop** — a pure-Python PySide6 app that renders 8 asset classes as an interactive squarified treemap, updated every few seconds from live Trading Economics feeds read through [Obscura](https://github.com/h4ckf0r0day/obscura), a local headless-browser engine.

![Market Heatmap](screenshot.png)

- **US Stocks, EU Stocks, Asia Stocks, Indexes, Cryptos, Bonds, Currencies, Commodities** — one canvas, grouped by sector / region / country
- **Live 5-second refresh** without tripping rate limits: staggered tab opens, blue-green tab renewal, exponential backoff with jitter on `403`/`429`/`503`, periodic browser recycling
- **8-currency G8 FX Strength Meter** derived from live pairs (exact inverse-return math, all 28 G8 pairs including 21 triangular crosses)
- **US session awareness** — stock quotes freeze at the last regular close when NYSE/Nasdaq are closed; optional live pre-market / after-hours quotes and a native↔USD price switch for EU & Asia stocks
- **Screening** — real-time accent-insensitive search, sector pinning, watchlist, ±% alert rings, Top Movers strip, per-category freshness dots
- **Native Windows 11 chrome** — frameless DWM rounded corners, Snap/Aero-Snap, custom caption buttons; zero popups: hover for rich tooltips, double-click for the source page

## How it works

One persistent `obscura serve --stealth` process keeps at most six Trading Economics overview tabs open. A hand-rolled **Chrome DevTools Protocol client** (a single WebSocket, no Selenium/Playwright/Node) multiplexes calls by message id and polls each tab with a delta-extraction protocol: a tiny JS function is installed once per tab, then steady-state polls cost ~7 bytes and only changed tiles are patched — so a ~500-stock map refreshes on a fixed cadence with near-zero overhead. A shared disk cache serves ~7 MB of immutable CDN JavaScript to tabs 2..6 with zero repeat transfers, and ad/tracker URLs are blocked at the network layer.

EU & Asia stocks come from Trading Economics' per-market treemaps (one bounded, deadline-capped HTTP read per country, grouped by country); only markets TE doesn't publish (South Korea) fall back to Yahoo Finance, badged on the tile.

The layout engine is a **pure-Python squarified treemap** with balanced `sqrt(count)` category partitioning, three sizing modes (Market Cap / Equal / Dollar Volume), and an aspect-ratio property test that mutation-verified guarantees squarish tiles — a slice-and-dice mutant fails the suite. Core domain logic (`models`, `session`, `treemap`) is pure and dependency-free; all network, threads, and Qt live behind that boundary.

## Requirements

- **Windows 10/11** with Python **3.14** (`winget install Python.Python.3.14`)
- [Obscura](https://github.com/h4ckf0r0day/obscura) v0.2.6 — the single-binary Rust headless browser the scanner drives over CDP. The scanner launches it as `obscura serve --stealth`, so install a **stealth** build: on Windows, grab the `-stealth` archive from [Releases](https://github.com/h4ckf0r0day/obscura/releases), extract it, and put it on your PATH (scoop's default manifest ships the non-stealth variant). If it lives elsewhere, pass `--obscura-bin <path>`.
- [yfinance](https://pypi.org/project/yfinance/) (optional — powers Dollar Volume sizing, off-hours US quotes, and the Yahoo fallback for markets TE doesn't cover; everything else degrades gracefully without it)

> **Platform note:** this is a Windows desktop app. It has **not** been tested on Linux or macOS. The Win32 frame integration (DWM corners, Snap, caption buttons) degrades to a no-op off Windows, so it may *run* elsewhere with the offscreen/platform plugins — but treat non-Windows as unsupported.

## Quick start

**Step 1 — clone and install the Python dependencies:**

```powershell
git clone https://github.com/gaspardglacos/market-heatmap.git
cd market-heatmap
pip install -r requirements.txt
```

**Step 2 — install [Obscura](https://github.com/h4ckf0r0day/obscura) (required, one-time):** the scanner reads its live feeds through Obscura, a single-binary Rust headless browser, and it is **not** a pip package — the app cannot run without it. On Windows, download the **`-stealth`** archive from the [Releases page](https://github.com/h4ckf0r0day/obscura/releases) (the scanner needs the stealth build; scoop's default manifest is non-stealth), extract it, and put the folder on your PATH. Full instructions for all platforms are in the [Obscura repository](https://github.com/h4ckf0r0day/obscura). The app then launches and manages Obscura entirely in the background — you never run it by hand.

**Step 3 — run:**

```powershell
python main.py
```

> If Obscura is already installed somewhere unusual, point the scanner at it: `python main.py --obscura-bin C:/path/to/obscura.exe`. If it can't be found, the app exits immediately with a message telling you exactly this.

Useful flags: `--interval 10` (refresh cadence), `--verbose` (status stream), `--refresh-minutes`, `--recycle-hours`, `--market-open 09:30 --market-close 16:00`.

| Shortcut | Action |
|---|---|
| `Ctrl+F` | search · `Esc` clears |
| `Ctrl+click` | star to watchlist |
| double-click | open the asset's page |
| mouse wheel / drag | zoom / pan · `Ctrl+0` reset |
| `F11` | map fullscreen |
| `Ctrl+S` | export the map as PNG |

## Testing

```powershell
$env:QT_QPA_PLATFORM="offscreen"; python -m pytest tests/ -q
```

233 tests — parser and cross-rate math pinned to exact values, offscreen GUI and pixel-regression tests, worker-thread failure paths, mutation-verified property tests. The suite is hermetic: no browser, no network.

## Known limitations

- NYSE **half-day sessions** (1 p.m. early closes) are not modeled — those days show regular hours until 4 p.m.
- `websockets` is pinned at 16.0; the code paths used are stable across 16→17
- No historical replay / intraday scrollback — deliberately; the map stays live and popup-free

## License

[MIT](LICENSE) — data belongs to Trading Economics / Yahoo Finance; this tool is a personal viewer for their public pages, so respect their terms and rate limits.
