from __future__ import annotations

import asyncio

from scanner.models import AssetCategory
from scanner.te_client import (
    CategoryTab,
    TradingEconomicsClient,
    parse_bonds_records,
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
    for i, cat in enumerate(AssetCategory):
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

    # Uncheck Indexes, Cryptos, Bonds -> keep only Stocks
    asyncio.run(client.close_disabled_tabs({AssetCategory.STOCKS}))

    assert list(client.tabs.keys()) == [AssetCategory.STOCKS]
    assert set(closed) == {"Indexes", "Cryptos", "Bonds"}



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
