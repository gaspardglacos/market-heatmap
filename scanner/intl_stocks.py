"""Curated European and Asian blue-chip equity feeds via Yahoo Finance batch quotes.

Design choices:
- Live prices, 1D changes, market caps, volumes, and FX conversion rates arrive
  together in 2 compact HTTP requests (~400ms for all 210 global blue chips).
- Market cap and daily dollar volume are FX-converted to USD using live Yahoo
  FX quotes (with static fallbacks) so tile weights and tooltip ``$`` figures
  are strictly apples-to-apples across EUR, GBP, CHF, JPY, HKD, TWD, KRW, INR,
  AUD, SGD, DKK, SEK, and NOK.
- London ``GBp`` (British pence) prices/changes are normalized to ``GBP``
  (÷ 100) for clean display and accurate USD dollar volume, while Yahoo's
  ``marketCap`` (already reported in GBP) is converted directly to USD.
- Multi-timeframe anchors (``1W / 1M / YTD / YoY``) are fetched once in the
  background via ``yfinance.download`` and combined with each live quote tick
  in O(1) without blocking initial startup.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
import logging
import math
from typing import Any, Iterable, Mapping

from scanner.models import AssetCategory, AssetItem

try:
    import yfinance as yf
except ImportError:  # pragma: no cover - optional runtime dep
    yf = None  # type: ignore[assignment]


INTL_STOCK_CATEGORIES: frozenset[AssetCategory] = frozenset(
    (AssetCategory.EU_STOCKS, AssetCategory.ASIA_STOCKS)
)

_QUOTE_URL = "https://query1.finance.yahoo.com/v7/finance/quote"
_QUOTE_FIELDS = (
    "symbol,currency,marketState,"
    "regularMarketPrice,regularMarketChange,regularMarketChangePercent,"
    "regularMarketVolume,averageDailyVolume10Day,marketCap"
)

# Yahoo Finance FX tickers to convert native equity currencies to USD.
# Each entry maps currency -> (yahoo_symbol, invert). Using USD-base pairs
# (e.g. KRW=X = 1347.48, JPY=X = 159.06) avoids Yahoo's 4-decimal truncation
# on tiny inverse quotes (KRWUSD=X = 0.0007 -> ~6% error).
_FX_SPECS: dict[str, tuple[str, bool]] = {
    "EUR": ("EURUSD=X", False),
    "GBP": ("GBPUSD=X", False),
    "AUD": ("AUDUSD=X", False),
    "CHF": ("CHF=X", True),
    "DKK": ("DKK=X", True),
    "SEK": ("SEK=X", True),
    "NOK": ("NOK=X", True),
    "JPY": ("JPY=X", True),
    "HKD": ("HKD=X", True),
    "TWD": ("TWD=X", True),
    "KRW": ("KRW=X", True),
    "INR": ("INR=X", True),
    "SGD": ("SGD=X", True),
    # The currencies below were missing entirely, so the USD switch silently
    # left those countries in native units (Nigeria, China, Indonesia,
    # Malaysia, Turkey, Israel, UAE, New Zealand, Russia).
    # All are "units per USD" pairs, hence invert=True.
    "CNY": ("CNY=X", True),
    "IDR": ("IDR=X", True),
    "ILS": ("ILS=X", True),
    "MYR": ("MYR=X", True),
    "NGN": ("NGN=X", True),
    "RUB": ("RUB=X", True),
    "TRY": ("TRY=X", True),
    "AED": ("AED=X", True),
    "NZD": ("NZDUSD=X", False),
}

_CATEGORY_FX_CURRENCIES: dict[AssetCategory, tuple[str, ...]] = {
    AssetCategory.EU_STOCKS: ("EUR", "GBP", "CHF", "DKK", "SEK", "NOK"),
    AssetCategory.ASIA_STOCKS: ("JPY", "HKD", "TWD", "KRW", "INR", "AUD", "SGD"),
}

# Conservative fallback rates used only if a live FX ticker temporarily omits a quote.
_FALLBACK_USD_RATES: dict[str, float] = {
    "USD": 1.0,
    "CNY": 0.1505,
    "IDR": 0.000055,
    "ILS": 0.300,
    "MYR": 0.240,
    "NGN": 0.00073,
    "RUB": 0.012,
    "TRY": 0.0197,
    "AED": 0.272,
    "NZD": 0.5473,
    "EUR": 1.09,
    "GBP": 1.30,
    "CHF": 1.18,
    "DKK": 0.146,
    "SEK": 0.097,
    "NOK": 0.100,
    "JPY": 0.0063,
    "HKD": 0.128,
    "TWD": 0.0305,
    "KRW": 0.00074,
    "INR": 0.0110,
    "AUD": 0.66,
    "SGD": 0.77,
}


@dataclass(frozen=True, slots=True)
class IntlStockSpec:
    """Static descriptor for one European or Asian blue-chip equity."""

    category: AssetCategory
    group: str
    yf_symbol: str
    ticker: str
    name: str
    subgroup: str


@dataclass(frozen=True, slots=True)
class HistoryAnchors:
    """Reference daily closes (in Yahoo's native quote units) for live multi-TF returns."""

    close_1w: float | None = None
    close_1m: float | None = None
    close_ytd: float | None = None
    close_1y: float | None = None


def _build_specs(
    category: AssetCategory,
    by_group: Mapping[str, tuple[tuple[str, str, str, str], ...]],
) -> tuple[IntlStockSpec, ...]:
    out: list[IntlStockSpec] = []
    for group, rows in by_group.items():
        for yf_sym, ticker, name, subgroup in rows:
            out.append(
                IntlStockSpec(
                    category=category,
                    group=group,
                    yf_symbol=yf_sym,
                    ticker=ticker,
                    name=name,
                    subgroup=subgroup,
                )
            )
    return tuple(out)


# ---- Curated European Blue Chips (114 stocks across 7 markets) -------------
# Group names are deliberately distinct from US Stock sectors and TE regions so
# MAP FILTER checkboxes and pins never collide across categories.
_EU_RAW: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "France": (
        ("MC.PA", "MC", "LVMH", "Luxury"),
        ("RMS.PA", "RMS", "Hermès", "Luxury"),
        ("OR.PA", "OR", "L'Oréal", "Consumer"),
        ("TTE.PA", "TTE", "TotalEnergies", "Energy"),
        ("SAN.PA", "SAN", "Sanofi", "Pharma"),
        ("AIR.PA", "AIR", "Airbus", "Aerospace"),
        ("SU.PA", "SU", "Schneider Electric", "Industrials"),
        ("AI.PA", "AI", "Air Liquide", "Chemicals"),
        ("SAF.PA", "SAF", "Safran", "Aerospace"),
        ("EL.PA", "EL", "EssilorLuxottica", "Healthcare"),
        ("BNP.PA", "BNP", "BNP Paribas", "Banks"),
        ("CS.PA", "CS", "AXA", "Insurance"),
        ("DG.PA", "DG", "Vinci", "Industrials"),
        ("SGO.PA", "SGO", "Saint-Gobain", "Materials"),
        ("BN.PA", "BN", "Danone", "Consumer"),
        ("ENGI.PA", "ENGI", "Engie", "Utilities"),
        ("ACA.PA", "ACA", "Crédit Agricole", "Banks"),
        ("ORA.PA", "ORA", "Orange", "Telecom"),
        ("GLE.PA", "GLE", "Société Générale", "Banks"),
        ("CAP.PA", "CAP", "Capgemini", "IT Services"),
    ),
    "Germany": (
        ("SAP.DE", "SAP", "SAP", "Software"),
        ("SIE.DE", "SIE", "Siemens", "Industrials"),
        ("DTE.DE", "DTE", "Deutsche Telekom", "Telecom"),
        ("ALV.DE", "ALV", "Allianz", "Insurance"),
        ("MUV2.DE", "MUV2", "Munich Re", "Insurance"),
        ("RHM.DE", "RHM", "Rheinmetall", "Defense"),
        ("ENR.DE", "ENR", "Siemens Energy", "Energy"),
        ("SHL.DE", "SHL", "Siemens Healthineers", "MedTech"),
        ("DBK.DE", "DBK", "Deutsche Bank", "Banks"),
        ("MBG.DE", "MBG", "Mercedes-Benz", "Autos"),
        ("BMW.DE", "BMW", "BMW", "Autos"),
        ("IFX.DE", "IFX", "Infineon", "Semis"),
        ("ADS.DE", "ADS", "Adidas", "Apparel"),
        ("DHL.DE", "DHL", "DHL Group", "Logistics"),
        ("BAS.DE", "BAS", "BASF", "Chemicals"),
        ("EOAN.DE", "EOAN", "E.ON", "Utilities"),
        ("DB1.DE", "DB1", "Deutsche Börse", "Exchanges"),
        ("VOW3.DE", "VOW3", "Volkswagen", "Autos"),
        ("CBK.DE", "CBK", "Commerzbank", "Banks"),
        ("BAYN.DE", "BAYN", "Bayer", "Pharma"),
    ),
    "United Kingdom": (
        ("AZN.L", "AZN", "AstraZeneca", "Pharma"),
        ("HSBA.L", "HSBA", "HSBC", "Banks"),
        ("SHEL.L", "SHEL", "Shell", "Energy"),
        ("ULVR.L", "ULVR", "Unilever", "Consumer"),
        ("RR.L", "RR", "Rolls-Royce", "Aerospace"),
        ("BATS.L", "BATS", "British American Tobacco", "Consumer"),
        ("REL.L", "REL", "RELX", "Data & Media"),
        ("RIO.L", "RIO", "Rio Tinto", "Mining"),
        ("GSK.L", "GSK", "GSK", "Pharma"),
        ("BP.L", "BP", "BP", "Energy"),
        ("LSEG.L", "LSEG", "London Stock Exchange", "Exchanges"),
        ("BARC.L", "BARC", "Barclays", "Banks"),
        ("BA.L", "BAE", "BAE Systems", "Defense"),
        ("LLOY.L", "LLOY", "Lloyds Banking", "Banks"),
        ("NWG.L", "NWG", "NatWest", "Banks"),
        ("DGE.L", "DGE", "Diageo", "Beverages"),
        ("NG.L", "NG", "National Grid", "Utilities"),
        ("GLEN.L", "GLEN", "Glencore", "Mining"),
        ("CPG.L", "CPG", "Compass Group", "Services"),
        ("III.L", "III", "3i Group", "Private Equity"),
    ),
    "Switzerland": (
        ("ROP.SW", "ROG", "Roche", "Pharma"),
        ("NESN.SW", "NESN", "Nestlé", "Consumer"),
        ("NOVN.SW", "NOVN", "Novartis", "Pharma"),
        ("ABBN.SW", "ABBN", "ABB", "Industrials"),
        ("UBSG.SW", "UBSG", "UBS Group", "Banks"),
        ("ZURN.SW", "ZURN", "Zurich Insurance", "Insurance"),
        ("CFR.SW", "CFR", "Richemont", "Luxury"),
        ("HOLN.SW", "HOLN", "Holcim", "Materials"),
        ("SREN.SW", "SREN", "Swiss Re", "Insurance"),
        ("LONN.SW", "LONN", "Lonza", "Biotech"),
        ("ALC.SW", "ALC", "Alcon", "MedTech"),
        ("SIKA.SW", "SIKA", "Sika", "Chemicals"),
        ("GIVN.SW", "GIVN", "Givaudan", "Chemicals"),
        ("SCMN.SW", "SCMN", "Swisscom", "Telecom"),
    ),
    "Benelux": (
        ("ASML.AS", "ASML", "ASML", "Semis"),
        ("PRX.AS", "PRX", "Prosus", "Internet"),
        ("INGA.AS", "INGA", "ING Group", "Banks"),
        ("ADYEN.AS", "ADYEN", "Adyen", "Payments"),
        ("WKL.AS", "WKL", "Wolters Kluwer", "Data"),
        ("AD.AS", "AD", "Ahold Delhaize", "Retail"),
        ("HEIA.AS", "HEIA", "Heineken", "Beverages"),
        ("ASM.AS", "ASM", "ASM International", "Semis"),
        ("ABI.BR", "ABI", "AB InBev", "Beverages"),
        ("UCB.BR", "UCB", "UCB", "Pharma"),
        ("KBC.BR", "KBC", "KBC Group", "Banks"),
        ("ARGX.BR", "ARGX", "argenx", "Biotech"),
    ),
    "Nordics": (
        ("NOVO-B.CO", "NOVO", "Novo Nordisk", "Pharma"),
        ("DSV.CO", "DSV", "DSV", "Logistics"),
        ("MAERSK-B.CO", "MAERSK", "Maersk", "Shipping"),
        ("INVE-B.ST", "INVE", "Investor AB", "Investment"),
        ("ATCO-A.ST", "ATCO", "Atlas Copco", "Industrials"),
        ("VOLV-B.ST", "VOLV", "Volvo", "Industrials"),
        ("SEB-A.ST", "SEB", "SEB", "Banks"),
        ("ASSA-B.ST", "ASSA", "Assa Abloy", "Industrials"),
        ("SAND.ST", "SAND", "Sandvik", "Industrials"),
        ("ERIC-B.ST", "ERIC", "Ericsson", "Telecom"),
        ("EQNR.OL", "EQNR", "Equinor", "Energy"),
        ("DNB.OL", "DNB", "DNB Bank", "Banks"),
        ("NDA-FI.HE", "NDA", "Nordea Bank", "Banks"),
        ("NOKIA.HE", "NOKIA", "Nokia", "Telecom"),
    ),
    "Spain & Italy": (
        ("ITX.MC", "ITX", "Inditex", "Retail"),
        ("IBE.MC", "IBE", "Iberdrola", "Utilities"),
        ("SAN.MC", "SANT", "Banco Santander", "Banks"),
        ("BBVA.MC", "BBVA", "BBVA", "Banks"),
        ("CABK.MC", "CABK", "CaixaBank", "Banks"),
        ("AMS.MC", "AMS", "Amadeus IT", "Travel Tech"),
        ("FER.MC", "FER", "Ferrovial", "Infrastructure"),
        ("UCG.MI", "UCG", "UniCredit", "Banks"),
        ("ISP.MI", "ISP", "Intesa Sanpaolo", "Banks"),
        ("ENEL.MI", "ENEL", "Enel", "Utilities"),
        ("RACE.MI", "RACE", "Ferrari", "Luxury Autos"),
        ("ENI.MI", "ENI", "Eni", "Energy"),
        ("G.MI", "GEN", "Generali", "Insurance"),
        ("LDO.MI", "LDO", "Leonardo", "Defense"),
    ),
}

# ---- Curated Asian Blue Chips (96 stocks across 6 markets) -----------------
# Numeric Asian exchange tickers use crisp, scannable tile symbols while keeping
# the exchange code in ``name`` so searching either "TSMC" or "2330" matches.
_ASIA_RAW: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "Japan": (
        ("7203.T", "TOYOTA", "Toyota Motor (7203.T)", "Autos"),
        ("8306.T", "MUFG", "Mitsubishi UFJ (8306.T)", "Banks"),
        ("6758.T", "SONY", "Sony Group (6758.T)", "Tech & Media"),
        ("6501.T", "HITACHI", "Hitachi (6501.T)", "Industrials"),
        ("6857.T", "ADVANT", "Advantest (6857.T)", "Semis"),
        ("9983.T", "UNIQLO", "Fast Retailing (9983.T)", "Retail"),
        ("8316.T", "SMFG", "Sumitomo Mitsui (8316.T)", "Banks"),
        ("9984.T", "SOFTBK", "SoftBank Group (9984.T)", "Tech"),
        ("8035.T", "TEL", "Tokyo Electron (8035.T)", "Semis"),
        ("6861.T", "KEYENCE", "Keyence (6861.T)", "Automation"),
        ("6098.T", "RECRUIT", "Recruit Holdings (6098.T)", "Services"),
        ("8058.T", "MITSUB", "Mitsubishi Corp (8058.T)", "Trading"),
        ("8766.T", "TOKIOM", "Tokio Marine (8766.T)", "Insurance"),
        ("8411.T", "MIZUHO", "Mizuho Financial (8411.T)", "Banks"),
        ("9432.T", "NTT", "NTT (9432.T)", "Telecom"),
        ("4063.T", "SHINET", "Shin-Etsu Chemical (4063.T)", "Materials"),
        ("7974.T", "NINTENDO", "Nintendo (7974.T)", "Gaming"),
        ("7011.T", "MHI", "Mitsubishi Heavy (7011.T)", "Defense"),
        ("4519.T", "CHUGAI", "Chugai Pharma (4519.T)", "Pharma"),
        ("8001.T", "ITOCHU", "ITOCHU (8001.T)", "Trading"),
        ("8031.T", "MITSUI", "Mitsui & Co (8031.T)", "Trading"),
        ("9433.T", "KDDI", "KDDI (9433.T)", "Telecom"),
        ("7267.T", "HONDA", "Honda Motor (7267.T)", "Autos"),
        ("4502.T", "TAKEDA", "Takeda Pharma (4502.T)", "Pharma"),
    ),
    "China & HK": (
        ("0700.HK", "TENCENT", "Tencent (0700.HK)", "Internet"),
        ("9988.HK", "BABA", "Alibaba (9988.HK)", "E-Commerce"),
        ("0939.HK", "CCB", "China Construction Bank (0939.HK)", "Banks"),
        ("1398.HK", "ICBC", "ICBC (1398.HK)", "Banks"),
        ("0941.HK", "CHMOB", "China Mobile (0941.HK)", "Telecom"),
        ("1810.HK", "XIAOMI", "Xiaomi (1810.HK)", "Hardware"),
        ("3690.HK", "MEITUAN", "Meituan (3690.HK)", "Internet"),
        ("1211.HK", "BYD", "BYD (1211.HK)", "EV & Autos"),
        ("3968.HK", "CMB", "China Merchants Bank (3968.HK)", "Banks"),
        ("0883.HK", "CNOOC", "CNOOC (0883.HK)", "Energy"),
        ("2318.HK", "PINGAN", "Ping An Insurance (2318.HK)", "Insurance"),
        ("1299.HK", "AIA", "AIA Group (1299.HK)", "Insurance"),
        ("0857.HK", "PETROC", "PetroChina (0857.HK)", "Energy"),
        ("9999.HK", "NETEASE", "NetEase (9999.HK)", "Gaming"),
        ("0388.HK", "HKEX", "HKEX (0388.HK)", "Exchanges"),
        ("9618.HK", "JD", "JD.com (9618.HK)", "E-Commerce"),
        ("9961.HK", "TRIP", "Trip.com (9961.HK)", "Travel"),
        ("0981.HK", "SMIC", "SMIC (0981.HK)", "Semis"),
        ("9888.HK", "BAIDU", "Baidu (9888.HK)", "Internet"),
        ("2015.HK", "LIAUTO", "Li Auto (2015.HK)", "EV & Autos"),
    ),
    "Taiwan": (
        ("2330.TW", "TSMC", "TSMC (2330.TW)", "Semis"),
        ("2317.TW", "FOXCONN", "Hon Hai / Foxconn (2317.TW)", "Hardware"),
        ("2454.TW", "MTK", "MediaTek (2454.TW)", "Semis"),
        ("2308.TW", "DELTA", "Delta Electronics (2308.TW)", "Hardware"),
        ("2382.TW", "QUANTA", "Quanta Computer (2382.TW)", "AI Servers"),
        ("2881.TW", "FUBON", "Fubon Financial (2881.TW)", "Financials"),
        ("2882.TW", "CATHAY", "Cathay Financial (2882.TW)", "Financials"),
        ("2412.TW", "CHT", "Chunghwa Telecom (2412.TW)", "Telecom"),
        ("3711.TW", "ASE", "ASE Technology (3711.TW)", "Semis"),
        ("2303.TW", "UMC", "UMC (2303.TW)", "Semis"),
        ("2891.TW", "CTBC", "CTBC Financial (2891.TW)", "Banks"),
        ("2357.TW", "ASUS", "ASUSTeK (2357.TW)", "Hardware"),
    ),
    "South Korea": (
        ("005930.KS", "SAMSUNG", "Samsung Electronics (005930.KS)", "Semis"),
        ("000660.KS", "SKHYNIX", "SK Hynix (000660.KS)", "Semis"),
        ("373220.KS", "LGES", "LG Energy Solution (373220.KS)", "Batteries"),
        ("207940.KS", "SAMBIO", "Samsung Biologics (207940.KS)", "Biotech"),
        ("005380.KS", "HYUNDAI", "Hyundai Motor (005380.KS)", "Autos"),
        ("000270.KS", "KIA", "Kia (000270.KS)", "Autos"),
        ("105560.KS", "KBFG", "KB Financial (105560.KS)", "Banks"),
        ("068270.KS", "CELLTR", "Celltrion (068270.KS)", "Biotech"),
        ("035420.KS", "NAVER", "NAVER (035420.KS)", "Internet"),
        ("055550.KS", "SHINHAN", "Shinhan Financial (055550.KS)", "Banks"),
        ("012450.KS", "HANWHA", "Hanwha Aerospace (012450.KS)", "Defense"),
        ("005490.KS", "POSCO", "POSCO Holdings (005490.KS)", "Materials"),
    ),
    "India": (
        ("RELIANCE.NS", "RELIANCE", "Reliance Industries", "Conglomerate"),
        ("HDFCBANK.NS", "HDFCBK", "HDFC Bank", "Banks"),
        ("TCS.NS", "TCS", "Tata Consultancy", "IT Services"),
        ("BHARTIARTL.NS", "BHARTI", "Bharti Airtel", "Telecom"),
        ("ICICIBANK.NS", "ICICIBK", "ICICI Bank", "Banks"),
        ("SBIN.NS", "SBIN", "State Bank of India", "Banks"),
        ("INFY.NS", "INFY", "Infosys", "IT Services"),
        ("BAJFINANCE.NS", "BAJFIN", "Bajaj Finance", "Financials"),
        ("HINDUNILVR.NS", "HUL", "Hindustan Unilever", "Consumer"),
        ("ITC.NS", "ITC", "ITC", "Consumer"),
        ("LT.NS", "LT", "Larsen & Toubro", "Industrials"),
        ("M&M.NS", "M&M", "Mahindra & Mahindra", "Autos"),
        ("SUNPHARMA.NS", "SUNPH", "Sun Pharma", "Pharma"),
        ("HCLTECH.NS", "HCLTECH", "HCL Technologies", "IT Services"),
    ),
    "Australia & SG": (
        ("CBA.AX", "CBA", "Commonwealth Bank", "Banks"),
        ("BHP.AX", "BHP", "BHP Group", "Mining"),
        ("CSL.AX", "CSL", "CSL", "Biotech"),
        ("NAB.AX", "NAB", "National Australia Bank", "Banks"),
        ("WBC.AX", "WBC", "Westpac", "Banks"),
        ("ANZ.AX", "ANZ", "ANZ Group", "Banks"),
        ("WES.AX", "WES", "Wesfarmers", "Retail"),
        ("MQG.AX", "MQG", "Macquarie Group", "Financials"),
        ("FMG.AX", "FMG", "Fortescue", "Mining"),
        ("WDS.AX", "WDS", "Woodside Energy", "Energy"),
        ("D05.SI", "DBS", "DBS Group (D05.SI)", "Banks"),
        ("O39.SI", "OCBC", "OCBC Bank (O39.SI)", "Banks"),
        ("U11.SI", "UOB", "UOB (U11.SI)", "Banks"),
        ("Z74.SI", "SINGTEL", "Singtel (Z74.SI)", "Telecom"),
    ),
}

EU_STOCK_SPECS: tuple[IntlStockSpec, ...] = _build_specs(AssetCategory.EU_STOCKS, _EU_RAW)
ASIA_STOCK_SPECS: tuple[IntlStockSpec, ...] = _build_specs(AssetCategory.ASIA_STOCKS, _ASIA_RAW)
ALL_INTL_STOCK_SPECS: tuple[IntlStockSpec, ...] = EU_STOCK_SPECS + ASIA_STOCK_SPECS


def specs_for_categories(enabled: Iterable[AssetCategory]) -> list[IntlStockSpec]:
    want = set(enabled) & INTL_STOCK_CATEGORIES
    if not want:
        return []
    return [s for s in ALL_INTL_STOCK_SPECS if s.category in want]


def _clean_positive(val: object) -> float | None:
    try:
        num = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num) or num <= 0.0:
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


def _pct_from_anchor(raw_price: float | None, anchor: float | None) -> float | None:
    if raw_price is None or anchor is None or anchor <= 0.0:
        return None
    pct = ((raw_price - anchor) / anchor) * 100.0
    if not math.isfinite(pct):
        return None
    return pct


def compute_history_anchors_from_series(
    dates_and_closes: Iterable[tuple[date, float]],
    today: date | None = None,
) -> HistoryAnchors:
    """Derive 1W / 1M / YTD / YoY reference closes from ascending ``(date, close)`` pairs."""
    pts = [
        (d, c)
        for d, c in dates_and_closes
        if c is not None and math.isfinite(c) and c > 0.0
    ]
    if not pts:
        return HistoryAnchors()
    pts.sort(key=lambda pair: pair[0])
    # Use max(date.today(), pts[-1][0]) so on Jan 2 before Yahoo appends the
    # first bar of the new year, YTD still anchors to Dec 31 of the prior year.
    ref_day = today if today is not None else max(date.today(), pts[-1][0])

    def last_on_or_before(cutoff: date) -> float | None:
        chosen: float | None = None
        for d, c in pts:
            if d <= cutoff:
                chosen = c
            else:
                break
        return chosen

    # YTD compares against the final trading day of the preceding calendar year.
    prev_year_end = date(ref_day.year - 1, 12, 31)
    c_1w = last_on_or_before(ref_day - timedelta(days=7))
    c_1m = last_on_or_before(ref_day - timedelta(days=30))
    c_ytd = last_on_or_before(prev_year_end)
    c_1y = last_on_or_before(ref_day - timedelta(days=365))
    return HistoryAnchors(
        close_1w=c_1w,
        close_1m=c_1m,
        close_ytd=c_ytd,
        close_1y=c_1y,
    )


def fetch_intl_history_anchors(
    specs: Iterable[IntlStockSpec],
    *,
    download_fn: Any = None,
    today: date | None = None,
) -> dict[str, HistoryAnchors]:
    """One-shot background fetch of 1W / 1M / YTD / YoY reference closes."""
    spec_list = list(specs)
    if not spec_list:
        return {}
    if download_fn is None:
        if yf is None:
            return {}
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        download_fn = yf.download

    symbols = sorted({s.yf_symbol for s in spec_list})
    try:
        df = download_fn(
            symbols,
            period="13mo",
            interval="1d",
            progress=False,
            threads=True,
            auto_adjust=False,
        )
    except Exception:
        return {}
    if df is None or getattr(df, "empty", True):
        return {}
    if "Close" not in df:
        return {}

    close_df = df["Close"]
    is_frame = hasattr(close_df, "columns")
    out: dict[str, HistoryAnchors] = {}
    for sym in symbols:
        try:
            series = close_df[sym] if is_frame else close_df
            # Defensive: if yfinance still returns a 1-col DataFrame, squeeze to Series.
            if hasattr(series, "columns"):
                series = series.iloc[:, 0]
            clean = series.dropna()
        except Exception:
            continue
        if clean.empty:
            continue
        pairs: list[tuple[date, float]] = []
        for idx, val in clean.items():
            c = _clean_positive(val)
            if c is None:
                continue
            d = idx.date() if hasattr(idx, "date") else idx
            if isinstance(d, date):
                pairs.append((d, c))
        if pairs:
            out[sym] = compute_history_anchors_from_series(pairs, today=today)
    return out


def fetch_intl_stocks_quotes(
    specs: Iterable[IntlStockSpec],
    *,
    anchors: Mapping[str, HistoryAnchors] | None = None,
    yf_data: Any = None,
    chunk_size: int = 180,
    timeout: float = 10.0,
    rates_out: dict[str, float] | None = None,
) -> list[AssetItem]:
    """Fetch live EU & Asia stock quotes plus USD FX rates atomically per category.

    Each category (EU = 114 stocks + 6 FX; Asia = 96 stocks + 7 FX) is queried
    in its own atomic batch so a transient error on one batch never returns a
    partial category (which would drop missing groups/pins) and only needed FX
    pairs are requested. Converts ``market_cap`` and ``dollar_volume`` into USD
    using full-precision FX quotes, normalizes London ``GBp``/``GBX`` pence to
    ``GBP``, falls back to ``averageDailyVolume10Day`` when a holiday/pre-open
    reports 0 intraday volume, and computes live ``1W / 1M / YTD / YoY`` from
    cached ``anchors``.
    """
    spec_list = list(specs)
    if not spec_list:
        return []
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    if yf_data is None:
        if yf is None:
            return []
        yf_data = yf.data.YfData()

    # Group specs by category so each category batch succeeds or fails atomically.
    by_cat: dict[AssetCategory, list[IntlStockSpec]] = {}
    for s in spec_list:
        by_cat.setdefault(s.category, []).append(s)

    step = max(1, int(chunk_size))
    anchor_map = anchors or {}
    items: list[AssetItem] = []

    for cat, cat_specs in by_cat.items():
        fx_ccys = _CATEGORY_FX_CURRENCIES.get(cat, tuple(_FX_SPECS.keys()))
        fx_syms = [_FX_SPECS[c][0] for c in fx_ccys if c in _FX_SPECS]
        all_syms = [s.yf_symbol for s in cat_specs] + fx_syms

        raw_quotes: dict[str, dict[str, Any]] = {}
        cat_ok = True
        for i in range(0, len(all_syms), step):
            chunk = all_syms[i : i + step]
            try:
                try:
                    resp = yf_data.get(
                        _QUOTE_URL,
                        params={"symbols": ",".join(chunk), "fields": _QUOTE_FIELDS},
                        timeout=timeout,
                    )
                except TypeError:
                    # Test doubles with get(url, params) signature without timeout kwarg.
                    resp = yf_data.get(
                        _QUOTE_URL,
                        params={"symbols": ",".join(chunk), "fields": _QUOTE_FIELDS},
                    )
                if getattr(resp, "status_code", 200) != 200:
                    cat_ok = False
                    break
                payload = resp.json()
            except Exception:
                cat_ok = False
                break
            for q in (payload.get("quoteResponse") or {}).get("result") or []:
                sym = str(q.get("symbol") or "").strip()
                if sym:
                    raw_quotes[sym] = q

        if not cat_ok or not raw_quotes:
            # Skip failed category completely so caller retains last good snapshot & pins.
            continue

        # Resolve live currency -> USD multipliers (inverting USD-base pairs for precision).
        usd_rates: dict[str, float] = dict(_FALLBACK_USD_RATES)
        for ccy in fx_ccys:
            fx_entry = _FX_SPECS.get(ccy)
            if fx_entry is None:
                continue
            fx_sym, invert = fx_entry
            fx_q = raw_quotes.get(fx_sym)
            if fx_q is not None:
                rate = _clean_positive(fx_q.get("regularMarketPrice"))
                if rate is not None:
                    usd_rates[ccy] = (1.0 / rate) if invert else rate
        if rates_out is not None:
            for ccy in fx_ccys:
                if ccy in usd_rates:
                    rates_out[ccy] = usd_rates[ccy]
            rates_out["USD"] = 1.0

        for spec in cat_specs:
            q = raw_quotes.get(spec.yf_symbol)
            if q is None:
                continue
            raw_price = _clean_positive(q.get("regularMarketPrice"))
            if raw_price is None:
                continue
            raw_change = _clean_finite(q.get("regularMarketChange"))
            pct_1d = _clean_finite(q.get("regularMarketChangePercent"))
            # Fall back to 10-day ADV when an exchange is on a local holiday / pre-open
            # (regularMarketVolume == 0) so Dollar Volume mode never falls back to 200x marketCap.
            raw_vol = _clean_positive(q.get("regularMarketVolume")) or _clean_positive(
                q.get("averageDailyVolume10Day")
            )
            raw_mcap = _clean_positive(q.get("marketCap"))
            raw_ccy = str(q.get("currency") or "USD").strip()

            # London Stock Exchange quotes prices in British pence (GBp/GBX),
            # which is 1/100 of a pound. Trading Economics shows those same
            # pence figures (LLOY 97.34, AZN 13,948.00), so the price is kept
            # verbatim and the unit says "GBp" to make the scale explicit.
            # Dividing by 100 here displayed every UK stock at 1/100 of the
            # quoted price.
            is_pence = raw_ccy in ("GBp", "GBX")
            display_ccy = "GBp" if is_pence else raw_ccy.upper()

            display_price = raw_price
            display_change = raw_change

            # FX rates are per CURRENCY unit, so a pence-denominated price has
            # to be brought into pounds before converting, or dollar volume
            # would come out 100x too large.
            fx_to_usd = usd_rates.get("GBP" if is_pence else display_ccy, 1.0)
            mcap_usd = (raw_mcap * fx_to_usd) if raw_mcap is not None else None
            dollar_vol_usd = (
                (raw_vol * (display_price / 100.0 if is_pence else display_price) * fx_to_usd)
                if raw_vol is not None
                else None
            )

            # Compute live multi-TF returns in Yahoo's native price units (so GBp
            # anchor closes and GBp live prices stay in matching pence units).
            anc = anchor_map.get(spec.yf_symbol)
            pct_1w = _pct_from_anchor(raw_price, anc.close_1w) if anc else None
            pct_1m = _pct_from_anchor(raw_price, anc.close_1m) if anc else None
            pct_ytd = _pct_from_anchor(raw_price, anc.close_ytd) if anc else None
            pct_yoy = _pct_from_anchor(raw_price, anc.close_1y) if anc else None

            items.append(
                AssetItem(
                    id=f"{spec.category.value}:{spec.ticker}",
                    ticker=spec.ticker,
                    name=spec.name,
                    category=spec.category,
                    group=spec.group,
                    subgroup=spec.subgroup,
                    price=display_price,
                    change=display_change,
                    pct_1d=pct_1d,
                    pct_1w=pct_1w,
                    pct_1m=pct_1m,
                    pct_ytd=pct_ytd,
                    pct_yoy=pct_yoy,
                    market_cap=mcap_usd,
                    dollar_volume=dollar_vol_usd,
                    url=f"https://finance.yahoo.com/quote/{spec.yf_symbol}",
                    unit=display_ccy,
                    # Marks this as a Yahoo fallback so the tile shows the
                    # source badge. Without it every item silently claimed to
                    # be TE and the badge could never appear.
                    source="Yahoo",
                )
            )

    return items


def _static_rates(currencies: Iterable[str]) -> dict[str, float]:
    """Fallback rates for currencies we know, omitting ones we do not.

    Omitting is deliberate: the converter treats a missing pair as "cannot
    convert" and leaves the item in its native unit, which is honest. A
    fabricated 1.0 would print a CNY price as if it were USD.
    """
    out: dict[str, float] = {"USD": 1.0}
    for ccy in currencies:
        rate = _FALLBACK_USD_RATES.get(ccy)
        if rate is not None:
            out[ccy] = rate
    return out


def fetch_fx_rates_usd(
    currencies: Iterable[str],
    *,
    yf_data: Any = None,
    timeout: float = 10.0,
) -> dict[str, float]:
    """Live currency -> USD multipliers for the given currencies.

    The intl quote batch used to be the only thing that populated these, so
    when TE started supplying the EU/Asia prices the USD switch lost its rates.
    This fetches them independently, so the toggle works whatever the equity
    source is. Falls back to the static table for any pair that fails.
    """
    wanted = [c for c in currencies if c and c.upper() != "USD"]
    rates: dict[str, float] = {"USD": 1.0}
    if not wanted:
        return rates
    if yf_data is None:
        if yf is None:
            return _static_rates(wanted)
        yf_data = yf.data.YfData()
    syms = [_FX_SPECS[c][0] for c in wanted if c in _FX_SPECS]
    if not syms:
        return _static_rates(wanted)
    try:
        try:
            resp = yf_data.get(
                _QUOTE_URL,
                params={"symbols": ",".join(syms), "fields": _QUOTE_FIELDS},
                timeout=timeout,
            )
        except TypeError:
            resp = yf_data.get(
                _QUOTE_URL,
                params={"symbols": ",".join(syms), "fields": _QUOTE_FIELDS},
            )
        payload = resp.json()
        rows = (payload.get("quoteResponse") or {}).get("result") or []
    except Exception:
        rows = []
    live: dict[str, float] = {}
    for row in rows:
        live[str(row.get("symbol") or "")] = row.get("regularMarketPrice")
    for ccy in wanted:
        entry = _FX_SPECS.get(ccy)
        if entry is None:
            # No ticker for this currency at all. Emitting a 1.0 rate would
            # relabel the price as USD at 1:1, so the pair is simply absent and
            # the converter leaves those items in their native unit instead.
            continue
        sym, invert = entry
        rate = _clean_positive(live.get(sym))
        if rate is None:
            fallback = _FALLBACK_USD_RATES.get(ccy)
            if fallback is not None:
                rates[ccy] = fallback
            continue
        rates[ccy] = (1.0 / rate) if invert else rate
    return rates


def convert_intl_stocks_to_usd(
    items: list[AssetItem],
    usd_rates: Mapping[str, float] | None = None,
) -> list[AssetItem]:
    """Convert display ``price`` and ``change`` of EU and Asia Stocks from native
    local currencies into USD using live FX rates (falling back to
    ``_FALLBACK_USD_RATES``). Percentage returns, USD market_cap, USD
    dollar_volume, US Stocks, and all other categories remain untouched.
    """
    if not items:
        return items
    rates = usd_rates or {}
    out: list[AssetItem] = []
    changed = False
    for it in items:
        if it.category not in INTL_STOCK_CATEGORIES or it.price is None:
            out.append(it)
            continue
        ccy = (it.unit or "USD").strip()
        ccy_upper = ccy.upper()
        if ccy_upper == "USD":
            out.append(it)
            continue
        fx = rates.get(ccy_upper) or _FALLBACK_USD_RATES.get(ccy_upper)
        if fx is None or not math.isfinite(fx) or fx <= 0.0:
            out.append(it)
            continue
        # "GBp" is pence: the FX rate is per pound, so divide by 100 first.
        # Case-insensitive: the rate key below is upper-cased, so an
        # exact "GBp" compare would skip the pence scale and overstate
        # a UK price by 100x if a producer ever emits "GBP"/"gbp".
        unit_scale = 0.01 if ccy.lower() == "gbp" and ccy != "GBP" else 1.0
        changed = True
        out.append(
            AssetItem(
                id=it.id,
                ticker=it.ticker,
                name=it.name,
                category=it.category,
                group=it.group,
                subgroup=it.subgroup,
                price=it.price * unit_scale * fx,
                change=(it.change * unit_scale * fx) if it.change is not None else None,
                pct_1d=it.pct_1d,
                pct_1w=it.pct_1w,
                pct_1m=it.pct_1m,
                pct_ytd=it.pct_ytd,
                pct_yoy=it.pct_yoy,
                market_cap=it.market_cap,
                dollar_volume=it.dollar_volume,
                url=it.url,
                unit="USD",
                source=it.source,
            )
        )
    return out if changed else items
