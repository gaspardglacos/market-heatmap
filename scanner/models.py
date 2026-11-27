from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import heapq
import math
import unicodedata


class AssetCategory(str, Enum):
    STOCKS = "Stocks"
    EU_STOCKS = "EU Stocks"
    ASIA_STOCKS = "Asia Stocks"
    INDEXES = "Indexes"
    CRYPTOS = "Cryptos"
    BONDS = "Bonds"
    CURRENCIES = "Currencies"
    COMMODITIES = "Commodities"

    @property
    def display_name(self) -> str:
        """User-facing label (keeps STOCKS.value == 'Stocks' for QSettings/ID compatibility)."""
        if self is AssetCategory.STOCKS:
            return "US Stocks"
        return self.value


# Canonical G8 currencies in interbank base/quote priority order.
G8_CURRENCIES: tuple[str, ...] = (
    "EUR",
    "GBP",
    "AUD",
    "NZD",
    "USD",
    "CAD",
    "CHF",
    "JPY",
)
G8_CURRENCY_NAMES: dict[str, str] = {
    "EUR": "Euro",
    "GBP": "British Pound",
    "AUD": "Australian Dollar",
    "NZD": "New Zealand Dollar",
    "USD": "US Dollar",
    "CAD": "Canadian Dollar",
    "CHF": "Swiss Franc",
    "JPY": "Japanese Yen",
}
_G8_SET: frozenset[str] = frozenset(G8_CURRENCIES)
_G8_RANK: dict[str, int] = {ccy: idx for idx, ccy in enumerate(G8_CURRENCIES)}


class Timeframe(str, Enum):
    D1 = "1D"
    W1 = "1W"
    M1 = "1M"
    YTD = "YTD"
    YOY = "YoY"


class SizeMode(str, Enum):
    MARKET_CAP = "Market Cap"
    EQUAL = "Equal"
    DOLLAR_VOLUME = "Dollar Volume"


class ColorMode(str, Enum):
    """What the tile fill encodes.

    PERCENT is the original behaviour: the asset's own move for the timeframe.
    RELATIVE_SECTOR colours by how far the asset sits from its sector average,
    so a flat stock in a sinking sector reads green. The number printed on the
    tile is ALWAYS the asset's real move, whichever mode is active, because
    showing the relative figure made a +14.82% YTD stock read "0.00%".
    """

    PERCENT = "Percent"
    RELATIVE_SECTOR = "Vs Sector"


@dataclass(frozen=True, slots=True)
class AssetItem:
    id: str
    ticker: str
    name: str
    category: AssetCategory
    group: str
    subgroup: str = ""
    price: float | None = None
    change: float | None = None
    pct_1d: float | None = None
    pct_1w: float | None = None
    pct_1m: float | None = None
    pct_ytd: float | None = None
    pct_yoy: float | None = None
    market_cap: float | None = None
    dollar_volume: float | None = None
    # Path on tradingeconomics.com for this asset, e.g. "/nvda:us",
    # "/united-states/government-bond-yield". Empty when the source page
    # exposed no link, in which case no page can be opened for it.
    url: str = ""
    # Display quote unit (e.g. "USD/t.oz", "USD/Bbl" for commodities). Stored
    # separately from subgroup so searching "USD" or "EUR" does not pollute
    # currency filters with dollar-denominated commodities.
    unit: str = ""
    # Where this quote came from: "TE" (tradingeconomics.com) or "Yahoo".
    # TE is the primary source; Yahoo is the fallback for markets TE does not
    # publish a shares treemap for. The tile shows a small source badge so a
    # Yahoo-sourced quote is never mistaken for a TE one.
    source: str = "TE"

    def pct_for(self, timeframe: Timeframe) -> float | None:
        if timeframe is Timeframe.D1:
            return self.pct_1d
        if timeframe is Timeframe.W1:
            return self.pct_1w
        if timeframe is Timeframe.M1:
            return self.pct_1m
        if timeframe is Timeframe.YTD:
            return self.pct_ytd
        if timeframe is Timeframe.YOY:
            return self.pct_yoy
        return self.pct_1d


@dataclass
class FilterState:
    enabled_categories: set[AssetCategory] = field(
        default_factory=lambda: set(AssetCategory)
    )
    excluded_groups: set[str] = field(default_factory=set)
    search_query: str = ""
    timeframe: Timeframe = Timeframe.D1
    size_mode: SizeMode = SizeMode.MARKET_CAP
    # At most one pinned group (sector / region) per asset class. Pinned groups
    # are the only thing shown for that class, so a pinned sector fills the
    # space that class would otherwise share with its siblings.
    pinned_groups: dict[AssetCategory, str] = field(default_factory=dict)
    # Assets the user starred (Ctrl+click). Ids, not tickers, because a ticker
    # can repeat across asset classes.
    watchlist: set[str] = field(default_factory=set)
    watch_only: bool = False
    # Absolute percent beyond which a tile is highlighted. None means off.
    alert_threshold: float | None = None
    color_mode: ColorMode = ColorMode.PERCENT
    # Active G8 currency selected in the FX Strength Meter (e.g. "JPY"), restricting
    # the view strictly to Currencies pairs containing that currency. Transient only.
    fx_currency: str | None = None


def toggle_pinned_group(
    state: FilterState, category: AssetCategory, group: str
) -> None:
    """Pin ``group`` for ``category``, or unpin it if it is already pinned."""
    if state.pinned_groups.get(category) == group:
        state.pinned_groups.pop(category, None)
    else:
        state.pinned_groups[category] = group


def item_passes_group_filter(
    category: AssetCategory,
    group: str,
    pinned_groups: dict[AssetCategory, str],
    excluded_groups: set[str],
) -> bool:
    """The single group-visibility rule: a pin overrides the group exclusion.

    Pinning a sector means "show me only this", so it must win over stale
    MAP FILTER checkboxes. Both filter_assets and the FX-universe check
    (and any future consumer) go through this one predicate so the
    precedence can never diverge between call sites.
    """
    pinned = pinned_groups.get(category)
    if pinned is not None:
        return group == pinned
    return group not in excluded_groups


# Finviz heatmap color stops: -3%, -2%, -1%, 0%, +1%, +2%, +3%
# The ramp stays on a warm-red / neutral-grey / green axis. Earlier values had
# a blue-heavy dark red (#8b444e) fading into a blue-grey neutral (#414554),
# which made small negative moves render mauve instead of a dull red.
_COLOR_STOPS: list[tuple[float, tuple[int, int, int]]] = [
    (-3.0, (221, 45, 45)),   # #dd2d2d strong red
    (-2.0, (170, 52, 52)),   # #aa3434 medium red
    (-1.0, (121, 58, 58)),   # #793a3a dark red (r>g=b: no purple cast)
    (0.0, (58, 58, 58)),     # #3a3a3a neutral grey (r=g=b: no hue at 0%)
    (1.0, (42, 112, 64)),    # #2a7040 dark green
    (2.0, (37, 154, 78)),    # #259a4e medium green
    (3.0, (32, 200, 88)),    # #20c858 bright green
]


def color_stops() -> list[tuple[float, tuple[int, int, int]]]:
    """The live gradient ramp, for UI elements that must not drift from it.

    Exposed so the legend is drawn from the same stops the tiles use; a
    hardcoded copy in the UI silently went stale once already.
    """
    return list(_COLOR_STOPS)


# Percentage move that fully saturates the color scale for each timeframe:
# +3% saturates on 1D, but a +3% YTD move is nothing — widen the window so
# longer timeframes do not render every tile as full red/green.
TIMEFRAME_COLOR_SCALE: dict[Timeframe, float] = {
    Timeframe.D1: 3.0,
    Timeframe.W1: 8.0,
    Timeframe.M1: 15.0,
    Timeframe.YTD: 25.0,
    Timeframe.YOY: 35.0,
}


def change_to_rgb(
    pct: float | None,
    category: AssetCategory = AssetCategory.STOCKS,
    timeframe: Timeframe = Timeframe.D1,
    scale: float | None = None,
) -> tuple[int, int, int]:
    """Map a percentage move onto the Finviz red -> charcoal -> green gradient.

    ``scale`` overrides the timeframe's saturation window, in the same units as
    ``pct``. Relative-to-sector colouring uses it because those values sit in a
    much narrower band than a raw price move and would otherwise render almost
    uniformly flat.
    """
    if pct is None:
        return (50, 54, 66)
    # inf/nan reach here from bad feed values ("Infinity", or a near-zero
    # prev-close division). Treat them as unknown rather than letting nan
    # propagate into the colour ramp.
    if not math.isfinite(pct):
        return (50, 54, 66)

    scaled = pct
    if scale is not None and scale > 0:
        # Caller supplied an explicit saturation window in the exact units of
        # ``pct`` (e.g. Vs Sector relative pp); normalize directly so tiles stay
        # faithful to the legend without double-amplifying FX or Bonds.
        scaled *= 3.0 / scale
    else:
        # Bonds and major FX move in tighter bands than equities; scale up so
        # yield shifts and daily currency swings remain visually legible.
        if category == AssetCategory.BONDS and timeframe == Timeframe.D1:
            scaled = pct * 2.5
        elif category == AssetCategory.BONDS:
            scaled = pct * 1.5
        elif category == AssetCategory.CURRENCIES and timeframe == Timeframe.D1:
            scaled = pct * 3.0
        elif category == AssetCategory.CURRENCIES:
            scaled = pct * 2.0
        # Normalize the timeframe's full saturation window onto the ±3 stop
        # range (identity for 1D, so 1D rendering is unchanged).
        scaled *= 3.0 / TIMEFRAME_COLOR_SCALE.get(timeframe, 3.0)

    clamped = -3.0 if scaled < -3.0 else (3.0 if scaled > 3.0 else scaled)
    pos = clamped + 3.0
    idx = int(pos)
    if idx >= 6:
        return _COLOR_STOPS[6][1]
    t = pos - idx
    if t == 0.0:
        return _COLOR_STOPS[idx][1]
    c0 = _COLOR_STOPS[idx][1]
    c1 = _COLOR_STOPS[idx + 1][1]
    return (
        round(c0[0] + (c1[0] - c0[0]) * t),
        round(c0[1] + (c1[1] - c0[1]) * t),
        round(c0[2] + (c1[2] - c0[2]) * t),
    )


_SEARCH_PUNCT_TABLE = str.maketrans("", "", "/-.'")


def _fold_search(text: str) -> str:
    """Lowercase and strip Unicode diacritics (e.g. 'Hermès' -> 'hermes', 'Nestlé' -> 'nestle')."""
    if not text:
        return ""
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _item_matches_search(
    item: AssetItem,
    tokens: list[str],
    compact_tokens: list[str],
) -> bool:
    """Case-, accent-, and punctuation-insensitive multi-token AND match across
    ticker, name, group, subgroup, and category display name (deliberately
    excluding ``item.unit`` so searching 'USD' does not pull in commodities or
    USD-converted EU/Asia stocks).
    """
    hay = (
        f"{_fold_search(item.ticker)} "
        f"{_fold_search(item.name)} "
        f"{_fold_search(item.group)} "
        f"{_fold_search(item.subgroup)} "
        f"{item.category.display_name.lower()}"
    )
    compact_hay: str | None = None
    for tok, ctok in zip(tokens, compact_tokens):
        if tok in hay:
            continue
        if ctok:
            if compact_hay is None:
                compact_hay = hay.translate(_SEARCH_PUNCT_TABLE)
            if ctok in compact_hay:
                continue
        return False
    return True


def filter_assets(items: list[AssetItem], state: FilterState) -> list[AssetItem]:
    q_folded = _fold_search(state.search_query.strip())
    tokens = q_folded.split() if q_folded else []
    compact_tokens = [tok.translate(_SEARCH_PUNCT_TABLE) for tok in tokens] if tokens else []
    fx_ccy = (state.fx_currency or "").strip().upper()
    enabled = state.enabled_categories
    watch_only = state.watch_only
    watchlist = state.watchlist
    pinned_groups = state.pinned_groups
    has_pins = bool(pinned_groups)
    excluded = state.excluded_groups
    has_excl = bool(excluded)
    result: list[AssetItem] = []
    append = result.append
    for item in items:
        cat = item.category
        if cat not in enabled:
            continue
        if fx_ccy:
            if cat is not AssetCategory.CURRENCIES:
                continue
            code = item.ticker.strip().upper()
            if len(code) != 6 or (code[:3] != fx_ccy and code[3:] != fx_ccy):
                continue
        if watch_only and item.id not in watchlist:
            continue
        if has_pins or has_excl:
            if not item_passes_group_filter(cat, item.group, pinned_groups, excluded):
                continue
        if tokens and not _item_matches_search(item, tokens, compact_tokens):
            continue
        append(item)
    return result


def compute_top_movers(
    items: list[AssetItem], timeframe: Timeframe, n: int = 5
) -> tuple[list[AssetItem], list[AssetItem]]:
    """Top-N gainers and losers by percentage for the timeframe (None pcts excluded).

    Ties break deterministically by ticker. Losses sort worst-first.
    """
    if n <= 0 or not items:
        return [], []
    isfinite = math.isfinite
    # (pct, ticker, id): the id breaks the last tie so two items sharing
    # both pct AND ticker (e.g. a stock and a commodity both "GOLD") keep a
    # stable order across snapshots instead of flickering with feed order.
    scored: list[tuple[float, str, str, AssetItem]] = []
    append = scored.append
    for item in items:
        pct = item.pct_for(timeframe)
        if pct is not None and isfinite(pct):
            append((pct, item.ticker, item.id, item))
    if not scored:
        return [], []
    gainers = [it for _, _, _, it in heapq.nsmallest(n, scored, key=lambda s: (-s[0], s[1], s[2]))]
    losers = [it for _, _, _, it in heapq.nsmallest(n, scored, key=lambda s: (s[0], s[1], s[2]))]
    return gainers, losers


def compute_fx_strength(
    items: list[AssetItem], timeframe: Timeframe
) -> list[tuple[str, float]]:
    """Compute live G8 currency relative strength for ``timeframe`` (strongest first).

    Derived purely from the ``Currencies`` pairs already in memory: for each
    G8 pair ``BASE/QUOTE`` with percentage move ``p``, ``BASE`` records ``+p``
    and ``QUOTE`` records the exact inverse return ``(1 / (1 + p/100) - 1) * 100``.
    Each currency's score is the mean of its directional returns against all
    available G8 peers. Ties break deterministically by canonical G8 order.
    """
    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    seen_pairs: set[tuple[str, str]] = set()

    for item in items:
        if item.category is not AssetCategory.CURRENCIES:
            continue
        code = item.ticker.strip().upper()
        if len(code) != 6 or not code.isalpha():
            continue
        base, quote = code[:3], code[3:]
        if base == quote or base not in _G8_SET or quote not in _G8_SET:
            continue
        pair_key = (base, quote) if base < quote else (quote, base)
        if pair_key in seen_pairs:
            continue
        pct = item.pct_for(timeframe)
        if pct is None or not math.isfinite(pct):
            continue
        factor = 1.0 + pct / 100.0
        if factor <= 1e-6:
            continue
        inv_pct = (1.0 / factor - 1.0) * 100.0
        if not math.isfinite(inv_pct):
            continue

        seen_pairs.add(pair_key)
        totals[base] = totals.get(base, 0.0) + pct
        counts[base] = counts.get(base, 0) + 1
        totals[quote] = totals.get(quote, 0.0) + inv_pct
        counts[quote] = counts.get(quote, 0) + 1

    ranked: list[tuple[str, float]] = []
    for ccy, total in totals.items():
        cnt = counts.get(ccy, 0)
        if cnt <= 0:
            continue
        avg = total / cnt
        if math.isfinite(avg):
            ranked.append((ccy, avg))
    ranked.sort(key=lambda entry: (-entry[1], _G8_RANK[entry[0]]))
    return ranked


def format_pct(val: float | None) -> str:
    if val is None:
        return "—"
    if val == 0:
        val = 0.0  # normalize -0.0 so a flat day never prints "-0.00%"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.2f}%"


def format_price(
    val: float | None,
    category: AssetCategory | None = None,
    ticker: str = "",
) -> str:
    if val is None:
        return "—"
    if category == AssetCategory.CURRENCIES:
        if ticker.upper().endswith("JPY"):
            return f"{val:.2f}"
        return f"{val:.4f}"
    abs_v = abs(val)
    if abs_v >= 1000:
        return f"{val:,.2f}"
    if abs_v >= 10:
        return f"{val:.2f}"
    if abs_v >= 1:
        return f"{val:.3f}"
    return f"{val:.4f}"


def format_market_cap(val: float | None) -> str:
    if val is None or val <= 0:
        return "—"
    if val >= 1e12:
        return f"${val / 1e12:.2f}T"
    if val >= 1e9:
        return f"${val / 1e9:.1f}B"
    if val >= 1e6:
        return f"${val / 1e6:.0f}M"
    return f"${val:,.0f}"


TE_BASE_URL = "https://tradingeconomics.com"


def asset_page_url(item: AssetItem) -> str | None:
    """Absolute tradingeconomics.com page for an asset, or None.

    Every category exposes a real path on the source page — stocks and cryptos
    as ``/<ticker>:<exchange>``, indexes as ``/<country>/stock-market`` and
    bonds as ``/<country>/government-bond-yield`` — so nothing is synthesised
    from a ticker here. If the page gave no link, there is no page to open.
    """
    path = (item.url or "").strip()
    if not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if not path.startswith("/"):
        path = "/" + path
    return TE_BASE_URL + path


def asset_source_name(item: AssetItem) -> str:
    """Human-readable site name for an asset's clickable external quote page."""
    url = (item.url or "").lower()
    if "finance.yahoo.com" in url:
        return "Yahoo Finance"
    return "Trading Economics"
