from __future__ import annotations

import logging
import math
from typing import Iterable

from scanner.models import AssetCategory, AssetItem

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - optional runtime dep
    yf = None  # type: ignore[assignment]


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
        # Handle share classes like BRKb -> BRK-B, BFb -> BF-B
        if len(t) >= 3 and t[-1] in ("a", "b", "c") and t[:-1].isupper():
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

        for item_id, is_usd_vol in targets:
            if is_usd_vol:
                # Recompute if mixed flag, though per yf_sym it's uniform
                out[item_id] = latest_dv
            else:
                out[item_id] = latest_dv

    return out
