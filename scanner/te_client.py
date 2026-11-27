from __future__ import annotations

import asyncio
import atexit
import base64
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import tempfile
import time
import zlib
from dataclasses import dataclass, field, replace
from typing import Any, Callable
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from scanner.models import AssetCategory, AssetItem, G8_CURRENCIES, G8_CURRENCY_NAMES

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

TE_CATEGORIES: frozenset[AssetCategory] = frozenset(CATEGORY_URLS)

# All 28 G8 major forex pairs (7 USD majors + 21 crosses) in canonical order.
MAJOR_FOREX_PAIRS: tuple[tuple[str, str], ...] = tuple(
    (G8_CURRENCIES[i], G8_CURRENCIES[j])
    for i in range(len(G8_CURRENCIES))
    for j in range(i + 1, len(G8_CURRENCIES))
)
_CURRENCY_NAMES: dict[str, str] = G8_CURRENCY_NAMES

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
    # Ads & tracking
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
    "*clarity.ms*",
    "*hotjar*",
    "*facebook*",
    "*twitter*",
    "*linkedin*",
    # Non-data presentation assets (CSS, images, fonts, video, UI widgets)
    "*.css",
    "*.css?*",
    "*.png",
    "*.png?*",
    "*.jpg",
    "*.jpg?*",
    "*.jpeg",
    "*.jpeg?*",
    "*.gif",
    "*.gif?*",
    "*.webp",
    "*.webp?*",
    "*.svg",
    "*.svg?*",
    "*.ico",
    "*.ico?*",
    "*.woff",
    "*.woff?*",
    "*.woff2",
    "*.woff2?*",
    "*.ttf",
    "*.ttf?*",
    "*.eot",
    "*.eot?*",
    "*.mp4*",
    "*.webm*",
    "*fonts.googleapis.com*",
    "*fonts.gstatic.com*",
    "*te-mini-chart-preview*",
    "*bootstrap*",
    "*charts-api.tradingeconomics.com*",
]

# Immutable public CDN JS libraries shared across all 6 Trading Economics tabs.
# Cached once (with gzip download + disk persistence) and served via CDP Fetch
# so tabs 2..6 and renewals transfer 0 bytes for ~7 MB of static scripts.
STATIC_ASSET_FETCH_PATTERNS = [
    {"urlPattern": "*d3fy651gv2fhd3.cloudfront.net/js/*", "requestStage": "Request"},
    {"urlPattern": "*d2bkl1xeetjryo.cloudfront.net/te-treemap-d3.js*", "requestStage": "Request"},
    {"urlPattern": "*cdnjs.cloudflare.com/ajax/libs/jquery/*", "requestStage": "Request"},
]

_ASSET_CACHE_TTL_S = 7 * 24 * 3600.0


class _StaticAssetCache:
    """In-memory + on-disk cache with per-loop in-flight deduplication for immutable CDN JS."""

    _MAX_MEM_ENTRIES = 64

    def __init__(self, cache_dir: Path | None = None) -> None:
        self._dir = cache_dir or (Path(tempfile.gettempdir()) / "obscura_scanner_cdn_cache")
        self._mem: dict[str, str] = {}  # url -> base64 body
        self._inflight: dict[tuple[int, str], asyncio.Future[str]] = {}

    def _put_mem(self, url: str, b64: str) -> None:
        if len(self._mem) >= self._MAX_MEM_ENTRIES and url not in self._mem:
            oldest = next(iter(self._mem))
            self._mem.pop(oldest, None)
        self._mem[url] = b64

    def _disk_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        return self._dir / f"{digest}.js"

    def _read_disk(self, url: str) -> str | None:
        p = self._disk_path(url)
        try:
            st = p.stat()
            if (time.time() - st.st_mtime) > _ASSET_CACHE_TTL_S or st.st_size <= 0:
                return None
            return base64.b64encode(p.read_bytes()).decode("ascii")
        except OSError:
            return None

    def _write_disk(self, url: str, raw: bytes) -> None:
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            p = self._disk_path(url)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(raw)
            os.replace(tmp, p)
        except OSError:
            pass

    @staticmethod
    def _download_sync(url: str) -> bytes:
        req = Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept-Encoding": "gzip, deflate",
            },
        )
        with urlopen(req, timeout=8.0) as resp:
            data = resp.read()
            enc = (resp.headers.get("Content-Encoding") or "").lower()
            if "gzip" in enc:
                return gzip.decompress(data)
            if "deflate" in enc:
                try:
                    return zlib.decompress(data)
                except zlib.error:
                    return zlib.decompress(data, -zlib.MAX_WBITS)
            return data

    async def get_base64(self, url: str) -> str:
        cached = self._mem.get(url)
        if cached is not None:
            return cached

        disk = self._read_disk(url)
        if disk is not None:
            self._put_mem(url, disk)
            return disk

        loop = asyncio.get_running_loop()
        ikey = (id(loop), url)
        existing = self._inflight.get(ikey)
        if existing is not None:
            return await asyncio.shield(existing)

        fut: asyncio.Future[str] = loop.create_future()
        # Prevent "Future exception was never retrieved" when sole requester fails
        fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        self._inflight[ikey] = fut
        try:
            raw = await asyncio.to_thread(self._download_sync, url)
            b64 = base64.b64encode(raw).decode("ascii")
            self._put_mem(url, b64)
            self._write_disk(url, raw)
            if not fut.done():
                fut.set_result(b64)
            return b64
        except asyncio.CancelledError:
            if not fut.done():
                fut.cancel()
            raise
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            self._inflight.pop(ikey, None)


_SHARED_ASSET_CACHE = _StaticAssetCache()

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


def _parse_title_metrics(title_text: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not title_text:
        return out
    for line in title_text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip().lower()
        v_raw = v.strip()
        val = parse_number(v_raw)
        if key == "value":
            out["value"] = val
            out["value_raw"] = v_raw
        elif key == "change":
            out["change"] = val
        elif key == "monthly":
            out["monthly"] = val
        elif key == "ytd":
            out["ytd"] = val
    return out


def _title_value_is_live(
    d3_price: float | None,
    d3_pct_1d: float | None,
    pct_1d: float | None,
    title_val: float | None,
    title_val_raw: str,
) -> bool:
    """Detect when <title> 'Value:' holds a live Socket.IO match.io.p price vs
    the static D3 initial render (which formats d.price via d3.format(',d')/.2f/.4f).
    """
    if title_val is None or not math.isfinite(title_val):
        return False
    if d3_price is None or not math.isfinite(d3_price):
        return True
    if (
        d3_pct_1d is not None
        and pct_1d is not None
        and abs(pct_1d - d3_pct_1d) > 0.015
    ):
        # Socket.IO TE_UpdateTreeMap updates Value: and Change: atomically together.
        return True
    abs_p = abs(d3_price)
    if abs_p > 100.0:
        # Initial D3 uses d3.format(",d") -> integer, comma-grouped when >= 1000.
        # Socket.IO writes raw JS float string ('Value: ' + match.io.p): no commas,
        # exact decimals when fractional.
        if abs(title_val - d3_price) > 0.505:
            return True
        if abs(title_val) >= 1000.0 and "," not in title_val_raw:
            return True
        if "." in title_val_raw and abs(title_val - d3_price) > 1e-6:
            return True
        return False
    if abs_p > 10.0:
        # Initial D3 uses d3.format(".2f") (max rounding diff 0.005).
        return abs(title_val - d3_price) > 0.0051
    # Initial D3 uses d3.format(".4f") (max rounding diff 0.00005).
    return abs(title_val - d3_price) > 0.000051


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

        # Trading Economics' Socket.IO TE_UpdateTreeMap writes the exact live
        # price ('Value: ' + match.io.p) and live % ('Change: ' + pch) into
        # <title> without mutating g.__data__.data (which stays at the previous
        # session/page-load snapshot). Prefer <title> Value whenever Socket.IO
        # has updated it; never divide a prior session's d3_price by its own
        # prior-day % change across a session boundary!
        title_val = title_metrics.get("value")
        title_val_raw = str(title_metrics.get("value_raw") or "")
        price = d3_price
        change = d3_change
        if _title_value_is_live(d3_price, d3_pct_1d, pct_1d, title_val, title_val_raw):
            price = title_val
            if (
                price is not None
                and pct_1d is not None
                and abs(1.0 + pct_1d / 100.0) > 1e-6
            ):
                prev_close = price / (1.0 + pct_1d / 100.0)
                change = _finite(price - prev_close)
        elif (
            title_val is None
            and d3_price is not None
            and d3_pct_1d is not None
            and pct_1d is not None
            and abs(pct_1d - d3_pct_1d) > 1e-4
            and abs(1.0 + d3_pct_1d / 100.0) > 1e-6
        ):
            prev_close = d3_price / (1.0 + d3_pct_1d / 100.0)
            price = prev_close * (1.0 + pct_1d / 100.0)
            change = price - prev_close
        elif price is None:
            price = title_val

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
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.innerText.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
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
        chg: signedChg(tds[3]),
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
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.innerText.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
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
        chg: idxChg >= 0 && idxChg < tds.length ? signedChg(tds[idxChg]) : '',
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
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.innerText.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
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
        chg: idxChg >= 0 && idxChg < cells.length ? signedChg(cells[idxChg]) : '',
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

# Pre-compiled, layout-free (textContent), direct-DOM-ref delta extractors.
# Installed ONCE per tab into window.__tePoll; subsequent polls evaluate only
# _POLL_CALL_JS (41 bytes) instead of re-sending & re-parsing ~14 KB of JS.
# First call returns {"full": ...} and caches direct DOM node refs in window.__tePrev;
# steady-state polls read cached element .textContent directly and return {"u": 1}
# (~7 bytes) when unchanged or compact {"d": ...} deltas when values tick.
_POLL_CALL_JS = "window.__tePoll ? window.__tePoll() : {m:1}"

TREEMAP_DELTA_FN_JS = r"""() => {
  const prev = window.__tePrev;
  if (prev && prev.svg && prev.svg.isConnected && prev.gs.length === prev.n) {
    const refs = prev.refs;
    const d = [];
    let intact = true;
    for (let i = 0; i < refs.length; i++) {
      const r = refs[i];
      if (
        !r.g.isConnected ||
        (r.titleEl && !r.titleEl.isConnected) ||
        (r.txtEl && !r.txtEl.isConnected)
      ) {
        intact = false;
        break;
      }
      const rawTitle = r.titleEl ? r.titleEl.textContent : '';
      const rawTxt = r.txtEl ? r.txtEl.textContent : '';
      if (rawTitle !== r.rawTitle || rawTxt !== r.rawTxt) {
        r.rawTitle = rawTitle;
        r.rawTxt = rawTxt;
        let liveVal = '';
        let livePct = rawTxt.trim();
        if (rawTitle) {
          const lines = rawTitle.split('\n');
          for (let k = 0; k < lines.length; k++) {
            const ln = lines[k];
            const colon = ln.indexOf(':');
            if (colon < 0) continue;
            const key = ln.slice(0, colon).trim().toLowerCase();
            const val = ln.slice(colon + 1).trim();
            if (key === 'value') liveVal = val;
            else if (key === 'change' && !livePct) livePct = val;
          }
        }
        d.push([r.t, liveVal, livePct]);
      }
    }
    if (intact) {
      return d.length ? { d } : { u: 1 };
    }
  }
  const gs = document.querySelectorAll('svg g');
  const out = [];
  const refs = [];
  let treemapSvg = null;
  for (let i = 0; i < gs.length; i++) {
    const g = gs[i];
    const node = g.__data__;
    const d = node && node.data;
    if (!d || !d.ticker) continue;
    if (!treemapSvg) treemapSvg = g.ownerSVGElement || g.closest('svg');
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
    const texts = g.getElementsByTagName('text');
    const txtEl = texts.length >= 2 ? texts[1] : null;
    const rawTxt = txtEl ? txtEl.textContent : '';
    const livePct = rawTxt.trim();
    const titleEl = g.querySelector('title');
    const rawTitle = titleEl ? titleEl.textContent : '';
    refs.push({ t: d.ticker, g, titleEl, txtEl, rawTitle, rawTxt });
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
      title_text: rawTitle
    });
  }
  if (treemapSvg && refs.length > 0) {
    const liveGs = treemapSvg.getElementsByTagName('g');
    window.__tePrev = { svg: treemapSvg, gs: liveGs, n: liveGs.length, refs };
  } else {
    window.__tePrev = null;
  }
  return { full: out };
}"""

TREEMAP_DELTA_JS = f"({TREEMAP_DELTA_FN_JS})()"

BONDS_DELTA_FN_JS = r"""() => {
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.textContent.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
  const prev = window.__tePrev;
  if (prev && prev.refs.length > 0 && prev.trs.length === prev.trLen && prev.refs[0].tr.isConnected) {
    const refs = prev.refs;
    let byReg = null;
    let intact = true;
    for (let i = 0; i < refs.length; i++) {
      const r = refs[i];
      if (!r.tr.isConnected) { intact = false; break; }
      const yRaw = r.yTd.textContent;
      const cRaw = signedChg(r.cTd);
      if (yRaw !== r.yRaw || cRaw !== r.cRaw) {
        r.yRaw = yRaw;
        r.cRaw = cRaw;
        if (!byReg) byReg = Object.create(null);
        let arr = byReg[r.region];
        if (!arr) { arr = []; byReg[r.region] = arr; }
        arr.push({
          symbol: r.symbol,
          country: r.country,
          yield: yRaw.trim(),
          chg: cRaw,
          weekly: r.wTd.textContent.trim(),
          monthly: r.mTd.textContent.trim(),
          ytd: r.ytdTd.textContent.trim(),
          yoy: r.yoyTd.textContent.trim(),
          url: r.url
        });
      }
    }
    if (intact) {
      if (!byReg) return { u: 1 };
      const delta = [];
      for (const region in byReg) delta.push({ region, rows: byReg[region] });
      return { d: delta };
    }
  }
  const tables = Array.from(document.querySelectorAll('table')).map((tbl) => {
    const ths = tbl.querySelectorAll('thead th');
    const region = ths.length >= 2 ? ths[1].textContent.trim() : 'Sovereign';
    return { tbl, region, isMajor: region.toLowerCase().includes('major') ? 1 : 0 };
  });
  // Process regional tables before Major10Y so duplicate sovereigns keep regional group
  tables.sort((a, b) => a.isMajor - b.isMajor);
  const liveTrs = document.getElementsByTagName('tr');
  const trLen = liveTrs.length;
  const full = [];
  const refs = [];
  const seenSym = Object.create(null);
  const seenCtry = Object.create(null);
  for (let t = 0; t < tables.length; t++) {
    const { tbl, region } = tables[t];
    const trs = tbl.querySelectorAll('tbody tr');
    const rows = [];
    for (let i = 0; i < trs.length; i++) {
      const tr = trs[i];
      const tds = tr.querySelectorAll('td');
      if (tds.length < 8) continue;
      const symbol = (tr.getAttribute('data-symbol') || '').trim();
      const country = tds[1].textContent.trim();
      if (!country) continue;
      const symKey = symbol.toLowerCase();
      const ctryKey = country.toLowerCase();
      if ((symKey && seenSym[symKey]) || seenCtry[ctryKey]) continue;
      if (symKey) seenSym[symKey] = 1;
      seenCtry[ctryKey] = 1;
      const yRaw = tds[2].textContent;
      const cRaw = signedChg(tds[3]);
      const anchor = tr.querySelector('a');
      const url = anchor ? (anchor.getAttribute('href') || '') : '';
      refs.push({
        region, symbol, country, url, tr,
        yTd: tds[2], cTd: tds[3], wTd: tds[4], mTd: tds[5], ytdTd: tds[6], yoyTd: tds[7],
        yRaw, cRaw
      });
      rows.push({
        symbol,
        country,
        yield: yRaw.trim(),
        chg: cRaw,
        weekly: tds[4].textContent.trim(),
        monthly: tds[5].textContent.trim(),
        ytd: tds[6].textContent.trim(),
        yoy: tds[7].textContent.trim(),
        url
      });
    }
    if (rows.length) full.push({ region, rows });
  }
  window.__tePrev = refs.length ? { trs: liveTrs, trLen, refs } : null;
  return { full };
}"""

BONDS_DELTA_JS = f"({BONDS_DELTA_FN_JS})()"

CURRENCIES_DELTA_FN_JS = r"""() => {
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.textContent.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
  const prev = window.__tePrev;
  if (prev && prev.refs.length > 0 && prev.trs.length === prev.trLen && prev.refs[0].tr.isConnected) {
    const refs = prev.refs;
    let changed = false;
    let intact = true;
    for (let i = 0; i < refs.length; i++) {
      const r = refs[i];
      if (!r.tr.isConnected) { intact = false; break; }
      const pRaw = r.pTd ? r.pTd.textContent : '';
      const cRaw = signedChg(r.cTd);
      const pctRaw = r.pctTd ? r.pctTd.textContent : '';
      const wRaw = r.wTd ? r.wTd.textContent : '';
      if (pRaw !== r.pRaw || cRaw !== r.cRaw || pctRaw !== r.pctRaw || wRaw !== r.wRaw) {
        changed = true;
        r.pRaw = pRaw; r.cRaw = cRaw; r.pctRaw = pctRaw; r.wRaw = wRaw;
      }
    }
    if (intact) {
      if (!changed) return { u: 1 };
      const rows = [];
      for (let i = 0; i < refs.length; i++) {
        const r = refs[i];
        rows.push({
          symbol: r.symbol,
          pair: r.pair,
          price: r.pRaw.trim(),
          chg: r.cRaw,
          pct: r.pctRaw.trim(),
          weekly: r.wRaw.trim(),
          monthly: r.mTd ? r.mTd.textContent.trim() : '',
          ytd: r.ytdTd ? r.ytdTd.textContent.trim() : '',
          yoy: r.yoyTd ? r.yoyTd.textContent.trim() : '',
          url: r.url
        });
      }
      return { full: [{ rows }] };
    }
  }
  const G8_MAJORS = {
    EURUSD: 1, GBPUSD: 1, AUDUSD: 1, NZDUSD: 1, USDCAD: 1, USDCHF: 1, USDJPY: 1
  };
  const tables = document.querySelectorAll('table');
  const liveTrs = document.getElementsByTagName('tr');
  const trLen = liveTrs.length;
  const rows = [];
  const refs = [];
  const seen = Object.create(null);

  for (let t = 0; t < tables.length; t++) {
    const tbl = tables[t];
    const colMap = {};
    let col = 0;
    const hdrRow = tbl.querySelector('thead tr');
    const ths = hdrRow ? hdrRow.querySelectorAll('th') : tbl.querySelectorAll('thead th');
    for (let i = 0; i < ths.length; i++) {
      const th = ths[i];
      const label = th.textContent.trim().toLowerCase();
      if (label && !(label in colMap)) colMap[label] = col;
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

    const trs = tbl.querySelectorAll('tbody tr');
    for (let i = 0; i < trs.length; i++) {
      const tr = trs[i];
      const symRaw = tr.getAttribute('data-symbol') || '';
      const symCode = symRaw.split(':')[0].replace(/[/ ]/g, '').toUpperCase();
      const tds = tr.querySelectorAll('td');
      if (tds.length <= idxPrice) continue;
      let code = (symCode.length === 6) ? symCode : '';
      let pairTd = null;
      let anchor = null;
      let pairText = '';
      if (!code) {
        pairTd = idxPrice > 0 ? tds[idxPrice - 1] : null;
        anchor = (pairTd && pairTd.querySelector('a')) || tr.querySelector('a');
        pairText = (anchor ? anchor.textContent : (pairTd ? pairTd.textContent : '')).trim();
        code = pairText.replace(/[/ ]/g, '').toUpperCase();
      }
      if (!G8_MAJORS[code] || seen[code]) continue;
      seen[code] = 1;
      if (!anchor) {
        pairTd = idxPrice > 0 ? tds[idxPrice - 1] : null;
        anchor = (pairTd && pairTd.querySelector('a')) || tr.querySelector('a');
        pairText = (anchor ? anchor.textContent : code).trim();
      }
      const tdAt = (k) => (k >= 0 && k < tds.length ? tds[k] : null);
      const pTd = tdAt(idxPrice), cTd = tdAt(idxChg), pctTd = tdAt(idxPct);
      const wTd = tdAt(idxWeekly), mTd = tdAt(idxMonthly), ytdTd = tdAt(idxYtd), yoyTd = tdAt(idxYoy);
      const pRaw = pTd ? pTd.textContent : '';
      const cRaw = signedChg(cTd);
      const pctRaw = pctTd ? pctTd.textContent : '';
      const wRaw = wTd ? wTd.textContent : '';
      const url = anchor ? (anchor.getAttribute('href') || '') : '';
      refs.push({
        symbol: symRaw, pair: pairText, url, tr,
        pTd, cTd, pctTd, wTd, mTd, ytdTd, yoyTd,
        pRaw, cRaw, pctRaw, wRaw
      });
      rows.push({
        symbol: symRaw,
        pair: pairText,
        price: pRaw.trim(),
        chg: cRaw,
        pct: pctRaw.trim(),
        weekly: wRaw.trim(),
        monthly: mTd ? mTd.textContent.trim() : '',
        ytd: ytdTd ? ytdTd.textContent.trim() : '',
        yoy: yoyTd ? yoyTd.textContent.trim() : '',
        url
      });
    }
  }
  window.__tePrev = refs.length ? { trs: liveTrs, trLen, refs } : null;
  return { full: rows.length ? [{ rows }] : [] };
}"""

CURRENCIES_DELTA_JS = f"({CURRENCIES_DELTA_FN_JS})()"

COMMODITIES_DELTA_FN_JS = r"""() => {
  const signedChg = (td) => {
    if (!td) return '';
    const dv = td.getAttribute('data-value');
    if (dv != null && dv.trim() !== '') return dv.trim();
    const txt = td.textContent.trim();
    if (txt && !txt.startsWith('-') && td.querySelector('.market-negative-image')) return '-' + txt;
    return txt;
  };
  const prev = window.__tePrev;
  if (prev && prev.refs.length > 0 && prev.trs.length === prev.trLen && prev.refs[0].tr.isConnected) {
    const refs = prev.refs;
    let byGrp = null;
    let intact = true;
    for (let i = 0; i < refs.length; i++) {
      const r = refs[i];
      if (!r.tr.isConnected) { intact = false; break; }
      const pRaw = r.pTd ? r.pTd.textContent : '';
      const cRaw = signedChg(r.cTd);
      const pctRaw = r.pctTd ? r.pctTd.textContent : '';
      if (pRaw !== r.pRaw || cRaw !== r.cRaw || pctRaw !== r.pctRaw) {
        r.pRaw = pRaw; r.cRaw = cRaw; r.pctRaw = pctRaw;
        if (!byGrp) byGrp = Object.create(null);
        let arr = byGrp[r.group];
        if (!arr) { arr = []; byGrp[r.group] = arr; }
        arr.push({
          symbol: r.symbol,
          name: r.name,
          unit: r.unit,
          price: pRaw.trim(),
          chg: cRaw,
          pct: pctRaw.trim(),
          weekly: r.wTd ? r.wTd.textContent.trim() : '',
          monthly: r.mTd ? r.mTd.textContent.trim() : '',
          ytd: r.ytdTd ? r.ytdTd.textContent.trim() : '',
          yoy: r.yoyTd ? r.yoyTd.textContent.trim() : '',
          url: r.url
        });
      }
    }
    if (intact) {
      if (!byGrp) return { u: 1 };
      const delta = [];
      for (const group in byGrp) delta.push({ group, rows: byGrp[group] });
      return { d: delta };
    }
  }
  const SKIP = { index: 1, electricity: 1 };
  const tables = document.querySelectorAll('table');
  const liveTrs = document.getElementsByTagName('tr');
  const trLen = liveTrs.length;
  const full = [];
  const refs = [];
  const seenSym = Object.create(null);
  const seenName = Object.create(null);

  const extractNameUnit = (nameTd) => {
    const anchor = nameTd ? nameTd.querySelector('a') : null;
    const anchorLines = (anchor ? anchor.textContent : '')
      .split(/\r?\n/)
      .map(s => s.replace(/\s+/g, ' ').trim())
      .filter(Boolean);
    const name = anchorLines[0] || '';
    let unit = '';
    if (nameTd) {
      const cands = nameTd.querySelectorAll('div, small');
      for (let k = 0; k < cands.length; k++) {
        const el = cands[k];
        if (anchor && anchor.contains(el)) continue;
        const txt = el.textContent.replace(/\s+/g, ' ').trim();
        if (txt && txt !== name) { unit = txt; break; }
      }
    }
    if (!name || !unit) {
      const lines = (nameTd ? nameTd.textContent : '')
        .split(/\r?\n/)
        .map(s => s.replace(/\s+/g, ' ').trim())
        .filter(Boolean);
      const n2 = name || lines[0] || '';
      if (!unit && lines.length > 1 && lines[lines.length - 1] !== n2) {
        unit = lines[lines.length - 1];
      }
      return [n2, unit, anchor];
    }
    return [name, unit, anchor];
  };

  for (let t = 0; t < tables.length; t++) {
    const tbl = tables[t];
    const colMap = {};
    const hdrEntries = [];
    let col = 0;
    const hdrRow = tbl.querySelector('thead tr');
    const ths = hdrRow ? hdrRow.querySelectorAll('th') : tbl.querySelectorAll('thead th');
    for (let i = 0; i < ths.length; i++) {
      const th = ths[i];
      const rawText = th.textContent.trim();
      const label = rawText.toLowerCase();
      hdrEntries.push({ col, text: rawText });
      if (label && !(label in colMap)) colMap[label] = col;
      const span = parseInt(th.getAttribute('colspan') || '1', 10);
      col += (Number.isFinite(span) && span > 0) ? span : 1;
    }
    const idxPrice = ('price' in colMap) ? colMap['price'] : -1;
    if (idxPrice < 0) continue;
    const grpHdr = hdrEntries.find(e => e.col < idxPrice && e.text.length > 0);
    const group = grpHdr ? grpHdr.text : 'Commodities';
    if (SKIP[group.toLowerCase()]) continue;

    const idxChg = ('chg' in colMap) ? colMap['chg'] : (('day' in colMap) ? colMap['day'] : -1);
    const idxPct = ('%chg' in colMap) ? colMap['%chg'] : (('%' in colMap) ? colMap['%'] : -1);
    const idxWeekly = ('weekly' in colMap) ? colMap['weekly'] : -1;
    const idxMonthly = ('monthly' in colMap) ? colMap['monthly'] : -1;
    const idxYtd = ('ytd' in colMap) ? colMap['ytd'] : -1;
    const idxYoy = ('yoy' in colMap) ? colMap['yoy'] : -1;

    const trs = tbl.querySelectorAll('tbody tr');
    const rows = [];
    for (let i = 0; i < trs.length; i++) {
      const tr = trs[i];
      const rawTds = tr.querySelectorAll('td');
      let cells = rawTds;
      let hasSpan = false;
      for (let j = 0; j < rawTds.length; j++) {
        const sp = rawTds[j].getAttribute('colspan');
        if (sp && sp !== '1') { hasSpan = true; break; }
      }
      if (hasSpan) {
        cells = [];
        for (let j = 0; j < rawTds.length; j++) {
          const span = parseInt(rawTds[j].getAttribute('colspan') || '1', 10);
          const cnt = (Number.isFinite(span) && span > 0) ? span : 1;
          for (let k = 0; k < cnt; k++) cells.push(rawTds[j]);
        }
      }
      if (cells.length <= idxPrice) continue;
      const tdAt = (k) => (k >= 0 && k < cells.length ? cells[k] : null);
      const pTd = tdAt(idxPrice), cTd = tdAt(idxChg), pctTd = tdAt(idxPct);
      const wTd = tdAt(idxWeekly), mTd = tdAt(idxMonthly), ytdTd = tdAt(idxYtd), yoyTd = tdAt(idxYoy);
      const symbol = (tr.getAttribute('data-symbol') || '').trim();
      const nameTd = idxPrice > 0 ? cells[idxPrice - 1] : cells[0];
      const [name, unit, anchor] = extractNameUnit(nameTd);
      const symKey = symbol.toLowerCase();
      const nameKey = name.toLowerCase();
      if ((symKey && seenSym[symKey]) || (nameKey && seenName[nameKey])) continue;
      if (symKey) seenSym[symKey] = 1;
      if (nameKey) seenName[nameKey] = 1;
      const url = anchor ? (anchor.getAttribute('href') || '') : '';
      const pRaw = pTd ? pTd.textContent : '';
      const cRaw = signedChg(cTd);
      const pctRaw = pctTd ? pctTd.textContent : '';
      refs.push({
        group, symbol, name, unit, url, tr,
        pTd, cTd, pctTd, wTd, mTd, ytdTd, yoyTd,
        pRaw, cRaw, pctRaw
      });
      rows.push({
        symbol,
        name,
        unit,
        price: pRaw.trim(),
        chg: cRaw,
        pct: pctRaw.trim(),
        weekly: wTd ? wTd.textContent.trim() : '',
        monthly: mTd ? mTd.textContent.trim() : '',
        ytd: ytdTd ? ytdTd.textContent.trim() : '',
        yoy: yoyTd ? yoyTd.textContent.trim() : '',
        url
      });
    }
    if (rows.length) full.push({ group, rows });
  }
  window.__tePrev = refs.length ? { trs: liveTrs, trLen, refs } : null;
  return { full };
}"""

COMMODITIES_DELTA_JS = f"({COMMODITIES_DELTA_FN_JS})()"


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
    cached_items: list[AssetItem] | None = None
    cached_prev_close: dict[str, float] = field(default_factory=dict)
    last_changed: bool = True
    poll_installed: bool = False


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
    changed: bool = True


class TradingEconomicsClient:
    """Persistent Obscura CDP multi-tab scanner for Trading Economics overview pages."""

    def __init__(
        self,
        obscura_bin: str = "obscura",
        refresh_minutes: float = 45.0,
        recycle_hours: float = 6.0,
        stale_seconds: float = 60.0,
        asset_cache: _StaticAssetCache | None = None,
        register_atexit: bool = True,
    ) -> None:
        self.obscura_bin = obscura_bin
        self.refresh_minutes = refresh_minutes
        self.recycle_hours = recycle_hours
        self.stale_seconds = stale_seconds
        self._asset_cache = asset_cache or _SHARED_ASSET_CACHE
        self._register_atexit = register_atexit

        self.proc: subprocess.Popen[bytes] | None = None
        self.ready_path: str | None = None
        self.pid: int | None = None
        self.ws: Any = None
        self._next_id = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self.tabs: dict[AssetCategory, CategoryTab] = {}
        self._tabs_by_sid: dict[str, CategoryTab] = {}
        self._ws_io_rids: dict[tuple[str, str], bool] = {}
        self._fetch_tasks: set[asyncio.Task[Any]] = set()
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
        if self._register_atexit and not self._atexit_registered:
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

    async def _handle_fetch_paused(self, sid: str, params: dict[str, Any]) -> None:
        rid = params.get("requestId")
        if not rid:
            return
        url = (params.get("request") or {}).get("url", "")
        try:
            b64 = await self._asset_cache.get_base64(url)
            await self.call(
                "Fetch.fulfillRequest",
                {
                    "requestId": rid,
                    "responseCode": 200,
                    "responseHeaders": [
                        {"name": "Content-Type", "value": "application/javascript; charset=utf-8"},
                        {"name": "Access-Control-Allow-Origin", "value": "*"},
                    ],
                    "body": b64,
                },
                session_id=sid,
            )
        except Exception:
            try:
                await self.call("Fetch.continueRequest", {"requestId": rid}, session_id=sid)
            except Exception:
                pass

    async def _reader_loop(self) -> None:
        try:
            async for raw in self.ws:
                # Pre-filter noisy CDP events (requestWillBeSent, dataReceived,
                # loadingFinished) before invoking json.loads.
                if isinstance(raw, bytes):
                    raw_s = raw.decode("utf-8", errors="ignore")
                else:
                    raw_s = raw
                if (
                    '"id"' not in raw_s
                    and "Fetch.requestPaused" not in raw_s
                    and "Network.responseReceived" not in raw_s
                    and "Network.webSocket" not in raw_s
                ):
                    continue

                msg = json.loads(raw_s)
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

                method = msg.get("method")
                if method == "Fetch.requestPaused":
                    task = asyncio.create_task(
                        self._handle_fetch_paused(sid, msg.get("params") or {})
                    )
                    self._fetch_tasks.add(task)
                    task.add_done_callback(self._fetch_tasks.discard)
                elif method == "Network.responseReceived":
                    resp = (msg.get("params") or {}).get("response") or {}
                    url = resp.get("url", "")
                    status = int(resp.get("status", 0) or 0)
                    if _is_te_critical_url(url):
                        if status in (403, 429, 503):
                            tab.rate_limited_status = status
                        elif 200 <= status < 400 and _is_te_heartbeat_url(url):
                            tab.last_heartbeat_at = time.perf_counter()
                            tab.io_heartbeats += 1
                elif method == "Network.webSocketCreated":
                    p = msg.get("params") or {}
                    url = p.get("url", "")
                    rid = p.get("requestId", "")
                    if rid and _is_te_heartbeat_url(url):
                        self._ws_io_rids[(sid, rid)] = True
                elif method == "Network.webSocketFrameReceived":
                    rid = (msg.get("params") or {}).get("requestId", "")
                    if rid and self._ws_io_rids.get((sid, rid)):
                        tab.last_heartbeat_at = time.perf_counter()
                        tab.io_heartbeats += 1
                elif method == "Network.webSocketClosed":
                    rid = (msg.get("params") or {}).get("requestId", "")
                    if rid:
                        self._ws_io_rids.pop((sid, rid), None)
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
            # Skip unused Page.enable / Runtime.enable domains to cut event chatter;
            # batch Network + BlockedURLs + immutable CDN Fetch cache in 1 round-trip.
            setup_calls = [
                self.call("Network.enable", session_id=session_id),
                self.call(
                    "Network.setBlockedURLs",
                    {"urls": BLOCKED_AD_TRACKER_PATTERNS},
                    session_id=session_id,
                ),
            ]
            await asyncio.gather(*setup_calls)
            fetch_enabled = False
            try:
                await self.call(
                    "Fetch.enable",
                    {"patterns": STATIC_ASSET_FETCH_PATTERNS},
                    session_id=session_id,
                )
                fetch_enabled = True
            except Exception:
                pass

            await asyncio.wait_for(
                self.call("Page.navigate", {"url": url}, session_id=session_id),
                timeout=timeout,
            )
            if tab.rate_limited_status is not None:
                raise RuntimeError(f"HTTP {tab.rate_limited_status} from {url}")

            # Wait for table rows or populated D3 nodes (no blind post-ready sleep).
            ready_js = (
                "document.querySelectorAll('table tbody tr[data-symbol]').length > 0"
                if category
                in (AssetCategory.BONDS, AssetCategory.CURRENCIES, AssetCategory.COMMODITIES)
                else "(() => { const gs = document.querySelectorAll('svg g'); if (gs.length <= 5) return false; for (let i = 0; i < gs.length; i++) { const d = gs[i].__data__ && gs[i].__data__.data; if (d && d.ticker) return true; } return false; })()"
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
                    if fetch_enabled:
                        try:
                            await self.call("Fetch.disable", session_id=session_id)
                        except Exception:
                            pass
                    return tab
                await asyncio.sleep(0.03)
            raise TimeoutError(f"Timed out waiting for {category.value} content on {url}")
        except Exception:
            await self._close_tab(tab)
            raise

    async def _close_tab(self, tab: CategoryTab) -> None:
        self._tabs_by_sid.pop(tab.session_id, None)
        for key in [k for k in self._ws_io_rids if k[0] == tab.session_id]:
            self._ws_io_rids.pop(key, None)
        if self.is_alive():
            try:
                await asyncio.wait_for(
                    self.call("Target.closeTarget", {"targetId": tab.target_id}),
                    timeout=2.0,
                )
            except Exception:
                pass

    @staticmethod
    def _record_prev_close(tab: CategoryTab, items: list[AssetItem]) -> None:
        prev_map: dict[str, float] = {}
        for it in items:
            if (
                it.price is not None
                and it.pct_1d is not None
                and math.isfinite(it.price)
                and math.isfinite(it.pct_1d)
                and abs(1.0 + it.pct_1d / 100.0) > 1e-6
            ):
                prev_map[it.ticker] = it.price / (1.0 + it.pct_1d / 100.0)
        tab.cached_prev_close = prev_map

    @staticmethod
    def _apply_treemap_delta(tab: CategoryTab, deltas: list[list[Any]]) -> list[AssetItem]:
        assert tab.cached_items is not None
        # Supports 3-element [ticker, live_price_str, live_pct_str] from <title>+<text>
        # and backward-compatible 2-element [ticker, live_pct_str].
        updates: dict[str, tuple[float | None, float | None]] = {}
        for entry in deltas:
            if not isinstance(entry, list) or len(entry) < 2:
                continue
            ticker = str(entry[0])
            if len(entry) >= 3:
                live_price = _finite(parse_number(entry[1]))
                live_pct = _finite(parse_number(entry[2]))
            else:
                live_price = None
                live_pct = _finite(parse_number(entry[1]))
            updates[ticker] = (live_price, live_pct)
        if not updates:
            tab.last_changed = False
            return tab.cached_items

        changed = False
        new_items = list(tab.cached_items)
        prev_map = tab.cached_prev_close
        for idx, it in enumerate(new_items):
            upd = updates.get(it.ticker)
            if upd is None:
                continue
            live_price, live_pct = upd
            new_pct = live_pct if live_pct is not None else it.pct_1d

            if live_price is not None:
                # Exact real-time Socket.IO match.io.p price from <title>
                new_price = live_price
                if new_pct is not None and abs(1.0 + new_pct / 100.0) > 1e-6:
                    prev_close = new_price / (1.0 + new_pct / 100.0)
                    new_chg = _finite(new_price - prev_close)
                    if math.isfinite(prev_close):
                        prev_map[it.ticker] = prev_close
                else:
                    new_chg = it.change
            elif new_pct is not None and new_pct != it.pct_1d:
                prev_close = prev_map.get(it.ticker)
                if prev_close is not None:
                    new_price = prev_close * (1.0 + new_pct / 100.0)
                    new_chg = _finite(new_price - prev_close)
                else:
                    new_price = it.price
                    new_chg = it.change
            else:
                continue

            if new_price == it.price and new_pct == it.pct_1d and new_chg == it.change:
                continue
            new_items[idx] = replace(it, price=new_price, change=new_chg, pct_1d=new_pct)
            changed = True

        tab.cached_items = new_items
        tab.last_changed = changed
        return new_items

    @staticmethod
    def _apply_table_delta(tab: CategoryTab, delta_items: list[AssetItem]) -> list[AssetItem]:
        assert tab.cached_items is not None
        if not delta_items:
            tab.last_changed = False
            return tab.cached_items
        by_id = {it.id: it for it in delta_items}
        new_items: list[AssetItem] = []
        existing_ids: set[str] = set()
        for old_it in tab.cached_items:
            existing_ids.add(old_it.id)
            upd = by_id.get(old_it.id)
            if upd is None:
                new_items.append(old_it)
            else:
                # Preserve canonical regional group (never downgrade to "Major" on partial delta)
                if upd.group == "Major" and old_it.group and old_it.group != "Major":
                    upd = replace(upd, group=old_it.group)
                new_items.append(upd)
        for it in delta_items:
            if it.id not in existing_ids:
                new_items.append(it)
        tab.cached_items = new_items
        tab.last_changed = True
        return new_items

    async def _extract_tab(self, tab: CategoryTab) -> list[AssetItem]:
        if tab.category == AssetCategory.BONDS:
            fn_js = BONDS_DELTA_FN_JS
        elif tab.category == AssetCategory.CURRENCIES:
            fn_js = CURRENCIES_DELTA_FN_JS
        elif tab.category == AssetCategory.COMMODITIES:
            fn_js = COMMODITIES_DELTA_FN_JS
        else:
            fn_js = TREEMAP_DELTA_FN_JS

        if tab.poll_installed:
            expr = _POLL_CALL_JS
        else:
            expr = f"window.__tePoll = {fn_js}; window.__tePoll()"

        ev = await asyncio.wait_for(
            self.call(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": True},
                session_id=tab.session_id,
            ),
            timeout=8.0,
        )
        res_obj = ev.get("result") or {}
        val = (res_obj.get("result") or {}).get("value")

        # Self-heal if page reloaded and cleared window.__tePoll
        if isinstance(val, dict) and val.get("m"):
            tab.poll_installed = False
            ev = await asyncio.wait_for(
                self.call(
                    "Runtime.evaluate",
                    {"expression": f"window.__tePoll = {fn_js}; window.__tePoll()", "returnByValue": True},
                    session_id=tab.session_id,
                ),
                timeout=8.0,
            )
            res_obj = ev.get("result") or {}
            val = (res_obj.get("result") or {}).get("value")

        if "exceptionDetails" not in res_obj and val is not None:
            tab.poll_installed = True

        # Self-heal if V8 has stale window.__tePrev while Python cache is empty
        # (e.g., an earlier initial extract timed out after V8 stored __tePrev).
        if (
            tab.cached_items is None
            and isinstance(val, dict)
            and (val.get("u") or "d" in val)
        ):
            ev = await asyncio.wait_for(
                self.call(
                    "Runtime.evaluate",
                    {
                        "expression": (
                            "window.__tePrev = null; "
                            f"window.__tePoll = {fn_js}; window.__tePoll()"
                        ),
                        "returnByValue": True,
                    },
                    session_id=tab.session_id,
                ),
                timeout=8.0,
            )
            res_obj = ev.get("result") or {}
            val = (res_obj.get("result") or {}).get("value")
            if "exceptionDetails" not in res_obj and val is not None:
                tab.poll_installed = True

        # Handle delta protocol {"u": 1} / {"d": ...} / {"full": ...}
        if isinstance(val, dict):
            if val.get("u") and tab.cached_items is not None:
                tab.last_changed = False
                return tab.cached_items
            if "d" in val and tab.cached_items is not None:
                delta_raw = val["d"]
                if isinstance(delta_raw, list):
                    if tab.category == AssetCategory.BONDS:
                        return self._apply_table_delta(tab, parse_bonds_records(delta_raw))
                    if tab.category == AssetCategory.COMMODITIES:
                        return self._apply_table_delta(tab, parse_commodities_records(delta_raw))
                    return self._apply_treemap_delta(tab, delta_raw)
            if "full" in val:
                val = val["full"]

        if not isinstance(val, list):
            tab.last_changed = False
            return tab.cached_items or []

        if tab.category == AssetCategory.BONDS:
            items = parse_bonds_records(val)
        elif tab.category == AssetCategory.CURRENCIES:
            items = parse_currencies_records(val)
        elif tab.category == AssetCategory.COMMODITIES:
            items = parse_commodities_records(val)
        else:
            items = parse_treemap_records(val, tab.category)
            self._record_prev_close(tab, items)

        tab.last_changed = (tab.cached_items != items)
        tab.cached_items = items
        return items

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
        on_partial: Callable[[list[AssetItem], str, dict[AssetCategory, CategoryHealth]], None] | None = None,
    ) -> PollResult:
        """Close tabs for unchecked categories, open/renew enabled tabs, and extract live items.

        Tab launches stay politely staggered (0.12s) while running concurrently;
        when ``on_partial`` is supplied, each newly ready tab streams its items
        to the UI immediately instead of waiting for the slowest page. Renewals
        and 6h recycles also run concurrently so one slow tab never stalls the
        other feeds.
        """
        te_enabled = set(enabled_categories) & TE_CATEGORIES
        await self.close_disabled_tabs(te_enabled)
        if not te_enabled:
            return PollResult([], "No categories selected")

        def _fill_te_health(
            target: dict[AssetCategory, CategoryHealth],
            *,
            ok: bool = False,
            stale: bool = False,
            rate_limited_status: int | None = None,
            note: str = "",
        ) -> dict[AssetCategory, CategoryHealth]:
            for c in te_enabled:
                if c not in target:
                    target[c] = CategoryHealth(
                        category=c,
                        ok=ok,
                        stale=stale,
                        rate_limited_status=rate_limited_status,
                        note=note,
                    )
            return target

        now = time.perf_counter()
        if now < self.backoff_until:
            rem = self.backoff_until - now
            msg = f"Rate-limit cooldown ({rem:.0f}s remaining)"
            return PollResult([], msg, _fill_te_health({}, ok=True, stale=True, note=msg))

        if not self.is_alive():
            await self.close()
            await self.start()

        # Recycle whole Obscura process cleanly if age exceeded (concurrent staggered open)
        if now >= self.next_recycle_at and self.tabs:
            new_client = TradingEconomicsClient(
                obscura_bin=self.obscura_bin,
                refresh_minutes=self.refresh_minutes,
                recycle_hours=self.recycle_hours,
                stale_seconds=self.stale_seconds,
                asset_cache=self._asset_cache,
                register_atexit=False,
            )
            try:
                await new_client.start()
                recycle_cats = [c for c in AssetCategory if c in te_enabled]
                recycle_tasks: list[asyncio.Task[tuple[AssetCategory, CategoryTab]]] = []

                async def _open_for_recycle(c: AssetCategory) -> tuple[AssetCategory, CategoryTab]:
                    return c, await new_client._open_category_tab(c)

                for idx, cat in enumerate(recycle_cats):
                    if idx > 0:
                        await asyncio.sleep(0.12)
                    recycle_tasks.append(asyncio.ensure_future(_open_for_recycle(cat)))
                for cat, new_tab in await asyncio.gather(*recycle_tasks):
                    new_client.tabs[cat] = new_tab

                # Drain any remaining fetch tasks & stop new_client's reader loop before
                # transferring ws ownership so self._reader_loop() owns all future CDP events.
                if new_client._fetch_tasks:
                    pending_f = list(new_client._fetch_tasks)
                    for ft in pending_f:
                        ft.cancel()
                    await asyncio.gather(*pending_f, return_exceptions=True)
                    new_client._fetch_tasks.clear()
                if new_client._reader_task is not None:
                    new_client._reader_task.cancel()
                    try:
                        await new_client._reader_task
                    except asyncio.CancelledError:
                        pass
                    new_client._reader_task = None

                await self.close()
                self.proc = new_client.proc
                self.ready_path = new_client.ready_path
                self.pid = new_client.pid
                self.ws = new_client.ws
                self._next_id = new_client._next_id
                self._pending = new_client._pending
                self.tabs = new_client.tabs
                self._tabs_by_sid = new_client._tabs_by_sid
                self._ws_io_rids = new_client._ws_io_rids
                self._fetch_tasks = set()
                self.started_at = new_client.started_at
                self.next_recycle_at = new_client.next_recycle_at
                self._reader_task = asyncio.create_task(self._reader_loop())
                new_client.proc = None
                new_client.ready_path = None
                new_client.ws = None
                new_client._pending = {}
                new_client._tabs_by_sid = {}
            except Exception as exc:
                await new_client.close()
                delay = self._trigger_backoff()
                msg = f"Recycle failed ({exc}); backing off {delay:.0f}s"
                return PollResult([], msg, _fill_te_health({}, ok=False, note=msg))

        ordered_cats = [c for c in AssetCategory if c in te_enabled]
        health: dict[AssetCategory, CategoryHealth] = {}
        pre_extracted: dict[AssetCategory, list[AssetItem]] = {}

        # Phase A (polite 0.08s stagger, hybrid schedule: Stocks first for fastest
        # first-map paint, then slower ?partial=markets tables, then fast treemaps).
        missing = [cat for cat in ordered_cats if self.tabs.get(cat) is None]
        if missing:
            _launch_rank = {
                AssetCategory.STOCKS: 0,
                AssetCategory.COMMODITIES: 1,
                AssetCategory.CURRENCIES: 2,
                AssetCategory.BONDS: 3,
                AssetCategory.INDEXES: 4,
                AssetCategory.CRYPTOS: 5,
            }
            launch_order = sorted(missing, key=lambda c: _launch_rank.get(c, 99))
            total_missing = len(launch_order)
            opened_count = 0

            async def _open_one(
                cat: AssetCategory,
            ) -> tuple[AssetCategory, CategoryTab | None, Exception | None]:
                nonlocal opened_count
                try:
                    tab = await self._open_category_tab(cat)
                except Exception as exc:
                    opened_count += 1
                    if on_progress is not None:
                        try:
                            on_progress(opened_count, total_missing)
                        except Exception:
                            pass
                    return cat, None, exc

                self.tabs[cat] = tab
                self._backoff_attempt = 0
                opened_count += 1
                if on_partial is not None and opened_count < total_missing:
                    try:
                        p_items = await self._extract_tab(tab)
                        pre_extracted[cat] = p_items
                        age = time.perf_counter() - tab.last_heartbeat_at
                        health[cat] = CategoryHealth(
                            cat,
                            ok=True,
                            item_count=len(p_items),
                            heartbeat_age_s=age,
                            stale=age >= self.stale_seconds and tab.io_heartbeats > 0,
                        )
                        if p_items:
                            on_partial(
                                p_items,
                                f"LOADING · {opened_count}/{total_missing} feeds",
                                dict(health),
                            )
                    except Exception:
                        pass
                if on_progress is not None:
                    try:
                        on_progress(opened_count, total_missing)
                    except Exception:
                        pass
                return cat, tab, None

            open_tasks: list[asyncio.Task[Any]] = []
            for idx, cat in enumerate(launch_order):
                if idx > 0:
                    await asyncio.sleep(0.08)
                open_tasks.append(asyncio.ensure_future(_open_one(cat)))

            rate_limited = False
            for cat, tab, exc in await asyncio.gather(*open_tasks):
                if exc is not None:
                    if "403" in str(exc) or "429" in str(exc) or "503" in str(exc):
                        rate_limited = True
                    else:
                        health[cat] = CategoryHealth(cat, ok=False, note=f"load error: {exc}")
            if rate_limited:
                delay = self._trigger_backoff()
                msg = f"Rate limited while opening tabs; cooling down {delay:.0f}s"
                return PollResult(
                    [], msg, _fill_te_health(health, ok=False, rate_limited_status=403, note=msg)
                )

        # Phase A2: detect rate-limits & renew stale/aged tabs concurrently
        ready: dict[AssetCategory, CategoryTab] = {}
        to_renew: list[tuple[AssetCategory, CategoryTab]] = []
        now = time.perf_counter()
        for cat in ordered_cats:
            tab = self.tabs.get(cat)
            if tab is None:
                continue

            if tab.rate_limited_status is not None:
                status = tab.rate_limited_status
                self.tabs.pop(cat, None)
                await self._close_tab(tab)
                delay = self._trigger_backoff()
                msg = f"HTTP {status} on {cat.display_name}; cooling down {delay:.0f}s"
                return PollResult(
                    [],
                    msg,
                    _fill_te_health(health, ok=False, rate_limited_status=status, note=msg),
                )

            stale = (now - tab.last_heartbeat_at) >= self.stale_seconds and tab.io_heartbeats > 0
            if cat not in pre_extracted and (now >= tab.next_refresh_at or stale):
                to_renew.append((cat, tab))
            else:
                ready[cat] = tab

        if to_renew:
            async def _renew_one(
                cat: AssetCategory, old_tab: CategoryTab
            ) -> tuple[AssetCategory, CategoryTab, Exception | None]:
                try:
                    new_tab = await self._open_category_tab(cat)
                    self.tabs[cat] = new_tab
                    await self._close_tab(old_tab)
                    self._backoff_attempt = 0
                    return cat, new_tab, None
                except Exception as exc:
                    return cat, old_tab, exc

            renewed = await asyncio.gather(*(_renew_one(c, t) for c, t in to_renew))
            for cat, tab, exc in renewed:
                if exc is not None:
                    if "403" in str(exc) or "429" in str(exc) or "503" in str(exc):
                        delay = self._trigger_backoff()
                        msg = f"HTTP rate limit during renewal ({delay:.0f}s)"
                        return PollResult(
                            [],
                            msg,
                            _fill_te_health(health, ok=False, rate_limited_status=403, note=msg),
                        )
                    tab.next_refresh_at = time.perf_counter() + 60.0
                ready[cat] = tab

        if not ready:
            return PollResult([], "No live tabs ready", health)

        # Phase B (local CDP reads): extract remaining ready tabs concurrently
        async def _extract_one(
            cat: AssetCategory, tab: CategoryTab
        ) -> tuple[AssetCategory, list[AssetItem] | None, str | None]:
            if cat in pre_extracted:
                return cat, pre_extracted[cat], None
            try:
                return cat, await self._extract_tab(tab), None
            except Exception as exc:
                return cat, None, str(exc)

        results = await asyncio.gather(
            *(_extract_one(cat, ready[cat]) for cat in ordered_cats if cat in ready)
        )

        all_items: list[AssetItem] = []
        failures = 0
        any_changed = bool(pre_extracted)
        for cat, items, err in results:
            tab = ready[cat]
            if err is not None:
                failures += 1
                any_changed = True
                self.tabs.pop(cat, None)
                await self._close_tab(tab)
                health[cat] = CategoryHealth(cat, ok=False, note=f"read error: {err}")
                continue
            assert items is not None
            all_items.extend(items)
            if tab.last_changed:
                any_changed = True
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
        return PollResult(all_items, status, health, changed=any_changed)

    async def close(self) -> None:
        pending_fetch = list(self._fetch_tasks)
        self._fetch_tasks.clear()
        for task in pending_fetch:
            task.cancel()
        if pending_fetch:
            await asyncio.gather(*pending_fetch, return_exceptions=True)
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
        self._ws_io_rids.clear()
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
