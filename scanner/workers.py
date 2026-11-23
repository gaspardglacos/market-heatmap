"""Background QThread workers for live Trading Economics CDP polling and dollar-volume refresh."""

from __future__ import annotations

import asyncio
import threading
import time

from PySide6.QtCore import QThread, Signal

from scanner.models import AssetCategory, AssetItem
from scanner.te_client import TradingEconomicsClient
from scanner.volume_client import (
    fetch_dollar_volumes,
    fetch_stock_session_quotes,
    te_to_yf_symbol,
)


class VolumeWorker(QThread):
    """On-demand background worker refreshing dollar volume via yfinance.

    Stays idle (zero network requests / zero bytes) unless activated by Dollar
    Volume sizing mode, handles progressive partial-startup snapshots cleanly
    (never penalizing non-yfinance categories or starving late-arriving Cryptos),
    and uses exponential backoff on real errors so offline runs never spin.
    """

    volumes_ready = Signal(dict)

    def __init__(self, refresh_seconds: float = 300.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._refresh_seconds = max(60.0, refresh_seconds)
        self._items: list[AssetItem] = []
        self._stop = False
        self._active = False
        self._wake = threading.Event()
        self._has_initial = False
        self._fetched_cats: set[AssetCategory] = set()
        self._next_fetch_at = 0.0
        self._fail_streak = 0

    def set_active(self, active: bool) -> None:
        with self._lock:
            was_active = self._active
            self._active = active
            has_eligible = any(te_to_yf_symbol(it) is not None for it in self._items)
            should_wake = (
                active
                and not was_active
                and has_eligible
                and time.perf_counter() >= self._next_fetch_at
            )
        if should_wake:
            self._wake.set()

    def submit_items(self, items: list[AssetItem]) -> None:
        eligible_cats = {
            it.category for it in items if te_to_yf_symbol(it) is not None
        }
        with self._lock:
            self._items = list(items)
            if not eligible_cats:
                return
            has_new_cat = not eligible_cats.issubset(self._fetched_cats)
            if has_new_cat and self._fail_streak == 0:
                self._next_fetch_at = 0.0
            should_wake = (
                self._active
                and (not self._has_initial or has_new_cat)
                and time.perf_counter() >= self._next_fetch_at
            )
        if should_wake:
            self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
        self._wake.set()

    def run(self) -> None:
        while True:
            with self._lock:
                if self._stop:
                    return
                active = self._active
                wait_s = (
                    max(0.0, self._next_fetch_at - time.perf_counter())
                    if active and self._next_fetch_at > 0.0
                    else self._refresh_seconds
                )
            self._wake.wait(timeout=wait_s if active else 3600.0)
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                if not self._active or time.perf_counter() < self._next_fetch_at:
                    continue
                items = list(self._items)
                fetched_cats = set(self._fetched_cats)
                has_initial = self._has_initial
            eligible = [it for it in items if te_to_yf_symbol(it) is not None]
            if not eligible:
                continue
            # If progressive startup just added a new eligible category (e.g. Cryptos
            # after Stocks), fetch only the newly arrived category immediately.
            missing_cats = {it.category for it in eligible} - fetched_cats
            batch = (
                [it for it in eligible if it.category in missing_cats]
                if (has_initial and missing_cats)
                else eligible
            )
            vols: dict[str, float] = {}
            try:
                vols = fetch_dollar_volumes(batch)
            except Exception:
                vols = {}
            now = time.perf_counter()
            if vols:
                with self._lock:
                    self._has_initial = True
                    self._fetched_cats.update(it.category for it in batch)
                    self._fail_streak = 0
                    self._next_fetch_at = now + self._refresh_seconds
                self.volumes_ready.emit(vols)
            else:
                with self._lock:
                    self._fail_streak += 1
                    backoff = min(900.0, 120.0 * (2 ** (self._fail_streak - 1)))
                    self._next_fetch_at = now + backoff


class ExtendedHoursWorker(QThread):
    """Off-hours US stock quote worker powering the Pre-market / Prev-close toggle.

    - Completely idle during US regular trading hours (``active=False``).
    - Outside regular hours with ``live_poll=False`` (Frozen previous close):
      fetches one ~500ms batch so all ~494 stocks have verified regular-close
      prices & cached pre/post quotes ready for an instant toggle, then sleeps.
    - Outside regular hours with ``live_poll=True`` (Live pre-market / after-hours):
      wakes immediately and refreshes all ~494 stocks on ``refresh_seconds`` cadence.
    """

    quotes_ready = Signal(dict)

    def __init__(self, refresh_seconds: float = 15.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._refresh_seconds = max(10.0, float(refresh_seconds))
        self._stocks: list[AssetItem] = []
        self._stock_count = 0
        self._stop = False
        self._active = False
        self._live_poll = False
        self._has_fetched = False
        self._next_fetch_at = 0.0
        self._fail_streak = 0
        self._wake = threading.Event()

    def set_mode(self, *, active: bool, live_poll: bool) -> None:
        with self._lock:
            was_active = self._active
            was_live = self._live_poll
            self._active = active
            self._live_poll = live_poll and active
            if not active:
                # Entering regular market hours: next off-hours session must re-fetch fresh close
                self._has_fetched = False
                self._fail_streak = 0
                self._next_fetch_at = 0.0
                return
            turning_live = self._live_poll and not was_live
            need_initial = active and (not was_active or not self._has_fetched)
            if turning_live:
                self._next_fetch_at = 0.0
            should_wake = bool(self._stocks) and (
                turning_live or (need_initial and time.perf_counter() >= self._next_fetch_at)
            )
        if should_wake:
            self._wake.set()

    def submit_items(self, items: list[AssetItem]) -> None:
        stocks = [it for it in items if it.category is AssetCategory.STOCKS]
        if not stocks:
            return
        with self._lock:
            grew = len(stocks) > self._stock_count
            self._stocks = stocks
            self._stock_count = len(stocks)
            if grew and self._fail_streak == 0:
                self._next_fetch_at = 0.0
            should_wake = (
                self._active
                and (not self._has_fetched or grew)
                and time.perf_counter() >= self._next_fetch_at
            )
        if should_wake:
            self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
        self._wake.set()

    def run(self) -> None:
        yf_data = None
        while True:
            with self._lock:
                if self._stop:
                    return
                active = self._active
                live_poll = self._live_poll
                has_fetched = self._has_fetched
                has_stocks = bool(self._stocks)
                now = time.perf_counter()
                if not active or not has_stocks:
                    wait_s = 3600.0
                elif not has_fetched or live_poll:
                    wait_s = max(0.0, self._next_fetch_at - now)
                else:
                    wait_s = 3600.0
            if wait_s > 0.0:
                self._wake.wait(timeout=wait_s)
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                if not self._active or not self._stocks:
                    continue
                if self._has_fetched and not self._live_poll:
                    continue
                if time.perf_counter() < self._next_fetch_at:
                    continue
                stocks = list(self._stocks)

            quotes: dict = {}
            try:
                if yf_data is None:
                    import yfinance as yf  # type: ignore[import-untyped]

                    yf_data = yf.data.YfData()
                quotes = fetch_stock_session_quotes(stocks, yf_data=yf_data)
            except Exception:
                quotes = {}
                yf_data = None

            now = time.perf_counter()
            if quotes:
                with self._lock:
                    self._has_fetched = True
                    self._fail_streak = 0
                    self._next_fetch_at = now + self._refresh_seconds
                self.quotes_ready.emit(quotes)
            else:
                yf_data = None
                with self._lock:
                    self._fail_streak += 1
                    backoff = min(300.0, 20.0 * (2 ** (self._fail_streak - 1)))
                    self._next_fetch_at = now + backoff


def _remaining_wait(cycle_start: float, interval: float, now: float) -> float:
    """Seconds until the next fixed-cadence tick (0 when the cycle overran)."""
    return max(0.0, cycle_start + interval - now)


class ScannerWorker(QThread):
    snapshot_ready = Signal(list, str)
    heartbeat_ready = Signal(str)
    status_changed = Signal(str)
    category_health_ready = Signal(dict)
    startup_progress = Signal(int, int)

    def __init__(
        self,
        obscura_bin: str = "obscura",
        poll_interval: float = 5.0,
        refresh_minutes: float = 45.0,
        recycle_hours: float = 6.0,
    ) -> None:
        super().__init__()
        self.obscura_bin = obscura_bin
        self._lock = threading.Lock()
        self._poll_interval = max(5.0, poll_interval)
        self._enabled_categories: set[AssetCategory] = set(AssetCategory)
        self._stop_requested = False
        self._wake_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client = TradingEconomicsClient(
            obscura_bin=obscura_bin,
            refresh_minutes=refresh_minutes,
            recycle_hours=recycle_hours,
        )

    def set_enabled_categories(self, categories: set[AssetCategory]) -> None:
        with self._lock:
            self._enabled_categories = set(categories)
        self.wake()

    def set_poll_interval(self, seconds: float) -> None:
        with self._lock:
            self._poll_interval = max(5.0, seconds)
        self.wake()

    def wake(self) -> None:
        if self._loop is not None and self._wake_event is not None:
            try:
                self._loop.call_soon_threadsafe(self._wake_event.set)
            except RuntimeError:
                pass

    def _emit_startup_progress(self, opened: int, total: int) -> None:
        self.startup_progress.emit(opened, total)

    def _emit_partial_snapshot(
        self, items: list[AssetItem], status: str, health: dict
    ) -> None:
        self.snapshot_ready.emit(items, status)
        self.category_health_ready.emit(health)

    def stop(self) -> None:
        with self._lock:
            self._stop_requested = True
        self.wake()

    def force_cleanup(self) -> None:
        self._client.close_sync()

    def run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._wake_event = asyncio.Event()
        try:
            loop.run_until_complete(self._run_loop())
        finally:
            # Let pending cancellations/close coroutines finish before the loop
            # dies, otherwise half-closed websockets and subprocess pipes are left
            # for interpreter finalization to untangle (that is the multi-second
            # delay users see after the window disappears).
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            self._client.close_sync()
            loop.close()
            self._loop = None

    async def _run_loop(self) -> None:
        self.status_changed.emit("Loading live market data...")
        try:
            ready_ms = await self._client.start()
            self.status_changed.emit("Connecting to live feeds...")
        except Exception as exc:
            self.status_changed.emit(f"Startup error: {exc}")
            return

        try:
            while True:
                with self._lock:
                    if self._stop_requested:
                        break
                    cats = set(self._enabled_categories)
                    interval = self._poll_interval

                cycle_start = time.perf_counter()
                if cats:
                    result = await self._client.poll_categories(
                        cats,
                        on_progress=self._emit_startup_progress,
                        on_partial=self._emit_partial_snapshot,
                    )
                    if result.items:
                        if result.changed:
                            self.snapshot_ready.emit(result.items, result.status)
                        else:
                            self.heartbeat_ready.emit(result.status)
                    else:
                        self.status_changed.emit(result.status)
                    self.category_health_ready.emit(result.health)
                else:
                    await self._client.close_disabled_tabs(set())
                    self.snapshot_ready.emit([], "No categories selected")
                    self.category_health_ready.emit({})

                # Fixed cadence: the next tick lands at cycle_start + interval,
                # so poll duration no longer stretches the refresh cycle.
                assert self._wake_event is not None
                remaining = _remaining_wait(cycle_start, interval, time.perf_counter())
                if remaining > 0.0:
                    self._wake_event.clear()
                    try:
                        await asyncio.wait_for(self._wake_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
        finally:
            await self._client.close()


