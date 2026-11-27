from __future__ import annotations

from datetime import date

import pytest

from scanner.intl_stocks import (
    ALL_INTL_STOCK_SPECS,
    ASIA_STOCK_SPECS,
    EU_STOCK_SPECS,
    INTL_STOCK_CATEGORIES,
    HistoryAnchors,
    IntlStockSpec,
    compute_history_anchors_from_series,
    convert_intl_stocks_to_usd,
    fetch_intl_stocks_quotes,
    specs_for_categories,
)
from scanner.models import AssetCategory, asset_page_url, asset_source_name


def test_intl_universe_integrity_and_no_group_collisions():
    assert len(EU_STOCK_SPECS) >= 100
    assert len(ASIA_STOCK_SPECS) >= 90
    assert len(ALL_INTL_STOCK_SPECS) == len(EU_STOCK_SPECS) + len(ASIA_STOCK_SPECS)

    # Every (category, ticker) and Yahoo symbol must be unique
    cat_tickers = [(s.category, s.ticker) for s in ALL_INTL_STOCK_SPECS]
    assert len(cat_tickers) == len(set(cat_tickers))
    yf_syms = [s.yf_symbol for s in ALL_INTL_STOCK_SPECS]
    assert len(yf_syms) == len(set(yf_syms))

    # Group names must stay disjoint across EU vs Asia and US Stock sectors / TE regions
    eu_groups = {s.group for s in EU_STOCK_SPECS}
    asia_groups = {s.group for s in ASIA_STOCK_SPECS}
    assert eu_groups.isdisjoint(asia_groups)
    us_and_te_groups = {
        "Technology",
        "Financials",
        "Healthcare",
        "Energy",
        "Industrials",
        "America",
        "Europe",
        "Asia",
        "Cryptos",
        "Currencies",
        "Energy & Fuels",
        "Metals",
        "Agricultural",
    }
    assert eu_groups.isdisjoint(us_and_te_groups)
    assert asia_groups.isdisjoint(us_and_te_groups)

    assert len(specs_for_categories({AssetCategory.EU_STOCKS})) == len(EU_STOCK_SPECS)
    assert len(specs_for_categories({AssetCategory.ASIA_STOCKS})) == len(ASIA_STOCK_SPECS)
    assert specs_for_categories({AssetCategory.STOCKS, AssetCategory.BONDS}) == []


def test_fetch_intl_stocks_normalizes_gbp_pence_fx_usd_mcap_and_anchors():
    specs = [
        IntlStockSpec(AssetCategory.EU_STOCKS, "United Kingdom", "AZN.L", "AZN", "AstraZeneca", "Pharma"),
        IntlStockSpec(AssetCategory.EU_STOCKS, "Benelux", "ASML.AS", "ASML", "ASML", "Semis"),
        IntlStockSpec(AssetCategory.ASIA_STOCKS, "Taiwan", "2330.TW", "TSMC", "TSMC (2330.TW)", "Semis"),
        IntlStockSpec(AssetCategory.ASIA_STOCKS, "Japan", "7203.T", "TOYOTA", "Toyota Motor (7203.T)", "Autos"),
    ]

    class _FakeResp:
        status_code = 200

        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class _FakeYfData:
        def get(self, url: str, params: dict, timeout: float = 10.0) -> _FakeResp:
            return _FakeResp(
                {
                    "quoteResponse": {
                        "result": [
                            # London GBp (pence): price=13450p (£134.50), marketCap already in GBP (£200B)
                            {
                                "symbol": "AZN.L",
                                "currency": "GBp",
                                "regularMarketPrice": 13450.0,
                                "regularMarketChange": 50.0,
                                "regularMarketChangePercent": 0.37,
                                "regularMarketVolume": 1_000_000,
                                "averageDailyVolume10Day": 2_000_000,
                                "marketCap": 200_000_000_000,
                            },
                            # Holiday zero intraday volume -> must fall back to averageDailyVolume10Day
                            {
                                "symbol": "ASML.AS",
                                "currency": "EUR",
                                "regularMarketPrice": 1200.0,
                                "regularMarketChange": 24.0,
                                "regularMarketChangePercent": 2.04,
                                "regularMarketVolume": 0,
                                "averageDailyVolume10Day": 500_000,
                                "marketCap": 450_000_000_000,
                            },
                            {
                                "symbol": "2330.TW",
                                "currency": "TWD",
                                "regularMarketPrice": 2000.0,
                                "regularMarketChange": 40.0,
                                "regularMarketChangePercent": 2.04,
                                "regularMarketVolume": 50_000_000,
                                "marketCap": 50_000_000_000_000,
                            },
                            {
                                "symbol": "7203.T",
                                "currency": "JPY",
                                "regularMarketPrice": 3300.0,
                                "regularMarketChange": -33.0,
                                "regularMarketChangePercent": -0.99,
                                "regularMarketVolume": 20_000_000,
                                "marketCap": 40_000_000_000_000,
                            },
                            # Live FX rates: direct (GBPUSD=X, EURUSD=X) + inverted USDxxx (TWD=X, JPY=X)
                            {"symbol": "GBPUSD=X", "regularMarketPrice": 1.30},
                            {"symbol": "EURUSD=X", "regularMarketPrice": 1.10},
                            {"symbol": "TWD=X", "regularMarketPrice": 33.3333333333},
                            {"symbol": "JPY=X", "regularMarketPrice": 153.846153846},
                        ]
                    }
                }
            )

    anchors = {
        # Note: AZN.L anchor is in Yahoo's native pence (13000p -> 13450p = +3.4615%)
        "AZN.L": HistoryAnchors(close_1w=13000.0, close_1m=12500.0, close_ytd=11000.0, close_1y=10000.0),
        "ASML.AS": HistoryAnchors(close_1w=1150.0, close_1m=1000.0, close_ytd=800.0, close_1y=900.0),
    }

    items = fetch_intl_stocks_quotes(specs, anchors=anchors, yf_data=_FakeYfData())
    by_tk = {it.ticker: it for it in items}
    assert set(by_tk.keys()) == {"AZN", "ASML", "TSMC", "TOYOTA"}

    # AZN.L: London quotes in pence and Trading Economics shows pence
    # (AZN 13,948.00, LLOY 97.34), so the price is passed through verbatim and
    # the unit says "GBp". Market cap stays GBP -> USD, and dollar volume is
    # still computed in POUNDS so it is not inflated 100x.
    azn = by_tk["AZN"]
    assert azn.unit == "GBp"
    assert azn.price == pytest.approx(13450.0)
    assert azn.change == pytest.approx(50.0)
    assert azn.pct_1d == pytest.approx(0.37)
    assert azn.market_cap == pytest.approx(200e9 * 1.30)
    assert azn.dollar_volume == pytest.approx(1_000_000 * 134.50 * 1.30)
    assert azn.pct_1w == pytest.approx((13450.0 - 13000.0) / 13000.0 * 100.0)
    assert azn.pct_yoy == pytest.approx(34.5)
    assert asset_page_url(azn) == "https://finance.yahoo.com/quote/AZN.L"
    assert asset_source_name(azn) == "Yahoo Finance"

    # ASML.AS: EUR -> USD
    asml = by_tk["ASML"]
    assert asml.unit == "EUR"
    assert asml.price == pytest.approx(1200.0)
    assert asml.market_cap == pytest.approx(450e9 * 1.10)
    assert asml.dollar_volume == pytest.approx(500_000 * 1200.0 * 1.10)
    assert asml.pct_1m == pytest.approx(20.0)
    assert asml.pct_ytd == pytest.approx(50.0)

    # TSMC & Toyota: TWD/JPY -> USD
    tsmc = by_tk["TSMC"]
    assert tsmc.unit == "TWD"
    assert tsmc.market_cap == pytest.approx(50e12 * 0.030)
    assert tsmc.dollar_volume == pytest.approx(50_000_000 * 2000.0 * 0.030)

    toyota = by_tk["TOYOTA"]
    assert toyota.unit == "JPY"
    assert toyota.market_cap == pytest.approx(40e12 * 0.0065)


def test_compute_history_anchors_picks_exact_cutoffs():
    series = [
        (date(2025, 11, 20), 100.0),
        (date(2025, 11, 21), 102.0),  # <= 2026-11-23 - 365d (2025-11-23)
        (date(2025, 12, 30), 115.0),  # last trading day of 2025 -> YTD anchor
        (date(2026, 1, 2), 118.0),
        (date(2026, 10, 23), 140.0),  # <= 2026-11-23 - 30d (2026-10-24) -> 1M anchor
        (date(2026, 11, 13), 150.0),  # <= 2026-11-23 - 7d (2026-11-16) -> 1W anchor
        (date(2026, 11, 20), 160.0),
    ]
    anc = compute_history_anchors_from_series(series, today=date(2026, 11, 23))
    assert anc.close_1y == 102.0
    assert anc.close_ytd == 115.0
    assert anc.close_1m == 140.0
    assert anc.close_1w == 150.0


def test_atomic_category_batch_failure_drops_only_failed_category():
    """If one category's HTTP batch fails, only that category is omitted (never
    partial stocks that would overwrite cached items or delete country pins)."""
    specs = [
        IntlStockSpec(AssetCategory.EU_STOCKS, "Benelux", "ASML.AS", "ASML", "ASML", "Semis"),
        IntlStockSpec(AssetCategory.ASIA_STOCKS, "Taiwan", "2330.TW", "TSMC", "TSMC (2330.TW)", "Semis"),
        IntlStockSpec(AssetCategory.ASIA_STOCKS, "India", "RELIANCE.NS", "RELIANCE", "Reliance", "Conglomerate"),
    ]

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload

        def json(self) -> dict:
            return self._payload

    class _FailAsiaYfData:
        def get(self, url: str, params: dict, timeout: float = 10.0) -> _FakeResp:
            if "2330.TW" in params["symbols"]:
                return _FakeResp(503, {})
            return _FakeResp(
                200,
                {
                    "quoteResponse": {
                        "result": [
                            {
                                "symbol": "ASML.AS",
                                "currency": "EUR",
                                "regularMarketPrice": 1200.0,
                                "regularMarketChange": 10.0,
                                "regularMarketChangePercent": 0.84,
                                "regularMarketVolume": 100_000,
                                "marketCap": 450e9,
                            },
                            {"symbol": "EURUSD=X", "regularMarketPrice": 1.10},
                        ]
                    }
                },
            )

    items = fetch_intl_stocks_quotes(specs, yf_data=_FailAsiaYfData())
    assert [it.id for it in items] == ["EU Stocks:ASML"]


def test_fetch_intl_history_anchors_handles_single_symbol_multiindex_dataframe():
    """yfinance 1.5+ returns a 1-column DataFrame for df['Close'] even with 1 symbol."""
    import pandas as pd
    from scanner.intl_stocks import fetch_intl_history_anchors

    idx = pd.to_datetime(["2025-11-20", "2025-12-30", "2026-10-20", "2026-11-13", "2026-11-20"])
    cols = pd.MultiIndex.from_product([["Close"], ["ASML.AS"]], names=["Price", "Ticker"])
    df = pd.DataFrame([[900.0], [1000.0], [1100.0], [1150.0], [1200.0]], index=idx, columns=cols)

    spec = IntlStockSpec(AssetCategory.EU_STOCKS, "Benelux", "ASML.AS", "ASML", "ASML", "Semis")
    anchors = fetch_intl_history_anchors(
        [spec], download_fn=lambda *a, **kw: df, today=date(2026, 11, 23)
    )
    assert "ASML.AS" in anchors
    assert anchors["ASML.AS"].close_ytd == 1000.0
    assert anchors["ASML.AS"].close_1w == 1150.0


def test_convert_intl_stocks_to_usd_converts_eu_and_asia_and_preserves_us():
    from scanner.intl_stocks import convert_intl_stocks_to_usd
    from scanner.models import AssetItem

    items = [
        AssetItem("EU Stocks:ASML", "ASML", "ASML", AssetCategory.EU_STOCKS, "Benelux", "Semis", 1200.0, 24.0, 2.04, market_cap=500e9, dollar_volume=400e6, unit="EUR"),
        AssetItem("EU Stocks:AZN", "AZN", "AstraZeneca", AssetCategory.EU_STOCKS, "United Kingdom", "Pharma", 134.50, 0.50, 0.37, market_cap=260e9, dollar_volume=50e6, unit="GBP"),
        AssetItem("EU Stocks:CPG", "CPG", "Compass Group", AssetCategory.EU_STOCKS, "United Kingdom", "Services", 33.60, 0.20, 0.60, market_cap=57e9, dollar_volume=40e6, unit="USD"),
        AssetItem("Asia Stocks:TOYOTA", "TOYOTA", "Toyota Motor", AssetCategory.ASIA_STOCKS, "Japan", "Autos", 3300.0, -33.0, -0.99, market_cap=244e9, dollar_volume=560e6, unit="JPY"),
        AssetItem("Asia Stocks:TSMC", "TSMC", "TSMC (2330.TW)", AssetCategory.ASIA_STOCKS, "Taiwan", "Semis", 2000.0, 40.0, 2.04, market_cap=1.6e12, dollar_volume=4.2e9, unit="TWD"),
        AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Technology", "Semis", 125.53, -20.45, -14.01, market_cap=3.1e12),
    ]
    out = convert_intl_stocks_to_usd(items, {"EUR": 1.10, "GBP": 1.30, "JPY": 0.0065, "TWD": 0.030})
    by_id = {it.id: it for it in out}

    # EU & Asia non-USD stocks convert price & change to USD; pct, mcap, dollar_volume stay exact
    asml = by_id["EU Stocks:ASML"]
    assert asml.unit == "USD"
    assert asml.price == pytest.approx(1320.0)
    assert asml.change == pytest.approx(26.4)
    assert asml.pct_1d == pytest.approx(2.04)
    assert asml.market_cap == pytest.approx(500e9)

    azn = by_id["EU Stocks:AZN"]
    assert azn.unit == "USD"
    assert azn.price == pytest.approx(134.50 * 1.30)
    assert azn.change == pytest.approx(0.50 * 1.30)

    toyota = by_id["Asia Stocks:TOYOTA"]
    assert toyota.unit == "USD"
    assert toyota.price == pytest.approx(3300.0 * 0.0065)
    assert toyota.change == pytest.approx(-33.0 * 0.0065)
    assert toyota.pct_1d == pytest.approx(-0.99)

    tsmc = by_id["Asia Stocks:TSMC"]
    assert tsmc.unit == "USD"
    assert tsmc.price == pytest.approx(60.0)

    # Already-USD EU stock and US stocks are untouched
    assert by_id["EU Stocks:CPG"].price == pytest.approx(33.60)
    assert by_id["EU Stocks:CPG"].unit == "USD"
    assert by_id["Stocks:NVDA"].price == pytest.approx(125.53)


def test_london_pence_prices_match_trading_economics_scale():
    """London shares quote in pence and Trading Economics displays those pence
    figures verbatim. The feed used to divide by 100, so every UK stock showed
    at 1/100 of the quoted price (LLOY 0.9738 instead of 97.38, AZN 139.20
    instead of 13,920.00). Verified against tradingeconomics.com for LLOY,
    HSBA and AZN.
    """

    class _FakeResp:
        status_code = 200

        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    class _FakeYfData:
        def get(self, url, params, timeout=10.0):
            return _FakeResp(
                {
                    "quoteResponse": {
                        "result": [
                            # Lloyds: 97.38 pence on the LSE.
                            {
                                "symbol": "LLOY.L",
                                "currency": "GBp",
                                "regularMarketPrice": 97.38,
                                "regularMarketChange": 1.20,
                                "regularMarketChangePercent": 1.25,
                                "regularMarketVolume": 100_000_000,
                                "marketCap": 60_000_000_000,
                            },
                            {"symbol": "GBPUSD=X", "regularMarketPrice": 1.30},
                        ]
                    }
                }
            )

    specs = [
        IntlStockSpec(
            AssetCategory.EU_STOCKS, "United Kingdom", "LLOY.L", "LLOY",
            "Lloyds Banking", "Banks",
        )
    ]
    items = fetch_intl_stocks_quotes(specs, yf_data=_FakeYfData())
    it = items[0]

    # The quoted pence figure is shown as-is, exactly like Trading Economics.
    assert it.price == pytest.approx(97.38)
    assert it.change == pytest.approx(1.20)
    # ...and the unit says pence, so the number cannot be misread as pounds.
    assert it.unit == "GBp"

    # Dollar volume must still be computed in POUNDS, not pence, or it would
    # come out 100x too large.
    expected_usd_vol = 100_000_000 * 0.9738 * 1.30
    assert it.dollar_volume == pytest.approx(expected_usd_vol)

    # The USD switch converts pence -> pounds -> dollars, not pence -> dollars.
    usd = convert_intl_stocks_to_usd(items, {"GBP": 1.30})
    assert usd[0].unit == "USD"
    assert usd[0].price == pytest.approx(97.38 * 0.01 * 1.30)
