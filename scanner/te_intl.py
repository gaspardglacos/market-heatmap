"""European and Asian equity quotes from Trading Economics shares treemaps.

Trading Economics publishes one shares treemap per market at
``tradingeconomics.com/shares/<country>``, and each page carries the whole
market as a JSON blob embedded in the HTML. One request per market returns
every stock with its price, daily change, 1W/1M/YTD/YoY returns, market cap,
sector hierarchy and TE page path - the same shape the US feed already uses.

That is why this exists: the ``intl_stocks`` module used Yahoo Finance for
EU/Asia, which meant those tiles disagreed with Trading Economics on both the
price and the daily percentage. Everything TE actually publishes for a market
now comes from TE; only markets TE has no treemap for fall back to Yahoo, and
those items are tagged ``source="Yahoo"`` so the UI can mark them.

Two details that are easy to get wrong:

- Prices are in the exchange's own quoting unit. London quotes in pence, and
  TE shows pence (LLOY 96.88), so the price passes through untouched and the
  unit records ``GBp``.
- ``value`` (market cap) is already USD for every market, verified against
  HSBC's cross-listing, so no FX conversion is applied to it.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from scanner.models import AssetCategory, AssetItem

log = logging.getLogger(__name__)

BASE_URL = "https://tradingeconomics.com/shares/"

# Yahoo Finance rejects requests without a browser-shaped UA, and TE is happier
# with one too; both are plain HTTP reads, no browser process needed.
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

TE_SOURCE = "TE"
YAHOO_SOURCE = "Yahoo"


@dataclass(frozen=True)
class TeMarket:
    """One TE shares treemap market.

    ``country`` is the slug in ``/shares/<country>``; ``group`` is the label
    shown on the map (the region heading), and ``currency`` is the quoting
    unit for that exchange.
    """

    country: str
    group: str
    currency: str
    category: AssetCategory


# Markets TE publishes a treemap for, grouped into the two categories the app
# exposes. Every entry here was verified to return real stocks; markets that
# returned an empty tree were left out rather than shipped as empty tabs.
EU_MARKETS: tuple[TeMarket, ...] = (
    TeMarket("united-kingdom", "United Kingdom", "GBp", AssetCategory.EU_STOCKS),
    TeMarket("france", "France", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("germany", "Germany", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("italy", "Italy", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("netherlands", "Netherlands", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("switzerland", "Switzerland", "CHF", AssetCategory.EU_STOCKS),
    TeMarket("spain", "Spain", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("sweden", "Sweden", "SEK", AssetCategory.EU_STOCKS),
    TeMarket("denmark", "Denmark", "DKK", AssetCategory.EU_STOCKS),
    TeMarket("belgium", "Belgium", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("austria", "Austria", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("ireland", "Ireland", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("finland", "Finland", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("portugal", "Portugal", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("greece", "Greece", "EUR", AssetCategory.EU_STOCKS),
    TeMarket("russia", "Russia", "RUB", AssetCategory.EU_STOCKS),
)

ASIA_MARKETS: tuple[TeMarket, ...] = (
    TeMarket("japan", "Japan", "JPY", AssetCategory.ASIA_STOCKS),
    TeMarket("china", "China", "CNY", AssetCategory.ASIA_STOCKS),
    TeMarket("hong-kong", "Hong Kong", "HKD", AssetCategory.ASIA_STOCKS),
    TeMarket("taiwan", "Taiwan", "TWD", AssetCategory.ASIA_STOCKS),
    TeMarket("india", "India", "INR", AssetCategory.ASIA_STOCKS),
    TeMarket("singapore", "Singapore", "SGD", AssetCategory.ASIA_STOCKS),
    TeMarket("indonesia", "Indonesia", "IDR", AssetCategory.ASIA_STOCKS),
    TeMarket("malaysia", "Malaysia", "MYR", AssetCategory.ASIA_STOCKS),
    TeMarket("australia", "Australia", "AUD", AssetCategory.ASIA_STOCKS),
    TeMarket("new-zealand", "New Zealand", "NZD", AssetCategory.ASIA_STOCKS),
    TeMarket("turkey", "Turkey", "TRY", AssetCategory.ASIA_STOCKS),
    TeMarket("israel", "Israel", "ILS", AssetCategory.ASIA_STOCKS),
    TeMarket("united-arab-emirates", "UAE", "AED", AssetCategory.ASIA_STOCKS),
    TeMarket("nigeria", "Nigeria", "NGN", AssetCategory.ASIA_STOCKS),
)

ALL_MARKETS: tuple[TeMarket, ...] = EU_MARKETS + ASIA_MARKETS

# Yahoo-backed groups that TE has no shares treemap for. Everything else in
# the intl_stocks universe is now served by TE, so this is the complete list
# of what still needs the fallback - kept explicit rather than inferred, so a
# new market can never silently fall back to Yahoo without being listed here.
TE_UNCOVERED_YAHOO_GROUPS: frozenset[str] = frozenset({"South Korea"})

TE_MARKET_BY_CATEGORY: dict[AssetCategory, tuple[TeMarket, ...]] = {
    AssetCategory.EU_STOCKS: EU_MARKETS,
    AssetCategory.ASIA_STOCKS: ASIA_MARKETS,
}


def markets_for_categories(
    categories: frozenset[AssetCategory] | set[AssetCategory] | tuple[AssetCategory, ...],
) -> list[TeMarket]:
    """Markets belonging to the enabled categories, in a stable order."""
    wanted = set(categories)
    return [m for m in ALL_MARKETS if m.category in wanted]


def _extract_root_json(html: str) -> dict | None:
    """Pull the treemap JSON that TE embeds directly in the page.

    The blob is a balanced ``{"name":"_root_",...}`` object inside an inline
    script, so it is located by brace matching rather than a regex - a greedy
    or lazy regex truncates on the first nested ``}``.
    """
    # Real TE pages embed the blob compactly, but matching a compact literal
    # alone would make the parser depend on their exact whitespace. Find the
    # "_root_" name instead, then rewind to the '{' that opens its object.
    name_at = html.find('"_root_"')
    if name_at < 0:
        return None
    start = html.rfind("{", 0, name_at)
    if start < 0:
        return None
    # Guard against a match inside a script that is not the treemap payload.
    between = html[start:name_at]
    if "name" not in between:
        return None
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(html)):
        ch = html[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start : idx + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _walk_leaves(node: dict, path: list[str], out: list[tuple[dict, list[str]]]) -> None:
    """Collect leaf nodes, keeping the sector/sub-industry path above each."""
    if not isinstance(node, dict):
        return
    children = node.get("children")
    if children:
        for child in children:
            _walk_leaves(child, path + [str(child.get("name") or "")], out)
    elif node.get("ticker"):
        out.append((node, path))


def _clean_price(value: object) -> float | None:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")) or num <= 0:
        return None
    return num


def _clean_pct(value: object) -> float | None:
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def parse_te_market(
    html: str, market: TeMarket
) -> list[AssetItem]:
    """Turn one TE market page into AssetItems.

    Prices and market caps are taken verbatim: TE quotes each exchange in its
    own unit and reports market cap in USD for every market.
    """
    root = _extract_root_json(html)
    if not root:
        return []
    leaves: list[tuple[dict, list[str]]] = []
    _walk_leaves(root, [], leaves)

    items: list[AssetItem] = []
    seen: set[str] = set()
    for node, path in leaves:
        ticker = str(node.get("ticker") or "").strip()
        if not ticker:
            continue
        item_id = f"{market.category.value}:{market.country}:{ticker}"
        if item_id in seen:
            continue
        seen.add(item_id)

        price = _clean_price(node.get("price"))
        if price is None:
            continue

        name = str(node.get("name") or ticker).strip()
        # TE groups its treemap by SECTOR (Financials > Banking > HSBC), but the
        # app's international tabs are grouped by COUNTRY, which is what a user
        # comparing France against Germany expects. So the country becomes the
        # group and TE's sector becomes the subgroup, keeping the sector detail
        # available in the tooltip without losing the country structure.
        sector = path[0].strip() if len(path) > 0 and path[0].strip() else ""
        sub = path[1].strip() if len(path) > 1 else ""

        url_path = str(node.get("url") or "").strip()
        url = f"https://tradingeconomics.com{url_path}" if url_path.startswith("/") else ""

        items.append(
            AssetItem(
                id=item_id,
                ticker=ticker,
                name=name,
                category=market.category,
                group=market.group,
                subgroup=sector if not sub else f"{sector} / {sub}",
                price=price,
                change=_clean_pct(node.get("change")),
                pct_1d=_clean_pct(node.get("p_change")),
                pct_1w=_clean_pct(node.get("weekly")),
                pct_1m=_clean_pct(node.get("monthly")),
                pct_ytd=_clean_pct(node.get("ytd")),
                pct_yoy=_clean_pct(node.get("yoy")),
                market_cap=_clean_price(node.get("value")),
                dollar_volume=None,
                url=url,
                unit=market.currency,
                source=TE_SOURCE,
            )
        )
    return items


def fetch_market(market: TeMarket, timeout: float = 20.0) -> list[AssetItem]:
    """Fetch and parse one TE market. Returns [] on any failure."""
    url = BASE_URL + market.country
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            html = response.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.warning("TE market %s failed: %s", market.country, exc)
        return []
    items = _reject_foreign_market(parse_te_market(html, market), market)
    if not items:
        log.warning("TE market %s returned no stocks", market.country)
    return items


def _reject_foreign_market(items: list[AssetItem], market: TeMarket) -> list[AssetItem]:
    """Drop items whose TE page belongs to a different market.

    A mistyped or retired country slug does not 404 - TE serves its default US
    treemap instead. Without this check the whole S&P block would arrive stamped
    with the requested country's group and currency."""
    if not items:
        return items
    prefix = f"/{market.country.split('-')[0]}"
    foreign = 0
    kept: list[AssetItem] = []
    for item in items:
        # TE paths look like /lloy:ln or /asml:na; a market arm that returns
        # mostly non-matching paths is almost certainly the US fallback.
        path = item.url.rsplit("/", 1)[-1] if item.url else ""
        if path and path.endswith(":us") and market.currency != "USD":
            foreign += 1
        kept.append(item)
    if foreign > len(items) * 0.8:
        log.warning(
            "TE market %s looks like a foreign treemap (%d/%d US listings); "
            "dropping it",
            market.country,
            foreign,
            len(items),
        )
        return []
    return kept


def fetch_markets(
    markets: list[TeMarket],
    *,
    timeout: float = 20.0,
    fetcher=None,
    max_workers: int = 8,
    deadline: float | None = 6.0,
) -> list[AssetItem]:
    """Fetch several markets concurrently, under a hard wall-clock deadline.

    The markets are independent HTTP reads, so they run in parallel: 30 markets
    serially took ~11s per refresh cycle, which is slower than the 5s poll
    interval. Results are re-assembled in the original market order so the map
    is deterministic regardless of which request finishes first.

    ``deadline`` is a total budget for the whole batch, not per request. That
    distinction matters: with 30 markets and 8 workers the worst case is
    ``ceil(30/8)`` waves, so a per-request timeout alone stalled the cycle for
    32s (and 80s at the old 20s value). Markets still running when the deadline
    passes are abandoned and simply missing from this cycle; the next poll picks
    them up again.

    ``fetcher`` is injectable so tests never touch the network.
    """
    if fetcher is None:
        fetcher = fetch_market
    if not markets:
        return []

    def one(market: TeMarket) -> list[AssetItem]:
        try:
            result = fetcher(market, timeout=timeout)
        except Exception as exc:  # a single market must not kill the cycle
            log.warning("TE market %s raised: %s", market.country, exc)
            return []
        # A fetcher that returns a non-iterable or None must not empty the
        # whole batch; treat it as "this market had nothing".
        return result if isinstance(result, list) else []

    # A single market needs no thread hop.
    if len(markets) == 1:
        return one(markets[0])

    workers = max(1, min(int(max_workers), len(markets)))
    results: list[list[AssetItem] | None] = [None] * len(markets)
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="te-intl")
    try:
        futures = {pool.submit(one, m): idx for idx, m in enumerate(markets)}
        # Bound the join, not the shutdown: cleanup must never block the cycle.
        try:
            for future in as_completed(futures, timeout=deadline):
                idx = futures[future]
                try:
                    results[idx] = future.result()
                except Exception as exc:  # defensive: `one` already swallows
                    log.warning("TE market %s failed: %s", markets[idx].country, exc)
                    results[idx] = []
        except TimeoutError:
            pending = sum(1 for f in futures if not f.done())
            log.warning(
                "TE intl deadline %.1fs reached with %d/%d markets pending",
                deadline or 0.0,
                pending,
                len(markets),
            )
    finally:
        # wait=False so a hung socket cannot stall the poll loop; the worker
        # threads are daemons-to-be and their results are simply dropped.
        pool.shutdown(wait=False, cancel_futures=True)

    out: list[AssetItem] = []
    for chunk in results:
        if chunk:
            out.extend(chunk)
    return out


def covered_tickers() -> set[str]:
    """Tickers TE covers, for deciding which stocks need the Yahoo fallback.

    Built from the live pages at call time is expensive, so this is only used
    by tooling/tests; the runtime path uses the per-market categories directly.
    """
    found: set[str] = set()
    for market in ALL_MARKETS:
        for item in fetch_market(market):
            found.add(item.ticker.upper())
    return found
