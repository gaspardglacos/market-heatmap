"""Stock market session clock and close-state freezing.

Pure logic: no Qt, no network, no I/O. Everything here is a function of an
explicit ``datetime``, which keeps it unit-testable without mocking the clock.

Scope: US regular trading hours (NYSE / Nasdaq) applied to the Stocks category
only. Other asset classes are deliberately unaffected.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from typing import Mapping, Protocol
from zoneinfo import ZoneInfo

from scanner.models import AssetCategory, AssetItem


class SessionState(str, Enum):
    PRE = "Pre-market"
    OPEN = "Open"
    POST = "After hours"
    CLOSED = "Closed"


US_EASTERN = ZoneInfo("America/New_York")

# NYSE/Nasdaq full-day closures. Generated from the exchange rules (nth-weekday,
# Easter offset for Good Friday, and the weekend-observance shift), not guessed.
# Extend by adding a year; nothing else needs to change.
MARKET_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        # 2027
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        # 2028 — Jan 1 falls on a Saturday, so the exchange closes Fri Dec 31 2027
        date(2027, 12, 31),
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    }
)


@dataclass(frozen=True)
class SessionClock:
    """US equity trading hours (NYSE / Nasdaq), in Eastern local time."""

    open_time: time = time(9, 30)
    close_time: time = time(16, 0)
    pre_open_time: time = time(4, 0)
    post_close_time: time = time(20, 0)

    def _local(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            # Naive input is interpreted as Eastern wall-clock time, not UTC.
            return moment.replace(tzinfo=US_EASTERN)
        return moment.astimezone(US_EASTERN)

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in MARKET_HOLIDAYS

    def state_at(self, moment: datetime) -> SessionState:
        local = self._local(moment)
        if not self.is_trading_day(local.date()):
            return SessionState.CLOSED
        clock = local.time()
        if self.open_time <= clock < self.close_time:
            return SessionState.OPEN
        if self.pre_open_time <= clock < self.open_time:
            return SessionState.PRE
        if self.close_time <= clock < self.post_close_time:
            return SessionState.POST
        return SessionState.CLOSED

    def is_open(self, moment: datetime) -> bool:
        return self.state_at(moment) is SessionState.OPEN

    def last_close_at(self, moment: datetime) -> datetime:
        """Most recent regular-session close at or before ``moment``.

        Walks back over weekends and holidays, so a Sunday resolves to the
        preceding Friday and a holiday Monday resolves to its Friday.
        """
        local = self._local(moment)
        day = local.date()
        if self.is_trading_day(day):
            today_close = datetime.combine(day, self.close_time, tzinfo=US_EASTERN)
            if local >= today_close:
                return today_close
        # Step back one day at a time to the previous trading day's close.
        candidate = day - timedelta(days=1)
        while not self.is_trading_day(candidate):
            candidate -= timedelta(days=1)
        return datetime.combine(candidate, self.close_time, tzinfo=US_EASTERN)

    def next_open_at(self, moment: datetime) -> datetime:
        """Next regular-session open after ``moment``."""
        local = self._local(moment)
        day = local.date()
        if self.is_trading_day(day):
            today_open = datetime.combine(day, self.open_time, tzinfo=US_EASTERN)
            if local < today_open:
                return today_open
        candidate = day + timedelta(days=1)
        while not self.is_trading_day(candidate):
            candidate += timedelta(days=1)
        return datetime.combine(candidate, self.open_time, tzinfo=US_EASTERN)


DEFAULT_CLOCK = SessionClock()


def session_label(state: SessionState, clock: SessionClock, moment: datetime) -> str:
    """Short human label for the status bar / tooltip."""
    if state is SessionState.OPEN:
        return "US open"
    if state is SessionState.PRE:
        return "US pre-market"
    if state is SessionState.POST:
        return "US after hours"
    local = clock._local(moment)
    last_close = clock.last_close_at(moment)
    if not clock.is_trading_day(local.date()):
        return f"US closed · last close {last_close:%a %d %b}"
    return f"US closed · last close {last_close:%d %b}"


@dataclass(frozen=True, slots=True)
class FrozenQuote:
    """A stock's last observed price/pct while the market was open."""

    price: float | None
    change: float | None
    pct_1d: float | None
    captured_at: datetime


class SessionFreezer:
    """Remembers stock quotes captured during regular hours.

    While the session is open every stock's live values are stored, so once the
    bell rings the app keeps showing the completed session's figure instead of
    whatever TE drifts to overnight. State lives in memory only.
    """

    def __init__(self, clock: SessionClock = DEFAULT_CLOCK) -> None:
        self.clock = clock
        self._frozen: dict[str, FrozenQuote] = {}

    def _freeze(self, items: list[AssetItem], moment: datetime) -> None:
        stamp = self.clock._local(moment)
        frozen_map = self._frozen
        for item in items:
            if item.category is not AssetCategory.STOCKS:
                continue
            if item.price is None and item.pct_1d is None:
                continue
            frozen_map[item.id] = FrozenQuote(
                price=item.price,
                change=item.change,
                pct_1d=item.pct_1d,
                captured_at=stamp,
            )

    def apply(self, items: list[AssetItem], moment: datetime) -> list[AssetItem]:
        """Freeze while open, then serve frozen values while closed."""
        if self.clock.is_open(moment):
            self._freeze(items, moment)
            return items
        if not self._frozen:
            return items

        frozen_map = self._frozen
        out: list[AssetItem] = []
        append = out.append
        for item in items:
            if item.category is not AssetCategory.STOCKS:
                append(item)
                continue
            frozen = frozen_map.get(item.id)
            if frozen is None:
                append(item)
                continue
            new_price = frozen.price if frozen.price is not None else item.price
            new_change = frozen.change if frozen.change is not None else item.change
            new_pct_1d = frozen.pct_1d if frozen.pct_1d is not None else item.pct_1d
            if (
                new_price == item.price
                and new_change == item.change
                and new_pct_1d == item.pct_1d
            ):
                append(item)
                continue
            append(
                AssetItem(
                    id=item.id,
                    ticker=item.ticker,
                    name=item.name,
                    category=item.category,
                    group=item.group,
                    subgroup=item.subgroup,
                    price=new_price,
                    change=new_change,
                    pct_1d=new_pct_1d,
                    pct_1w=item.pct_1w,
                    pct_1m=item.pct_1m,
                    pct_ytd=item.pct_ytd,
                    pct_yoy=item.pct_yoy,
                    market_cap=item.market_cap,
                    dollar_volume=item.dollar_volume,
                    url=item.url,
                    unit=item.unit,
                    source=item.source,
                )
            )
        return out

    def frozen_at(self, item_id: str) -> FrozenQuote | None:
        return self._frozen.get(item_id)

    @property
    def has_frozen(self) -> bool:
        return bool(self._frozen)

    def clear(self) -> None:
        self._frozen.clear()


class _SessionQuoteLike(Protocol):
    reg_price: float | None
    reg_change: float | None
    reg_pct: float | None
    pre_price: float | None
    pre_change: float | None
    pre_pct: float | None
    post_price: float | None
    post_change: float | None
    post_pct: float | None


def apply_stock_session_quotes(
    items: list[AssetItem],
    quotes: Mapping[str, _SessionQuoteLike],
    state: SessionState,
    *,
    live_extended: bool,
) -> list[AssetItem]:
    """Apply consistent off-hours stock quotes (either live pre/post-market or
    clean previous regular-session close) across all US stocks.

    - During ``SessionState.OPEN``: no-op (Trading Economics live feed owns Stocks).
    - When ``live_extended`` is True during ``PRE`` / ``POST``: applies live
      pre/post-market price & change; stocks with no extended-hours prints yet
      display ``regularMarketPrice`` at ``0.00%`` (flat) rather than mixing in
      the previous day's regular-session move.
    - Otherwise (frozen previous close, or ``CLOSED``): applies verified
      ``regularMarketPrice`` / ``regularMarketChangePercent`` uniformly so no
      sporadic TE Socket.IO or stale after-hours prints leak onto the map.
    - Non-stock categories are always left untouched.
    """
    if state is SessionState.OPEN or not quotes:
        return items

    use_pre = live_extended and state is SessionState.PRE
    use_post = live_extended and state is SessionState.POST

    out: list[AssetItem] = []
    append = out.append
    for item in items:
        if item.category is not AssetCategory.STOCKS:
            append(item)
            continue
        q = quotes.get(item.id)
        if q is None:
            append(item)
            continue

        if use_pre:
            if q.pre_price is not None and q.pre_pct is not None:
                new_price, new_change, new_pct = q.pre_price, q.pre_change, q.pre_pct
            elif q.reg_price is not None:
                new_price, new_change, new_pct = q.reg_price, 0.0, 0.0
            else:
                append(item)
                continue
        elif use_post:
            if q.post_price is not None and q.post_pct is not None:
                new_price, new_change, new_pct = q.post_price, q.post_change, q.post_pct
            elif q.reg_price is not None:
                new_price, new_change, new_pct = q.reg_price, 0.0, 0.0
            else:
                append(item)
                continue
        else:
            if q.reg_price is not None and q.reg_pct is not None:
                new_price, new_change, new_pct = q.reg_price, q.reg_change, q.reg_pct
            else:
                append(item)
                continue

        if (
            new_price == item.price
            and new_change == item.change
            and new_pct == item.pct_1d
        ):
            append(item)
            continue

        append(
            AssetItem(
                id=item.id,
                ticker=item.ticker,
                name=item.name,
                category=item.category,
                group=item.group,
                subgroup=item.subgroup,
                price=new_price,
                change=new_change,
                pct_1d=new_pct,
                pct_1w=item.pct_1w,
                pct_1m=item.pct_1m,
                pct_ytd=item.pct_ytd,
                pct_yoy=item.pct_yoy,
                market_cap=item.market_cap,
                dollar_volume=item.dollar_volume,
                url=item.url,
                unit=item.unit,
                source=item.source,
            )
        )
    return out
