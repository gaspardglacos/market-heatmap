from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from scanner.models import AssetCategory, AssetItem, SizeMode


@dataclass(frozen=True, slots=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    def inset(self, pad_x: float, pad_top: float, pad_right: float = 0.0, pad_bottom: float = 0.0) -> Rect:
        nx = self.x + pad_x
        ny = self.y + pad_top
        nw = self.w - pad_x - pad_right
        nh = self.h - pad_top - pad_bottom
        return Rect(nx, ny, nw if nw > 0.0 else 0.0, nh if nh > 0.0 else 0.0)


@dataclass(frozen=True, slots=True)
class CategoryBox:
    category: AssetCategory
    rect: Rect
    header_rect: Rect


@dataclass(frozen=True, slots=True)
class GroupBox:
    category: AssetCategory
    title: str
    rect: Rect
    header_rect: Rect


@dataclass(frozen=True, slots=True)
class TileBox:
    item: AssetItem
    rect: Rect


@dataclass(frozen=True, slots=True)
class TreemapLayout:
    categories: list[CategoryBox]
    groups: list[GroupBox]
    tiles: list[TileBox]


@dataclass(frozen=True, slots=True)
class _GroupPlan:
    title: str
    items: list[AssetItem]
    fracs: list[float]


@dataclass(frozen=True, slots=True)
class _CategoryPlan:
    category: AssetCategory
    show_group_headers: bool
    group_plans: list[_GroupPlan]
    group_fracs: list[float]


@dataclass(frozen=True, slots=True)
class TreemapPlan:
    """Pre-grouped, pre-weighted, pre-sorted layout plan reusable across window resizes."""

    cat_plans: list[_CategoryPlan]
    cat_fracs: list[float]


def _squarify_sorted_fracs(
    fracs: list[float],
    bx: float,
    by: float,
    bw: float,
    bh: float,
) -> list[Rect]:
    """Allocation-minimal squarifier for pre-sorted descending fractions summing to 1.0."""
    n = len(fracs)
    if n == 0 or bw <= 0.0 or bh <= 0.0:
        return [Rect(bx, by, 0.0, 0.0) for _ in range(n)]
    if n == 1:
        return [Rect(bx, by, bw, bh)]

    total_area = bw * bh
    out: list[Rect] = []
    append = out.append
    row_start = 0
    f_sum = fracs[0]
    f_max = fracs[0]
    f_min = fracs[0]

    for i in range(1, n):
        short_side = bw if bw < bh else bh
        if short_side <= 0.0:
            # Flush pending row and remaining items as zero-area
            z = Rect(bx, by, 0.0, 0.0)
            for _ in range(row_start, n):
                append(z)
            return out

        f = fracs[i]
        k = (short_side * short_side) / total_area
        if k <= 0.0 or f <= 0.0 or f_min <= 0.0:
            z = Rect(bx, by, 0.0, 0.0)
            for _ in range(row_start, n):
                append(z)
            return out
        s2 = f_sum * f_sum
        a1 = (k * f_max) / s2
        b1 = s2 / (k * f_min)
        cur_worst = a1 if a1 > b1 else b1

        nf = f_sum + f
        nf2 = nf * nf
        a2 = (k * f_max) / nf2
        b2 = nf2 / (k * f)
        new_worst = a2 if a2 > b2 else b2

        if new_worst <= cur_worst:
            f_sum = nf
            f_min = f
        else:
            row_area = f_sum * total_area
            if bw >= bh:
                strip_w = row_area / bh
                scale_h = bh / f_sum
                cy = by
                for j in range(row_start, i):
                    rh = fracs[j] * scale_h
                    append(Rect(bx, cy, strip_w, rh))
                    cy += rh
                bx += strip_w
                bw = bw - strip_w
                if bw < 0.0:
                    bw = 0.0
            else:
                strip_h = row_area / bw
                scale_w = bw / f_sum
                cx = bx
                for j in range(row_start, i):
                    rw = fracs[j] * scale_w
                    append(Rect(cx, by, rw, strip_h))
                    cx += rw
                by += strip_h
                bh = bh - strip_h
                if bh < 0.0:
                    bh = 0.0
            row_start = i
            f_sum = f
            f_max = f
            f_min = f

    # Flush final row
    if bw <= 0.0 or bh <= 0.0 or f_sum <= 0.0:
        z = Rect(bx, by, 0.0, 0.0)
        for _ in range(row_start, n):
            append(z)
    elif bw >= bh:
        strip_w = (f_sum * total_area) / bh
        scale_h = bh / f_sum
        cy = by
        for j in range(row_start, n):
            rh = fracs[j] * scale_h
            append(Rect(bx, cy, strip_w, rh))
            cy += rh
    else:
        strip_h = (f_sum * total_area) / bw
        scale_w = bw / f_sum
        cx = bx
        for j in range(row_start, n):
            rw = fracs[j] * scale_w
            append(Rect(cx, by, rw, strip_h))
            cx += rw

    return out


def _squarify_tiles_into(
    items: list[AssetItem],
    fracs: list[float],
    bx: float,
    by: float,
    bw: float,
    bh: float,
    tile_boxes: list[TileBox],
) -> None:
    """Emit TileBox entries directly into tile_boxes with zero intermediate rect lists."""
    n = len(fracs)
    if n == 0 or bw <= 0.0 or bh <= 0.0:
        return
    append = tile_boxes.append
    if n == 1:
        append(TileBox(item=items[0], rect=Rect(bx, by, bw, bh)))
        return

    total_area = bw * bh
    row_start = 0
    f_sum = fracs[0]
    f_max = fracs[0]
    f_min = fracs[0]

    for i in range(1, n):
        short_side = bw if bw < bh else bh
        if short_side <= 0.0:
            z = Rect(bx, by, 0.0, 0.0)
            for j in range(row_start, n):
                append(TileBox(item=items[j], rect=z))
            return

        f = fracs[i]
        k = (short_side * short_side) / total_area
        if k <= 0.0 or f <= 0.0 or f_min <= 0.0:
            z = Rect(bx, by, 0.0, 0.0)
            for j in range(row_start, n):
                append(TileBox(item=items[j], rect=z))
            return
        s2 = f_sum * f_sum
        a1 = (k * f_max) / s2
        b1 = s2 / (k * f_min)
        cur_worst = a1 if a1 > b1 else b1

        nf = f_sum + f
        nf2 = nf * nf
        a2 = (k * f_max) / nf2
        b2 = nf2 / (k * f)
        new_worst = a2 if a2 > b2 else b2

        if new_worst <= cur_worst:
            f_sum = nf
            f_min = f
        else:
            row_area = f_sum * total_area
            if bw >= bh:
                strip_w = row_area / bh
                scale_h = bh / f_sum
                cy = by
                for j in range(row_start, i):
                    rh = fracs[j] * scale_h
                    append(TileBox(item=items[j], rect=Rect(bx, cy, strip_w, rh)))
                    cy += rh
                bx += strip_w
                bw = bw - strip_w
                if bw < 0.0:
                    bw = 0.0
            else:
                strip_h = row_area / bw
                scale_w = bw / f_sum
                cx = bx
                for j in range(row_start, i):
                    rw = fracs[j] * scale_w
                    append(TileBox(item=items[j], rect=Rect(cx, by, rw, strip_h)))
                    cx += rw
                by += strip_h
                bh = bh - strip_h
                if bh < 0.0:
                    bh = 0.0
            row_start = i
            f_sum = f
            f_max = f
            f_min = f

    if bw <= 0.0 or bh <= 0.0 or f_sum <= 0.0:
        z = Rect(bx, by, 0.0, 0.0)
        for j in range(row_start, n):
            append(TileBox(item=items[j], rect=z))
    elif bw >= bh:
        strip_w = (f_sum * total_area) / bh
        scale_h = bh / f_sum
        cy = by
        for j in range(row_start, n):
            rh = fracs[j] * scale_h
            append(TileBox(item=items[j], rect=Rect(bx, cy, strip_w, rh)))
            cy += rh
    else:
        strip_h = (f_sum * total_area) / bw
        scale_w = bw / f_sum
        cx = bx
        for j in range(row_start, n):
            rw = fracs[j] * scale_w
            append(TileBox(item=items[j], rect=Rect(cx, by, rw, strip_h)))
            cx += rw


def _layout_row_indexed(
    row: list[tuple[int, float]],
    row_sum: float,
    bounds: Rect,
    out: list[Rect | None],
) -> Rect:
    bx, by, bw, bh = bounds.x, bounds.y, bounds.w, bounds.h
    if row_sum <= 0.0 or bw <= 0.0 or bh <= 0.0:
        zero = Rect(bx, by, 0.0, 0.0)
        for r_idx, _ in row:
            out[r_idx] = zero
        return bounds

    if bw >= bh:
        strip_w = row_sum / bh
        inv_w = 1.0 / strip_w if strip_w > 0.0 else 0.0
        cy = by
        for r_idx, area in row:
            rh = area * inv_w
            out[r_idx] = Rect(bx, cy, strip_w, rh)
            cy += rh
        rem_w = bw - strip_w
        return Rect(bx + strip_w, by, rem_w if rem_w > 0.0 else 0.0, bh)

    strip_h = row_sum / bw
    inv_h = 1.0 / strip_h if strip_h > 0.0 else 0.0
    cx = bx
    for r_idx, area in row:
        rw = area * inv_h
        out[r_idx] = Rect(cx, by, rw, strip_h)
        cx += rw
    rem_h = bh - strip_h
    return Rect(bx, by + strip_h, bw, rem_h if rem_h > 0.0 else 0.0)


def squarify_rects(weights: list[float], bounds: Rect) -> list[Rect]:
    """Squarified treemap returning one Rect per input weight in the original order."""
    n = len(weights)
    if n == 0 or bounds.w <= 0.0 or bounds.h <= 0.0:
        return [Rect(bounds.x, bounds.y, 0.0, 0.0) for _ in weights]
    if n == 1:
        return [bounds]

    total_area = bounds.w * bounds.h
    safe_weights = [
        w if (math.isfinite(w) and w > 1e-9) else 1e-9 for w in weights
    ]
    w_sum = sum(safe_weights)
    if not math.isfinite(w_sum) or w_sum <= 0.0:
        safe_weights = [1.0] * n
        w_sum = float(n)
    scale = total_area / w_sum

    indexed = [(i, safe_weights[i] * scale) for i in range(n)]
    indexed.sort(key=lambda pair: pair[1], reverse=True)

    out: list[Rect | None] = [None] * n
    rem_bounds = bounds
    row: list[tuple[int, float]] = []
    row_sum = 0.0
    row_max = 0.0
    row_min = 0.0

    for idx, area in indexed:
        short_side = rem_bounds.w if rem_bounds.w < rem_bounds.h else rem_bounds.h
        w2 = short_side * short_side
        if short_side <= 0.0 or w2 <= 0.0:
            out[idx] = Rect(rem_bounds.x, rem_bounds.y, 0.0, 0.0)
            continue

        if not row:
            row.append((idx, area))
            row_sum = area
            row_max = area
            row_min = area
            continue

        # Since indexed is sorted descending, area <= row_min <= row_max -> O(1) aspect check.
        if area <= 0.0 or row_min <= 0.0:
            out[idx] = Rect(rem_bounds.x, rem_bounds.y, 0.0, 0.0)
            continue
        s2 = row_sum * row_sum
        a1 = (w2 * row_max) / s2
        b1 = s2 / (w2 * row_min)
        cur_worst = a1 if a1 > b1 else b1

        ns = row_sum + area
        ns2 = ns * ns
        a2 = (w2 * row_max) / ns2
        b2 = ns2 / (w2 * area)
        new_worst = a2 if a2 > b2 else b2

        if new_worst <= cur_worst:
            row.append((idx, area))
            row_sum = ns
            row_min = area
        else:
            rem_bounds = _layout_row_indexed(row, row_sum, rem_bounds, out)
            row = [(idx, area)]
            row_sum = area
            row_max = area
            row_min = area

    if row:
        _layout_row_indexed(row, row_sum, rem_bounds, out)

    zero = Rect(bounds.x, bounds.y, 0.0, 0.0)
    return [r if r is not None else zero for r in out]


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
        if item.dollar_volume is not None and math.isfinite(item.dollar_volume) and item.dollar_volume > 0:
            return float(item.dollar_volume)
        if item.market_cap is not None and math.isfinite(item.market_cap) and item.market_cap > 0:
            return float(item.market_cap)
        return fallback_val
    if item.market_cap is not None and math.isfinite(item.market_cap) and item.market_cap > 0:
        return float(item.market_cap)
    return fallback_val


def _norm_sorted_pairs(pairs: list[tuple[Any, float]]) -> tuple[list[Any], list[float]]:
    """Sort (obj, weight) descending and normalize weights to fractions summing to 1.0."""
    n = len(pairs)
    clean = [
        (obj, w if (math.isfinite(w) and w > 1e-9) else 1e-9) for obj, w in pairs
    ]
    clean.sort(key=lambda p: p[1], reverse=True)
    total = 0.0
    for _, w in clean:
        total += w
    objs = [p[0] for p in clean]
    if not math.isfinite(total) or total <= 0.0:
        eq = 1.0 / n if n > 0 else 0.0
        return objs, [eq] * n
    inv = 1.0 / total
    fracs = [p[1] * inv for p in clean]
    return objs, fracs


def prepare_treemap_plan(
    items: list[AssetItem],
    size_mode: SizeMode = SizeMode.MARKET_CAP,
    pinned_groups: dict[AssetCategory, str] | None = None,
) -> TreemapPlan:
    """Build a geometry-independent pre-sorted treemap plan (reused across resizes)."""
    if not items:
        return TreemapPlan(cat_plans=[], cat_fracs=[])

    pinned_groups = pinned_groups or {}
    by_category: dict[AssetCategory, list[AssetItem]] = defaultdict(list)
    for item in items:
        by_category[item.category].append(item)

    cat_order = [c for c in AssetCategory if c in by_category]
    cat_pairs: list[tuple[_CategoryPlan, float]] = []

    for cat in cat_order:
        cat_items = by_category[cat]
        cat_weight = math.sqrt(len(cat_items))

        if (
            size_mode is SizeMode.EQUAL
            or cat is AssetCategory.CURRENCIES
            or cat is AssetCategory.COMMODITIES
        ):
            fallback_cap = 1.0
        elif size_mode is SizeMode.DOLLAR_VOLUME:
            vals = [
                i.dollar_volume
                for i in cat_items
                if i.dollar_volume is not None and math.isfinite(i.dollar_volume) and i.dollar_volume > 0
            ]
            fallback_cap = (sorted(vals)[len(vals) // 2]) if vals else 1.0
        else:
            vals = [
                i.market_cap
                for i in cat_items
                if i.market_cap is not None and math.isfinite(i.market_cap) and i.market_cap > 0
            ]
            fallback_cap = (sorted(vals)[len(vals) // 2]) if vals else 1.0

        by_group: dict[str, list[AssetItem]] = defaultdict(list)
        for it in cat_items:
            by_group[it.group or cat.value].append(it)

        grp_pairs: list[tuple[_GroupPlan, float]] = []
        for gname, g_items in by_group.items():
            ipairs: list[tuple[AssetItem, float]] = []
            g_sum = 0.0
            for it in g_items:
                w = _item_weight(it, size_mode, fallback_cap)
                w_safe = w if (math.isfinite(w) and w > 1e-9) else 1e-9
                g_sum += w_safe
                ipairs.append((it, w_safe))
            if size_mode is not SizeMode.EQUAL:
                ipairs.sort(key=lambda p: p[1], reverse=True)
            s_items = [p[0] for p in ipairs]
            if not math.isfinite(g_sum) or g_sum <= 0.0:
                eq = 1.0 / len(ipairs)
                s_fracs = [eq] * len(ipairs)
                g_sum = float(len(ipairs))
            else:
                inv_g = 1.0 / g_sum
                s_fracs = [p[1] * inv_g for p in ipairs]
            grp_pairs.append((_GroupPlan(title=gname, items=s_items, fracs=s_fracs), g_sum))

        group_plans, group_fracs = _norm_sorted_pairs(grp_pairs)
        show_group_headers = len(group_plans) > 1 or (cat in pinned_groups)
        cplan = _CategoryPlan(
            category=cat,
            show_group_headers=show_group_headers,
            group_plans=group_plans,
            group_fracs=group_fracs,
        )
        cat_pairs.append((cplan, cat_weight))

    cat_plans, cat_fracs = _norm_sorted_pairs(cat_pairs)
    return TreemapPlan(cat_plans=cat_plans, cat_fracs=cat_fracs)


def layout_treemap_plan(plan: TreemapPlan, width: float, height: float) -> TreemapLayout:
    """Compute exact category/group/tile Rects from a pre-sorted TreemapPlan."""
    if not plan.cat_plans or width <= 1 or height <= 1:
        return TreemapLayout(categories=[], groups=[], tiles=[])

    w = float(width)
    h = float(height)
    cat_plans = plan.cat_plans
    n_cats = len(cat_plans)
    cat_rects = _squarify_sorted_fracs(plan.cat_fracs, 0.0, 0.0, w, h)

    category_boxes: list[CategoryBox] = []
    group_boxes: list[GroupBox] = []
    tile_boxes: list[TileBox] = []

    show_cat_headers = n_cats > 1 or height >= 260
    cat_pad = 2.0 if n_cats > 1 else 0.0

    for cplan, crect in zip(cat_plans, cat_rects):
        cat = cplan.category
        inner_cat = crect.inset(cat_pad, cat_pad, cat_pad, cat_pad) if cat_pad else crect

        cat_hdr_h = 18.0 if (show_cat_headers and inner_cat.h >= 60 and inner_cat.w >= 70) else 0.0
        cat_hdr_rect = Rect(inner_cat.x, inner_cat.y, inner_cat.w, cat_hdr_h)
        category_boxes.append(CategoryBox(category=cat, rect=inner_cat, header_rect=cat_hdr_rect))

        content_cat = inner_cat.inset(0.0, cat_hdr_h) if cat_hdr_h else inner_cat
        if content_cat.w <= 1 or content_cat.h <= 1:
            continue

        group_rects = _squarify_sorted_fracs(
            cplan.group_fracs, content_cat.x, content_cat.y, content_cat.w, content_cat.h
        )
        show_group_headers = cplan.show_group_headers
        g_pad = 1.5 if show_group_headers else 0.0

        for gplan, grect in zip(cplan.group_plans, group_rects):
            inner_grp = grect.inset(g_pad, g_pad, g_pad, g_pad) if g_pad else grect
            fits = inner_grp.h >= 44 and inner_grp.w >= 30
            grp_hdr_h = 15.0 if (show_group_headers and fits) else 0.0
            grp_hdr_rect = Rect(inner_grp.x, inner_grp.y, inner_grp.w, grp_hdr_h)
            group_boxes.append(
                GroupBox(category=cat, title=gplan.title, rect=inner_grp, header_rect=grp_hdr_rect)
            )

            tx = inner_grp.x
            ty = inner_grp.y + grp_hdr_h
            tw = inner_grp.w
            th = inner_grp.h - grp_hdr_h
            if tw <= 0.5 or th <= 0.5:
                continue

            _squarify_tiles_into(gplan.items, gplan.fracs, tx, ty, tw, th, tile_boxes)

    return TreemapLayout(categories=category_boxes, groups=group_boxes, tiles=tile_boxes)


def compute_treemap(
    items: list[AssetItem],
    width: float,
    height: float,
    size_mode: SizeMode = SizeMode.MARKET_CAP,
    pinned_groups: dict[AssetCategory, str] | None = None,
) -> TreemapLayout:
    if not items or width <= 1 or height <= 1:
        return TreemapLayout(categories=[], groups=[], tiles=[])
    plan = prepare_treemap_plan(items, size_mode, pinned_groups)
    return layout_treemap_plan(plan, width, height)
