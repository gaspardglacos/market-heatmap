from __future__ import annotations

import asyncio
import atexit
import json
import math
import os
import random
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable
from urllib.parse import urlparse

from scanner.models import AssetCategory, AssetItem

try:
    import websockets
except ImportError:  # pragma: no cover - runtime dependency
    websockets = None  # type: ignore[assignment]


CATEGORY_URLS: dict[AssetCategory, str] = {
    AssetCategory.STOCKS: "https://tradingeconomics.com/shares/treemap",
    AssetCategory.INDEXES: "https://tradingeconomics.com/stocks/treemap",
    AssetCategory.CRYPTOS: "https://tradingeconomics.com/crypto/treemap",
    AssetCategory.BONDS: "https://tradingeconomics.com/bonds",
    AssetCategory.CURRENCIES: "https://tradingeconomics.com/currencies",
    AssetCategory.COMMODITIES: "https://tradingeconomics.com/commodities",
}

# Canonical G8 currencies in interbank base/quote priority order, producing
# all 28 major forex pairs (7 USD majors + 21 crosses).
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
MAJOR_FOREX_PAIRS: tuple[tuple[str, str], ...] = tuple(
    (G8_CURRENCIES[i], G8_CURRENCIES[j])
    for i in range(len(G8_CURRENCIES))
    for j in range(i + 1, len(G8_CURRENCIES))
)
_CURRENCY_NAMES: dict[str, str] = {
    "EUR": "Euro",
    "GBP": "British Pound",
    "AUD": "Australian Dollar",
    "NZD": "New Zealand Dollar",
    "USD": "US Dollar",
    "CAD": "Canadian Dollar",
    "CHF": "Swiss Franc",
    "JPY": "Japanese Yen",
}

# Stablecoins tracked against a fixed peg rather than a market. Their "move" is
# peg noise in the hundredths of a percent, so they occupy a large slice of the
# market-cap-sized map while telling you nothing, and they distort the Cryptos
# sector average that Vs Sector mode compares against.
EXCLUDED_CRYPTO_TICKERS: frozenset[str] = frozenset({"USDT", "USDC"})

# Non-physical tables on Trading Economics /commodities: composite commodity
# indexes (already covered conceptually by Indexes) and wholesale day-ahead
# electricity auctions (country names with 100-300%+ daily auction spikes).
EXCLUDED_COMMODITY_GROUPS: frozenset[str] = frozenset({"index", "electricity"})

# Disambiguate commodity group names that collide with Stock sectors in
# MAP FILTER / excluded_groups (e.g. Stocks already owns "Energy").
_COMMODITY_GROUP_NAMES: dict[str, str] = {
    "energy": "Energy & Fuels",
}

# Short, scannable heatmap labels keyed by lowercased TE commodity name.
_COMMODITY_TICKERS: dict[str, str] = {
    # Energy
    "crude oil": "WTI",
    "brent": "BRENT",
    "natural gas": "NATGAS",
    "gasoline": "GASOLINE",
    "heating oil": "HEATOIL",
    "coal": "COAL",
    "eu gas": "EU GAS",
    "uk gas": "UK GAS",
    "ethanol": "ETHANOL",
    "naphtha": "NAPHTHA",
    "propane": "PROPANE",
    "uranium": "URANIUM",
    "methanol": "METHANOL",
    "coking coal": "COK COAL",
    "lng jkm": "LNG JKM",
    "german gas": "DE GAS",
    "urals oil": "URALS",
    # Metals
    "gold": "GOLD",
    "silver": "SILVER",
    "copper": "COPPER",
    "steel": "STEEL",
    "lithium": "LITHIUM",
    "iron ore cny": "IRON CNY",
    "platinum": "PLAT",
    "scrap aluminum": "SCRAP AL",
    "iron ore": "IRON ORE",
    "silicon": "SILICON",
    "scrap steel": "SCRAP ST",
    "titanium": "TITANIUM",
    "hrc steel": "HRC",
    "aluminum alloy": "AL ALLOY",
    "cobalt hydroxide": "CO HYD",
    # Agricultural
    "soybeans": "SOY",
    "wheat": "WHEAT",
    "lumber": "LUMBER",
    "palm oil": "PALM OIL",
    "cheese": "CHEESE",
    "milk": "MILK",
    "rubber": "RUBBER",
    "orange juice": "OJ",
    "coffee": "COFFEE",
    "cotton": "COTTON",
    "rice": "RICE",
    "canola": "CANOLA",
    "oat": "OAT",
    "wool": "WOOL",
    "sugar": "SUGAR",
    "cocoa": "COCOA",
    "tea": "TEA",
    "sunflower oil": "SUN OIL",
    "rapeseed": "RAPESEED",
    "barley": "BARLEY",
    "butter": "BUTTER",
    "corn": "CORN",
    # Industrial
    "bitumen": "BITUMEN",
    "cobalt": "COBALT",
    "lead": "LEAD",
    "aluminum": "ALUM",
    "tin": "TIN",
    "zinc": "ZINC",
    "nickel": "NICKEL",
    "molybdenum": "MOLY",
    "palladium": "PALLAD",
    "rhodium": "RHODIUM",
    "phosphorus": "PHOSPH",
    "polyethylene": "POLYETH",
    "polyvinyl": "PVC",
    "polypropylene": "POLYPRO",
    "synthetic rubber": "SYN RUB",
    "soda ash": "SODA ASH",
    "neodymium": "NEODYM",
    "styrene": "STYRENE",
    "sulfur": "SULFUR",
    "tellurium": "TELLUR",
    "urea": "UREA",
    "di-ammonium": "DAP",
    "magnesium": "MAGNES",
    "gallium": "GALLIUM",
    "germanium": "GERMAN",
    "manganese": "MANGAN",
    "indium": "INDIUM",
    "kraft pulp": "PULP",
    # Livestock
    "feeder cattle": "FEEDER",
    "live cattle": "CATTLE",
    "lean hogs": "HOGS",
    "beef": "BEEF",
    "poultry": "POULTRY",
    "eggs us": "EGGS US",
    "eggs ch": "EGGS CN",
    "salmon": "SALMON",
}

BLOCKED_AD_TRACKER_PATTERNS = [
    "*googlesyndication*",
    "*doubleclick*",
    "*prebid*",
    "*id5-sync*",
    "*googletagmanager*",
    "*google-analytics*",
    "*adtrafficquality*",
    "*fundingchoicesmessages*",
    "*adsafeprotected*",
    "*criteo*",
]

COUNTRY_SHORT_CODES: dict[str, str] = {
    "United States": "US",
    "United Kingdom": "UK",
    "Germany": "DE",
    "France": "FR",
    "Italy": "IT",
    "Spain": "ES",
    "Japan": "JP",
    "China": "CN",
    "Canada": "CA",
    "Australia": "AU",
    "New Zealand": "NZ",
    "Switzerland": "CH",
    "Netherlands": "NL",
    "Belgium": "BE",
    "Austria": "AT",
    "Sweden": "SE",
    "Norway": "NO",
    "Denmark": "DK",
    "Finland": "FI",
    "Portugal": "PT",
    "Greece": "GR",
    "Ireland": "IE",
    "Poland": "PL",
    "Russia": "RU",
    "Turkey": "TR",
    "Brazil": "BR",
    "Mexico": "MX",
    "India": "IN",
    "South Korea": "KR",
    "Singapore": "SG",
    "Indonesia": "ID",
    "Malaysia": "MY",
    "Thailand": "TH",
    "Vietnam": "VN",
    "South Africa": "ZA",
    "Nigeria": "NG",
    "Kenya": "KE",
    "Zambia": "ZM",
    "Euro Area": "EU",
}


def parse_number(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s or s in ("—", "-", "N/A", "null", "None"):
        return None
    s = (
        s.replace("\u2212", "-")
        .replace(",", "")
        .replace("%", "")
        .replace("$", "")
        .replace("+", "")
        .strip()
    )
    try:
        return float(s)
    except ValueError:
        return None


def _parse_title_metrics(title_text: str) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    if not title_text:
        return out
    for line in title_text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        val = parse_number(v)
        if key == "value":
            out["value"] = val
        elif key == "change":
            out["change"] = val
        elif key == "monthly":
            out["monthly"] = val
        elif key == "ytd":
            out["ytd"] = val
    return out


def parse_treemap_records(
    raw_nodes: list[dict[str, Any]], category: AssetCategory
) -> list[AssetItem]:
    items: list[AssetItem] = []
    seen_ids: set[str] = set()

    for node in raw_nodes:
        ticker = str(node.get("ticker") or "").strip()
        if not ticker:
            continue
        # Skip stablecoins at the source, so they never reach the map, the
        # movers strip, the sector averages, or the volume fetch.
        if category is AssetCategory.CRYPTOS and ticker.upper() in EXCLUDED_CRYPTO_TICKERS:
            continue
        item_id = f"{category.value}:{ticker}"
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)

        name = str(node.get("name") or ticker).strip()
        group = str(node.get("group") or category.value).strip()
        subgroup = str(node.get("subgroup") or "").strip()

        d3_price = parse_number(node.get("price"))
        d3_change = parse_number(node.get("change"))
        d3_pct_1d = parse_number(node.get("p_change"))
        weekly = parse_number(node.get("weekly"))
        monthly = parse_number(node.get("monthly"))
        ytd = parse_number(node.get("ytd"))
        yoy = parse_number(node.get("yoy"))
        market_cap = parse_number(node.get("value"))

        live_pct = parse_number(node.get("live_pct"))
        title_metrics = _parse_title_metrics(str(node.get("title_text") or ""))
        if live_pct is None:
            live_pct = title_metrics.get("change")
        pct_1d = live_pct if live_pct is not None else d3_pct_1d

        if title_metrics.get("monthly") is not None and monthly is None:
            monthly = title_metrics["monthly"]
        if title_metrics.get("ytd") is not None and ytd is None:
            ytd = title_metrics["ytd"]

        # Preserve decimal precision from d3_price while adjusting for live % movement
        price = d3_price
        change = d3_change
        if (
            d3_price is not None
            and d3_pct_1d is not None
            and pct_1d is not None
            and abs(pct_1d - d3_pct_1d) > 1e-4
            and abs(1.0 + d3_pct_1d / 100.0) > 1e-6
        ):
            prev_close = d3_price / (1.0 + d3_pct_1d / 100.0)
            price = prev_close * (1.0 + pct_1d / 100.0)
            change = price - prev_close
        elif price is None:
            price = title_metrics.get("value")

        items.append(
            AssetItem(
                id=item_id,
                ticker=ticker,
                name=name,
                category=category,
                group=group,
                subgroup=subgroup,
                price=price,
                change=change,
                pct_1d=pct_1d,
                pct_1w=weekly,
                pct_1m=monthly,
                pct_ytd=ytd,
                pct_yoy=yoy,
                market_cap=market_cap,
                url=str(node.get("url") or "").strip(),
            )
        )
    return items


def _bond_ticker_for_country(country: str, symbol: str) -> str:
    code = COUNTRY_SHORT_CODES.get(country)
    if code:
        return f"{code} 10Y"
    clean = re.sub(r"[^A-Za-z ]", "", country).strip()
    if len(clean) <= 10 and clean:
        return clean
    return symbol.split(":")[0][:8] or country[:8]


def parse_bonds_records(raw_tables: list[dict[str, Any]]) -> list[AssetItem]:
    items_by_symbol: dict[str, AssetItem] = {}

    # Process regional tables after Major10Y so regional grouping wins on duplicates
    ordered = sorted(
        raw_tables,
        key=lambda t: 1 if str(t.get("region", "")).lower().startswith("major") else 0,
    )
    for tbl in ordered:
        region = str(tbl.get("region") or "Sovereign").strip()
        is_major = region.lower().startswith("major")
        for row in tbl.get("rows") or []:
            symbol = str(row.get("symbol") or "").strip()
            country = str(row.get("country") or "").strip()
            if not country:
                continue
            key = symbol or country
            if key in items_by_symbol:
                continue

            yield_val = parse_number(row.get("yield"))
            chg = parse_number(row.get("chg"))
            pct_1d: float | None = None
            if yield_val is not None and chg is not None:
                prev = yield_val - chg
                if abs(prev) > 1e-6:
                    pct_1d = (chg / prev) * 100.0

            group = "Major" if is_major else region
            items_by_symbol[key] = AssetItem(
                id=f"{AssetCategory.BONDS.value}:{key}",
                ticker=_bond_ticker_for_country(country, symbol),
                name=country,
                category=AssetCategory.BONDS,
                group=group,
                subgroup="10Y Sovereign",
                price=yield_val,
                change=chg,
                pct_1d=pct_1d,
                pct_1w=parse_number(row.get("weekly")),
                pct_1m=parse_number(row.get("monthly")),
                pct_ytd=parse_number(row.get("ytd")),
                pct_yoy=parse_number(row.get("yoy")),
                market_cap=None,
                url=str(row.get("url") or "").strip(),
            )
    return list(items_by_symbol.values())


def _finite(val: float | None) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    return val


def parse_currencies_records(raw_tables: list[dict[str, Any]]) -> list[AssetItem]:
    """Parse Trading Economics /currencies tables into all 28 G8 major forex pairs.

    The /currencies page exposes the 7 G8 USD majors directly (EURUSD, GBPUSD,
    AUDUSD, NZDUSD, USDCAD, USDCHF, USDJPY) via live Socket.IO updates. Any of
    the 28 pairs not directly present in the table (the 21 G8 crosses) is derived
    exactly via triangular cross-rates against USD across price and all five
    timeframes: pct(A/B) = ((1 + r_A) / (1 + r_B) - 1) * 100.
    """
    direct: dict[str, dict[str, Any]] = {}
    for tbl in raw_tables:
        for row in tbl.get("rows") or []:
            sym_raw = str(row.get("symbol") or "").strip()
            pair_raw = str(row.get("pair") or "").strip()
            sym_code = sym_raw.split(":")[0].replace("/", "").replace(" ", "").upper()
            pair_code = pair_raw.replace("/", "").replace(" ", "").upper()
            code = sym_code if len(sym_code) == 6 and sym_code.isalpha() else pair_code
            if len(code) != 6 or not code.isalpha():
                continue
            if code in direct:
                continue

            price = _finite(parse_number(row.get("price")))
            if price is None or price <= 0:
                continue
            pct_1d = _finite(parse_number(row.get("pct")))
            raw_chg = _finite(parse_number(row.get("chg")))
            # Trading Economics renders Chg as an unsigned magnitude on /currencies;
            # apply the sign from %Chg so negative moves carry a negative change.
            if raw_chg is not None and pct_1d is not None:
                if pct_1d < 0:
                    chg: float | None = -abs(raw_chg)
                elif pct_1d > 0:
                    chg = abs(raw_chg)
                else:
                    chg = raw_chg
            elif pct_1d is not None and (1.0 + pct_1d / 100.0) > 1e-6:
                prev = price / (1.0 + pct_1d / 100.0)
                chg = _finite(price - prev)
            else:
                chg = raw_chg

            direct[code] = {
                "price": price,
                "change": chg,
                "pct_1d": pct_1d,
                "pct_1w": _finite(parse_number(row.get("weekly"))),
                "pct_1m": _finite(parse_number(row.get("monthly"))),
                "pct_ytd": _finite(parse_number(row.get("ytd"))),
                "pct_yoy": _finite(parse_number(row.get("yoy"))),
                "url": str(row.get("url") or "").strip(),
            }

    # Normalize each G8 currency into live USD value and per-timeframe return factor
    # (1 + r_ccy_vs_usd) so cross-rate prices and returns are exact.
    tf_keys = ("pct_1d", "pct_1w", "pct_1m", "pct_ytd", "pct_yoy")
    usd_val: dict[str, float] = {"USD": 1.0}
    usd_factor: dict[str, dict[str, float]] = {
        "USD": {k: 1.0 for k in tf_keys}
    }

    for ccy in G8_CURRENCIES:
        if ccy == "USD":
            continue
        direct_usd = direct.get(f"{ccy}USD")
        inverse_usd = direct.get(f"USD{ccy}")
        if direct_usd is not None:
            usd_val[ccy] = direct_usd["price"]
            factors: dict[str, float] = {}
            for k in tf_keys:
                p = direct_usd[k]
                if p is not None and (1.0 + p / 100.0) > 1e-6:
                    factors[k] = 1.0 + p / 100.0
            usd_factor[ccy] = factors
        elif inverse_usd is not None:
            usd_val[ccy] = 1.0 / inverse_usd["price"]
            factors = {}
            for k in tf_keys:
                p = inverse_usd[k]
                if p is not None and (1.0 + p / 100.0) > 1e-6:
                    factors[k] = 1.0 / (1.0 + p / 100.0)
            usd_factor[ccy] = factors

    items: list[AssetItem] = []
    for base, quote in MAJOR_FOREX_PAIRS:
        ticker = f"{base}{quote}"
        is_usd_major = "USD" in (base, quote)
        group = "USD Majors" if is_usd_major else "Major Crosses"
        subgroup = f"{base}/{quote}"
        name = f"{_CURRENCY_NAMES[base]} / {_CURRENCY_NAMES[quote]}"
        default_url = f"/{ticker.lower()}:cur"

        row = direct.get(ticker)
        if row is not None:
            items.append(
                AssetItem(
                    id=f"{AssetCategory.CURRENCIES.value}:{ticker}",
                    ticker=ticker,
                    name=name,
                    category=AssetCategory.CURRENCIES,
                    group=group,
                    subgroup=subgroup,
                    price=row["price"],
                    change=row["change"],
                    pct_1d=row["pct_1d"],
                    pct_1w=row["pct_1w"],
                    pct_1m=row["pct_1m"],
                    pct_ytd=row["pct_ytd"],
                    pct_yoy=row["pct_yoy"],
                    market_cap=None,
                    url=row["url"] or default_url,
                )
            )
            continue

        if base not in usd_val or quote not in usd_val:
            continue

        cross_price = _finite(usd_val[base] / usd_val[quote])
        if cross_price is None or cross_price <= 0:
            continue
        base_f = usd_factor.get(base, {})
        quote_f = usd_factor.get(quote, {})
        cross_pcts: dict[str, float | None] = {}
        for k in tf_keys:
            if k in base_f and k in quote_f and quote_f[k] > 1e-9:
                cross_pcts[k] = _finite((base_f[k] / quote_f[k] - 1.0) * 100.0)
            else:
                cross_pcts[k] = None

        p1d = cross_pcts["pct_1d"]
        cross_chg: float | None = None
        if p1d is not None and (1.0 + p1d / 100.0) > 1e-6:
            prev_cross = cross_price / (1.0 + p1d / 100.0)
            cross_chg = _finite(cross_price - prev_cross)

        items.append(
            AssetItem(
                id=f"{AssetCategory.CURRENCIES.value}:{ticker}",
                ticker=ticker,
                name=name,
                category=AssetCategory.CURRENCIES,
                group=group,
                subgroup=subgroup,
                price=cross_price,
                change=cross_chg,
                pct_1d=cross_pcts["pct_1d"],
                pct_1w=cross_pcts["pct_1w"],
                pct_1m=cross_pcts["pct_1m"],
                pct_ytd=cross_pcts["pct_ytd"],
                pct_yoy=cross_pcts["pct_yoy"],
                market_cap=None,
                url=default_url,
            )
        )

    return items


def _commodity_ticker(name: str, symbol: str) -> str:
    mapped = _COMMODITY_TICKERS.get(name.strip().lower())
    if mapped:
        return mapped
    clean = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ]", "", name)).strip()
    if clean and len(clean) <= 8:
        return clean.upper()
    sym_code = symbol.split(":")[0].strip().upper()
    if sym_code and len(sym_code) <= 8:
        return sym_code
    return (clean or sym_code or name)[:8].strip().upper()


def parse_commodities_records(raw_tables: list[dict[str, Any]]) -> list[AssetItem]:
    """Parse Trading Economics /commodities tables into physical commodity items.

    Skips composite Index baskets and volatile wholesale Electricity tables so
    the map highlights physical Energy & Fuels, Metals, Industrial, Agricultural,
    and Livestock commodities with clean units and signed daily changes.
    """
    items: list[AssetItem] = []
    seen_symbols: set[str] = set()
    seen_names: set[str] = set()

    for tbl in raw_tables:
        raw_group = str(tbl.get("group") or "").strip() or "Commodities"
        if raw_group.lower() in EXCLUDED_COMMODITY_GROUPS:
            continue
        group = _COMMODITY_GROUP_NAMES.get(raw_group.lower(), raw_group)
        for row in tbl.get("rows") or []:
            symbol = str(row.get("symbol") or "").strip()
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            sym_key = symbol.upper()
            name_key = name.lower()
            if (sym_key and sym_key in seen_symbols) or name_key in seen_names:
                continue

            price = _finite(parse_number(row.get("price")))
            if price is None or price <= 0:
                continue
            pct_1d = _finite(parse_number(row.get("pct")))
            raw_chg = _finite(parse_number(row.get("chg")))
            # Trading Economics renders Chg as an unsigned magnitude on
            # /commodities; apply the sign from %Chg just like /currencies.
            if raw_chg is not None and pct_1d is not None:
                if pct_1d < 0:
                    chg: float | None = -abs(raw_chg)
                elif pct_1d > 0:
                    chg = abs(raw_chg)
                else:
                    chg = raw_chg
            elif pct_1d is not None and (1.0 + pct_1d / 100.0) > 1e-6:
                prev = price / (1.0 + pct_1d / 100.0)
                chg = _finite(price - prev)
            else:
                chg = raw_chg

            if sym_key:
                seen_symbols.add(sym_key)
            seen_names.add(name_key)
            key = sym_key or name_key
            items.append(
                AssetItem(
                    id=f"{AssetCategory.COMMODITIES.value}:{key}",
                    ticker=_commodity_ticker(name, symbol),
                    name=name,
                    category=AssetCategory.COMMODITIES,
                    group=group,
                    subgroup="",
                    price=price,
                    change=chg,
                    pct_1d=pct_1d,
                    pct_1w=_finite(parse_number(row.get("weekly"))),
                    pct_1m=_finite(parse_number(row.get("monthly"))),
                    pct_ytd=_finite(parse_number(row.get("ytd"))),
                    pct_yoy=_finite(parse_number(row.get("yoy"))),
                    market_cap=None,
                    url=str(row.get("url") or "").strip(),
                    unit=str(row.get("unit") or "").strip(),
                )
            )
    return items


TREEMAP_EXTRACT_JS = r"""
(() => {
  const gs = Array.from(document.querySelectorAll('svg g'));
  const out = [];
  for (const g of gs) {
    const node = g.__data__;
    const d = node && node.data;
    if (!d || !d.ticker) continue;
    let group = '';
    let subgroup = '';
    const p1 = node.parent && node.parent.data && node.parent.data.name;
    const p2 = node.parent && node.parent.parent && node.parent.parent.data && node.parent.parent.data.name;
    if (p2 && p2 !== '_root_') {
      group = p2;
      subgroup = (p1 && p1 !== '_root_') ? p1 : '';
    } else if (p1 && p1 !== '_root_') {
      group = p1;
    }
    const texts = Array.from(g.querySelectorAll('text'));
    const livePct = texts.length >= 2 ? texts[1].textContent.trim() : '';
    const titleEl = g.querySelector('title');
    out.push({
      group,
      subgroup,
      ticker: d.ticker,
      name: d.name,
      value: d.value,
      price: d.price,
      change: d.change,
      p_change: d.p_change,
      weekly: d.weekly,
      monthly: d.monthly,
      ytd: d.ytd,
      yoy: d.yoy,
      url: d.url,
      live_pct: livePct,
      title_text: titleEl ? titleEl.textContent : ''
    });
  }
  return out;
})()
"""

BONDS_EXTRACT_JS = r"""
(() => {
  const tables = Array.from(document.querySelectorAll('table'));
  const out = [];
  for (const tbl of tables) {
    const ths = Array.from(tbl.querySelectorAll('thead th'));
    const region = ths.length >= 2 ? ths[1].innerText.trim() : 'Sovereign';
    const rows = [];
    for (const tr of tbl.querySelectorAll('tbody tr')) {
      const tds = Array.from(tr.querySelectorAll('td'));
      if (tds.length < 8) continue;
      const anchor = tr.querySelector('a');
      rows.push({
        symbol: tr.getAttribute('data-symbol') || '',
        country: tds[1].innerText.trim(),
        yield: tds[2].innerText.trim(),
        chg: tds[3].innerText.trim(),
        weekly: tds[4].innerText.trim(),
        monthly: tds[5].innerText.trim(),
        ytd: tds[6].innerText.trim(),
        yoy: tds[7].innerText.trim(),
        url: anchor ? (anchor.getAttribute('href') || '') : ''
      });
    }
    if (rows.length > 0) {
      out.push({ region, rows });
    }
  }
  return out;
})()
"""

CURRENCIES_EXTRACT_JS = r"""
(() => {
  const tables = Array.from(document.querySelectorAll('table'));
  const out = [];
  for (const tbl of tables) {
    const colMap = {};
    let col = 0;
    const hdrRow = tbl.querySelector('thead tr');
    const ths = hdrRow ? hdrRow.querySelectorAll('th') : tbl.querySelectorAll('thead th');
    for (const th of ths) {
      const label = th.innerText.trim().toLowerCase();
      if (label && !(label in colMap)) {
        colMap[label] = col;
      }
      const span = parseInt(th.getAttribute('colspan') || '1', 10);
      col += (Number.isFinite(span) && span > 0) ? span : 1;
    }
    const idxPrice = ('price' in colMap) ? colMap['price'] : -1;
    if (idxPrice < 0) continue;
    const idxChg = ('chg' in colMap) ? colMap['chg'] : -1;
    const idxPct = ('%chg' in colMap) ? colMap['%chg'] : (('%' in colMap) ? colMap['%'] : -1);
    const idxWeekly = ('weekly' in colMap) ? colMap['weekly'] : -1;
    const idxMonthly = ('monthly' in colMap) ? colMap['monthly'] : -1;
    const idxYtd = ('ytd' in colMap) ? colMap['ytd'] : -1;
    const idxYoy = ('yoy' in colMap) ? colMap['yoy'] : -1;
    const rows = [];
    for (const tr of tbl.querySelectorAll('tbody tr')) {
      const tds = Array.from(tr.querySelectorAll('td'));
      if (tds.length <= idxPrice) continue;
      const pairTd = idxPrice > 0 ? tds[idxPrice - 1] : null;
      const anchor = (pairTd && pairTd.querySelector('a')) || tr.querySelector('a');
      const pairText = (anchor ? anchor.innerText : (pairTd ? pairTd.innerText : '')).trim();
      const cell = (i) => (i >= 0 && i < tds.length ? tds[i].innerText.trim() : '');
      rows.push({
        symbol: tr.getAttribute('data-symbol') || '',
        pair: pairText,
        price: cell(idxPrice),
        chg: cell(idxChg),
        pct: cell(idxPct),
        weekly: cell(idxWeekly),
        monthly: cell(idxMonthly),
        ytd: cell(idxYtd),
        yoy: cell(idxYoy),
        url: anchor ? (anchor.getAttribute('href') || '') : ''
      });
    }
    if (rows.length > 0) {
      out.push({ rows });
    }
  }
  return out;
})()
"""

COMMODITIES_EXTRACT_JS = r"""
(() => {
  const tables = Array.from(document.querySelectorAll('table'));
  const out = [];
  for (const tbl of tables) {
    const colMap = {};
    const hdrEntries = [];
    let col = 0;
    const hdrRow = tbl.querySelector('thead tr');
    const ths = Array.from(hdrRow ? hdrRow.querySelectorAll('th') : tbl.querySelectorAll('thead th'));
    for (const th of ths) {
      const rawText = th.innerText.trim();
      const label = rawText.toLowerCase();
      hdrEntries.push({ col, text: rawText });
      if (label && !(label in colMap)) {
        colMap[label] = col;
      }
      const span = parseInt(th.getAttribute('colspan') || '1', 10);
      col += (Number.isFinite(span) && span > 0) ? span : 1;
    }
    const idxPrice = ('price' in colMap) ? colMap['price'] : -1;
    if (idxPrice < 0) continue;
    const grpHdr = hdrEntries.find(e => e.col < idxPrice && e.text.length > 0);
    const group = grpHdr ? grpHdr.text : 'Commodities';
    const idxChg = ('chg' in colMap) ? colMap['chg'] : (('day' in colMap) ? colMap['day'] : -1);
    const idxPct = ('%chg' in colMap) ? colMap['%chg'] : (('%' in colMap) ? colMap['%'] : -1);
    const idxWeekly = ('weekly' in colMap) ? colMap['weekly'] : -1;
    const idxMonthly = ('monthly' in colMap) ? colMap['monthly'] : -1;
    const idxYtd = ('ytd' in colMap) ? colMap['ytd'] : -1;
    const idxYoy = ('yoy' in colMap) ? colMap['yoy'] : -1;
    const rows = [];
    for (const tr of tbl.querySelectorAll('tbody tr')) {
      const cells = [];
      for (const td of tr.querySelectorAll('td')) {
        const span = parseInt(td.getAttribute('colspan') || '1', 10);
        const count = (Number.isFinite(span) && span > 0) ? span : 1;
        for (let k = 0; k < count; k++) cells.push(td);
      }
      if (cells.length <= idxPrice) continue;
      const nameTd = idxPrice > 0 ? cells[idxPrice - 1] : cells[0];
      const anchor = nameTd ? nameTd.querySelector('a') : null;
      const lines = (nameTd ? nameTd.innerText : '')
        .split(/\r?\n/)
        .map(s => s.trim())
        .filter(Boolean);
      const anchorLines = (anchor ? anchor.innerText : '')
        .split(/\r?\n/)
        .map(s => s.trim())
        .filter(Boolean);
      const name = (anchorLines[0] || '') || (lines[0] || '');
      const unit = (lines.length > 1 && lines[lines.length - 1] !== name)
        ? lines[lines.length - 1]
        : '';
      const cell = (i) => (i >= 0 && i < cells.length ? cells[i].innerText.trim() : '');
      rows.push({
        symbol: tr.getAttribute('data-symbol') || '',
        name,
        unit,
        price: cell(idxPrice),
        chg: cell(idxChg),
        pct: cell(idxPct),
        weekly: cell(idxWeekly),
        monthly: cell(idxMonthly),
        ytd: cell(idxYtd),
        yoy: cell(idxYoy),
        url: anchor ? (anchor.getAttribute('href') || '') : ''
      });
    }
    if (rows.length > 0) {
      out.push({ group, rows });
    }
  }
  return out;
})()
"""


def _is_te_critical_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "tradingeconomics.com" or host.endswith(".tradingeconomics.com")


def _is_te_heartbeat_url(url: str) -> bool:
    return "io.tradingeconomics.com" in url


@dataclass
class CategoryTab:
    category: AssetCategory
    target_id: str
    session_id: str
    created_at: float
    last_heartbeat_at: float
    rate_limited_status: int | None = None
    next_refresh_at: float = 0.0
    io_heartbeats: int = 0


@dataclass
class CategoryHealth:
    """Per-category outcome of one poll cycle, for UI freshness indicators."""

    category: AssetCategory
    ok: bool
    item_count: int = 0
    heartbeat_age_s: float | None = None
    stale: bool = False
    rate_limited_status: int | None = None
    note: str = ""


@dataclass
class PollResult:
    items: list[AssetItem]
    status: str
    health: dict[AssetCategory, CategoryHealth] = field(default_factory=dict)


class TradingEconomicsClient:
    """Persistent Obscura CDP multi-tab scanner for Trading Economics overview pages."""

    def __init__(
        self,
        obscura_bin: str = "obscura",
        refresh_minutes: float = 45.0,
        recycle_hours: float = 6.0,
        stale_seconds: float = 60.0,
    ) -> None:
        self.obscura_bin = obscura_bin
        self.refresh_minutes = refresh_minutes
        self.recycle_hours = recycle_hours
        self.stale_seconds = stale_seconds

        self.proc: subprocess.Popen[bytes] | None = None
        self.ready_path: str | None = None
        self.pid: int | None = None
        self.ws: Any = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self.tabs: dict[AssetCategory, CategoryTab] = {}
        self._tabs_by_sid: dict[str, CategoryTab] = {}
        self.started_at: float = 0.0
        self.next_recycle_at: float = float("inf")
        self._backoff_attempt: int = 0
        self.backoff_until: float = 0.0
        self._atexit_registered = False

    async def start(self) -> float:
        if websockets is None:
            raise RuntimeError("The 'websockets' Python package is required.")

        fd, ready_path = tempfile.mkstemp(prefix="obscura_scanner_", suffix=".json")
        os.close(fd)
        try:
            os.remove(ready_path)
        except OSError:
            pass
        self.ready_path = ready_path

        t0 = time.perf_counter()
        self.proc = subprocess.Popen(
            [
                self.obscura_bin,
                "serve",
                "--stealth",
                "--quiet",
                "--host",
                "127.0.0.1",
                "-p",
                "0",
                "--ready-file",
                ready_path,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if not self._atexit_registered:
            atexit.register(self.close_sync)
            self._atexit_registered = True

        ready = await self._wait_for_ready_file(timeout=12.0)
        self.pid = int(ready["pid"])
        self.started_at = time.perf_counter()
        if self.recycle_hours > 0:
            self.next_recycle_at = self.started_at + (
                self.recycle_hours * 3600.0 * random.uniform(0.85, 1.15)
            )
        else:
            self.next_recycle_at = float("inf")

        ws_url = f"ws://{ready['host']}:{ready['port']}{ready['websocket_path']}"
        self.ws = await websockets.connect(ws_url, max_size=16 * 1024 * 1024)
        self._reader_task = asyncio.create_task(self._reader_loop())
        return (time.perf_counter() - t0) * 1000.0

    async def _wait_for_ready_file(self, timeout: float) -> dict[str, Any]:
        assert self.proc is not None and self.ready_path is not None
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"obscura serve exited early ({self.proc.returncode})")
            if os.path.exists(self.ready_path):
                try:
                    with open(self.ready_path, "r", encoding="utf-8") as f:
                        raw = f.read().strip()
                    if raw:
                        return json.loads(raw)
                except (OSError, json.JSONDecodeError):
                    pass
            await asyncio.sleep(0.02)
        raise TimeoutError("Timed out waiting for Obscura CDP ready file")

    async def _reader_loop(self) -> None:
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                msg_id = msg.get("id")
                if msg_id is not None and msg_id in self._pending:
                    fut = self._pending.pop(msg_id)
                    if not fut.done():
                        fut.set_result(msg)
                    continue

                sid = msg.get("sessionId")
                tab = self._tabs_by_sid.get(sid) if sid else None
                if tab is None:
                    continue

                if msg.get("method") == "Network.responseReceived":
                    resp = msg.get("params", {}).get("response", {})
                    url = resp.get("url", "")
                    status = int(resp.get("status", 0) or 0)
                    if _is_te_critical_url(url):
                        if status in (403, 429, 503):
                            tab.rate_limited_status = status
                        elif 200 <= status < 400 and _is_te_heartbeat_url(url):
                            tab.last_heartbeat_at = time.perf_counter()
                            tab.io_heartbeats += 1
        except asyncio.CancelledError:
            raise
        except Exception:
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("Obscura CDP WebSocket closed"))
            self._pending.clear()

    def is_alive(self) -> bool:
        return (
            self.proc is not None
            and self.proc.poll() is None
            and self._reader_task is not None
            and not self._reader_task.done()
        )

    async def call(
        self, method: str, params: dict[str, Any] | None = None, session_id: str | None = None
    ) -> dict[str, Any]:
        if self.ws is None:
            raise ConnectionError("Obscura CDP WebSocket is not connected")
        self._next_id += 1
        cid = self._next_id
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[cid] = fut
        payload: dict[str, Any] = {"id": cid, "method": method, "params": params or {}}
        if session_id is not None:
            payload["sessionId"] = session_id
        await self.ws.send(json.dumps(payload))
        resp = await fut
        if "error" in resp:
            raise RuntimeError(f"CDP {method} failed: {resp['error']}")
        return resp

    async def _open_category_tab(self, category: AssetCategory, timeout: float = 20.0) -> CategoryTab:
        url = CATEGORY_URLS[category]
        target = await self.call("Target.createTarget", {"url": "about:blank"})
        target_id = target["result"]["targetId"]
        attached = await self.call(
            "Target.attachToTarget", {"targetId": target_id, "flatten": True}
        )
        session_id = attached["result"]["sessionId"]

        now = time.perf_counter()
        refresh_s = (
            self.refresh_minutes * 60.0 * random.uniform(0.85, 1.15)
            if self.refresh_minutes > 0
            else float("inf")
        )
        tab = CategoryTab(
            category=category,
            target_id=target_id,
            session_id=session_id,
            created_at=now,
            last_heartbeat_at=now,
            next_refresh_at=now + refresh_s,
        )
        self._tabs_by_sid[session_id] = tab

        try:
            await self.call("Page.enable", session_id=session_id)
            await self.call("Runtime.enable", session_id=session_id)
            await self.call("Network.enable", session_id=session_id)
            await self.call(
                "Network.setBlockedURLs",
                {"urls": BLOCKED_AD_TRACKER_PATTERNS},
                session_id=session_id,
            )

            await asyncio.wait_for(
                self.call("Page.navigate", {"url": url}, session_id=session_id),
                timeout=timeout,
            )
            if tab.rate_limited_status is not None:
                raise RuntimeError(f"HTTP {tab.rate_limited_status} from {url}")

            # Wait briefly for D3 SVG or table rows to finish rendering. Opens now
            # run concurrently, so this patience costs max(one page), not the sum.
            ready_js = (
                "document.querySelectorAll('table tbody tr[data-symbol]').length > 0"
                if category
                in (AssetCategory.BONDS, AssetCategory.CURRENCIES, AssetCategory.COMMODITIES)
                else "document.querySelectorAll('svg g').length > 5"
            )
            deadline = time.perf_counter() + 15.0
            while time.perf_counter() < deadline:
                if tab.rate_limited_status is not None:
                    raise RuntimeError(f"HTTP {tab.rate_limited_status} from {url}")
                ev = await self.call(
                    "Runtime.evaluate",
                    {"expression": ready_js, "returnByValue": True},
                    session_id=session_id,
                )
                if ev.get("result", {}).get("result", {}).get("value") is True:
                    # Give io.min.js a brief moment to connect and populate initial ticks
                    await asyncio.sleep(0.5)
                    return tab
                await asyncio.sleep(0.15)
            raise TimeoutError(f"Timed out waiting for {category.value} content on {url}")
        except Exception:
            await self._close_tab(tab)
            raise

    async def _close_tab(self, tab: CategoryTab) -> None:
        self._tabs_by_sid.pop(tab.session_id, None)
        if self.is_alive():
            try:
                await asyncio.wait_for(
                    self.call("Target.closeTarget", {"targetId": tab.target_id}),
                    timeout=2.0,
                )
            except Exception:
                pass

    async def _extract_tab(self, tab: CategoryTab) -> list[AssetItem]:
        if tab.category == AssetCategory.BONDS:
            js = BONDS_EXTRACT_JS
        elif tab.category == AssetCategory.CURRENCIES:
            js = CURRENCIES_EXTRACT_JS
        elif tab.category == AssetCategory.COMMODITIES:
            js = COMMODITIES_EXTRACT_JS
        else:
            js = TREEMAP_EXTRACT_JS
        ev = await asyncio.wait_for(
            self.call(
                "Runtime.evaluate",
                {"expression": js, "returnByValue": True},
                session_id=tab.session_id,
            ),
            timeout=8.0,
        )
        val = ev.get("result", {}).get("result", {}).get("value")
        if not isinstance(val, list):
            return []
        if tab.category == AssetCategory.BONDS:
            return parse_bonds_records(val)
        if tab.category == AssetCategory.CURRENCIES:
            return parse_currencies_records(val)
        if tab.category == AssetCategory.COMMODITIES:
            return parse_commodities_records(val)
        return parse_treemap_records(val, tab.category)

    def _trigger_backoff(self) -> float:
        self._backoff_attempt += 1
        cap = min(300.0, 15.0 * (2 ** max(0, self._backoff_attempt - 1)))
        delay = random.uniform(cap * 0.6, cap)
        self.backoff_until = time.perf_counter() + delay
        return delay

    async def close_disabled_tabs(self, enabled_categories: set[AssetCategory]) -> None:
        disabled = [cat for cat in list(self.tabs.keys()) if cat not in enabled_categories]
        for cat in disabled:
            tab = self.tabs.pop(cat, None)
            if tab is not None:
                await self._close_tab(tab)

    async def poll_categories(
        self,
        enabled_categories: set[AssetCategory],
        on_progress: Callable[[int, int], None] | None = None,
    ) -> PollResult:
        """Close tabs for unchecked categories, open/renew enabled tabs, and extract live items.

        Tab launches stay staggered (politeness) but missing tabs open concurrently —
        their page content waits overlap, so one slow page never serializes startup
        into a single-category snapshot. Extraction of ready tabs also runs
        concurrently so one slow or failing tab neither delays nor zeroes out the
        others.
        """
        await self.close_disabled_tabs(enabled_categories)
        if not enabled_categories:
            return PollResult([], "No categories selected")

        now = time.perf_counter()
        if now < self.backoff_until:
            rem = self.backoff_until - now
            return PollResult([], f"Rate-limit cooldown ({rem:.0f}s remaining)")

        if not self.is_alive():
            await self.close()
            await self.start()

        # Recycle whole Obscura process cleanly if age exceeded
        if now >= self.next_recycle_at and self.tabs:
            new_client = TradingEconomicsClient(
                obscura_bin=self.obscura_bin,
                refresh_minutes=self.refresh_minutes,
                recycle_hours=self.recycle_hours,
                stale_seconds=self.stale_seconds,
            )
            try:
                await new_client.start()
                for cat in AssetCategory:
                    if cat in enabled_categories:
                        new_client.tabs[cat] = await new_client._open_category_tab(cat)
                        await asyncio.sleep(0.35)
                await self.close()
                self.proc = new_client.proc
                self.ready_path = new_client.ready_path
                self.pid = new_client.pid
                self.ws = new_client.ws
                self._next_id = new_client._next_id
                self._pending = new_client._pending
                self._reader_task = new_client._reader_task
                self.tabs = new_client.tabs
                self._tabs_by_sid = new_client._tabs_by_sid
                self.started_at = new_client.started_at
                self.next_recycle_at = new_client.next_recycle_at
                new_client.proc = None
                new_client._reader_task = None
                new_client.ws = None
            except Exception as exc:
                await new_client.close()
                delay = self._trigger_backoff()
                return PollResult([], f"Recycle failed ({exc}); backing off {delay:.0f}s")

        ordered_cats = [c for c in AssetCategory if c in enabled_categories]
        health: dict[AssetCategory, CategoryHealth] = {}

        # Phase A (polite but concurrent): launch missing tabs staggered by 0.5s so
        # their page content waits overlap — one slow page no longer serializes
        # startup into a single-category first snapshot. Each tab that comes ready
        # reports (opened, total) via on_progress for startup progress UI.
        missing = [cat for cat in ordered_cats if self.tabs.get(cat) is None]
        if missing:
            total_missing = len(missing)

            async def _open_one(
                cat: AssetCategory,
            ) -> tuple[AssetCategory, CategoryTab | None, Exception | None]:
                try:
                    return cat, await self._open_category_tab(cat), None
                except Exception as exc:
                    return cat, None, exc

            open_tasks: list[asyncio.Task] = []
            for idx, cat in enumerate(missing):
                if idx > 0:
                    await asyncio.sleep(0.5)
                open_tasks.append(asyncio.ensure_future(_open_one(cat)))

            rate_limited = False
            opened = 0
            for fut in asyncio.as_completed(open_tasks):
                cat, tab, exc = await fut
                opened += 1
                if exc is not None:
                    if "403" in str(exc) or "429" in str(exc) or "503" in str(exc):
                        rate_limited = True
                    else:
                        health[cat] = CategoryHealth(cat, ok=False, note=f"load error: {exc}")
                else:
                    self.tabs[cat] = tab
                    self._backoff_attempt = 0
                if on_progress is not None:
                    try:
                        on_progress(opened, total_missing)
                    except Exception:
                        pass
            if rate_limited:
                delay = self._trigger_backoff()
                return PollResult(
                    [], f"Rate limited while opening tabs; cooling down {delay:.0f}s", health
                )

        # Phase A2: renew stale/aged tabs and collect the ready set
        ready: dict[AssetCategory, CategoryTab] = {}
        for cat in ordered_cats:
            tab = self.tabs.get(cat)
            if tab is None:
                continue

            if tab.rate_limited_status is not None:
                status = tab.rate_limited_status
                self.tabs.pop(cat, None)
                await self._close_tab(tab)
                delay = self._trigger_backoff()
                return PollResult(
                    [], f"HTTP {status} on {cat.value}; cooling down {delay:.0f}s", health
                )

            # Silent blue-green tab renewal when token age or socket staleness triggers
            now = time.perf_counter()
            stale = (now - tab.last_heartbeat_at) >= self.stale_seconds and tab.io_heartbeats > 0
            if now >= tab.next_refresh_at or stale:
                try:
                    new_tab = await self._open_category_tab(cat)
                    self.tabs[cat] = new_tab
                    await self._close_tab(tab)
                    tab = new_tab
                    self._backoff_attempt = 0
                except Exception as exc:
                    if "403" in str(exc) or "429" in str(exc) or "503" in str(exc):
                        delay = self._trigger_backoff()
                        return PollResult(
                            [], f"HTTP rate limit during renewal ({delay:.0f}s)", health
                        )
                    tab.next_refresh_at = time.perf_counter() + 60.0
            ready[cat] = tab

        if not ready:
            return PollResult([], "No live tabs ready", health)

        # Phase B (local CDP reads): extract all ready tabs concurrently
        async def _extract_one(
            cat: AssetCategory, tab: CategoryTab
        ) -> tuple[AssetCategory, list[AssetItem] | None, str | None]:
            try:
                return cat, await self._extract_tab(tab), None
            except Exception as exc:
                return cat, None, str(exc)

        results = await asyncio.gather(
            *(_extract_one(cat, tab) for cat, tab in ready.items())
        )

        all_items: list[AssetItem] = []
        failures = 0
        for cat, items, err in results:
            tab = ready[cat]
            if err is not None:
                failures += 1
                self.tabs.pop(cat, None)
                await self._close_tab(tab)
                health[cat] = CategoryHealth(cat, ok=False, note=f"read error: {err}")
                continue
            all_items.extend(items)
            age = time.perf_counter() - tab.last_heartbeat_at
            health[cat] = CategoryHealth(
                cat,
                ok=True,
                item_count=len(items),
                heartbeat_age_s=age,
                stale=age >= self.stale_seconds and tab.io_heartbeats > 0,
            )

        status = f"LIVE · {len(all_items)} assets"
        if failures:
            status += f" ({failures} feed error{'s' if failures > 1 else ''})"
        return PollResult(all_items, status, health)

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass
            self.ws = None
        self.tabs.clear()
        self._tabs_by_sid.clear()
        self.close_sync()

    def close_sync(self) -> None:
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        self.proc = None
        if self.ready_path and os.path.exists(self.ready_path):
            try:
                os.remove(self.ready_path)
            except OSError:
                pass
        self.ready_path = None
