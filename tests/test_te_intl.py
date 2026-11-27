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


def test_fetch_markets_runs_concurrently():
    """30 serial market fetches took ~11s per cycle, slower than the 5s poll.
    They are independent HTTP reads, so they run in parallel."""
    import time

    def slow(market, timeout=20.0):
        time.sleep(0.15)
        return parse_te_market(_page([{"ticker": market.country.upper(), "name": "X", "price": 1.0}]), market)

    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(8)]
    t0 = time.perf_counter()
    out = fetch_markets(markets, fetcher=slow)
    elapsed = time.perf_counter() - t0
    assert len(out) == 8
    # Serial would be ~1.2s. Parallel with 8 workers is ~0.15s; allow 0.45s so
    # the assertion also fails if the pool ran fewer than 3 workers (which
    # 0.6s did not catch).
    assert elapsed < 0.45, f"not parallel: {elapsed:.2f}s for 8 x 0.15s fetches"


def test_fetch_markets_preserves_market_order():
    """Results must come back in market order regardless of which HTTP call
    finishes first, so the map layout is deterministic."""
    import random
    import time

    def jittery(market, timeout=20.0):
        time.sleep(random.uniform(0.0, 0.08))
        return parse_te_market(
            _page([{"ticker": market.country.upper(), "name": "X", "price": 1.0}]), market
        )

    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(10)]
    runs = [[i.ticker for i in fetch_markets(markets, fetcher=jittery)] for _ in range(4)]
    assert all(r == runs[0] for r in runs), runs
    assert runs[0] == [f"C{i}" for i in range(10)]


def test_fetch_markets_isolates_a_failing_market():
    def failing(market, timeout=20.0):
        if market.country == "c2":
            raise TimeoutError("boom")
        return parse_te_market(
            _page([{"ticker": market.country.upper(), "name": "X", "price": 1.0}]), market
        )

    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(5)]
    out = fetch_markets(markets, fetcher=failing)
    assert len(out) == 4
    assert not any(i.ticker == "C2" for i in out)


def test_fetch_markets_handles_empty_and_single_inputs():
    assert fetch_markets([]) == []
    solo = TeMarket("solo", "Solo", "EUR", AssetCategory.EU_STOCKS)
    got = fetch_markets(
        [solo],
        fetcher=lambda m, timeout=20.0: parse_te_market(
            _page([{"ticker": "SOLO", "name": "Solo", "price": 2.0}]), m
        ),
    )
    assert [i.ticker for i in got] == ["SOLO"]


def test_fetch_markets_is_bounded_by_the_deadline():
    """A per-request timeout alone is not a bound: with 30 markets and 8 workers
    the worst case is ceil(30/8) waves, which stalled the cycle for 32s (80s at
    the old 20s value) against a 5s poll. The deadline caps the whole batch."""
    import time

    def hang(market, timeout=20.0):
        time.sleep(timeout)
        return []

    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(30)]
    t0 = time.perf_counter()
    out = fetch_markets(markets, fetcher=hang, timeout=8.0, max_workers=8, deadline=0.5)
    elapsed = time.perf_counter() - t0

    assert out == []
    assert elapsed < 1.5, f"deadline not enforced: {elapsed:.2f}s"


def test_fetch_markets_returns_partial_results_when_the_deadline_hits():
    """Markets that finish in time are kept; stragglers are dropped, not fatal."""
    import time

    def mixed(market, timeout=20.0):
        n = int(market.country[1:])
        if n >= 8:
            time.sleep(5.0)
        return parse_te_market(
            _page([{"ticker": market.country.upper(), "name": "X", "price": 1.0}]), market
        )

    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(12)]
    out = fetch_markets(markets, fetcher=mixed, max_workers=8, deadline=1.0)
    tickers = [i.ticker for i in out]
    assert len(out) == 8, tickers
    assert "C0" in tickers and "C11" not in tickers


def test_fetch_markets_tolerates_a_fetcher_returning_the_wrong_type():
    """A fetcher returning None/int must cost one market, not the whole batch."""
    def weird(market, timeout=20.0):
        if market.country == "a":
            return 42
        if market.country == "b":
            return None
        return parse_te_market(
            _page([{"ticker": market.country.upper(), "name": "X", "price": 1.0}]), market
        )

    markets = [TeMarket(c, c, "EUR", AssetCategory.EU_STOCKS) for c in ("a", "b", "c", "d")]
    out = fetch_markets(markets, fetcher=weird, deadline=3.0)
    assert [i.ticker for i in out] == ["C", "D"]


def test_fetch_markets_does_not_leak_threads():
    import threading

    before = threading.active_count()
    markets = [TeMarket(f"c{i}", f"G{i}", "EUR", AssetCategory.EU_STOCKS) for i in range(6)]
    fetch_markets(
        markets,
        fetcher=lambda m, timeout=20.0: parse_te_market(
            _page([{"ticker": m.country.upper(), "name": "X", "price": 1.0}]), m
        ),
        deadline=5.0,
    )
    # Pool threads may still be winding down; they must not accumulate.
    import time
    for _ in range(20):
        if threading.active_count() <= before:
            break
        time.sleep(0.1)
    assert threading.active_count() <= before, threading.active_count()


def test_unknown_currency_is_omitted_not_fabricated_as_one():
    """A 1.0 rate relabels a CNY/IDR/RUB price as USD at 1:1, which is a lie.
    Missing pairs must be absent so the converter leaves the item native."""
    from scanner.intl_stocks import fetch_fx_rates_usd

    # These now HAVE tickers, so they must return real rates, not 1.0.
    rates = fetch_fx_rates_usd({"RUB", "CNY", "IDR", "MYR", "TRY", "ILS", "AED", "NGN"})
    for ccy in ("RUB", "CNY", "IDR", "MYR", "TRY", "ILS", "AED", "NGN"):
        assert ccy in rates, f"{ccy} lost its FX ticker"
        assert rates[ccy] != 1.0, f"{ccy} fabricated as 1.0"
        assert 0 < rates[ccy] < 10000, rates[ccy]
    # A currency with no ticker at all must still be omitted, never 1.0.
    bogus = fetch_fx_rates_usd({"ZZZ"})
    assert "ZZZ" not in bogus


def test_converter_leaves_unconvertible_items_in_their_native_unit():
    """End to end: only pairs we have a rate for may become USD."""
    from scanner.intl_stocks import convert_intl_stocks_to_usd, fetch_fx_rates_usd
    from scanner.models import AssetCategory, AssetItem

    def mk(t, ccy, price):
        return AssetItem(
            id=f"EU Stocks:{t}", ticker=t, name=t, category=AssetCategory.EU_STOCKS,
            group="X", price=price, pct_1d=1.0, unit=ccy, source="TE",
        )

    items = [mk("EURONE", "EUR", 1000.0), mk("ZZZONE", "ZZZ", 1500.0)]
    rates = fetch_fx_rates_usd({"EUR"})
    rates["EUR"] = 1.10  # pin so the assertion is not network dependent
    out = convert_intl_stocks_to_usd(items, rates)

    assert out[0].unit == "USD" and out[0].price == pytest.approx(1100.0)
    # A currency with no rate must NOT be relabelled USD at 1:1.
    assert out[1].unit == "ZZZ"
    assert out[1].price == pytest.approx(1500.0)


def test_yahoo_items_are_tagged_and_the_tag_survives_usd_conversion():
    """Regression: `source` was never set, so the tile badge could never show
    and Yahoo quotes silently claimed to be TE."""
    from scanner.intl_stocks import convert_intl_stocks_to_usd
    from scanner.models import AssetCategory, AssetItem

    yahoo = AssetItem(
        id="Asia Stocks:SAMSUNG", ticker="SAMSUNG", name="Samsung",
        category=AssetCategory.ASIA_STOCKS, group="South Korea",
        price=70000.0, pct_1d=1.0, unit="KRW", source="Yahoo",
    )
    te = AssetItem(
        id="EU Stocks:LLOY", ticker="LLOY", name="Lloyds",
        category=AssetCategory.EU_STOCKS, group="United Kingdom",
        price=96.8, pct_1d=1.0, unit="GBp", source="TE",
    )
    out = convert_intl_stocks_to_usd([yahoo, te], {"KRW": 0.00074, "GBP": 1.31})
    assert out[0].source == "Yahoo", "USD conversion dropped the Yahoo tag"
    assert out[1].source == "TE"


def test_every_te_currency_has_an_fx_ticker():
    """Regression: 9 currencies had no FX ticker at all, so the USD switch
    silently left those countries (Nigeria, China, Indonesia, Malaysia, Turkey,
    Israel, UAE, New Zealand, Russia) in native units."""
    from scanner.intl_stocks import _FX_SPECS
    from scanner.te_intl import ALL_MARKETS

    # "GBp" is pence, not a currency Yahoo quotes; the converter scales it to
    # GBP before converting, so it is deliberately absent from the ticker table.
    required = sorted({m.currency for m in ALL_MARKETS} - {"GBp"})
    missing = [c for c in required if c not in _FX_SPECS]
    assert missing == [], f"currencies with no FX ticker: {missing}"


def test_every_te_currency_converts_to_usd_end_to_end():
    """Every country's stock must become USD, with no currency left native."""
    from scanner.intl_stocks import convert_intl_stocks_to_usd, fetch_fx_rates_usd
    from scanner.models import AssetCategory, AssetItem
    from scanner.te_intl import ALL_MARKETS

    ccys = sorted({m.currency for m in ALL_MARKETS})
    rates = fetch_fx_rates_usd(set(ccys), timeout=20)

    items = []
    for m in ALL_MARKETS:
        items.append(
            AssetItem(
                id=f"{m.category.value}:{m.country}", ticker=m.country[:6].upper(),
                name=m.country, category=m.category, group=m.group,
                price=1000.0, pct_1d=1.0, unit=m.currency, source="TE",
            )
        )
    out = convert_intl_stocks_to_usd(items, rates)
    native = sorted({a.unit for a in out if a.unit != "USD"})
    assert native == [], f"still in native units after USD switch: {native}"
    for a in out:
        assert a.price > 0, a


def test_known_rate_sanity_for_nigeria_and_china():
    """Spot-check two markets that were broken, against published USD rates.

    Trading Economics quotes USD/NGN ~1,360 and USD/CNY ~6.66, so 1 unit of each
    must convert to roughly 1/1360 and 1/6.66 dollars. This pins the direction
    of the conversion, which is easy to get backwards for "units per USD" pairs.
    """
    from scanner.intl_stocks import fetch_fx_rates_usd

    rates = fetch_fx_rates_usd({"NGN", "CNY"}, timeout=20)
    ngn_per_usd = 1.0 / rates["NGN"]
    cny_per_usd = 1.0 / rates["CNY"]
    # Wide bands: the point is direction and magnitude, not a fixed quote.
    assert 900 < ngn_per_usd < 2500, ngn_per_usd
    assert 5.0 < cny_per_usd < 9.0, cny_per_usd


def test_worker_asks_for_fx_for_every_present_currency():
    """Regression: the worker gated the FX fetch on `not live_rates`. The Yahoo
    South-Korea batch always fills live_rates (with its own 8 keys), so the gate
    stayed shut and every TE currency used the hardcoded fallback table - the
    normal path, not an edge case. Mirrors the worker's selection logic.
    """
    from scanner.intl_stocks import INTL_STOCK_CATEGORIES, _FX_SPECS
    from scanner.models import AssetCategory, AssetItem
    from scanner.te_intl import ALL_MARKETS

    # Simulate a snapshot: one item per TE market plus a Yahoo Korea item.
    items = [
        AssetItem(
            id=f"{m.category.value}:{m.country}", ticker=m.country[:6].upper(),
            name=m.country, category=m.category, group=m.group,
            price=100.0, pct_1d=1.0, unit=m.currency, source="TE",
        )
        for m in ALL_MARKETS
    ]
    items.append(
        AssetItem(
            id="Asia Stocks:SAMSUNG", ticker="SAMSUNG", name="Samsung",
            category=AssetCategory.ASIA_STOCKS, group="South Korea",
            price=70000.0, pct_1d=1.0, unit="KRW", source="Yahoo",
        )
    )

    present = {
        (i.unit or "").strip()
        for i in items
        if i.category in INTL_STOCK_CATEGORIES
    }
    wanted = {("GBP" if c == "GBp" else c) for c in present} - {"", "USD"}
    wanted = {c for c in wanted if c in _FX_SPECS}

    # Every TE currency must be requested, not just the ones Yahoo already gave.
    for market in ALL_MARKETS:
        expected = "GBP" if market.currency == "GBp" else market.currency
        assert expected in wanted, (
            f"{market.country} ({market.currency}) never asked for an FX rate"
        )
    assert "KRW" in wanted


def test_pence_scaling_is_case_insensitive():
    """`ccy == "GBp"` was an exact compare against an upper-cased rate key, so a
    producer emitting "GBP" or "gbp" would have skipped the 0.01 and overstated
    UK prices by 100x."""
    from scanner.intl_stocks import convert_intl_stocks_to_usd
    from scanner.models import AssetCategory, AssetItem

    def mk(ccy, price):
        return AssetItem(
            id="EU Stocks:T", ticker="T", name="T",
            category=AssetCategory.EU_STOCKS, group="United Kingdom",
            price=price, pct_1d=1.0, unit=ccy, source="TE",
        )

    rates = {"GBP": 1.31}
    # 1190.7 pence and 11.907 pounds are the same amount of money.
    pence = convert_intl_stocks_to_usd([mk("GBp", 1190.7)], rates)[0]
    pounds = convert_intl_stocks_to_usd([mk("GBP", 11.907)], rates)[0]
    assert pence.price == pytest.approx(pounds.price, abs=0.01)
