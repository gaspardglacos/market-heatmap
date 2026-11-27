from __future__ import annotations

from datetime import date, datetime, time, timezone

import pytest

from scanner.models import AssetCategory, AssetItem
from scanner.session import (
    DEFAULT_CLOCK,
    MARKET_HOLIDAYS,
    US_EASTERN,
    SessionClock,
    SessionFreezer,
    SessionState,
    apply_stock_session_quotes,
    session_label,
)
from scanner.volume_client import (
    StockSessionQuote,
    fetch_stock_session_quotes,
    te_to_yf_symbol,
)


def _et(*args) -> datetime:
    """Build an Eastern-local datetime: _et(2026, 11, 19, 10, 30)."""
    return datetime(*args, tzinfo=US_EASTERN)


def _stock(id_="Stocks:AAPL", price=100.0, change=1.0, pct=1.0) -> AssetItem:
    return AssetItem(
        id=id_,
        ticker=id_.split(":")[-1],
        name="Apple",
        category=AssetCategory.STOCKS,
        group="Technology",
        price=price,
        change=change,
        pct_1d=pct,
    )


# --- trading day / holiday calendar -----------------------------------------


def test_weekends_are_closed() -> None:
    assert not DEFAULT_CLOCK.is_trading_day(date(2026, 11, 21))  # Saturday
    assert not DEFAULT_CLOCK.is_trading_day(date(2026, 11, 22))  # Sunday
    assert DEFAULT_CLOCK.is_trading_day(date(2026, 11, 20))  # Friday


def test_known_holidays_are_closed() -> None:
    for day in (
        date(2026, 1, 1),  # New Year
        date(2026, 4, 3),  # Good Friday
        date(2026, 7, 3),  # Independence Day observed
        date(2026, 11, 26),  # Thanksgiving
        date(2026, 12, 25),  # Christmas
        date(2027, 12, 24),  # Christmas Day observed (Dec 25, 2027 is a Saturday)
    ):
        assert day in MARKET_HOLIDAYS
        assert not DEFAULT_CLOCK.is_trading_day(day)


def test_new_years_eve_2027_is_a_trading_day() -> None:
    """B4b regression: NYSE's own calendar observes no year-end closure for
    2027 ("Because the holiday falls on Saturday, January 1, 2028, no New
    Year's Day holiday is observed"), and Dec 31, 2021 traded a full session.
    The table wrongly closed it, freezing live quotes all day.
    """
    assert date(2027, 12, 31) not in MARKET_HOLIDAYS
    assert DEFAULT_CLOCK.is_trading_day(date(2027, 12, 31))
    assert DEFAULT_CLOCK.state_at(_et(2027, 12, 31, 12, 0)) is SessionState.OPEN
    # The next session after the Dec 24 holiday weekend resolves through
    # Dec 31 rather than skipping to 2028.
    assert DEFAULT_CLOCK.last_close_at(_et(2028, 1, 3, 12, 0)) == _et(
        2027, 12, 31, 16, 0
    )


def test_observed_shift_moves_saturday_holiday_to_friday() -> None:
    # 2027-12-25 is a Saturday -> NYSE closes Friday 2027-12-24. By contrast,
    # 2028-01-01 is also a Saturday but NYSE explicitly observes NO New Year
    # holiday for 2028, so Dec 31, 2027 stays a regular trading day.
    assert date(2027, 12, 24) in MARKET_HOLIDAYS
    assert not DEFAULT_CLOCK.is_trading_day(date(2027, 12, 24))
    assert date(2027, 12, 31) not in MARKET_HOLIDAYS
    assert DEFAULT_CLOCK.is_trading_day(date(2027, 12, 31))


def test_holiday_never_lands_on_a_weekend() -> None:
    for day in MARKET_HOLIDAYS:
        assert day.weekday() < 5, f"{day} is a weekend day but listed as a holiday"


# --- session state boundaries ------------------------------------------------


def test_state_boundaries_are_exact() -> None:
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 3, 59)) is SessionState.CLOSED
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 4, 0)) is SessionState.PRE
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 9, 29)) is SessionState.PRE
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 9, 30)) is SessionState.OPEN
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 15, 59)) is SessionState.OPEN
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 16, 0)) is SessionState.POST
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 19, 59)) is SessionState.POST
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 19, 20, 0)) is SessionState.CLOSED


def test_weekend_is_closed_regardless_of_clock_time() -> None:
    assert DEFAULT_CLOCK.state_at(_et(2026, 11, 22, 12, 0)) is SessionState.CLOSED


def test_dst_is_handled_by_zoneinfo() -> None:
    summer = _et(2026, 7, 15, 12, 0)
    winter = _et(2026, 1, 15, 12, 0)
    # EDT is UTC-4, EST is UTC-5: same wall clock, different absolute instant.
    assert summer.utcoffset().total_seconds() == -4 * 3600
    assert winter.utcoffset().total_seconds() == -5 * 3600
    # Both are mid-session on a Thursday.
    assert DEFAULT_CLOCK.state_at(summer) is SessionState.OPEN
    assert DEFAULT_CLOCK.state_at(winter) is SessionState.OPEN


def test_utc_input_is_converted_not_misread() -> None:
    # 15:00 UTC == 10:00 EST -> open.
    assert DEFAULT_CLOCK.state_at(datetime(2026, 1, 15, 15, 0, tzinfo=timezone.utc)) is SessionState.OPEN
    # 22:00 UTC == 17:00 EST -> after hours.
    assert DEFAULT_CLOCK.state_at(datetime(2026, 1, 15, 22, 0, tzinfo=timezone.utc)) is SessionState.POST


def test_naive_input_is_treated_as_eastern_wall_clock() -> None:
    assert DEFAULT_CLOCK.state_at(datetime(2026, 11, 19, 12, 0)) is SessionState.OPEN


def test_configurable_hours() -> None:
    early = SessionClock(open_time=time(8, 0), close_time=time(13, 0))
    assert early.state_at(_et(2026, 11, 19, 8, 30)) is SessionState.OPEN
    assert early.state_at(_et(2026, 11, 19, 13, 30)) is SessionState.POST


# --- last close / next open --------------------------------------------------


def test_last_close_on_a_trading_day_after_the_bell() -> None:
    close = DEFAULT_CLOCK.last_close_at(_et(2026, 11, 19, 20, 0))
    assert close == _et(2026, 11, 19, 16, 0)


def test_last_close_before_the_bell_is_previous_day() -> None:
    close = DEFAULT_CLOCK.last_close_at(_et(2026, 11, 19, 8, 0))
    assert close == _et(2026, 11, 18, 16, 0)


def test_sunday_resolves_to_friday_close() -> None:
    close = DEFAULT_CLOCK.last_close_at(_et(2026, 11, 22, 12, 0))  # Sunday
    assert close == _et(2026, 11, 20, 16, 0)  # Friday
    assert close.strftime("%A") == "Friday"


def test_holiday_monday_resolves_to_prior_friday() -> None:
    # 2026-05-25 is Memorial Day.
    close = DEFAULT_CLOCK.last_close_at(_et(2026, 5, 25, 12, 0))
    assert close == _et(2026, 5, 22, 16, 0)


# --- freezing behaviour ------------------------------------------------------


def test_freezer_passes_through_while_open() -> None:
    freezer = SessionFreezer()
    live = [_stock(price=200.0, change=2.0, pct=1.0)]
    out = freezer.apply(live, _et(2026, 11, 19, 12, 0))
    assert out == live
    assert freezer.has_frozen


def test_freezer_serves_last_open_price_after_the_bell() -> None:
    freezer = SessionFreezer()
    freezer.apply([_stock(price=200.0, change=2.0, pct=1.0)], _et(2026, 11, 19, 12, 0))
    # TE drifts overnight; the frozen value must win.
    drifted = [_stock(price=999.0, change=7.0, pct=9.9)]
    out = freezer.apply(drifted, _et(2026, 11, 19, 18, 0))
    assert out[0].price == 200.0
    assert out[0].change == 2.0
    assert out[0].pct_1d == 1.0


def test_freezer_holds_through_the_weekend() -> None:
    freezer = SessionFreezer()
    freezer.apply([_stock(price=200.0, change=2.0, pct=1.0)], _et(2026, 11, 20, 14, 0))
    sunday = freezer.apply([_stock(price=1.0, change=0.0, pct=0.0)], _et(2026, 11, 22, 12, 0))
    assert sunday[0].price == 200.0
    assert sunday[0].pct_1d == 1.0


def test_freezer_updates_while_open() -> None:
    freezer = SessionFreezer()
    freezer.apply([_stock(price=200.0, change=2.0, pct=1.0)], _et(2026, 11, 19, 10, 0))
    freezer.apply([_stock(price=210.0, change=12.0, pct=6.0)], _et(2026, 11, 19, 15, 0))
    out = freezer.apply([_stock(price=0.0, change=0.0, pct=0.0)], _et(2026, 11, 19, 18, 0))
    assert out[0].price == 210.0


def test_freezer_leaves_other_categories_untouched() -> None:
    freezer = SessionFreezer()
    crypto = AssetItem(
        id="Cryptos:BTCUSD",
        ticker="BTCUSD",
        name="Bitcoin",
        category=AssetCategory.CRYPTOS,
        group="Cryptocurrency",
        price=100.0,
        change=1.0,
        pct_1d=1.0,
    )
    freezer.apply([crypto], _et(2026, 11, 19, 12, 0))
    moved = AssetItem(
        id="Cryptos:BTCUSD",
        ticker="BTCUSD",
        name="Bitcoin",
        category=AssetCategory.CRYPTOS,
        group="Cryptocurrency",
        price=150.0,
        change=5.0,
        pct_1d=5.0,
    )
    out = freezer.apply([moved], _et(2026, 11, 19, 18, 0))
    assert out[0].price == 150.0


def test_freezer_reports_unknown_stock_verbatim() -> None:
    freezer = SessionFreezer()
    out = freezer.apply([_stock(price=50.0, change=0.5, pct=1.0)], _et(2026, 11, 22, 12, 0))
    assert out[0].price == 50.0


# --- labels ------------------------------------------------------------------


def test_labels_describe_each_state() -> None:
    assert "open" in session_label(SessionState.OPEN, DEFAULT_CLOCK, _et(2026, 11, 19, 12, 0))
    assert "pre" in session_label(SessionState.PRE, DEFAULT_CLOCK, _et(2026, 11, 19, 8, 0))
    assert "after" in session_label(SessionState.POST, DEFAULT_CLOCK, _et(2026, 11, 19, 18, 0))


def test_closed_label_names_the_prior_session() -> None:
    label = session_label(SessionState.CLOSED, DEFAULT_CLOCK, _et(2026, 11, 22, 12, 0))
    assert "Fri" in label


# --- off-hours regular-close vs live pre/post-market quotes -----------------


def test_apply_stock_session_quotes_pre_live_vs_frozen_and_flat_untraded() -> None:
    nvda = _stock("Stocks:NVDA", price=134.5, change=9.0, pct=7.16)
    avgo = _stock("Stocks:AVGO", price=304.41, change=-42.24, pct=-12.19)
    quiet = _stock("Stocks:AEE", price=88.0, change=-2.0, pct=-2.22)
    btc = AssetItem(
        id="Cryptos:BTCUSD",
        ticker="BTCUSD",
        name="Bitcoin",
        category=AssetCategory.CRYPTOS,
        group="Cryptos",
        price=71425.0,
        change=-2600.0,
        pct_1d=-3.51,
    )
    quotes = {
        "Stocks:NVDA": StockSessionQuote(
            reg_price=125.53,
            reg_change=-20.45,
            reg_pct=-14.01,
            pre_price=134.44,
            pre_change=8.91,
            pre_pct=7.10,
            post_price=130.01,
            post_change=4.48,
            post_pct=3.57,
        ),
        "Stocks:AVGO": StockSessionQuote(
            reg_price=304.41,
            reg_change=-42.24,
            reg_pct=-12.19,
            pre_price=319.10,
            pre_change=14.69,
            pre_pct=4.82,
            post_price=311.51,
            post_change=7.10,
            post_pct=2.33,
        ),
        "Stocks:AEE": StockSessionQuote(
            reg_price=88.0,
            reg_change=-2.0,
            reg_pct=-2.22,
            pre_price=None,
            pre_change=None,
            pre_pct=None,
        ),
    }

    items = [nvda, avgo, quiet, btc]

    # Regular session OPEN -> untouched (TE live feed owns Stocks)
    assert apply_stock_session_quotes(items, quotes, SessionState.OPEN, live_extended=True) == items

    # Pre-market FROZEN -> all stocks cleanly on regular close; NVDA's TE pre-market tick overridden
    frozen_pre = apply_stock_session_quotes(items, quotes, SessionState.PRE, live_extended=False)
    by_id = {it.id: it for it in frozen_pre}
    assert (by_id["Stocks:NVDA"].price, by_id["Stocks:NVDA"].pct_1d) == (125.53, -14.01)
    assert (by_id["Stocks:AVGO"].price, by_id["Stocks:AVGO"].pct_1d) == (304.41, -12.19)
    assert (by_id["Stocks:AEE"].price, by_id["Stocks:AEE"].pct_1d) == (88.0, -2.22)
    assert by_id["Cryptos:BTCUSD"].price == 71425.0

    # Pre-market LIVE -> NVDA & AVGO both show live pre-market; untraded AEE shows 0.00% flat
    live_pre = apply_stock_session_quotes(items, quotes, SessionState.PRE, live_extended=True)
    by_id = {it.id: it for it in live_pre}
    assert (by_id["Stocks:NVDA"].price, by_id["Stocks:NVDA"].pct_1d) == (134.44, 7.10)
    assert (by_id["Stocks:AVGO"].price, by_id["Stocks:AVGO"].pct_1d) == (319.10, 4.82)
    assert (by_id["Stocks:AEE"].price, by_id["Stocks:AEE"].change, by_id["Stocks:AEE"].pct_1d) == (88.0, 0.0, 0.0)
    assert by_id["Cryptos:BTCUSD"].price == 71425.0

    # After-hours LIVE -> uses post_price / post_pct
    live_post = apply_stock_session_quotes(items, quotes, SessionState.POST, live_extended=True)
    by_id = {it.id: it for it in live_post}
    assert (by_id["Stocks:AVGO"].price, by_id["Stocks:AVGO"].pct_1d) == (311.51, 2.33)
    assert (by_id["Stocks:AEE"].price, by_id["Stocks:AEE"].pct_1d) == (88.0, 0.0)

    # Weekend CLOSED -> always regular close even if live_extended=True
    closed_out = apply_stock_session_quotes(items, quotes, SessionState.CLOSED, live_extended=True)
    by_id = {it.id: it for it in closed_out}
    assert (by_id["Stocks:NVDA"].price, by_id["Stocks:NVDA"].pct_1d) == (125.53, -14.01)


def test_te_to_yf_symbol_maps_uppercase_share_classes_and_batch_quotes() -> None:
    bfb = _stock("Stocks:BFB", price=30.0, change=0.0, pct=0.0)
    brkb = _stock("Stocks:BRKB", price=570.0, change=0.0, pct=0.0)
    avgo = _stock("Stocks:AVGO", price=304.41, change=0.0, pct=0.0)
    assert te_to_yf_symbol(bfb) == ("BF-B", False)
    assert te_to_yf_symbol(brkb) == ("BRK-B", False)

    class _FakeResp:
        status_code = 200

        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class _FakeYfData:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def get(self, url: str, params: dict) -> _FakeResp:
            self.calls.append(params["symbols"])
            return _FakeResp(
                {
                    "quoteResponse": {
                        "result": [
                            {
                                "symbol": "BF-B",
                                "marketState": "PRE",
                                "regularMarketPrice": 29.5,
                                "regularMarketChange": -0.2,
                                "regularMarketChangePercent": -0.67,
                                "preMarketPrice": 30.4,
                                "preMarketChange": 0.9,
                                "preMarketChangePercent": 3.05,
                            },
                            {
                                "symbol": "AVGO",
                                "marketState": "PRE",
                                "regularMarketPrice": 304.41,
                                "regularMarketChange": -42.24,
                                "regularMarketChangePercent": -12.19,
                                "preMarketPrice": 319.10,
                                "preMarketChange": 14.69,
                                "preMarketChangePercent": 4.82,
                            },
                        ]
                    }
                }
            )

    fake = _FakeYfData()
    out = fetch_stock_session_quotes([bfb, brkb, avgo], yf_data=fake)
    assert fake.calls == ["AVGO,BF-B,BRK-B"]
    assert out["Stocks:BFB"].pre_price == 30.4
    assert out["Stocks:BFB"].reg_pct == -0.67
    assert out["Stocks:AVGO"].pre_pct == 4.82
    assert out["Stocks:AVGO"].reg_price == 304.41
