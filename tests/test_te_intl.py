"""Tests for the Trading Economics international shares feed."""

from __future__ import annotations

import json

import pytest

from scanner.models import AssetCategory
from scanner.te_intl import (
    ALL_MARKETS,
    ASIA_MARKETS,
    EU_MARKETS,
    TE_UNCOVERED_YAHOO_GROUPS,
    TeMarket,
    fetch_markets,
    markets_for_categories,
    parse_te_market,
)


def _page(leaves: list[dict], sectors: dict[str, list[dict]] | None = None) -> str:
    """Build a TE-shaped page: root > sector > sub > leaf."""
    sectors = sectors or {"Financials": leaves}
    children = []
    for sector, sub_leaves in sectors.items():
        children.append(
            {
                "name": sector,
                "children": [
                    {
                        "name": "Banking",
                        "children": sub_leaves,
                    }
                ],
            }
        )
    root = {"name": "_root_", "children": children}
    return "<html><script>const data = " + json.dumps(root) + ";</script></html>"


UK = TeMarket("united-kingdom", "United Kingdom", "GBp", AssetCategory.EU_STOCKS)


def test_london_price_is_pence_verbatim_and_marked_as_te():
    """TE quotes London in pence (LLOY 96.8) and the feed must show that same
    number; it used to be divided by 100 so every UK stock was 1/100th."""
    leaf = {
        "ticker": "LLOY",
        "name": "Lloyds Banking",
        "price": 96.8,
        "change": 0.62,
        "p_change": 0.64,
        "weekly": 1.2,
        "monthly": 6.3,
        "ytd": 20.1,
        "yoy": 1.25,
        "value": 81_551_721_491.0,
        "url": "/lloy:ln",
    }
    items = parse_te_market(_page([leaf]), UK)
    assert len(items) == 1
    it = items[0]
    assert it.price == pytest.approx(96.8)
    assert it.unit == "GBp"
    assert it.pct_1d == pytest.approx(0.64)
    assert it.group == "United Kingdom"
    assert "Financials" in it.subgroup
    assert it.source == "TE"
    assert it.url == "https://tradingeconomics.com/lloy:ln"


def test_group_is_the_country_not_te_sector():
    """TE groups by sector; the app groups by country, so the tab shows
    France/Germany/etc rather than Financials/Energy."""
    leaf = {"ticker": "SAP", "name": "SAP", "price": 194.0, "p_change": 1.0, "value": 2e11}
    de = TeMarket("germany", "Germany", "EUR", AssetCategory.EU_STOCKS)
    items = parse_te_market(_page([leaf], {"Technology": [leaf]}), de)
    assert items[0].group == "Germany"
    assert "Technology" in items[0].subgroup


def test_market_cap_is_used_verbatim_because_te_reports_usd():
    """Verified against HSBC's cross-listing: TE's `value` is already USD, so
    converting it again would be wrong."""
    leaf = {"ticker": "HSBA", "name": "HSBC", "price": 1267.0, "p_change": 1.7, "value": 324_104_797_445.0}
    items = parse_te_market(_page([leaf]), UK)
    assert items[0].market_cap == pytest.approx(324_104_797_445.0)


def test_bad_rows_are_skipped_not_fatal():
    leaves = [
        {"ticker": "", "name": "no ticker", "price": 10.0},
        {"ticker": "BAD", "name": "no price", "price": None},
        {"ticker": "NEG", "name": "negative", "price": -5.0},
        {"ticker": "OK", "name": "fine", "price": 12.5, "p_change": 1.0},
    ]
    items = parse_te_market(_page(leaves), UK)
    assert [i.ticker for i in items] == ["OK"]


def test_page_without_treemap_yields_nothing():
    assert parse_te_market("<html>no data here</html>", UK) == []


def test_duplicate_tickers_within_a_market_are_deduped():
    leaf = {"ticker": "DUP", "name": "Dup", "price": 1.0, "p_change": 0.0}
    items = parse_te_market(_page([leaf, dict(leaf)]), UK)
    assert len(items) == 1


def test_markets_for_categories_filters_by_category():
    eu = markets_for_categories({AssetCategory.EU_STOCKS})
    assert eu and all(m.category is AssetCategory.EU_STOCKS for m in eu)
    both = markets_for_categories({AssetCategory.EU_STOCKS, AssetCategory.ASIA_STOCKS})
    assert len(both) == len(EU_MARKETS) + len(ASIA_MARKETS)
    assert markets_for_categories({AssetCategory.CRYPTOS}) == []


def test_every_market_is_well_formed():
    keys = set()
    for m in ALL_MARKETS:
        assert m.country and "/" not in m.country
        assert m.group and m.currency
        key = (m.category, m.country)
        assert key not in keys, f"duplicate market {key}"
        keys.add(key)


def test_one_failing_market_does_not_kill_the_cycle():
    """A single market timing out must not blank the whole tab."""
    good = {"ticker": "OK", "name": "Fine", "price": 10.0, "p_change": 1.0}

    def fetcher(market, timeout=20.0):
        if market.country == "france":
            raise TimeoutError("boom")
        return parse_te_market(_page([good]), market)

    out = fetch_markets(
        [TeMarket("france", "France", "EUR", AssetCategory.EU_STOCKS),
         TeMarket("germany", "Germany", "EUR", AssetCategory.EU_STOCKS)],
        fetcher=fetcher,
    )
    assert len(out) == 1
    assert out[0].group == "Germany"


def test_yahoo_fallback_list_is_explicit_and_small():
    """Only markets TE genuinely has no treemap for may use Yahoo."""
    assert "South Korea" in TE_UNCOVERED_YAHOO_GROUPS
    # Every TE-covered market must NOT be in the fallback list.
    for m in ALL_MARKETS:
        assert m.group not in TE_UNCOVERED_YAHOO_GROUPS
