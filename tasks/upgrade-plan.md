# Implementation Plan: Scanner Upgrades — Five Quick Wins

> Companion checklist: `tasks/todo.md` → section "Upgrade Plan (v2)" (tasks U1–U10, checkpoints U-A…U-E).
> The original v1 build plan (`tasks/plan.md`) is delivered — every module exists and the full suite (16 tests) passes — and is intentionally left untouched, unticked boxes included.

## Overview

Five upgrades selected from the 2026-11-18 brainstorm, each an independent vertical slice: (1) auto-scaling heatmap color ranges per timeframe, (2) concurrent CDP tab extraction with fixed-cadence polling, (3) settings persistence, (4) a top-movers strip plus per-category freshness indicators, (5) project hygiene (`requirements.txt`, a real `--verbose`, SPEC fixes). No new third-party dependencies.

## Architecture Decisions

- **Color scaling stays pure and 1D-identical.** Add `TIMEFRAME_COLOR_SCALE: dict[Timeframe, float]` in `scanner/models.py` (D1 3.0, W1 8.0, M1 15.0, YTD 25.0, YOY 35.0). `change_to_rgb` normalizes with `norm = pct × (3.0 / scale)` before hitting the existing ±3 stops ([models.py:99](../scanner/models.py#L99)). For 1D non-bonds the factor is exactly 1.0, so today's rendering — and today's tests — are unchanged. Bond sensitivity (×2.5 on 1D, ×1.5 otherwise, [models.py:92-97](../scanner/models.py#L92-L97)) is applied before normalization.
- **Extraction becomes concurrent; politeness is not traded away.** Tab opens, renewals, and recycle stay sequential and staggered in `poll_categories` ([te_client.py:679](../scanner/te_client.py#L679)). Only the local `Runtime.evaluate` extractions fan out via `asyncio.gather(..., return_exceptions=True)` over already-open tabs. The single CDP websocket already multiplexes by message id in `_reader_loop`, so parallel calls are safe without protocol changes.
- **A richer poll contract.** `poll_categories` returns `PollResult(items, status, health: dict[AssetCategory, CategoryHealth])` — per-category ok flag, item count, heartbeat age, rate-limit status, and an error note. The worker emits a new `category_health_ready(dict)` signal. One tab failing no longer zeroes the whole snapshot.
- **Fixed cadence, not sleep-after-work.** The worker records `cycle_start`, polls, then waits `max(0, cycle_start + interval − now)` via a pure helper `_remaining_wait(cycle_start, interval, now)` (unit-testable without clocks). A 2s poll on a 5s interval waits 3s — the effective cycle is the interval the user set ([ui.py:483-488](../scanner/ui.py#L483-L488) today sleeps the full interval after every poll).
- **Persistence via QSettings (INI), versioned.** Organization `obscura-market-scanner`, INI format, all keys under a `v1/` prefix so future schema changes can migrate. Restore validates: poll interval clamped ≥ 5.0, unknown enum values → defaults. Saved on close: window geometry, sidebar pinned, enabled categories, excluded groups, timeframe, size mode, poll interval, always-on-top. Search query stays transient by design.
- **Movers as a pure function.** `compute_top_movers(items, timeframe, n=5)` in `models.py` (None pcts excluded, deterministic ticker tie-break), rendered as a compact sidebar strip; clicking a mover sets the search filter — no popups, no animations, per spec boundaries.

## Task List

### Phase 1 — Auto-scaled colors per timeframe

- [x] **Task U1: `TIMEFRAME_COLOR_SCALE` + normalization in `change_to_rgb`**
  - **Description:** Add the scale table and normalize pct before the existing stop interpolation, keeping D1 non-bond output byte-identical. Bond multipliers apply before normalization.
  - **Acceptance criteria:**
    - Regression guard: `change_to_rgb(1.0, STOCKS, D1) == (53, 118, 78)` and clamping at ±3 on D1 behaves exactly as before (existing tests `test_color_gradient_stops_and_clamping` and `test_bond_color_scaling_is_more_sensitive_on_1d` pass unchanged).
    - `change_to_rgb(25.0, STOCKS, YTD)` equals the saturated bright green; `change_to_rgb(10.0, STOCKS, YTD)` is greener than `change_to_rgb(1.0, STOCKS, YTD)` but not saturated.
    - New tests cover W1/M1/YOY scaling and bond behavior at non-1D scales.
  - **Verification:** `python -m pytest tests/test_models.py -q`
  - **Dependencies:** None
  - **Files likely touched:** `scanner/models.py`, `tests/test_models.py`
  - **Estimated scope:** S

- [x] **Task U2: dynamic legend labels**
  - **Description:** The bottom legend bar ([ui.py:1398](../scanner/ui.py#L1398)) shows fixed ±3% labels; recompute label text from `TIMEFRAME_COLOR_SCALE[active timeframe]` on every timeframe change.
  - **Acceptance criteria:** switching to YTD shows ±25% labels; 1D still shows ±3%; no legend change when categories/filters change.
  - **Verification:** manual visual check + GUI smoke assertion on legend text after a timeframe switch
  - **Dependencies:** U1 (uses the scale table)
  - **Files likely touched:** `scanner/ui.py`, `tests/test_ui.py`
  - **Estimated scope:** S

### Checkpoint U-A
- [x] Full suite green (`python -m pytest tests/ -q`); 1D rendering byte-identical (regression assertions pass)

### Phase 2 — Concurrent extraction & true 5s cadence

- [x] **Task U3: `PollResult` + concurrent tab extraction**
  - **Description:** Introduce `CategoryHealth` and `PollResult` dataclasses in `te_client.py`. Rework `poll_categories`: opens/renewals/recycle unchanged (sequential, staggered); extraction of ready tabs fans out via `asyncio.gather(..., return_exceptions=True)`; per-tab outcome lands in `health`. Update worker unpacking and any call sites.
  - **Acceptance criteria:**
    - Returns `PollResult`; a failing tab yields `ok=False` + note while other categories still contribute items (fake-client test).
    - 403/429/503 still triggers the global exponential backoff exactly as before (fake-client test).
    - No change to tab-open staggering or blue-green renewal timing.
  - **Verification:** new `tests/test_te_client.py` with stubbed `_extract_tab`/`_open_category_tab`; then full suite
  - **Dependencies:** None (must land together with U4 — one vertical slice)
  - **Files likely touched:** `scanner/te_client.py`, `scanner/ui.py` (worker unpack), `tests/test_te_client.py` (new), `tests/test_te_parser.py` (call sites)
  - **Estimated scope:** M

- [x] **Task U4: fixed-cadence scheduling + health signal**
  - **Description:** Worker loop records `cycle_start`, polls, waits `max(0, cycle_start + interval − now)` via pure helper `_remaining_wait`; emits `category_health_ready(dict)` alongside `snapshot_ready`.
  - **Acceptance criteria:**
    - `_remaining_wait` unit tests: a 2s poll on a 5s interval waits 3s; an overrunning poll (longer than interval) waits 0; manual-poll `wake()` still interrupts immediately.
    - Signal carries one health entry per enabled category.
  - **Verification:** `python -m pytest tests/test_ui.py -q` + manual run showing ~5.0s status cycles (was interval + poll duration)
  - **Dependencies:** U3 (`PollResult`)
  - **Files likely touched:** `scanner/ui.py`, `tests/test_ui.py`
  - **Estimated scope:** S

### Checkpoint U-B
- [x] Full suite green; live headless run with all 4 categories confirmed true 5s cycles (1.24s poll waited 3.76s)

### Phase 3 — Settings persistence

- [x] **Task U5: QSettings save/restore**
  - **Description:** Save on `closeEvent`; restore (validated) in `MainWindow.__init__`. Keys under `v1/` prefix, INI format. First launch with no stored settings behaves exactly as today.
  - **Acceptance criteria:**
    - Offscreen roundtrip test: mutate geometry, sidebar pinned, categories, excluded groups, timeframe, size mode, poll interval, pin-on-top → close → reopen → all restored.
    - Corrupt/invalid stored values (unknown enum, interval 1.0) fall back to defaults / clamp to 5.0.
  - **Verification:** `python -m pytest tests/test_ui.py -q` (new offscreen roundtrip test)
  - **Dependencies:** None
  - **Files likely touched:** `scanner/ui.py`, `tests/test_ui.py`
  - **Estimated scope:** M

### Checkpoint U-C
- [x] Full suite green; offscreen save/restore roundtrip test restores all state

### Phase 4 — Movers strip & freshness dots

- [x] **Task U6: `compute_top_movers` pure function**
  - **Description:** Top-N gainers/losers by `pct_for(timeframe)`; `None` pcts excluded; deterministic tie-break by ticker.
  - **Acceptance criteria:** unit tests cover ordering, ties, None handling, n larger than input.
  - **Verification:** `python -m pytest tests/test_models.py -q`
  - **Dependencies:** None
  - **Files likely touched:** `scanner/models.py`, `tests/test_models.py`
  - **Estimated scope:** XS

- [x] **Task U7: sidebar movers strip with click-to-filter**
  - **Description:** Two compact lists (gainers/losers: ticker + pct) in the sidebar, recomputed per snapshot for the active timeframe; click sets the search query to that ticker. No popups, no animations.
  - **Acceptance criteria:** GUI smoke test feeds a fixture snapshot and asserts row contents; clicking a row sets the search filter and the treemap narrows.
  - **Verification:** `python -m pytest tests/test_ui.py -q`
  - **Dependencies:** U6
  - **Files likely touched:** `scanner/ui.py`, `tests/test_ui.py`
  - **Estimated scope:** S

- [x] **Task U8: per-category freshness dots**
  - **Description:** A status dot next to each category toggle, driven by `category_health_ready`: green = heartbeat fresh; amber = stale beyond `stale_seconds`; red = rate-limited/backoff; gray = category disabled. Dots only update on state change (no per-frame churn).
  - **Acceptance criteria:** GUI smoke feeds health dicts and asserts dot state mapping for all four states.
  - **Verification:** `python -m pytest tests/test_ui.py -q`
  - **Dependencies:** U3/U4 (health signal)
  - **Files likely touched:** `scanner/ui.py`, `tests/test_ui.py`
  - **Estimated scope:** S

### Checkpoint U-D
- [x] Full suite green; movers + dots verified by GUI smoke tests (visual pass with live data left for the user)

### Phase 5 — Hygiene

- [x] **Task U9: `requirements.txt` pinned to installed versions**
  - **Description:** Pin the runtime + test dependencies actually in use (PySide6, websockets, yfinance, pytest, pytest-asyncio — confirm exact versions via `pip` at implementation time), with a comment noting Python 3.14.
  - **Acceptance criteria:** `pip install --dry-run -r requirements.txt` resolves cleanly.
  - **Verification:** dry-run install
  - **Dependencies:** None
  - **Files likely touched:** `requirements.txt` (new)
  - **Estimated scope:** XS

- [x] **Task U10: implement `--verbose` + fix SPEC drift**
  - **Description:** [SPEC.md:46](../SPEC.md#L46) documents `--interval 8 --verbose` but the flag does not exist. Implement `--verbose` in `market_scanner.py` (print worker status changes and per-poll durations to stdout); update SPEC command examples to the 5s default and real flag.
  - **Acceptance criteria:** `python market_scanner.py --help` matches SPEC.md's Commands section; a verbose run prints status lines without changing default behavior.
  - **Verification:** `--help` output diffed against SPEC; short verbose run
  - **Dependencies:** None
  - **Files likely touched:** `market_scanner.py`, `SPEC.md`
  - **Estimated scope:** XS

### Checkpoint U-E
- [x] Full suite green; `--help` ↔ SPEC.md consistent (no stray processes; repo has no git history)

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| 1D color rendering regresses | High | Normalization factor is exactly 1.0 on D1; add regression test with literal RGB tuples before touching code |
| Concurrent CDP calls interleave badly on one websocket | Medium | `_reader_loop` already routes by message id into per-call futures; fake-client tests exercise error isolation before live use |
| One slow tab delays the gather | Medium | `Runtime.evaluate` has an 8s timeout (`_extract_tab`); gather completes when all futures settle — bounded by that timeout |
| QSettings schema drift across versions | Low | `v1/` key prefix + validated restore with defaults fallback |
| Movers recompute cost on the UI thread | Low | O(n log n) sort over ~600 items per snapshot only (not per paint) |
| Fixed cadence fires while a poll overruns | Low | `_remaining_wait` clamps at 0; no polling overlap (still strictly sequential polls) |

## Out of Scope (deferred, from the same brainstorm)

- `orjson` for faster CDP message parsing (new dependency)
- SQLite snapshot recorder / intraday replay / own 1W–YoY recomputation
- Threshold alerts, watchlist & portfolio overlays
- Additional asset classes (commodities, currencies, ETFs) and non-TE fallback sources
- `crypto_stream.py` consolidation or retirement

## Open Questions

- Are the scale values (±8 / ±15 / ±25 / ±35) right? Tunable in one line after a visual check with live data.
- Should the search query persist across restarts? Plan says no (transient); trivially flippable in U5.
- Movers click behavior is "set search filter" — alternative was highlight-only. Plan commits to filtering.
