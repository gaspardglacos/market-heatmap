"""Worker-thread failure-path tests.

The audit found that IntlStocksWorker's error handlers referenced an
undefined `log`, so the first fetch failure killed the thread via
NameError instead of entering backoff (audit B1). These tests drive the
real worker with injected failing fetchers and assert it SURVIVES the
failure and keeps its bookkeeping intact.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time

from PySide6.QtWidgets import QApplication

from scanner.models import AssetCategory, AssetItem
from scanner import workers as workers_mod
from scanner.workers import IntlStocksWorker


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_intl_worker_survives_a_te_fetch_failure(monkeypatch):
    """A raising TE fetch must not kill the worker thread (B1 regression).

    Before the fix, the `except Exception:` handler called log.exception
    with `log` undefined in workers.py, so the handler itself raised
    NameError and IntlStocksWorker.run() died silently.
    """
    _app()

    def boom(*args, **kwargs):
        raise RuntimeError("simulated TE outage")

    monkeypatch.setattr(workers_mod, "fetch_te_markets", boom)
    # Intl path also asks Yahoo for the uncovered group + FX; make any of
    # the other calls fail too so both handlers get exercised.
    monkeypatch.setattr(workers_mod, "fetch_intl_stocks_quotes", boom)
    monkeypatch.setattr(workers_mod, "fetch_fx_rates_usd", boom)
    # The anchors refresh must not touch the network either.
    monkeypatch.setattr(workers_mod, "fetch_intl_history_anchors", lambda specs: {})

    w = IntlStocksWorker(poll_interval=10.0)
    w.set_enabled_categories({AssetCategory.EU_STOCKS, AssetCategory.ASIA_STOCKS})
    w.start()
    try:
        # The worker must still be alive well after a failure cycle would
        # have run; a dead thread reports isRunning() == False.
        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline:
            if w._fail_streak >= 1:
                break
            assert w.isRunning(), "IntlStocksWorker thread died on a fetch failure"
            time.sleep(0.02)
        assert w.isRunning(), "IntlStocksWorker thread died on a fetch failure"
        assert w._fail_streak >= 1, "worker never observed the failure"
        assert w._next_fetch_at > 0.0, "worker never entered backoff"
    finally:
        w.stop()
        w.wait(2000)
    assert not w.isRunning()


def test_volume_worker_fetches_a_category_arriving_mid_fetch(monkeypatch):
    """N1 regression: a snapshot arriving during an in-flight fetch must not
    have its fetch-now signal clobbered by the post-fetch bookkeeping.

    Before the fix, submit_items set _next_fetch_at = 0.0 for the new
    category, but the finishing iteration stamped _next_fetch_at =
    now + refresh unconditionally - so Cryptos arriving mid-Stocks-fetch
    waited a full 300s cycle for its Dollar Volume batch.
    """
    _app()
    import threading

    from scanner.workers import VolumeWorker

    stock = AssetItem("Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Tech")
    crypto = AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos")

    fetch_started = threading.Event()
    release_fetch = threading.Event()
    fetched_batches: list[set[AssetCategory]] = []

    def fake_fetch(items):
        fetched_batches.append({it.category for it in items})
        fetch_started.set()
        release_fetch.wait(5)
        return {it.id: 1e9 for it in items}

    monkeypatch.setattr(workers_mod, "fetch_dollar_volumes", fake_fetch)

    w = VolumeWorker(refresh_seconds=300.0)
    w.set_active(True)
    w.submit_items([stock])
    w.start()
    try:
        assert fetch_started.wait(2), "first fetch never started"

        # Cryptos arrive mid-Stocks-fetch (staggered startup does exactly
        # this ~0.1s apart) and must be fetched immediately after.
        w.submit_items([stock, crypto])
        release_fetch.set()

        deadline = time.perf_counter() + 3.0
        while time.perf_counter() < deadline:
            if len(fetched_batches) >= 2:
                break
            assert w.isRunning()
            time.sleep(0.02)
        assert len(fetched_batches) >= 2, (
            f"new category waited for the full refresh cycle; batches={fetched_batches}"
        )
        assert AssetCategory.CRYPTOS in fetched_batches[1]
    finally:
        w.stop()
        w.wait(2000)
    assert not w.isRunning()
