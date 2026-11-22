"""Background QThread workers for live Trading Economics CDP polling and dollar-volume refresh."""

from __future__ import annotations

import asyncio
import threading
import time

from PySide6.QtCore import QThread, Signal

from scanner.models import AssetCategory, AssetItem
from scanner.te_client import TradingEconomicsClient
from scanner.volume_client import fetch_dollar_volumes


class VolumeWorker(QThread):
    """Background worker refreshing dollar volume via yfinance without blocking live price polling."""

    volumes_ready = Signal(dict)

    def __init__(self, refresh_seconds: float = 120.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._refresh_seconds = max(30.0, refresh_seconds)
        self._items: list[AssetItem] = []
        self._stop = False
        self._wake = threading.Event()
        self._has_initial = False

    def submit_items(self, items: list[AssetItem]) -> None:
        with self._lock:
            self._items = list(items)
            should_wake = not self._has_initial and bool(items)
        if should_wake:
            self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
        self._wake.set()

    def run(self) -> None:
        while True:
            self._wake.wait(timeout=self._refresh_seconds)
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                items = list(self._items)
            if not items:
                continue
            try:
                vols = fetch_dollar_volumes(items)
                if vols:
                    self._has_initial = True
                    self.volumes_ready.emit(vols)
            except Exception:
                pass


def _remaining_wait(cycle_start: float, interval: float, now: float) -> float:
    """Seconds until the next fixed-cadence tick (0 when the cycle overran)."""
    return max(0.0, cycle_start + interval - now)


class ScannerWorker(QThread):
    snapshot_ready = Signal(list, str)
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
                        cats, on_progress=self._emit_startup_progress
                    )
                    if result.items:
                        self.snapshot_ready.emit(result.items, result.status)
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


