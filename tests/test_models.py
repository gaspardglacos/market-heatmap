from __future__ import annotations

from scanner.models import (
    AssetCategory,
    AssetItem,
    FilterState,
    SizeMode,
    Timeframe,
    apply_pins,
    asset_page_url,
    change_to_rgb,
    color_stops,
    compute_top_movers,
    filter_assets,
    format_market_cap,
    format_pct,
    format_price,
    toggle_pinned_group,
)


def make_item(
    ticker: str = "AAPL",
    name: str = "Apple",
    category: AssetCategory = AssetCategory.STOCKS,
    group: str = "Information Technology",
    subgroup: str = "Hardware",
    price: float | None = 200.0,
    change: float | None = 2.0,
    pct_1d: float | None = 1.0,
    pct_1w: float | None = 2.0,
    pct_1m: float | None = 3.0,
    pct_ytd: float | None = 10.0,
    pct_yoy: float | None = 15.0,
    market_cap: float | None = 3_000_000_000_000.0,
    url: str = "",
) -> AssetItem:
    return AssetItem(
        id=f"{category.value}:{ticker}",
        ticker=ticker,
        name=name,
        category=category,
        group=group,
        subgroup=subgroup,
        price=price,
        change=change,
        pct_1d=pct_1d,
        pct_1w=pct_1w,
        pct_1m=pct_1m,
        pct_ytd=pct_ytd,
        pct_yoy=pct_yoy,
        market_cap=market_cap,
        url=url,
    )


def test_asset_item_pct_for_timeframe():
    item = make_item(pct_1d=1.1, pct_1w=-2.2, pct_1m=3.3, pct_ytd=4.4, pct_yoy=-5.5)
    assert item.pct_for(Timeframe.D1) == 1.1
    assert item.pct_for(Timeframe.W1) == -2.2
    assert item.pct_for(Timeframe.M1) == 3.3
    assert item.pct_for(Timeframe.YTD) == 4.4
    assert item.pct_for(Timeframe.YOY) == -5.5


def test_color_gradient_stops_and_clamping():
    neutral = change_to_rgb(0.0, AssetCategory.STOCKS, Timeframe.D1)
    pos_1 = change_to_rgb(1.0, AssetCategory.STOCKS, Timeframe.D1)
    pos_3 = change_to_rgb(3.0, AssetCategory.STOCKS, Timeframe.D1)
    pos_10 = change_to_rgb(10.0, AssetCategory.STOCKS, Timeframe.D1)
    neg_3 = change_to_rgb(-3.0, AssetCategory.STOCKS, Timeframe.D1)
    neg_10 = change_to_rgb(-10.0, AssetCategory.STOCKS, Timeframe.D1)

    # Neutral is dark slate; +3% has dominant green; -3% has dominant red; clamped beyond ±3%
    assert pos_3[1] > pos_1[1] > neutral[1]
    assert pos_3[1] > pos_3[0] and pos_3[1] > pos_3[2]
    assert neg_3[0] > neg_3[1] and neg_3[0] > neg_3[2]
    assert pos_10 == pos_3
    assert neg_10 == neg_3


def test_bond_color_scaling_is_more_sensitive_on_1d():
    stock_rgb = change_to_rgb(0.5, AssetCategory.STOCKS, Timeframe.D1)
    bond_rgb = change_to_rgb(0.5, AssetCategory.BONDS, Timeframe.D1)
    neutral = change_to_rgb(0.0, AssetCategory.BONDS, Timeframe.D1)
    # 0.5% move on a Bond saturates green noticeably more than 0.5% on a Stock
    assert (bond_rgb[1] - neutral[1]) > (stock_rgb[1] - neutral[1])


def test_timeframe_color_scale_regression_1d():
    # Exact 1D anchors (legacy fixed ±3% window, current warm-neutral palette)
    assert change_to_rgb(1.0, AssetCategory.STOCKS, Timeframe.D1) == (42, 112, 64)
    assert change_to_rgb(3.0, AssetCategory.STOCKS, Timeframe.D1) == (32, 200, 88)
    assert change_to_rgb(-3.0, AssetCategory.STOCKS, Timeframe.D1) == (221, 45, 45)


def test_negative_ramp_has_no_purple_cast():
    """Regression: the dark red stop must stay red, not drift mauve.

    The old ramp mixed a blue-heavy dark red (#8b444e, b=78) with a blue-grey
    neutral (#414554, b>g), so a small negative move rendered purple. The
    neutral stop is now exactly r=g=b and the red stops are r>g=b, so no
    negative step can pick up a blue cast.
    """
    for pct in (-0.1, -0.5, -1.0, -1.5, -2.0, -2.5, -3.0):
        r, g, b = change_to_rgb(pct, AssetCategory.STOCKS, Timeframe.D1)
        assert r > g, f"{pct}% is not red-dominant: {(r, g, b)}"
        assert b == g, f"{pct}% picks up a blue cast: {(r, g, b)}"

    # A dead-flat tile is a true neutral grey, not a blue-tinted charcoal.
    neutral = change_to_rgb(0.0, AssetCategory.STOCKS, Timeframe.D1)
    assert neutral[0] == neutral[1] == neutral[2]


def test_longer_timeframes_widen_the_saturation_window():
    d1_10 = change_to_rgb(10.0, AssetCategory.STOCKS, Timeframe.D1)
    ytd_1 = change_to_rgb(1.0, AssetCategory.STOCKS, Timeframe.YTD)
    ytd_10 = change_to_rgb(10.0, AssetCategory.STOCKS, Timeframe.YTD)
    ytd_25 = change_to_rgb(25.0, AssetCategory.STOCKS, Timeframe.YTD)
    ytd_40 = change_to_rgb(40.0, AssetCategory.STOCKS, Timeframe.YTD)

    # A +10% YTD move is mid-green, not saturated bright green
    assert ytd_10[1] > ytd_1[1]
    assert ytd_10 != d1_10  # same % reads calmer on the longer timeframe
    assert ytd_10 != (32, 200, 88)
    # ±25% is exactly full saturation on YTD, clamped beyond
    assert ytd_25 == (32, 200, 88)
    assert ytd_40 == ytd_25
    assert change_to_rgb(-25.0, AssetCategory.STOCKS, Timeframe.YTD) == (221, 45, 45)


def test_w1_m1_yoy_windows_saturate_at_their_scale():
    for tf, edge in ((Timeframe.W1, 8.0), (Timeframe.M1, 15.0), (Timeframe.YOY, 35.0)):
        assert change_to_rgb(edge, AssetCategory.STOCKS, tf) == (32, 200, 88)
        assert change_to_rgb(-edge, AssetCategory.STOCKS, tf) == (221, 45, 45)


def test_bond_sensitivity_survives_timeframe_scaling():
    # Bonds keep their ×1.5 boost on W1: they saturate before stocks do
    assert change_to_rgb(5.5, AssetCategory.BONDS, Timeframe.W1) == (32, 200, 88)
    assert change_to_rgb(5.5, AssetCategory.STOCKS, Timeframe.W1) != (32, 200, 88)


def test_compute_top_movers_orders_and_excludes_none():
    items = [
        make_item("AAA", pct_1d=2.0),
        make_item("BBB", pct_1d=5.0),
        make_item("CCC", pct_1d=-1.5),
        make_item("DDD", pct_1d=-4.0),
        make_item("EEE", pct_1d=None),  # no 1D data -> excluded
        make_item("FFF", pct_1d=0.25),
    ]
    gainers, losers = compute_top_movers(items, Timeframe.D1, n=3)
    assert [i.ticker for i in gainers] == ["BBB", "AAA", "FFF"]
    # Worst-3 by pct: even a mild gainer outranks a strong one
    assert [i.ticker for i in losers] == ["DDD", "CCC", "FFF"]


def test_compute_top_movers_ties_break_by_ticker_and_small_n():
    items = [
        make_item("ZED", pct_1d=3.0),
        make_item("ABE", pct_1d=3.0),
        make_item("MID", pct_1d=-2.0),
        make_item("BAD", pct_1d=-2.0),
    ]
    gainers, losers = compute_top_movers(items, Timeframe.D1, n=2)
    # Ties on equal pct resolve deterministically by ticker
    assert [i.ticker for i in gainers] == ["ABE", "ZED"]
    assert [i.ticker for i in losers] == ["BAD", "MID"]

    # n larger than the scored set returns everything, still ordered
    gainers_all, losers_all = compute_top_movers(items, Timeframe.D1, n=10)
    assert len(gainers_all) == 4 and len(losers_all) == 4
    assert gainers_all[0].ticker == "ABE" and losers_all[0].ticker == "BAD"


def test_filter_assets_by_category_group_and_query():
    items = [
        make_item("NVDA", "Nvidia", AssetCategory.STOCKS, "Information Technology", "Semiconductors"),
        make_item("JPM", "JPMorgan", AssetCategory.STOCKS, "Financials", "Banks"),
        make_item("BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos", ""),
        make_item("US10Y", "United States 10Y", AssetCategory.BONDS, "America", ""),
        make_item("US500", "US Index 500", AssetCategory.INDEXES, "America", ""),
    ]

    # Hide cryptos and bonds
    state = FilterState(
        enabled_categories={AssetCategory.STOCKS, AssetCategory.INDEXES},
    )
    res = filter_assets(items, state)
    assert [i.ticker for i in res] == ["NVDA", "JPM", "US500"]

    # Exclude Financials group
    state2 = FilterState(
        enabled_categories={AssetCategory.STOCKS},
        excluded_groups={"Financials"},
    )
    assert [i.ticker for i in filter_assets(items, state2)] == ["NVDA"]

    # Search by substring (ticker or name, case-insensitive)
    state3 = FilterState(
        enabled_categories=set(AssetCategory),
        search_query="bitc",
    )
    assert [i.ticker for i in filter_assets(items, state3)] == ["BTCUSD"]


def _pin_items():
    return [
        make_item("NVDA", "Nvidia", AssetCategory.STOCKS, "Information Technology", "Semis"),
        make_item("AAPL", "Apple", AssetCategory.STOCKS, "Information Technology", "Hardware"),
        make_item("JPM", "JPMorgan", AssetCategory.STOCKS, "Financials", "Banks"),
        make_item("US500", "US Index 500", AssetCategory.INDEXES, "America", ""),
        make_item("DE40", "Germany 40", AssetCategory.INDEXES, "Europe", ""),
    ]


def test_toggle_pinned_group_pins_and_unpins():
    state = FilterState()
    toggle_pinned_group(state, AssetCategory.STOCKS, "Information Technology")
    assert state.pinned_groups == {AssetCategory.STOCKS: "Information Technology"}

    # Toggling the same group again clears the pin.
    toggle_pinned_group(state, AssetCategory.STOCKS, "Information Technology")
    assert state.pinned_groups == {}


def test_pinning_one_group_per_category_replaces_the_previous():
    state = FilterState()
    toggle_pinned_group(state, AssetCategory.STOCKS, "Information Technology")
    toggle_pinned_group(state, AssetCategory.STOCKS, "Financials")
    assert state.pinned_groups == {AssetCategory.STOCKS: "Financials"}


def test_pins_are_independent_across_categories():
    state = FilterState()
    toggle_pinned_group(state, AssetCategory.STOCKS, "Information Technology")
    toggle_pinned_group(state, AssetCategory.INDEXES, "Europe")
    assert state.pinned_groups == {
        AssetCategory.STOCKS: "Information Technology",
        AssetCategory.INDEXES: "Europe",
    }

    items = _pin_items()
    out = filter_assets(items, state)
    # Only the pinned group of each pinned class survives; unpinned classes keep all.
    assert [i.ticker for i in out] == ["NVDA", "AAPL", "DE40"]


def test_pin_filters_within_its_category_only():
    state = FilterState(pinned_groups={AssetCategory.STOCKS: "Information Technology"})
    out = filter_assets(_pin_items(), state)
    assert {i.ticker for i in out} == {"NVDA", "AAPL", "US500", "DE40"}


def test_pin_overrides_group_exclusion():
    # A stale MAP FILTER exclusion must not hide the group the user just pinned.
    state = FilterState(
        pinned_groups={AssetCategory.STOCKS: "Information Technology"},
        excluded_groups={"Information Technology"},
    )
    out = filter_assets(_pin_items(), state)
    assert {i.ticker for i in out if i.category is AssetCategory.STOCKS} == {"NVDA", "AAPL"}


def test_apply_pins_is_a_noop_without_pins():
    items = _pin_items()
    assert apply_pins(items, FilterState()) == items


def test_pin_still_respects_category_visibility_and_search():
    state = FilterState(
        pinned_groups={AssetCategory.STOCKS: "Information Technology"},
        enabled_categories={AssetCategory.INDEXES},
    )
    # Stocks are disabled, so the pin has nothing to show.
    assert [i.ticker for i in filter_assets(_pin_items(), state)] == ["US500", "DE40"]

    state2 = FilterState(
        pinned_groups={AssetCategory.STOCKS: "Information Technology"},
        search_query="aapl",
    )
    assert [i.ticker for i in filter_assets(_pin_items(), state2)] == ["AAPL"]


def test_formatting_helpers():
    assert format_pct(2.345) == "+2.35%"
    assert format_pct(-0.4) == "-0.40%"
    assert format_pct(None) == "—"

    assert format_market_cap(5_144_393_300_000) == "$5.14T"
    assert format_market_cap(48_147_000_000) == "$48.1B"
    assert format_market_cap(850_000_000) == "$850M"
    assert format_market_cap(None) == "—"

    assert format_price(71478.99) == "71,478.99"
    assert format_price(0.17341) == "0.1734"
    assert format_price(None) == "—"


def test_asset_page_url_builds_absolute_links_from_real_paths():
    # Paths exactly as the Trading Economics pages expose them.
    stock = make_item(url="/nvda:us")
    assert asset_page_url(stock) == "https://tradingeconomics.com/nvda:us"

    index = make_item(url="/united-states/stock-market")
    assert asset_page_url(index) == "https://tradingeconomics.com/united-states/stock-market"

    bond = make_item(url="/united-states/government-bond-yield")
    assert asset_page_url(bond) == "https://tradingeconomics.com/united-states/government-bond-yield"


def test_asset_page_url_tolerates_missing_slash_and_absolute_urls():
    assert asset_page_url(make_item(url="nvda:us")) == "https://tradingeconomics.com/nvda:us"
    # An absolute URL is passed through untouched.
    absolute = "https://tradingeconomics.com/x"
    assert asset_page_url(make_item(url=absolute)) == absolute


def test_asset_page_url_returns_none_when_no_link_was_published():
    assert asset_page_url(make_item(url="")) is None
    assert asset_page_url(make_item(url="   ")) is None


def test_currency_color_scaling_and_price_formatting():
    # 1D saturates at ±1.0% (3x sensitivity) so typical FX swings read clearly.
    fx_full_green = change_to_rgb(1.0, AssetCategory.CURRENCIES, Timeframe.D1)
    stock_full_green = change_to_rgb(3.0, AssetCategory.STOCKS, Timeframe.D1)
    assert fx_full_green == stock_full_green

    fx_full_red = change_to_rgb(-1.0, AssetCategory.CURRENCIES, Timeframe.D1)
    stock_full_red = change_to_rgb(-3.0, AssetCategory.STOCKS, Timeframe.D1)
    assert fx_full_red == stock_full_red

    # Longer timeframes use 2x sensitivity (e.g. YTD ±12.5% saturates the ±25% window).
    assert change_to_rgb(12.5, AssetCategory.CURRENCIES, Timeframe.YTD) == stock_full_green
    mid = change_to_rgb(4.0, AssetCategory.CURRENCIES, Timeframe.YTD)
    assert mid[1] > mid[0] and mid != stock_full_green

    # Standard FX decimals: 4dp for non-JPY pairs, 2dp for JPY pairs.
    assert format_price(1.09674, AssetCategory.CURRENCIES, "EURUSD") == "1.0967"
    assert format_price(0.83986, AssetCategory.CURRENCIES, "USDCHF") == "0.8399"
    assert format_price(158.554, AssetCategory.CURRENCIES, "USDJPY") == "158.55"
    assert format_price(173.891, AssetCategory.CURRENCIES, "EURJPY") == "173.89"
    assert format_price(None, AssetCategory.CURRENCIES, "EURUSD") == "—"

    fx = make_item(category=AssetCategory.CURRENCIES, ticker="EURGBP", url="/eurgbp:cur")
    assert asset_page_url(fx) == "https://tradingeconomics.com/eurgbp:cur"

    # Explicit scale (used by Vs Sector) overrides category multipliers so tiles match the legend.
    assert change_to_rgb(0.5, AssetCategory.CURRENCIES, Timeframe.D1, scale=2.0) == change_to_rgb(
        0.5, AssetCategory.STOCKS, Timeframe.D1, scale=2.0
    )
    assert change_to_rgb(0.5, AssetCategory.BONDS, Timeframe.D1, scale=2.0) == change_to_rgb(
        0.5, AssetCategory.STOCKS, Timeframe.D1, scale=2.0
    )

    # compute_top_movers ignores inf/nan feed corruption.
    bad = [
        make_item(ticker="INF", pct_1d=float("inf")),
        make_item(ticker="NAN", pct_1d=float("nan")),
        make_item(ticker="OK", pct_1d=1.25),
    ]
    g, l = compute_top_movers(bad, Timeframe.D1, n=5)
    assert [it.ticker for it in g] == ["OK"]
    assert [it.ticker for it in l] == ["OK"]
