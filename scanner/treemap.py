from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

from scanner.models import AssetCategory, AssetItem, SizeMode


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    def inset(self, pad_x: float, pad_top: float, pad_right: float = 0.0, pad_bottom: float = 0.0) -> Rect:
        nx = self.x + pad_x
        ny = self.y + pad_top
        nw = max(0.0, self.w - pad_x - pad_right)
        nh = max(0.0, self.h - pad_top - pad_bottom)
        return Rect(nx, ny, nw, nh)


@dataclass(frozen=True)
class CategoryBox:
    category: AssetCategory
    rect: Rect
    header_rect: Rect


@dataclass(frozen=True)
class GroupBox:
    category: AssetCategory
    title: str
    rect: Rect
    header_rect: Rect


@dataclass(frozen=True)
class TileBox:
    item: AssetItem
    rect: Rect


@dataclass(frozen=True)
class TreemapLayout:
    categories: list[CategoryBox]
    groups: list[GroupBox]
    tiles: list[TileBox]


def _worst_aspect(row: list[float], short_side: float) -> float:
    if not row or short_side <= 0:
        return float("inf")
    s = sum(row)
    if s <= 0:
        return float("inf")
    s2 = s * s
    w2 = short_side * short_side
    r_max = max(row)
    r_min = min(row)
    return max((w2 * r_max) / s2, s2 / (w2 * r_min))


def _layout_row(row: list[float], bounds: Rect) -> tuple[list[Rect], Rect]:
    s = sum(row)
    rects: list[Rect] = []
    if s <= 0 or bounds.w <= 0 or bounds.h <= 0:
        return [Rect(bounds.x, bounds.y, 0.0, 0.0) for _ in row], bounds

    if bounds.w >= bounds.h:
        # Place row as a vertical strip on the left edge
        strip_w = s / bounds.h
        cy = bounds.y
        for area in row:
            rh = area / strip_w if strip_w > 0 else 0.0
            rects.append(Rect(bounds.x, cy, strip_w, rh))
            cy += rh
        rem = Rect(bounds.x + strip_w, bounds.y, max(0.0, bounds.w - strip_w), bounds.h)
    else:
        # Place row as a horizontal strip on the top edge
        strip_h = s / bounds.w
        cx = bounds.x
        for area in row:
            rw = area / strip_h if strip_h > 0 else 0.0
            rects.append(Rect(cx, bounds.y, rw, strip_h))
            cx += rw
        rem = Rect(bounds.x, bounds.y + strip_h, bounds.w, max(0.0, bounds.h - strip_h))
    return rects, rem


def squarify_rects(weights: list[float], bounds: Rect) -> list[Rect]:
    """Squarified treemap returning one Rect per input weight in the original order."""
    n = len(weights)
    if n == 0 or bounds.w <= 0 or bounds.h <= 0:
        return [Rect(bounds.x, bounds.y, 0.0, 0.0) for _ in weights]

    total_area = bounds.w * bounds.h
    safe_weights = [max(w, 1e-9) for w in weights]
    total_w = sum(safe_weights)
    scale = total_area / total_w

    indexed = sorted(
        [(i, safe_weights[i] * scale) for i in range(n)],
        key=lambda pair: pair[1],
        reverse=True,
    )

    out: list[Rect | None] = [None] * n
    rem_bounds = bounds
    row: list[tuple[int, float]] = []

    for idx, area in indexed:
        short_side = min(rem_bounds.w, rem_bounds.h)
        if short_side <= 0:
            out[idx] = Rect(rem_bounds.x, rem_bounds.y, 0.0, 0.0)
            continue

        current_areas = [a for _, a in row]
        if not row or _worst_aspect(current_areas + [area], short_side) <= _worst_aspect(current_areas, short_side):
            row.append((idx, area))
        else:
            row_rects, rem_bounds = _layout_row(current_areas, rem_bounds)
            for (r_idx, _), rect in zip(row, row_rects):
                out[r_idx] = rect
            row = [(idx, area)]

    if row:
        row_rects, _ = _layout_row([a for _, a in row], rem_bounds)
        for (r_idx, _), rect in zip(row, row_rects):
            out[r_idx] = rect

    return [r if r is not None else Rect(bounds.x, bounds.y, 0.0, 0.0) for r in out]


# Compressed relative FX turnover weights (informed by BIS Triennial survey)
# so liquid majors stand out in Market Cap / Dollar Volume sizing while every
# minor G8 cross still keeps a readable tile (~6:1 max ratio, never slivers).
FX_LIQUIDITY_WEIGHTS: dict[str, float] = {
    "EURUSD": 4.5,
    "USDJPY": 3.6,
    "GBPUSD": 3.0,
    "AUDUSD": 2.3,
    "USDCAD": 2.4,
    "USDCHF": 2.0,
    "NZDUSD": 1.5,
    "EURJPY": 1.9,
    "EURGBP": 1.8,
    "GBPJPY": 1.6,
    "EURCHF": 1.4,
    "AUDJPY": 1.3,
    "EURAUD": 1.2,
    "EURCAD": 1.2,
    "GBPCHF": 1.1,
    "GBPAUD": 1.1,
    "GBPCAD": 1.1,
    "CADJPY": 1.1,
    "CHFJPY": 1.0,
    "AUDCAD": 1.0,
    "AUDNZD": 1.0,
    "AUDCHF": 0.9,
    "EURNZD": 0.9,
    "GBPNZD": 0.9,
    "NZDJPY": 0.9,
    "CADCHF": 0.8,
    "NZDCAD": 0.8,
    "NZDCHF": 0.75,
}

# Compressed relative market-prominence weights for global commodities so
# benchmark contracts (Gold, WTI, Brent, Silver, NatGas, Copper, Grains) stand
# out in Market Cap / Dollar Volume sizing without crushing niche commodities.
COMMODITY_WEIGHTS: dict[str, float] = {
    "GOLD": 5.5,
    "WTI": 5.2,
    "BRENT": 4.6,
    "SILVER": 4.0,
    "NATGAS": 3.8,
    "COPPER": 3.8,
    "CORN": 3.2,
    "WHEAT": 3.2,
    "SOY": 3.2,
    "GASOLINE": 2.8,
    "HEATOIL": 2.6,
    "EU GAS": 2.6,
    "PLAT": 2.6,
    "ALUM": 2.6,
    "COFFEE": 2.6,
    "SUGAR": 2.5,
    "COCOA": 2.5,
    "COTTON": 2.4,
    "COAL": 2.4,
    "IRON ORE": 2.4,
    "LITHIUM": 2.4,
    "NICKEL": 2.3,
    "ZINC": 2.2,
    "URANIUM": 2.2,
    "STEEL": 2.2,
    "PALLAD": 2.2,
    "CATTLE": 2.2,
    "HOGS": 2.0,
    "UK GAS": 2.0,
    "LUMBER": 1.8,
    "FEEDER": 1.8,
    "PALM OIL": 1.8,
    "TIN": 1.7,
    "LEAD": 1.6,
    "COBALT": 1.6,
    "OJ": 1.6,
    "RICE": 1.6,
    "RUBBER": 1.6,
}


def _item_weight(item: AssetItem, size_mode: SizeMode, fallback_val: float) -> float:
    if size_mode == SizeMode.EQUAL:
        return 1.0
    if item.category == AssetCategory.CURRENCIES:
        return FX_LIQUIDITY_WEIGHTS.get(item.ticker.upper(), 1.0)
    if item.category == AssetCategory.COMMODITIES:
        return COMMODITY_WEIGHTS.get(item.ticker.upper(), 1.0)
    if size_mode == SizeMode.DOLLAR_VOLUME:
        if item.dollar_volume is not None and item.dollar_volume > 0:
            return float(item.dollar_volume)
        if item.market_cap is not None and item.market_cap > 0:
            return float(item.market_cap)
        return fallback_val
    if item.market_cap is not None and item.market_cap > 0:
        return float(item.market_cap)
    return fallback_val


def compute_treemap(
    items: list[AssetItem],
    width: float,
    height: float,
    size_mode: SizeMode = SizeMode.MARKET_CAP,
    pinned_groups: dict[AssetCategory, str] | None = None,
) -> TreemapLayout:
    if not items or width <= 1 or height <= 1:
        return TreemapLayout(categories=[], groups=[], tiles=[])

    pinned_groups = pinned_groups or {}

    # Partition by category with balanced sqrt(count) weighting so huge $65T Indexes
    # do not crush Stocks, Cryptos, or Bonds when multiple categories are shown.
    by_category: dict[AssetCategory, list[AssetItem]] = defaultdict(list)
    for item in items:
        by_category[item.category].append(item)

    cat_order = [c for c in AssetCategory if c in by_category]
    cat_weights = [math.sqrt(len(by_category[c])) for c in cat_order]
    root_bounds = Rect(0.0, 0.0, float(width), float(height))
    cat_rects = squarify_rects(cat_weights, root_bounds)

    category_boxes: list[CategoryBox] = []
    group_boxes: list[GroupBox] = []
    tile_boxes: list[TileBox] = []

    show_cat_headers = len(cat_order) > 1 or height >= 260

    for cat, crect in zip(cat_order, cat_rects):
        cat_items = by_category[cat]
        cat_pad = 2.0 if len(cat_order) > 1 else 0.0
        inner_cat = crect.inset(cat_pad, cat_pad, cat_pad, cat_pad)

        cat_hdr_h = 18.0 if (show_cat_headers and inner_cat.h >= 60 and inner_cat.w >= 70) else 0.0
        cat_hdr_rect = Rect(inner_cat.x, inner_cat.y, inner_cat.w, cat_hdr_h)
        category_boxes.append(CategoryBox(category=cat, rect=inner_cat, header_rect=cat_hdr_rect))

        content_cat = inner_cat.inset(0.0, cat_hdr_h)
        if content_cat.w <= 1 or content_cat.h <= 1:
            continue

        # Fallback metric within category for items missing market_cap / dollar_volume
        if size_mode == SizeMode.DOLLAR_VOLUME:
            vals = [i.dollar_volume for i in cat_items if i.dollar_volume is not None and i.dollar_volume > 0]
        else:
            vals = [i.market_cap for i in cat_items if i.market_cap is not None and i.market_cap > 0]
        fallback_cap = (sorted(vals)[len(vals) // 2]) if vals else 1.0

        by_group: dict[str, list[AssetItem]] = defaultdict(list)
        for it in cat_items:
            by_group[it.group or cat.value].append(it)

        group_names = list(by_group.keys())
        group_weights = [
            sum(_item_weight(it, size_mode, fallback_cap) for it in by_group[g])
            for g in group_names
        ]
        group_rects = squarify_rects(group_weights, content_cat)
        # Header bands are only informative when a category holds several
        # groups — except when a group is pinned. A pinned sector's header is
        # the only control that can unpin it, so it must always be drawn.
        is_pinned = cat in pinned_groups
        show_group_headers = len(group_names) > 1 or is_pinned

        for gname, grect in zip(group_names, group_rects):
            g_items = by_group[gname]
            g_pad = 1.5 if show_group_headers else 0.0
            inner_grp = grect.inset(g_pad, g_pad, g_pad, g_pad)
            # A header needs room for a title and the pin affordance. Narrow
            # slivers that are still tall enough keep a band so they stay
            # pinnable; very short boxes drop it.
            fits = inner_grp.h >= 44 and inner_grp.w >= 30
            grp_hdr_h = 15.0 if (show_group_headers and fits) else 0.0
            grp_hdr_rect = Rect(inner_grp.x, inner_grp.y, inner_grp.w, grp_hdr_h)
            group_boxes.append(
                GroupBox(category=cat, title=gname, rect=inner_grp, header_rect=grp_hdr_rect)
            )

            tile_area = inner_grp.inset(0.0, grp_hdr_h)
            if tile_area.w <= 0.5 or tile_area.h <= 0.5:
                continue

            item_weights = [_item_weight(it, size_mode, fallback_cap) for it in g_items]
            t_rects = squarify_rects(item_weights, tile_area)
            for it, trect in zip(g_items, t_rects):
                tile_boxes.append(TileBox(item=it, rect=trect))

    return TreemapLayout(categories=category_boxes, groups=group_boxes, tiles=tile_boxes)
