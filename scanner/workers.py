"""Background QThread workers for live Trading Economics CDP polling and dollar-volume refresh."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import threading
import time

from PySide6.QtCore import QThread, Signal

from scanner.intl_stocks import (
    ALL_INTL_STOCK_SPECS,
    INTL_STOCK_CATEGORIES,
    HistoryAnchors,
    _FX_SPECS,
    fetch_intl_history_anchors,
    fetch_fx_rates_usd,
    fetch_intl_stocks_quotes,
    quiet_yfinance_logger,
    specs_for_categories,
)
from scanner.te_intl import (
    TE_UNCOVERED_YAHOO_GROUPS,
    fetch_markets as fetch_te_markets,
    markets_for_categories,
)
from scanner.models import AssetCategory, AssetItem
from scanner.te_client import CategoryHealth, TE_CATEGORIES, TradingEconomicsClient
from scanner.volume_client import (
    fetch_dollar_volumes,
    fetch_stock_session_quotes,
    te_to_yf_symbol,
)

log = logging.getLogger(__name__)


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
                # Categories this iteration was told to fetch; a snapshot
                # arriving mid-fetch can request more (submit_items sets
                # _next_fetch_at = 0.0 for a new category), and the stamp
                # below must not clobber that immediate-retry signal.
                requested_cats = {
                    it.category for it in items if te_to_yf_symbol(it) is not None
                }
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
                    # Don't clobber a fetch-now signal written by a snapshot
                    # that arrived mid-fetch requesting a category this
                    # iteration did not cover (mirror IntlStocksWorker).
                    new_pending = any(
                        te_to_yf_symbol(it) is not None
                        and it.category not in self._fetched_cats
                        for it in self._items
                    )
                    self._next_fetch_at = (
                        0.0 if new_pending else (now + self._refresh_seconds)
                    )
                self.volumes_ready.emit(vols)
            else:
                with self._lock:
                    self._fail_streak += 1
                    backoff = min(900.0, 120.0 * (2 ** (self._fail_streak - 1)))
                    new_pending = any(
                        te_to_yf_symbol(it) is not None
                        and it.category not in self._fetched_cats
                        for it in self._items
                    )
                    self._next_fetch_at = 0.0 if new_pending else (now + backoff)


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


class IntlStocksWorker(QThread):
    """Background worker streaming curated EU & Asia blue-chip stocks via Yahoo Finance.

    - Live 1D prices, USD-normalized market caps, and USD dollar volumes load
      in ~400ms (2 atomic per-category batch requests) on a gentle cadence (min 10s).
    - 1W / 1M / YTD / YoY anchor closes fetch in a background daemon thread
      (refreshing across UTC midnight / 6h TTL or retrying partial fetches) so
      multi-timeframe returns stay fresh without delaying initial paint.
    """

    snapshot_ready = Signal(list, str)
    heartbeat_ready = Signal(str)
    category_health_ready = Signal(dict)
    fx_rates_ready = Signal(dict)

    _ANCHOR_TTL_S = 6.0 * 3600.0
    _ANCHOR_RETRY_S = 60.0

    def __init__(self, poll_interval: float = 15.0) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._poll_interval = max(10.0, float(poll_interval))
        self._enabled_categories: set[AssetCategory] = set(INTL_STOCK_CATEGORIES)
        self._stop = False
        self._wake = threading.Event()
        self._anchors: dict[str, HistoryAnchors] = {}
        self._anchors_ver: int = 0
        self._anchors_inflight: bool = False
        self._anchors_fetched_at: float = 0.0
        self._anchors_utc_day: tuple[int, int, int] | None = None
        self._anchors_next_retry_at: float = 0.0
        self._last_sig: tuple[tuple[str, float | None, float | None, float], ...] = ()
        self._last_anchors_ver: int = -1
        self._next_fetch_at: float = 0.0
        self._fail_streak: int = 0

    def set_enabled_categories(self, categories: set[AssetCategory]) -> None:
        intl = set(categories) & INTL_STOCK_CATEGORIES
        with self._lock:
            added = bool(intl - self._enabled_categories)
            self._enabled_categories = intl
            if not intl:
                self._last_sig = ()
            if added:
                self._next_fetch_at = 0.0
        if added:
            self._wake.set()

    def set_poll_interval(self, seconds: float) -> None:
        with self._lock:
            self._poll_interval = max(10.0, float(seconds))
            if self._next_fetch_at > 0.0:
                self._next_fetch_at = min(
                    self._next_fetch_at, time.perf_counter() + self._poll_interval
                )
        self._wake.set()

    def stop(self) -> None:
        with self._lock:
            self._stop = True
        self._wake.set()

    def _maybe_refresh_history_anchors(self) -> None:
        # yfinance is an optional dependency; without it every anchor fetch
        # returns {} and the retry timer would spawn a doomed daemon thread
        # every _ANCHOR_RETRY_S forever. Nothing to refresh in that case.
        try:
            import yfinance  # noqa: F401  # availability probe only
        except ImportError:
            return
        now_perf = time.perf_counter()
        utc_now = datetime.now(timezone.utc)
        utc_day = (utc_now.year, utc_now.month, utc_now.day)
        # Only the specs the Yahoo fallback path can ever consume (markets
        # TE has no treemap for) need history anchors - TE-sourced items
        # carry their own multi-timeframe returns from the TE page. Fetching
        # all ~210 curated symbols downloaded 13-month history for 198
        # symbols whose results were never read.
        anchor_specs = [
            sp
            for sp in ALL_INTL_STOCK_SPECS
            if sp.group in TE_UNCOVERED_YAHOO_GROUPS
        ]
        min_complete = int(len(anchor_specs) * 0.8)

        with self._lock:
            if self._stop or self._anchors_inflight:
                return
            if now_perf < self._anchors_next_retry_at:
                return
            incomplete = len(self._anchors) < min_complete
            stale = (
                self._anchors_fetched_at <= 0.0
                or (now_perf - self._anchors_fetched_at) >= self._ANCHOR_TTL_S
                or self._anchors_utc_day != utc_day
            )
            if not (incomplete or stale):
                return
            self._anchors_inflight = True

        def _bg() -> None:
            try:
                anchors = fetch_intl_history_anchors(anchor_specs)
            except Exception:
                anchors = {}
            done_perf = time.perf_counter()
            done_utc = datetime.now(timezone.utc)
            done_day = (done_utc.year, done_utc.month, done_utc.day)
            wake_now = False
            with self._lock:
                self._anchors_inflight = False
                if self._stop:
                    return
                if anchors:
                    self._anchors.update(anchors)
                    self._anchors_ver += 1
                    self._anchors_fetched_at = done_perf
                    self._anchors_utc_day = done_day
                    self._next_fetch_at = 0.0
                    wake_now = True
                if len(self._anchors) < min_complete:
                    self._anchors_next_retry_at = done_perf + self._ANCHOR_RETRY_S
            if wake_now:
                self._wake.set()

        threading.Thread(
            target=_bg, name="intl-history-anchors", daemon=True
        ).start()

    def run(self) -> None:
        yf_data = None
        while True:
            with self._lock:
                if self._stop:
                    return
                enabled = set(self._enabled_categories)
                now = time.perf_counter()
                wait_s = (
                    max(0.0, self._next_fetch_at - now)
                    if enabled
                    else 3600.0
                )
            if wait_s > 0.0:
                self._wake.wait(timeout=wait_s)
            self._wake.clear()
            with self._lock:
                if self._stop:
                    return
                enabled = set(self._enabled_categories)
                if not enabled or time.perf_counter() < self._next_fetch_at:
                    continue
                anchors_copy = dict(self._anchors)
                anchors_ver = self._anchors_ver
                interval = self._poll_interval

            # Only the groups TE has no treemap for still need Yahoo.
            specs = [
                sp
                for sp in specs_for_categories(enabled)
                if sp.group in TE_UNCOVERED_YAHOO_GROUPS
            ]
            te_markets = markets_for_categories(enabled)
            if not specs and not te_markets:
                continue

            items: list[AssetItem] = []
            live_rates: dict[str, float] = {}
            # Trading Economics is the source of record: its per-market shares
            # treemaps cover every exchange the app shows, so EU/Asia quotes
            # match TE on both price and daily percentage. The Yahoo path below
            # only runs when the user has selected a market TE has no treemap
            # for, and those items are tagged source="Yahoo" so the tile marks
            # them rather than passing them off as TE.
            if te_markets:
                try:
                    # Both budgets must stay under the 2s the UI waits before
                    # falling through to QThread.terminate(): killing this
                    # thread while its thread pool is alive corrupts the
                    # interpreter (verified access violation). The deadline caps
                    # the whole batch, so this is a real wall-clock bound rather
                    # than waves x timeout.
                    # 16 workers is what makes this fast (30 markets in ~0.2s);
                    # with 8 the 4 waves alone ate the budget. The 1.5s deadline
                    # then rarely binds and keeps the whole call inside the 2s
                    # the UI waits before QThread.terminate().
                    items.extend(
                        fetch_te_markets(
                            te_markets, timeout=1.5, deadline=1.5, max_workers=16
                        )
                    )
                except Exception:
                    log.exception("TE international fetch failed")
            if specs:
                try:
                    quiet_yfinance_logger()
                    if yf_data is None:
                        import yfinance as yf  # type: ignore[import-untyped]

                        yf_data = yf.data.YfData()
                    items.extend(
                        fetch_intl_stocks_quotes(
                            specs,
                            anchors=anchors_copy,
                            yf_data=yf_data,
                            timeout=10.0,
                            rates_out=live_rates,
                        )
                    )
                except Exception:
                    live_rates = {}
                    yf_data = None
            # The Yahoo quote batch only returns rates for the currencies it was
            # asked about (its own _CATEGORY_FX_CURRENCIES, 13 of them), so it
            # does NOT cover the TE markets. Gating on `not live_rates` meant
            # that whenever the South Korea Yahoo call succeeded the gate stayed
            # shut and every TE currency fell back to the hardcoded table - the
            # normal path, not an edge case. Always ask for the currencies
            # actually present in this snapshot and merge them in.
            if items:
                present = {
                    (it.unit or "").strip()
                    for it in items
                    if it.category in INTL_STOCK_CATEGORIES
                }
                # "GBp" is pence; the converter scales it by 0.01 and then needs
                # the GBP rate, so request GBP under its currency name.
                wanted = {("GBP" if c == "GBp" else c) for c in present}
                wanted -= {"", "USD"}
                wanted = {c for c in wanted if c in _FX_SPECS}
                if wanted:
                    try:
                        fetched = fetch_fx_rates_usd(
                            wanted, yf_data=yf_data, timeout=10.0
                        )
                        # Live values win; anything the batch already had and the
                        # new fetch missed is preserved.
                        live_rates = {**live_rates, **fetched}
                    except Exception:
                        log.exception("intl FX fetch failed")

            now_perf = time.perf_counter()
            health: dict[AssetCategory, CategoryHealth] = {}
            counts: dict[AssetCategory, int] = {c: 0 for c in enabled}
            for it in items:
                if it.category in counts:
                    counts[it.category] += 1

            for cat in enabled:
                cnt = counts.get(cat, 0)
                health[cat] = CategoryHealth(
                    category=cat,
                    ok=cnt > 0,
                    item_count=cnt,
                    heartbeat_age_s=0.0 if cnt > 0 else None,
                    stale=cnt == 0,
                )

            with self._lock:
                if self._stop:
                    return
                # Don't clobber an immediate wakeup queued while this fetch was in flight.
                needs_recheck = (
                    self._anchors_ver != anchors_ver
                    or self._enabled_categories != enabled
                )
                if items:
                    self._fail_streak = 0
                    self._next_fetch_at = 0.0 if needs_recheck else (now_perf + interval)
                else:
                    yf_data = None
                    self._fail_streak += 1
                    backoff = min(300.0, 20.0 * (2 ** (self._fail_streak - 1)))
                    self._next_fetch_at = 0.0 if needs_recheck else (now_perf + backoff)

            if items:
                if live_rates:
                    self.fx_rates_ready.emit(live_rates)
                sig = tuple(
                    (it.id, it.price, it.pct_1d, round(it.dollar_volume or 0.0, -6))
                    for it in items
                )
                changed = (
                    sig != self._last_sig
                    or anchors_ver != self._last_anchors_ver
                )
                status_txt = f"LIVE · {len(items)} assets"
                if changed:
                    self._last_sig = sig
                    self._last_anchors_ver = anchors_ver
                    self.snapshot_ready.emit(items, status_txt)
                else:
                    self.heartbeat_ready.emit(status_txt)
                self.category_health_ready.emit(health)
                self._maybe_refresh_history_anchors()
            else:
                self.category_health_ready.emit(health)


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
        except FileNotFoundError:
            # Obscura binary missing at runtime (e.g. uninstalled after the
            # app started, or run_app used without the CLI preflight).
            self.status_changed.emit(
                "Startup error: Obscura not found. Install the stealth build "
                "from github.com/h4ckf0r0day/obscura/releases, or pass "
                "--obscura-bin <path>. See README for details."
            )
            return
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

                # Clear BEFORE the poll: a wake() arriving mid-poll (category
                # toggle, interval change, stop) then leaves the event set, so
                # the wait below returns immediately instead of discarding the
                # signal (the old clear-after-poll dropped it and a user
                # action could wait a full interval; stop() could be swallowed
                # the same way).
                assert self._wake_event is not None
                self._wake_event.clear()

                cycle_start = time.perf_counter()
                te_cats = cats & TE_CATEGORIES
                if te_cats:
                    result = await self._client.poll_categories(
                        te_cats,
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
                    if not cats:
                        self.snapshot_ready.emit([], "No categories selected")
                        self.category_health_ready.emit({})

                # Fixed cadence: the next tick lands at cycle_start + interval,
                # so poll duration no longer stretches the refresh cycle.
                remaining = _remaining_wait(cycle_start, interval, time.perf_counter())
                if remaining > 0.0:
                    try:
                        await asyncio.wait_for(self._wake_event.wait(), timeout=remaining)
                    except asyncio.TimeoutError:
                        pass
        finally:
            await self._client.close()


