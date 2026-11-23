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
        def get(self, url: str, params: dict) -> _FakeResp:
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
                                "marketCap": 200_000_000_000,
                            },
                            {
                                "symbol": "ASML.AS",
                                "currency": "EUR",
                                "regularMarketPrice": 1200.0,
                                "regularMarketChange": 24.0,
                                "regularMarketChangePercent": 2.04,
                                "regularMarketVolume": 500_000,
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
                            # Live FX rates
                            {"symbol": "GBPUSD=X", "regularMarketPrice": 1.30},
                            {"symbol": "EURUSD=X", "regularMarketPrice": 1.10},
                            {"symbol": "TWDUSD=X", "regularMarketPrice": 0.030},
                            {"symbol": "JPYUSD=X", "regularMarketPrice": 0.0065},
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

    # AZN.L: GBp -> GBP normalized for display & dollar volume; marketCap converted from GBP -> USD
    azn = by_tk["AZN"]
    assert azn.unit == "GBP"
    assert azn.price == pytest.approx(134.50)
    assert azn.change == pytest.approx(0.50)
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
