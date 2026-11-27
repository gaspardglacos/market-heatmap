from __future__ import annotations

from scanner.models import AssetCategory, AssetItem, SizeMode
from scanner.treemap import Rect, compute_treemap, squarify_rects


def _item(ticker: str, cat: AssetCategory, group: str, cap: float | None) -> AssetItem:
    return AssetItem(
        id=f"{cat.value}:{ticker}",
        ticker=ticker,
        name=ticker,
        category=cat,
        group=group,
        price=100.0,
        change=1.0,
        pct_1d=1.0,
        market_cap=cap,
    )


def _area(r: Rect) -> float:
    return max(0.0, r.w) * max(0.0, r.h)


def _overlaps(a: Rect, b: Rect, eps: float = 1e-6) -> bool:
    ix = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    iy = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    return ix > eps and iy > eps


def test_squarify_rects_covers_bounds_without_overlap():
    bounds = Rect(0, 0, 800, 600)
    weights = [60.0, 25.0, 10.0, 5.0]
    rects = squarify_rects(weights, bounds)
    assert len(rects) == 4
    assert abs(sum(_area(r) for r in rects) - _area(bounds)) < 1e-3
    for i in range(len(rects)):
        assert rects[i].w > 0 and rects[i].h > 0
        for j in range(i + 1, len(rects)):
            assert not _overlaps(rects[i], rects[j])


def test_squarify_produces_squarish_tiles_not_slice_and_dice_slivers():
    """The 'squarified' property itself: aspect ratios stay bounded.

    Coverage/proportionality tests alone pass for a slice-and-dice mutant
    (every row flushes immediately -> pure slivers, identical areas), so
    the layout's defining quality needs its own assertion. Slice-and-dice
    on the classic weights produces aspect ratios well above 20; a real
    squarifier stays under ~6 for this input on a 4:3 canvas.
    """
    bounds = Rect(0, 0, 800, 600)
    weights = [60.0, 25.0, 10.0, 5.0]
    rects = squarify_rects(weights, bounds)
    worst = 1.0
    for r in rects:
        aspect = max(r.w / r.h, r.h / r.w)
        worst = max(worst, aspect)
    assert worst <= 6.0, f"squarify degenerated into slivers (worst aspect {worst:.1f})"

    # A steeper distribution must still avoid slivers on the dominant tile.
    rects = squarify_rects([85.0, 9.0, 4.0, 2.0], bounds)
    for r in rects:
        aspect = max(r.w / r.h, r.h / r.w)
        assert aspect <= 12.0, f"worst aspect {aspect:.1f} on steep weights"


def test_compute_treemap_balanced_across_categories_and_no_tile_overlap():
    items = [
        _item("US500", AssetCategory.INDEXES, "America", 65_000_000_000_000.0),
        _item("DE40", AssetCategory.INDEXES, "Europe", 3_000_000_000_000.0),
        _item("AAPL", AssetCategory.STOCKS, "Tech", 5_000_000_000_000.0),
        _item("NVDA", AssetCategory.STOCKS, "Tech", 4_900_000_000_000.0),
        _item("JPM", AssetCategory.STOCKS, "Financials", 700_000_000_000.0),
        _item("BTCUSD", AssetCategory.CRYPTOS, "Cryptos", 1_400_000_000_000.0),
        _item("ETHUSD", AssetCategory.CRYPTOS, "Cryptos", 320_000_000_000.0),
        _item("US10Y", AssetCategory.BONDS, "America", None),
        _item("DE10Y", AssetCategory.BONDS, "Europe", None),
    ]

    layout = compute_treemap(items, 1200, 800, SizeMode.MARKET_CAP)
    assert len(layout.tiles) == len(items)
    assert len(layout.categories) == 4

    # Indexes ($68T) must not starve Cryptos ($1.7T) or Bonds (no market cap)
    cat_areas = {c.category: _area(c.rect) for c in layout.categories}
    assert cat_areas[AssetCategory.CRYPTOS] > 0.10 * (1200 * 800)
    assert cat_areas[AssetCategory.BONDS] > 0.10 * (1200 * 800)

    # Inside Cryptos, BTC (~$1.4T) must be noticeably larger than ETH (~$320B)
    tile_by_ticker = {t.item.ticker: t for t in layout.tiles}
    assert _area(tile_by_ticker["BTCUSD"].rect) > 3.0 * _area(tile_by_ticker["ETHUSD"].rect)

    # No two asset tiles overlap
    for i in range(len(layout.tiles)):
        r = layout.tiles[i].rect
        assert r.w >= 0 and r.h >= 0
        for j in range(i + 1, len(layout.tiles)):
            assert not _overlaps(r, layout.tiles[j].rect)


def test_equal_size_mode_gives_similar_areas_within_group():
    items = [
        _item("BTCUSD", AssetCategory.CRYPTOS, "Cryptos", 1_400_000_000_000.0),
        _item("ETHUSD", AssetCategory.CRYPTOS, "Cryptos", 320_000_000_000.0),
        _item("SOLUSD", AssetCategory.CRYPTOS, "Cryptos", 48_000_000_000.0),
    ]
    layout = compute_treemap(items, 900, 600, SizeMode.EQUAL)
    areas = [_area(t.rect) for t in layout.tiles]
    assert max(areas) - min(areas) < 1e-2


def test_empty_or_tiny_bounds_is_safe():
    assert compute_treemap([], 1000, 600, SizeMode.MARKET_CAP).tiles == []
    items = [_item("AAPL", AssetCategory.STOCKS, "Tech", 100.0)]
    assert compute_treemap(items, 0, 0, SizeMode.MARKET_CAP).tiles == []
    # Small corner window still produces valid layout
    small = compute_treemap(items, 180, 120, SizeMode.MARKET_CAP)
    assert len(small.tiles) == 1
    assert small.tiles[0].rect.w > 0 and small.tiles[0].rect.h > 0


def test_currencies_weighted_by_liquidity_in_cap_mode_and_equal_in_equal_mode():
    items = [
        _item("EURUSD", AssetCategory.CURRENCIES, "USD Majors", None),
        _item("USDJPY", AssetCategory.CURRENCIES, "USD Majors", None),
        _item("NZDUSD", AssetCategory.CURRENCIES, "USD Majors", None),
        _item("EURGBP", AssetCategory.CURRENCIES, "Major Crosses", None),
        _item("NZDCHF", AssetCategory.CURRENCIES, "Major Crosses", None),
    ]
    cap_layout = compute_treemap(items, 1000, 600, SizeMode.MARKET_CAP)
    cap_areas = {t.item.ticker: _area(t.rect) for t in cap_layout.tiles}
    # EURUSD is the most liquid FX pair; NZDCHF the least among G8 crosses.
    assert cap_areas["EURUSD"] > cap_areas["NZDUSD"]
    assert cap_areas["EURGBP"] > cap_areas["NZDCHF"]

    eq_layout = compute_treemap(items, 1000, 600, SizeMode.EQUAL)
    eq_majors = [_area(t.rect) for t in eq_layout.tiles if t.item.group == "USD Majors"]
    assert max(eq_majors) - min(eq_majors) < 1e-2


def test_commodities_weighted_by_prominence_and_equal_in_equal_mode():
    items = [
        _item("GOLD", AssetCategory.COMMODITIES, "Metals", None),
        _item("SILVER", AssetCategory.COMMODITIES, "Metals", None),
        _item("SILICON", AssetCategory.COMMODITIES, "Metals", None),
        _item("WTI", AssetCategory.COMMODITIES, "Energy", None),
        _item("NAPHTHA", AssetCategory.COMMODITIES, "Energy", None),
    ]
    cap_layout = compute_treemap(items, 1000, 600, SizeMode.MARKET_CAP)
    cap_areas = {t.item.ticker: _area(t.rect) for t in cap_layout.tiles}
    assert cap_areas["GOLD"] > cap_areas["SILICON"]
    assert cap_areas["WTI"] > cap_areas["NAPHTHA"]

    dv_layout = compute_treemap(items, 1000, 600, SizeMode.DOLLAR_VOLUME)
    dv_areas = {t.item.ticker: _area(t.rect) for t in dv_layout.tiles}
    assert dv_areas["GOLD"] > dv_areas["SILICON"]

    eq_layout = compute_treemap(items, 1000, 600, SizeMode.EQUAL)
    eq_metals = [_area(t.rect) for t in eq_layout.tiles if t.item.group == "Metals"]
    assert max(eq_metals) - min(eq_metals) < 1e-2


def test_non_finite_and_extreme_weights_never_divide_by_zero():
    import math
    from scanner.treemap import layout_treemap_plan, prepare_treemap_plan

    bounds = Rect(0.0, 0.0, 800.0, 600.0)
    rects = squarify_rects([math.inf, math.nan, -5.0, 10.0], bounds)
    assert len(rects) == 4
    assert all(math.isfinite(r.w) and math.isfinite(r.h) for r in rects)

    items = [
        _item("INF1", AssetCategory.STOCKS, "Tech", math.inf),
        _item("NAN1", AssetCategory.STOCKS, "Tech", math.nan),
        _item("OK1", AssetCategory.STOCKS, "Tech", 1e12),
        _item("BIG1", AssetCategory.STOCKS, "Tech", 1e308),
        _item("BIG2", AssetCategory.STOCKS, "Tech", 1e308),
    ]
    plan = prepare_treemap_plan(items, SizeMode.MARKET_CAP)
    layout = layout_treemap_plan(plan, 1000.0, 600.0)
    assert len(layout.tiles) == len(items)
    assert all(math.isfinite(t.rect.w) and math.isfinite(t.rect.h) for t in layout.tiles)
