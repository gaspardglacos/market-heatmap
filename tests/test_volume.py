from __future__ import annotations

from scanner.models import AssetCategory, AssetItem, SizeMode
from scanner.treemap import compute_treemap
from scanner.volume_client import te_to_yf_symbol


def test_te_to_yf_symbol_maps_stocks_cryptos_and_indexes():
    nvda = AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Tech")
    brkb = AssetItem("Stocks:BRKb", "BRKb", "Berkshire", AssetCategory.STOCKS, "Fin")
    btc = AssetItem("Cryptos:BTCUSD", "BTCUSD", "Bitcoin", AssetCategory.CRYPTOS, "Cryptos")
    doge = AssetItem("Cryptos:DOGUSD", "DOGUSD", "Dogecoin", AssetCategory.CRYPTOS, "Cryptos")
    spx = AssetItem("Indexes:US Index 500", "US Index 500", "S&P 500", AssetCategory.INDEXES, "America")
    bond = AssetItem("Bonds:USGG10YR:IND", "US 10Y", "United States", AssetCategory.BONDS, "America")
    fx = AssetItem("Currencies:EURUSD", "EURUSD", "Euro / US Dollar", AssetCategory.CURRENCIES, "USD Majors")
    gold = AssetItem("Commodities:XAUUSD:CUR", "GOLD", "Gold", AssetCategory.COMMODITIES, "Metals", unit="USD/t.oz")

    assert te_to_yf_symbol(nvda) == ("NVDA", False)
    assert te_to_yf_symbol(brkb) == ("BRK-B", False)
    assert te_to_yf_symbol(btc) == ("BTC-USD", True)
    assert te_to_yf_symbol(doge) == ("DOGE-USD", True)
    assert te_to_yf_symbol(spx) is None
    assert te_to_yf_symbol(bond) is None
    assert te_to_yf_symbol(fx) is None
    assert te_to_yf_symbol(gold) is None


def test_treemap_sizes_by_dollar_volume_when_selected():
    # AAPL has slightly larger Market Cap, but NVDA has 10x larger Dollar Volume
    aapl = AssetItem(
        "Stocks:AAPL", "AAPL", "Apple", AssetCategory.STOCKS, "Tech",
        market_cap=5.1e12, dollar_volume=1.1e10
    )
    nvda = AssetItem(
        "Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Tech",
        market_cap=5.0e12, dollar_volume=1.2e11
    )

    cap_layout = compute_treemap([aapl, nvda], 1000, 600, SizeMode.MARKET_CAP)
    cap_areas = {t.item.ticker: t.rect.w * t.rect.h for t in cap_layout.tiles}
    assert cap_areas["AAPL"] > cap_areas["NVDA"]

    dv_layout = compute_treemap([aapl, nvda], 1000, 600, SizeMode.DOLLAR_VOLUME)
    dv_areas = {t.item.ticker: t.rect.w * t.rect.h for t in dv_layout.tiles}
    assert dv_areas["NVDA"] > 8.0 * dv_areas["AAPL"]
