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


def test_uppercase_share_class_tickers_need_the_explicit_map():
    """An all-uppercase ticker's trailing letter is part of the name (NVDA),
    so uppercase share classes (BRKB) cannot be detected heuristically and
    must come from _STOCK_SPECIAL - the dynamic branch is lowercase-only
    by design. A heuristic that also accepted 'A/B/C' would mangle NVDA into
    NVD-A (caught as a regression during the audit remediation).
    """
    from scanner.volume_client import _STOCK_SPECIAL

    for up_ticker in _STOCK_SPECIAL:
        item = AssetItem(f"Stocks:{up_ticker}", up_ticker, "X", AssetCategory.STOCKS, "G")
        yf_sym = te_to_yf_symbol(item)
        assert yf_sym is not None
        assert yf_sym[0] == _STOCK_SPECIAL[up_ticker]
    nvda = AssetItem("Stocks:NVDA", "NVDA", "Nvidia", AssetCategory.STOCKS, "Tech")
    assert te_to_yf_symbol(nvda) == ("NVDA", False)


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


def test_volume_worker_handles_progressive_partial_snapshots_without_backoff(monkeypatch):
    import time
    from scanner import workers as workers_mod
    from scanner.workers import VolumeWorker

    fetched_batches: list[list[AssetCategory]] = []

    def fake_fetch(items):
        cats = sorted({it.category for it in items}, key=lambda c: c.value)
        fetched_batches.append(cats)
        return {it.id: 1e9 for it in items}

    monkeypatch.setattr(workers_mod, "fetch_dollar_volumes", fake_fetch)

    w = VolumeWorker(refresh_seconds=300.0)
    w.set_active(True)
    w.start()
    try:
        # 1. Non-yfinance partial snapshot (Bonds only) must not call fetch or trigger backoff
        bond = AssetItem(id="Bonds:US10Y", ticker="US 10Y", name="US 10Y", category=AssetCategory.BONDS, group="America")
        w.submit_items([bond])
        time.sleep(0.08)
        assert fetched_batches == []
        assert w._fail_streak == 0

        # 2. Stocks arrive -> fetched immediately
        stock = AssetItem(id="Stocks:AAPL", ticker="AAPL", name="Apple", category=AssetCategory.STOCKS, group="Tech")
        w.submit_items([bond, stock])
        deadline = time.perf_counter() + 2.0
        while len(fetched_batches) < 1 and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert fetched_batches == [[AssetCategory.STOCKS]]

        # 3. Cryptos arrive 100ms later -> fetched immediately (only Cryptos, not starved for 300s!)
        crypto = AssetItem(id="Cryptos:BTCUSD", ticker="BTCUSD", name="Bitcoin", category=AssetCategory.CRYPTOS, group="Cryptos")
        w.submit_items([bond, stock, crypto])
        deadline = time.perf_counter() + 2.0
        while len(fetched_batches) < 2 and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert fetched_batches == [[AssetCategory.STOCKS], [AssetCategory.CRYPTOS]]
    finally:
        w.stop()
        w.wait(2000)
