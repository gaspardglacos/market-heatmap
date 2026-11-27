from __future__ import annotations

import asyncio

from scanner.models import AssetCategory
from scanner.te_client import (
    CategoryTab,
    EXCLUDED_COMMODITY_GROUPS,
    MAJOR_FOREX_PAIRS,
    TE_CATEGORIES,
    TradingEconomicsClient,
    parse_bonds_records,
    parse_commodities_records,
    parse_currencies_records,
    parse_number,
    parse_treemap_records,
)


def test_parse_number_handles_unicode_minus_commas_and_percent():
    assert parse_number("−3.50%") == -3.50
    assert parse_number("+2.15%") == 2.15
    assert parse_number("71,478.99") == 71478.99
    assert parse_number("$1,234") == 1234.0
    assert parse_number("—") is None
    assert parse_number(None) is None


def test_parse_treemap_records_prefers_live_svg_pct_over_static_d3():
    raw = [
        {
            "group": "Information Technology",
            "subgroup": "Semiconductors",
            "ticker": "NVDA",
            "name": "Nvidia",
            "value": 5_073_772_000_000.0,
            "price": 166.19,
            "change": -7.54,
            "p_change": -4.3401,
            "weekly": -8.4857,
            "monthly": -27.2755,
            "ytd": -10.8901,
            "yoy": -11.0618,
            "live_pct": "-3.87%",
            "title_text": "Nvidia\nValue: 167\nChange: -3.87%\nMonthly: -27.28%\nYTD: -10.89%",
        },
        {
            "group": "Information Technology",
            "subgroup": "Hardware",
            "ticker": "AAPL",
            "name": "Apple",
            "value": 5_144_393_300_000.0,
            "price": 354.88,
            "change": -0.75,
            "p_change": -0.2109,
            "weekly": 3.1118,
            "monthly": 3.9880,
            "ytd": 30.5378,
            "yoy": 30.0165,
            "live_pct": "−0.21%",
            "title_text": "",
        },
    ]

    items = parse_treemap_records(raw, AssetCategory.STOCKS)
    assert len(items) == 2
    nvda = items[0]
    assert nvda.ticker == "NVDA"
    assert nvda.category == AssetCategory.STOCKS
    assert nvda.group == "Information Technology"
    assert nvda.subgroup == "Semiconductors"
    assert nvda.market_cap == 5_073_772_000_000.0
    assert nvda.pct_1d == -3.87
    # Derived live price adjusts from 166.19 (-4.3401%) to ~167.01 (-3.87%)
    assert nvda.price is not None and 166.9 < nvda.price < 167.2
    assert items[1].pct_1d == -0.21


def test_parse_bonds_records_deduplicates_major_table_and_computes_pct_1d():
    raw_tables = [
        {
            "region": "Major10Y",
            "rows": [
                {
                    "symbol": "USGG10YR:IND",
                    "country": "United States",
                    "yield": "5.1340",
                    "chg": "0.1440",
                    "weekly": "0.30%",
                    "monthly": "-0.09%",
                    "ytd": "0.96%",
                    "yoy": "1.01%",
                }
            ],
        },
        {
            "region": "America",
            "rows": [
                {
                    "symbol": "USGG10YR:IND",
                    "country": "United States",
                    "yield": "5.1340",
                    "chg": "0.1440",
                    "weekly": "0.30%",
                    "monthly": "-0.09%",
                    "ytd": "0.96%",
                    "yoy": "1.01%",
                }
            ],
        },
        {
            "region": "Europe",
            "rows": [
                {
                    "symbol": "GDBR10:IND",
                    "country": "Germany",
                    "yield": "3.3573",
                    "chg": "0.0337",
                    "weekly": "0.11%",
                    "monthly": "-0.10%",
                    "ytd": "0.49%",
                    "yoy": "0.67%",
                }
            ],
        },
    ]

    items = parse_bonds_records(raw_tables)
    assert len(items) == 2
    by_name = {i.name: i for i in items}
    assert by_name["United States"].group == "America"
    assert by_name["United States"].ticker == "US 10Y"
    assert by_name["Germany"].group == "Europe"
    assert by_name["Germany"].ticker == "DE 10Y"
    assert abs(by_name["United States"].pct_1d - (0.1440 / (5.1340 - 0.1440) * 100.0)) < 1e-4


def test_close_disabled_tabs_closes_unchecked_categories_immediately():
    client = TradingEconomicsClient()
    closed: list[str] = []

    async def fake_close_tab(tab: CategoryTab) -> None:
        closed.append(tab.category.value)
        client._tabs_by_sid.pop(tab.session_id, None)

    client._close_tab = fake_close_tab  # type: ignore[method-assign]
    for i, cat in enumerate(TE_CATEGORIES):
        tab = CategoryTab(
            category=cat,
            target_id=f"page-{i}",
            session_id=f"sid-{i}",
            created_at=0.0,
            last_heartbeat_at=0.0,
            next_refresh_at=9999.0,
        )
        client.tabs[cat] = tab
        client._tabs_by_sid[tab.session_id] = tab

    # Uncheck all categories except Stocks
    asyncio.run(client.close_disabled_tabs({AssetCategory.STOCKS}))

    assert list(client.tabs.keys()) == [AssetCategory.STOCKS]
    assert set(closed) == {"Indexes", "Cryptos", "Bonds", "Currencies", "Commodities"}



def test_stablecoins_are_dropped_from_crypto_and_only_crypto():
    """USDT and USDC are pegged, so their move is coin-flip noise that still
    occupies a market-cap slice and skews the Cryptos sector average."""
    raw = [
        {"ticker": "BTCUSD", "name": "Bitcoin", "group": "Cryptos", "price": "71000"},
        {"ticker": "USDT", "name": "Tether", "group": "Cryptos", "price": "1.0"},
        {"ticker": "USDC", "name": "USD Coin", "group": "Cryptos", "price": "1.0"},
        {"ticker": "usdt", "name": "Tether lower", "group": "Cryptos", "price": "1.0"},
    ]
    crypto = parse_treemap_records(raw, AssetCategory.CRYPTOS)
    assert [i.ticker for i in crypto] == ["BTCUSD"], [i.ticker for i in crypto]

    # A same-named ticker in another asset class must NOT be filtered.
    stocks = parse_treemap_records(
        [{"ticker": "USDT", "name": "Some Stock", "group": "Energy", "price": "10"}],
        AssetCategory.STOCKS,
    )
    assert [i.ticker for i in stocks] == ["USDT"]

    # And the exclusion list is exactly what was asked for.
    from scanner.te_client import EXCLUDED_CRYPTO_TICKERS

    assert EXCLUDED_CRYPTO_TICKERS == frozenset({"USDT", "USDC"})


def _sample_currency_tables() -> list[dict]:
    return [
        {
            "rows": [
                {"symbol": "EURUSD:CUR", "pair": "EURUSD", "price": "1.10000", "chg": "0.0110", "pct": "1.00%", "weekly": "2.00%", "monthly": "-1.00%", "ytd": "3.00%", "yoy": "4.00%", "url": "/euro-area/currency"},
                {"symbol": "GBPUSD:CUR", "pair": "GBPUSD", "price": "1.30000", "chg": "0.0130", "pct": "1.00%", "weekly": "-1.00%", "monthly": "2.00%", "ytd": "1.00%", "yoy": "2.00%", "url": "/united-kingdom/currency"},
                {"symbol": "AUDUSD:CUR", "pair": "AUDUSD", "price": "0.66000", "chg": "0.0033", "pct": "-0.50%", "weekly": "-2.00%", "monthly": "-3.00%", "ytd": "-1.00%", "yoy": "0.50%", "url": "/australia/currency"},
                {"symbol": "NZDUSD:CUR", "pair": "NZDUSD", "price": "0.55000", "chg": "0.0011", "pct": "-0.20%", "weekly": "-1.00%", "monthly": "-2.00%", "ytd": "-2.50%", "yoy": "-1.00%", "url": "/new-zealand/currency"},
                {"symbol": "USDCAD:CUR", "pair": "USDCAD", "price": "1.40000", "chg": "0.0070", "pct": "0.50%", "weekly": "1.00%", "monthly": "1.50%", "ytd": "2.00%", "yoy": "1.00%", "url": "/canada/currency"},
                {"symbol": "USDCHF:CUR", "pair": "USDCHF", "price": "0.84000", "chg": "0.0042", "pct": "-0.50%", "weekly": "0.20%", "monthly": "1.00%", "ytd": "3.00%", "yoy": "2.00%", "url": "/switzerland/currency"},
                {"symbol": "USDJPY:CUR", "pair": "USDJPY", "price": "150.000", "chg": "3.000", "pct": "2.00%", "weekly": "-1.00%", "monthly": "0.50%", "ytd": "4.00%", "yoy": "5.00%", "url": "/japan/currency"},
                # Non-G8 exotic row should be ignored (map shows only the 28 major G8 pairs)
                {"symbol": "USDMXN:CUR", "pair": "USDMXN", "price": "19.15", "chg": "0.07", "pct": "0.40%", "weekly": "1.0%", "monthly": "2.0%", "ytd": "3.0%", "yoy": "4.0%", "url": "/mexico/currency"},
            ]
        }
    ]


def test_parse_currencies_builds_all_28_major_pairs_with_exact_cross_math():
    items = parse_currencies_records(_sample_currency_tables())
    assert len(items) == 28
    assert len(MAJOR_FOREX_PAIRS) == 28
    by_ticker = {it.ticker: it for it in items}
    assert set(by_ticker.keys()) == {f"{b}{q}" for b, q in MAJOR_FOREX_PAIRS}

    # Grouping: 7 USD Majors + 21 Major Crosses
    usd_majors = [it for it in items if it.group == "USD Majors"]
    crosses = [it for it in items if it.group == "Major Crosses"]
    assert len(usd_majors) == 7
    assert len(crosses) == 21

    # Unsigned Chg magnitude on TE must carry negative sign when %Chg is negative.
    assert by_ticker["AUDUSD"].change == -0.0033
    assert by_ticker["USDCHF"].change == -0.0042
    assert by_ticker["EURUSD"].change == 0.0110

    # EUR/GBP: both EURUSD and GBPUSD +1% 1D -> exact 0.00% cross move.
    eurgbp = by_ticker["EURGBP"]
    assert abs(eurgbp.price - (1.10 / 1.30)) < 1e-9
    assert abs(eurgbp.pct_1d - 0.0) < 1e-9
    assert abs(eurgbp.pct_1w - ((1.02 / 0.99 - 1.0) * 100.0)) < 1e-9
    assert eurgbp.url == "/eurgbp:cur"

    # GBP/JPY: GBPUSD * USDJPY = 1.30 * 150 = 195.0; 1D = (1.01 * 1.02 - 1) * 100 = +3.02%.
    gbpjpy = by_ticker["GBPJPY"]
    assert abs(gbpjpy.price - 195.0) < 1e-9
    assert abs(gbpjpy.pct_1d - 3.02) < 1e-9
    assert gbpjpy.change is not None and gbpjpy.change > 0

    # CAD/CHF: inverted legs -> USDCHF / USDCAD = 0.84 / 1.40 = 0.60; 1D = (0.995 / 1.005 - 1)*100.
    cadchf = by_ticker["CADCHF"]
    assert abs(cadchf.price - 0.60) < 1e-9
    assert abs(cadchf.pct_1d - ((0.995 / 1.005 - 1.0) * 100.0)) < 1e-9

    # Exotics excluded; every emitted item has a real URL and None market_cap.
    assert "USDMXN" not in by_ticker
    assert all(it.market_cap is None and it.url for it in items)


def test_parse_currencies_handles_missing_leg_gracefully():
    tables = _sample_currency_tables()
    tables[0]["rows"] = [r for r in tables[0]["rows"] if r["pair"] != "USDJPY"]
    items = parse_currencies_records(tables)
    # 7 remaining G8 currencies -> C(7, 2) = 21 pairs, none mentioning JPY.
    assert len(items) == 21
    assert all("JPY" not in it.ticker for it in items)


def test_parse_currencies_guards_corrupt_pct_and_overflow():
    import math

    tables = [
        {
            "rows": [
                # pct_1d = -150% with no chg must not produce a flipped positive change
                {"symbol": "EURUSD:CUR", "pair": "EURUSD", "price": "1.10", "chg": "", "pct": "-150%"},
                # Extreme overflow price against tiny leg must not leak inf into AssetItem
                {"symbol": "GBPUSD:CUR", "pair": "GBPUSD", "price": "1e300", "chg": "0", "pct": "0%"},
                {"symbol": "USDJPY:CUR", "pair": "USDJPY", "price": "1e300", "chg": "0", "pct": "0%"},
            ]
        }
    ]
    items = parse_currencies_records(tables)
    by_t = {it.ticker: it for it in items}
    assert by_t["EURUSD"].change is None
    assert "GBPJPY" not in by_t  # 1e300 * 1e300 overflows -> dropped, not inf
    for it in items:
        assert it.price is not None and math.isfinite(it.price)
        if it.change is not None:
            assert math.isfinite(it.change)


def test_parse_commodities_parses_physical_groups_signs_chg_and_skips_index_electricity():
    raw_tables = [
        {
            "group": "Energy",
            "rows": [
                {
                    "symbol": "CL1:COM",
                    "name": "Crude Oil",
                    "unit": "USD/Bbl",
                    "price": "83.410",
                    "chg": "0.970",
                    "pct": "1.18%",
                    "weekly": "-5.82%",
                    "monthly": "-14.14%",
                    "ytd": "45.26%",
                    "yoy": "43.66%",
                    "url": "/commodity/crude-oil",
                },
                {
                    "symbol": "HO1:COM",
                    "name": "Heating Oil",
                    "unit": "USD/Gal",
                    "price": "3.9216",
                    "chg": "0.0298",
                    "pct": "-0.75%",
                    "weekly": "-7.91%",
                    "monthly": "-17.67%",
                    "ytd": "84.85%",
                    "yoy": "59.65%",
                    "url": "/commodity/heating-oil",
                },
                # Duplicate symbol must be ignored
                {
                    "symbol": "CL1:COM",
                    "name": "Crude Oil",
                    "unit": "USD/Bbl",
                    "price": "83.410",
                    "chg": "0.970",
                    "pct": "1.18%",
                    "url": "/commodity/crude-oil",
                },
            ],
        },
        {
            "group": "Metals",
            "rows": [
                {
                    "symbol": "XAUUSD:CUR",
                    "name": "Gold",
                    "unit": "USD/t.oz",
                    "price": "3535.00",
                    "chg": "91.07",
                    "pct": "-2.51%",
                    "weekly": "-8.93%",
                    "monthly": "-14.64%",
                    "ytd": "-18.17%",
                    "yoy": "-12.97%",
                    "url": "/commodity/gold",
                },
                # Corrupt price / non-finite values guarded cleanly
                {
                    "symbol": "BAD:COM",
                    "name": "Corrupt",
                    "unit": "USD/T",
                    "price": "NaN",
                    "chg": "1.0",
                    "pct": "1.0%",
                },
            ],
        },
        {
            "group": "Index",
            "rows": [
                {
                    "symbol": "CRYTR:IND",
                    "name": "CRB Index",
                    "unit": "Index Points",
                    "price": "479.40",
                    "chg": "2.28",
                    "pct": "-0.47%",
                    "url": "/commodity/crb",
                }
            ],
        },
        {
            "group": "Electricity",
            "rows": [
                {
                    "symbol": "ESPELEPRI:COM",
                    "name": "Spain",
                    "unit": "EUR/MWh",
                    "price": "141.71",
                    "chg": "109.03",
                    "pct": "333.63%",
                    "url": "/spain/electricity-price",
                }
            ],
        },
    ]

    assert EXCLUDED_COMMODITY_GROUPS == frozenset({"index", "electricity"})
    items = parse_commodities_records(raw_tables)
    assert len(items) == 3
    by_ticker = {it.ticker: it for it in items}
    assert set(by_ticker.keys()) == {"WTI", "HEATOIL", "GOLD"}

    wti = by_ticker["WTI"]
    assert wti.category is AssetCategory.COMMODITIES
    assert wti.group == "Energy & Fuels"
    assert wti.subgroup == ""
    assert wti.unit == "USD/Bbl"
    assert wti.price == 83.41
    assert wti.change == 0.97
    assert wti.pct_1d == 1.18
    assert wti.market_cap is None
    assert wti.url == "/commodity/crude-oil"

    # Unsigned TE Chg magnitude carries negative sign when %Chg < 0
    assert by_ticker["GOLD"].change == -91.07
    assert by_ticker["HEATOIL"].change == -0.0298
    assert by_ticker["GOLD"].unit == "USD/t.oz"


def test_parse_commodities_edge_cases_and_fallback_tickers():
    import math
    from scanner.models import FilterState, filter_assets

    raw_tables = [
        {
            "group": "   ",  # whitespace-only falls back to "Commodities"
            "rows": [
                # Missing chg derived from price and pct_1d
                {"symbol": "RARE:COM", "name": "Iron - Ore X", "unit": "USD/T", "price": "105.0", "chg": "", "pct": "5.0%"},
                # Case-insensitive duplicate symbol must be dropped
                {"symbol": "rare:com", "name": "Iron - Ore X Dup", "unit": "USD/T", "price": "105.0", "chg": "", "pct": "5.0%"},
                # Corrupt pct_1d <= -100% with no chg -> change is None (no sign flip)
                {"symbol": "CRASH:COM", "name": "Long Unmapped Commodity", "unit": "EUR/T", "price": "10.0", "chg": "", "pct": "-150%"},
                # Zero/negative/inf prices dropped
                {"symbol": "ZERO:COM", "name": "Zero", "price": "0", "pct": "0%"},
                {"symbol": "INF:COM", "name": "Inf", "price": "inf", "pct": "1%"},
                # Missing symbol uses lowercase name key; short name keeps clean uppercase ticker
                {"symbol": "", "name": "Bauxite", "unit": "USD/T", "price": "50.0", "chg": "0", "pct": "0.00%"},
            ],
        }
    ]
    items = parse_commodities_records(raw_tables)
    assert len(items) == 3
    assert all(it.group == "Commodities" for it in items)
    by_t = {it.ticker: it for it in items}
    assert set(by_t.keys()) == {"RARE", "CRASH", "BAUXITE"}
    assert abs((by_t["RARE"].change or 0.0) - 5.0) < 1e-6
    assert by_t["CRASH"].change is None
    assert all(it.price is not None and math.isfinite(it.price) for it in items)

    # Searching "USD" must NOT match commodities solely because their unit is USD/T
    filtered = filter_assets(items, FilterState(search_query="USD"))
    assert filtered == []


def test_parse_treemap_uses_live_title_price_across_session_boundary_and_preserves_static_decimals():
    """Regression: TE's Socket.IO TE_UpdateTreeMap writes live match.io.p into
    <title> 'Value: ...' without updating g.__data__.data. Across a session
    boundary (Friday close in d3, Monday live quote in <title>), dividing d3_price
    by (1 + d3_pct_1d) recovered Thursday's close and produced a wildly wrong price.
    """
    raw = [
        # 1. Cross-session live NVDA tick: Friday close 125.53 (-14.01%), Monday live 136.12 (+8.44%)
        {
            "group": "Information Technology",
            "subgroup": "Semiconductors",
            "ticker": "NVDA",
            "name": "Nvidia",
            "value": 3.76e12,
            "price": 125.53,
            "change": -20.45,
            "p_change": -14.0088,
            "live_pct": "8.44%",
            "title_text": "Nvidia\nValue: 136.12\nChange: 8.44%\nMonthly: -43.45%\nYTD: -32.69%",
        },
        # 2. Static pre-tick AAPL: integer-rounded D3 title "343" must keep exact d3_price 342.56
        {
            "group": "Information Technology",
            "subgroup": "Hardware",
            "ticker": "AAPL",
            "name": "Apple",
            "value": 5.14e12,
            "price": 342.56,
            "change": -6.65,
            "p_change": -1.9043,
            "live_pct": "−1.90%",
            "title_text": "Apple\nValue: 343\nChange: -1.90%\nMonthly: -0.42%\nYTD: 26.01%",
        },
        # 3. Live ETHUSD price tick where rounded % stayed equal (0.32% -> 0.32%)
        {
            "group": "Cryptos",
            "ticker": "ETHUSD",
            "name": "Ether",
            "value": 2.74e11,
            "price": 1725.24351,
            "change": 5.5108,
            "p_change": 0.32,
            "live_pct": "0.32%",
            "title_text": "Ether\nValue: 1725.25916\nChange: 0.32%",
        },
        # 4. Static pre-tick BTCUSD: comma-formatted D3 title "61,338" keeps exact d3_price 61338.23
        {
            "group": "Cryptos",
            "ticker": "BTCUSD",
            "name": "Bitcoin",
            "value": 1.23e12,
            "price": 61338.23,
            "change": 251.86,
            "p_change": 0.41,
            "live_pct": "0.41%",
            "title_text": "Bitcoin\nValue: 61,338\nChange: 0.41%",
        },
    ]

    stocks = parse_treemap_records(raw[:2], AssetCategory.STOCKS)
    nvda, aapl = stocks[0], stocks[1]
    assert nvda.price == 136.12
    assert nvda.pct_1d == 8.44
    assert nvda.change is not None and abs(nvda.change - (136.12 - 136.12 / 1.0844)) < 1e-4
    assert aapl.price == 342.56
    assert aapl.change == -6.65

    cryptos = parse_treemap_records(raw[2:], AssetCategory.CRYPTOS)
    eth, btc = cryptos[0], cryptos[1]
    assert eth.price == 1725.25916
    assert btc.price == 61338.23


def test_parse_bonds_negative_signed_chg_produces_negative_pct_1d():
    raw_tables = [
        {
            "region": "Europe",
            "rows": [
                {
                    "symbol": "GUKG10:IND",
                    "country": "United Kingdom",
                    "yield": "5.2267",
                    "chg": "-0.0160",
                    "weekly": "-0.12%",
                    "monthly": "-0.12%",
                    "ytd": "0.75%",
                    "yoy": "0.69%",
                }
            ],
        }
    ]
    items = parse_bonds_records(raw_tables)
    assert len(items) == 1
    uk = items[0]
    assert uk.change == -0.0160
    assert uk.pct_1d is not None and uk.pct_1d < 0
    assert abs(uk.pct_1d - (-0.0160 / (5.2267 + 0.0160) * 100.0)) < 1e-4


def test_parse_bonds_negative_yield_pct_keeps_the_change_sign():
    """B5 regression: with a negative prev yield, chg/prev flips the sign of
    pct_1d - a RISING negative yield rendered red and a falling one green.
    The percent must carry the sign of the move, not of prev.
    """
    raw_tables = [
        {
            "region": "Major 10Y",
            "rows": [
                {
                    "symbol": "GJGB10:IND",
                    "country": "Japan",
                    "yield": "-0.10",
                    "chg": "+0.01",
                    "weekly": "",
                    "monthly": "",
                    "ytd": "",
                    "yoy": "",
                },
                {
                    "symbol": "GSWISS10:IND",
                    "country": "Switzerland",
                    "yield": "-0.05",
                    "chg": "-0.01",
                    "weekly": "",
                    "monthly": "",
                    "ytd": "",
                    "yoy": "",
                },
            ],
        }
    ]
    items = parse_bonds_records(raw_tables)
    by_name = {i.name: i for i in items}
    # Japan's yield ROSE 1bp from -0.11 to -0.10: pct must be positive.
    assert by_name["Japan"].pct_1d is not None and by_name["Japan"].pct_1d > 0
    # Switzerland's yield FELL 1bp: pct must be negative.
    assert by_name["Switzerland"].pct_1d is not None and by_name["Switzerland"].pct_1d < 0


def test_parse_bonds_near_zero_prev_yield_is_not_a_200_percent_move():
    """A prev close within a rounding whisker of zero must not explode the
    displayed percent to +/-200%; treat it as unknown instead.
    """
    raw_tables = [
        {
            "region": "Major 10Y",
            "rows": [
                {
                    "symbol": "GZERO10:IND",
                    "country": "ZeroLand",
                    "yield": "0.005",
                    "chg": "+0.010",
                    "weekly": "",
                    "monthly": "",
                    "ytd": "",
                    "yoy": "",
                }
            ],
        }
    ]
    items = parse_bonds_records(raw_tables)
    assert items[0].pct_1d is None

