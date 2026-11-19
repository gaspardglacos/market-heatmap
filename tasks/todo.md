# Tasks: Obscura Market Heatmap Scanner

- [x] Task 1: Core models, Finviz color scale, formatters, and filtering (`scanner/models.py`, `tests/test_models.py`)
- [x] Task 2: Squarified treemap layout engine (`scanner/treemap.py`, `tests/test_treemap.py`)
- [x] Checkpoint 1: Foundation tests pass (`python -m pytest tests/test_models.py tests/test_treemap.py -v`)
- [x] Task 3: Trading Economics parsers & Obscura CDP multi-tab engine (`scanner/te_client.py`, `tests/test_te_parser.py`)
- [x] Checkpoint 2: Full unit + parser suite passes
- [x] Task 4: PySide6 Finviz-style desktop UI (`scanner/ui.py`, `market_scanner.py`)
- [x] Task 5: End-to-end verification & visual check

## Upgrade Plan (v2) — Five Quick Wins

Full detail: `tasks/upgrade-plan.md`

- [x] Task U1: Per-timeframe color scaling (`scanner/models.py`, `tests/test_models.py`)
- [x] Task U2: Dynamic legend labels (`scanner/ui.py`, `tests/test_ui.py`)
- [x] Checkpoint U-A: Full suite green; 1D colors byte-identical
- [x] Task U3: PollResult + concurrent tab extraction (`scanner/te_client.py`, `tests/test_te_client.py`)
- [x] Task U4: Fixed-cadence scheduling + category health signal (`scanner/ui.py`, `tests/test_ui.py`)
- [x] Checkpoint U-B: Full suite green; live run confirmed true 5s cycles (1.24s poll waited exactly 3.76s)
- [x] Task U5: QSettings persistence roundtrip (`scanner/ui.py`, `tests/test_ui.py`)
- [x] Checkpoint U-C: Full suite green; offscreen roundtrip test restores all state
- [x] Task U6: `compute_top_movers` pure function (`scanner/models.py`, `tests/test_models.py`)
- [x] Task U7: Sidebar movers strip with click-to-filter (`scanner/ui.py`, `tests/test_ui.py`)
- [x] Task U8: Per-category freshness dots (`scanner/ui.py`, `tests/test_ui.py`)
- [x] Checkpoint U-D: Full suite green; movers + dots verified by GUI smoke tests on fixture snapshots (visual pass with live data left for the user — run `python market_scanner.py`)
- [x] Task U9: `requirements.txt` pinned (`requirements.txt`)
- [x] Task U10: `--verbose` flag + SPEC.md command fixes (`market_scanner.py`, `SPEC.md`)
- [x] Checkpoint U-E: Full suite green (33 tests); `--help` matches SPEC.md
