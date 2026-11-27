from __future__ import annotations

from dataclasses import dataclass
import logging
import math
from typing import Any, Iterable

from scanner.models import AssetCategory, AssetItem

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - optional runtime dep
    yf = None  # type: ignore[assignment]


_STOCK_SPECIAL = {
    "BFB": "BF-B",
    "BFA": "BF-A",
    "BRKB": "BRK-B",
    "BRKA": "BRK-A",
}

_CRYPTO_SPECIAL = {
    "DOG": "DOGE",
    "HYP": "HYPE",
    "MTC": "POL",
    "AVX": "AVAX",
    "LNK": "LINK",
    "ATM": "ATOM",
    "HBA": "HBAR",
    "UST": "USDT",
    "USC": "USDC",
    "ALG": "ALGO",
}


def te_to_yf_symbol(item: AssetItem) -> tuple[str, bool] | None:
    """Map an AssetItem to (yfinance_symbol, volume_is_already_usd)."""
    t = item.ticker.strip()
    if not t:
        return None
    if item.category == AssetCategory.STOCKS:
        up = t.upper()
        if up in _STOCK_SPECIAL:
            return (_STOCK_SPECIAL[up], False)
        # Handle share classes like BRKb -> BRK-B, BFb -> BF-B. Only when the
        # trailing letter is lowercase: an all-uppercase ticker (NVDA, BF-B
        # style BRKB is handled by _STOCK_SPECIAL) is a plain symbol whose
        # final A/B/C is part of the name, not a class suffix.
        if (
            len(t) >= 3
            and t[-1] in ("a", "b", "c")
            and t[-1].islower()
            and t[:-1].isupper()
        ):
            return (f"{t[:-1]}-{t[-1].upper()}", False)
        return (t.replace(".", "-"), False)
    if item.category == AssetCategory.CRYPTOS:
        base = t[:-3] if t.endswith("USD") and len(t) > 3 else t
        base = _CRYPTO_SPECIAL.get(base.upper(), base.upper())
        return (f"{base}-USD", True)
    return None


def _clean_positive(val: object) -> float | None:
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num) or num <= 0:
        return None
    return num


def _clean_finite(val: object) -> float | None:
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


@dataclass(frozen=True, slots=True)
class StockSessionQuote:
    """Regular-session close + extended-hours (pre/post-market) quote for one stock."""

    reg_price: float | None = None
    reg_change: float | None = None
    reg_pct: float | None = None
    pre_price: float | None = None
    pre_change: float | None = None
    pre_pct: float | None = None
    post_price: float | None = None
    post_change: float | None = None
    post_pct: float | None = None


_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_FIELDS = (
    "symbol,marketState,"
    "regularMarketPrice,regularMarketChange,regularMarketChangePercent,"
    "preMarketPrice,preMarketChange,preMarketChangePercent,"
    "postMarketPrice,postMarketChange,postMarketChangePercent"
)


def fetch_stock_session_quotes(
    items: Iterable[AssetItem],
    *,
    yf_data: Any = None,
    chunk_size: int = 200,
) -> dict[str, StockSessionQuote]:
    """Batch-fetch regular close and live pre/post-market quotes for US stocks.

    Returns a mapping of ``item.id -> StockSessionQuote``. All ~494 S&P 500
    tickers resolve in 3 compact HTTP requests (~500ms total).
    """
    if yf_data is None:
        if yf is None:
            return {}
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        yf_data = yf.data.YfData()

    mapping: dict[str, list[str]] = {}
    for item in items:
        if item.category is not AssetCategory.STOCKS:
            continue
        res = te_to_yf_symbol(item)
        if res is None:
            continue
        mapping.setdefault(res[0], []).append(item.id)

    if not mapping:
        return {}

    symbols = sorted(mapping.keys())
    step = max(1, int(chunk_size))
    out: dict[str, StockSessionQuote] = {}

    for i in range(0, len(symbols), step):
        chunk = symbols[i : i + step]
        try:
            resp = yf_data.get(
                _QUOTE_URL,
                params={"symbols": ",".join(chunk), "fields": _QUOTE_FIELDS},
            )
            if getattr(resp, "status_code", 200) != 200:
                continue
            payload = resp.json()
        except Exception:
            continue

        results = (payload.get("quoteResponse") or {}).get("result") or []
        for q in results:
            sym = str(q.get("symbol") or "").strip().upper()
            targets = mapping.get(sym)
            if not targets:
                continue
            quote = StockSessionQuote(
                reg_price=_clean_positive(q.get("regularMarketPrice")),
                reg_change=_clean_finite(q.get("regularMarketChange")),
                reg_pct=_clean_finite(q.get("regularMarketChangePercent")),
                pre_price=_clean_positive(q.get("preMarketPrice")),
                pre_change=_clean_finite(q.get("preMarketChange")),
                pre_pct=_clean_finite(q.get("preMarketChangePercent")),
                post_price=_clean_positive(q.get("postMarketPrice")),
                post_change=_clean_finite(q.get("postMarketChange")),
                post_pct=_clean_finite(q.get("postMarketChangePercent")),
            )
            if (
                quote.reg_price is None
                and quote.pre_price is None
                and quote.post_price is None
            ):
                continue
            for item_id in targets:
                out[item_id] = quote

    return out


def fetch_dollar_volumes(items: Iterable[AssetItem]) -> dict[str, float]:
    """Batch-fetch daily dollar volume via yfinance for Stocks, Cryptos, and major Indexes."""
    if yf is None:
        return {}

    logging.getLogger("yfinance").setLevel(logging.CRITICAL)

    mapping: dict[str, list[tuple[str, bool]]] = {}
    for item in items:
        res = te_to_yf_symbol(item)
        if res is None:
            continue
        yf_sym, is_usd_vol = res
        mapping.setdefault(yf_sym, []).append((item.id, is_usd_vol))

    if not mapping:
        return {}

    symbols = sorted(mapping.keys())
    df = yf.download(
        symbols,
        period="5d",
        interval="1d",
        progress=False,
        threads=True,
        auto_adjust=False,
    )
    if df is None or df.empty:
        return {}

    out: dict[str, float] = {}
    single = len(symbols) == 1
    close_df = df["Close"] if "Close" in df else None
    vol_df = df["Volume"] if "Volume" in df else None
    if vol_df is None or close_df is None:
        return {}

    for yf_sym, targets in mapping.items():
        try:
            v_series = vol_df if single else vol_df[yf_sym]
            c_series = close_df if single else close_df[yf_sym]
        except KeyError:
            continue

        # Prefer the latest valid positive trading day; fall back to 5-day mean
        latest_dv: float | None = None
        for idx in range(len(v_series) - 1, -1, -1):
            v = _clean_positive(v_series.iloc[idx])
            c = _clean_positive(c_series.iloc[idx])
            if v is not None and c is not None:
                latest_dv = v if targets[0][1] else (v * c)
                break

        if latest_dv is None:
            continue

        for item_id, _is_usd_vol in targets:
            out[item_id] = latest_dv

    return out
