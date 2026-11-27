from __future__ import annotations

import asyncio
import time

from scanner.models import AssetCategory, AssetItem
from scanner.te_client import (
    CategoryTab,
    PollResult,
    TE_CATEGORIES,
    TradingEconomicsClient,
)


def _mk_tab(cat: AssetCategory, i: int) -> CategoryTab:
    return CategoryTab(
        category=cat,
        target_id=f"page-{i}",
        session_id=f"sid-{i}",
        created_at=0.0,
        last_heartbeat_at=time.perf_counter(),
        next_refresh_at=float("inf"),  # perf_counter can exceed any fixed epoch
        io_heartbeats=5,
    )


def _mk_items(cat: AssetCategory, n: int) -> list[AssetItem]:
    return [
        AssetItem(
            id=f"{cat.value}:{i}",
            ticker=f"T{i}",
            name=f"Ticker {i}",
            category=cat,
            group=cat.value,
        )
        for i in range(n)
    ]


def _prepared_client(cats: set[AssetCategory]) -> TradingEconomicsClient:
    client = TradingEconomicsClient()
    client.next_recycle_at = float("inf")
    client.is_alive = lambda: True  # type: ignore[method-assign]
    for i, cat in enumerate(sorted(cats, key=lambda c: c.value)):
        tab = _mk_tab(cat, i)
        client.tabs[cat] = tab
        client._tabs_by_sid[tab.session_id] = tab
    return client


def test_poll_result_extracts_all_tabs_concurrently():
    client = _prepared_client(set(TE_CATEGORIES))

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        await asyncio.sleep(0.08)
        return _mk_items(tab.category, 3)

    client._extract_tab = fake_extract  # type: ignore[method-assign]

    t0 = time.perf_counter()
    # Passing all AssetCategory (including non-TE EU/Asia) skips non-TE cleanly
    result = asyncio.run(client.poll_categories(set(AssetCategory)))
    elapsed = time.perf_counter() - t0

    assert isinstance(result, PollResult)
    expected_total = 3 * len(TE_CATEGORIES)
    assert len(result.items) == expected_total
    assert result.status.startswith(f"LIVE · {expected_total} assets")
    assert all(h.ok and h.item_count == 3 for h in result.health.values())
    assert set(result.health.keys()) == set(TE_CATEGORIES)
    # Sequential N x 0.08s would be >= 0.48s; gathered must land far below
    assert elapsed < 0.25


def test_one_failing_tab_does_not_zero_out_the_rest():
    client = _prepared_client(set(TE_CATEGORIES))

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        if tab.category == AssetCategory.CRYPTOS:
            raise RuntimeError("CDP read error")
        return _mk_items(tab.category, 2)

    client._extract_tab = fake_extract  # type: ignore[method-assign]

    result = asyncio.run(client.poll_categories(set(TE_CATEGORIES)))

    assert len(result.items) == 2 * (len(TE_CATEGORIES) - 1)  # remaining tabs still contribute
    assert AssetCategory.CRYPTOS not in client.tabs  # failed tab closed
    assert result.health[AssetCategory.CRYPTOS].ok is False
    assert "read error" in result.health[AssetCategory.CRYPTOS].note
    assert result.health[AssetCategory.STOCKS].ok
    assert result.health[AssetCategory.STOCKS].item_count == 2
    assert "feed error" in result.status


def test_rate_limited_tab_triggers_global_backoff():
    client = _prepared_client({AssetCategory.STOCKS})
    client.tabs[AssetCategory.STOCKS].rate_limited_status = 403

    async def noop_close(tab: CategoryTab) -> None:
        client._tabs_by_sid.pop(tab.session_id, None)

    client._close_tab = noop_close  # type: ignore[method-assign]

    result = asyncio.run(client.poll_categories({AssetCategory.STOCKS}))

    assert result.items == []
    assert result.status.startswith("HTTP 403")
    assert client.backoff_until > time.perf_counter()
    assert AssetCategory.STOCKS not in client.tabs


def test_health_marks_stale_heartbeats():
    client = _prepared_client({AssetCategory.BONDS})
    client.tabs[AssetCategory.BONDS].last_heartbeat_at = time.perf_counter() - 120.0

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        return _mk_items(tab.category, 1)

    client._extract_tab = fake_extract  # type: ignore[method-assign]

    result = asyncio.run(client.poll_categories({AssetCategory.BONDS}))
    h = result.health[AssetCategory.BONDS]
    assert h.ok and h.item_count == 1
    assert h.heartbeat_age_s is not None and h.heartbeat_age_s >= 120.0
    assert h.stale is True


def test_missing_tabs_open_concurrently_instead_of_serially():
    client = TradingEconomicsClient()
    client.next_recycle_at = float("inf")
    client.is_alive = lambda: True  # type: ignore[method-assign]

    async def fake_open(cat: AssetCategory) -> CategoryTab:
        await asyncio.sleep(0.6)
        return _mk_tab(cat, 0)

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        return _mk_items(tab.category, 1)

    async def noop_close(tab: CategoryTab) -> None:
        pass

    client._open_category_tab = fake_open  # type: ignore[method-assign]
    client._extract_tab = fake_extract  # type: ignore[method-assign]
    client._close_tab = noop_close  # type: ignore[method-assign]

    t0 = time.perf_counter()
    result = asyncio.run(client.poll_categories(set(AssetCategory)))
    elapsed = time.perf_counter() - t0

    # All TE categories land in the FIRST snapshot together; non-TE skipped
    n_cats = len(TE_CATEGORIES)
    assert len(result.items) == n_cats
    assert all(h.ok for h in result.health.values())
    # Overlapping waits: ~0.5*(n-1) stagger + 0.6s wait ≈ 3.1s for 6 tabs.
    # Sequential opens (stagger + full wait per tab) would take >= 6.0s.
    assert elapsed < 4.2


def test_rate_limit_during_open_triggers_backoff():
    client = TradingEconomicsClient()
    client.next_recycle_at = float("inf")
    client.is_alive = lambda: True  # type: ignore[method-assign]

    async def failing_open(cat: AssetCategory) -> CategoryTab:
        raise RuntimeError("HTTP 403 from https://tradingeconomics.com/x")

    client._open_category_tab = failing_open  # type: ignore[method-assign]

    result = asyncio.run(client.poll_categories({AssetCategory.STOCKS}))

    assert result.items == []
    assert "Rate limited" in result.status
    assert client.backoff_until > time.perf_counter()
    assert AssetCategory.STOCKS not in client.tabs


def test_progress_callback_reports_tab_readiness():
    client = TradingEconomicsClient()
    client.next_recycle_at = float("inf")
    client.is_alive = lambda: True  # type: ignore[method-assign]

    async def fake_open(cat: AssetCategory) -> CategoryTab:
        await asyncio.sleep(0.05)
        return _mk_tab(cat, 0)

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        return _mk_items(tab.category, 1)

    async def noop_close(tab: CategoryTab) -> None:
        pass

    client._open_category_tab = fake_open  # type: ignore[method-assign]
    client._extract_tab = fake_extract  # type: ignore[method-assign]
    client._close_tab = noop_close  # type: ignore[method-assign]

    events: list[tuple[int, int]] = []

    result = asyncio.run(
        client.poll_categories(
            set(AssetCategory), on_progress=lambda o, t: events.append((o, t))
        )
    )

    n_cats = len(TE_CATEGORIES)
    assert len(result.items) == n_cats
    # One milestone per TE tab, in completion order: 1..N of N
    assert [o for o, _ in events] == list(range(1, n_cats + 1))
    assert all(t == n_cats for _, t in events)


def test_delta_extraction_handles_unchanged_and_treemap_price_updates():
    client = TradingEconomicsClient()
    tab = _mk_tab(AssetCategory.STOCKS, 0)
    responses = [
        # 1st call: full payload
        {
            "result": {
                "result": {
                    "value": {
                        "full": [
                            {
                                "group": "Technology",
                                "subgroup": "Semis",
                                "ticker": "NVDA",
                                "name": "Nvidia",
                                "value": 5e12,
                                "price": 110.0,
                                "change": 10.0,
                                "p_change": 10.0,
                                "live_pct": "+10.00%",
                                "url": "/nvda:us",
                            }
                        ]
                    }
                }
            }
        },
        # 2nd call: unchanged (~7 bytes)
        {"result": {"result": {"value": {"u": 1}}}},
        # 3rd call: single ticker delta
        {"result": {"result": {"value": {"d": [["NVDA", "+15.00%"]]}}}},
    ]
    call_idx = 0

    async def fake_call(method, params=None, session_id=None):
        nonlocal call_idx
        resp = responses[call_idx]
        call_idx += 1
        return resp

    client.call = fake_call  # type: ignore[method-assign]

    items1 = asyncio.run(client._extract_tab(tab))
    assert len(items1) == 1 and items1[0].pct_1d == 10.0 and tab.last_changed is True

    items2 = asyncio.run(client._extract_tab(tab))
    assert items2 is items1 and tab.last_changed is False

    items3 = asyncio.run(client._extract_tab(tab))
    assert tab.last_changed is True
    assert items3[0].pct_1d == 15.0
    # prev_close = 110 / 1.10 = 100.0 -> new price = 115.0, change = 15.0
    assert abs((items3[0].price or 0.0) - 115.0) < 1e-6
    assert abs((items3[0].change or 0.0) - 15.0) < 1e-6


def test_partial_startup_callback_streams_fast_tabs_before_slow_ones():
    client = TradingEconomicsClient()
    client.next_recycle_at = float("inf")
    client.is_alive = lambda: True  # type: ignore[method-assign]

    async def fake_open(cat: AssetCategory) -> CategoryTab:
        await asyncio.sleep(0.02 if cat is AssetCategory.STOCKS else 0.15)
        return _mk_tab(cat, 0)

    extract_calls: list[AssetCategory] = []

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        extract_calls.append(tab.category)
        return _mk_items(tab.category, 1)

    client._open_category_tab = fake_open  # type: ignore[method-assign]
    client._extract_tab = fake_extract  # type: ignore[method-assign]

    partials: list[tuple[list[AssetItem], str]] = []
    res = asyncio.run(
        client.poll_categories(
            {AssetCategory.STOCKS, AssetCategory.BONDS},
            on_partial=lambda items, st, _h: partials.append((items, st)),
        )
    )
    assert len(partials) == 1
    assert partials[0][0][0].category is AssetCategory.STOCKS
    assert len(res.items) == 2
    # Each tab extracted exactly once (no double extraction in Phase B)
    assert len(extract_calls) == 2


def test_persistent_poll_helper_sends_tiny_call_and_self_heals_on_reload():
    client = TradingEconomicsClient()
    tab = _mk_tab(AssetCategory.STOCKS, 0)
    sent_exprs: list[str] = []
    responses = [
        # 1st call installs window.__tePoll and returns full payload
        {
            "result": {
                "result": {
                    "value": {
                        "full": [
                            {
                                "group": "Technology",
                                "ticker": "AAPL",
                                "name": "Apple",
                                "value": 3e12,
                                "price": 200.0,
                                "change": 2.0,
                                "p_change": 1.0,
                                "live_pct": "+1.00%",
                                "url": "/aapl:us",
                            }
                        ]
                    }
                }
            }
        },
        # 2nd call sends tiny window.__tePoll() call -> unchanged
        {"result": {"result": {"value": {"u": 1}}}},
        # 3rd call simulates page reload -> {m: 1} triggers automatic reinstall!
        {"result": {"result": {"value": {"m": 1}}}},
        # 4th call (automatic reinstall) returns refreshed full payload
        {
            "result": {
                "result": {
                    "value": {
                        "full": [
                            {
                                "group": "Technology",
                                "ticker": "AAPL",
                                "name": "Apple",
                                "value": 3e12,
                                "price": 204.0,
                                "change": 6.0,
                                "p_change": 3.0,
                                "live_pct": "+3.00%",
                                "url": "/aapl:us",
                            }
                        ]
                    }
                }
            }
        },
    ]
    idx = 0

    async def fake_call(method, params=None, session_id=None):
        nonlocal idx
        sent_exprs.append((params or {}).get("expression", ""))
        resp = responses[idx]
        idx += 1
        return resp

    client.call = fake_call  # type: ignore[method-assign]

    items1 = asyncio.run(client._extract_tab(tab))
    assert len(items1) == 1 and tab.poll_installed is True
    assert "window.__tePoll =" in sent_exprs[0]

    items2 = asyncio.run(client._extract_tab(tab))
    assert items2 is items1
    assert len(sent_exprs[1]) < 60

    items3 = asyncio.run(client._extract_tab(tab))
    assert len(items3) == 1 and items3[0].pct_1d == 3.0
    assert len(sent_exprs) == 4
    assert "window.__tePoll =" in sent_exprs[3]


def test_extract_tab_self_heals_when_v8_delta_arrives_with_empty_cache():
    client = TradingEconomicsClient()
    tab = _mk_tab(AssetCategory.STOCKS, 0)
    assert tab.cached_items is None
    sent_exprs: list[str] = []
    responses = [
        # Stale __tePrev returns {"u": 1} while Python cache is still None
        {"result": {"result": {"value": {"u": 1}}}},
        # Forced reset rebuilds and returns full snapshot
        {
            "result": {
                "result": {
                    "value": {
                        "full": [
                            {
                                "group": "Technology",
                                "ticker": "MSFT",
                                "name": "Microsoft",
                                "value": 3e12,
                                "price": 400.0,
                                "change": 4.0,
                                "p_change": 1.0,
                                "live_pct": "+1.00%",
                                "url": "/msft:us",
                            }
                        ]
                    }
                }
            }
        },
    ]
    idx = 0

    async def fake_call(method, params=None, session_id=None):
        nonlocal idx
        sent_exprs.append((params or {}).get("expression", ""))
        r = responses[idx]
        idx += 1
        return r

    client.call = fake_call  # type: ignore[method-assign]
    items = asyncio.run(client._extract_tab(tab))
    assert len(items) == 1 and items[0].ticker == "MSFT"
    assert "window.__tePrev = null" in sent_exprs[1]


def test_apply_table_delta_preserves_regional_bond_group():
    tab = _mk_tab(AssetCategory.BONDS, 0)
    tab.cached_items = [
        AssetItem(
            id="Bonds:USGG10YR:IND",
            ticker="US 10Y",
            name="United States 10Y",
            category=AssetCategory.BONDS,
            group="America",
            price=4.20,
            pct_1d=0.05,
        )
    ]
    delta_major = [
        AssetItem(
            id="Bonds:USGG10YR:IND",
            ticker="US 10Y",
            name="United States 10Y",
            category=AssetCategory.BONDS,
            group="Major",
            price=4.25,
            pct_1d=0.10,
        )
    ]
    updated = TradingEconomicsClient._apply_table_delta(tab, delta_major)
    assert len(updated) == 1
    assert updated[0].price == 4.25
    assert updated[0].group == "America"


def test_static_asset_cache_dedup_disk_and_cancel_safety(tmp_path):
    from scanner.te_client import _StaticAssetCache

    cache = _StaticAssetCache(cache_dir=tmp_path)
    calls = 0

    def fake_dl(url: str) -> bytes:
        nonlocal calls
        calls += 1
        time.sleep(0.05)
        return b"console.log('ok');"

    cache._download_sync = fake_dl  # type: ignore[method-assign]

    async def run_dedup():
        res = await asyncio.gather(
            cache.get_base64("https://cdn.example/a.js"),
            cache.get_base64("https://cdn.example/a.js"),
        )
        return res

    r1, r2 = asyncio.run(run_dedup())
    assert r1 == r2 and calls == 1

    # Fresh instance hits disk cache without downloading again
    cache2 = _StaticAssetCache(cache_dir=tmp_path)
    cache2._download_sync = fake_dl  # type: ignore[method-assign]
    r3 = asyncio.run(cache2.get_base64("https://cdn.example/a.js"))
    assert r3 == r1 and calls == 1

    # Cancellation of first requester does not hang second waiter
    cache3 = _StaticAssetCache(cache_dir=tmp_path / "c3")

    def slow_dl(url: str) -> bytes:
        time.sleep(0.25)
        return b"ok"

    cache3._download_sync = slow_dl  # type: ignore[method-assign]

    async def run_cancel():
        t1 = asyncio.create_task(cache3.get_base64("https://cdn.example/slow.js"))
        await asyncio.sleep(0.02)
        t2 = asyncio.create_task(cache3.get_base64("https://cdn.example/slow.js"))
        await asyncio.sleep(0.02)
        t1.cancel()
        out = await asyncio.gather(t1, t2, return_exceptions=True)
        return out

    o1, o2 = asyncio.run(run_cancel())
    assert isinstance(o1, asyncio.CancelledError)
    assert isinstance(o2, asyncio.CancelledError)


def test_treemap_3elem_delta_uses_live_socket_price_and_detects_price_only_ticks():
    client = TradingEconomicsClient()
    tab = _mk_tab(AssetCategory.STOCKS, 0)
    responses = [
        # Initial Friday close snapshot
        {
            "result": {
                "result": {
                    "value": {
                        "full": [
                            {
                                "group": "Information Technology",
                                "ticker": "NVDA",
                                "name": "Nvidia",
                                "value": 3.76e12,
                                "price": 125.53,
                                "change": -20.45,
                                "p_change": -14.0088,
                                "live_pct": "−14.01%",
                                "title_text": "Nvidia\nValue: 126\nChange: -14.01%",
                                "url": "/nvda:us",
                            }
                        ]
                    }
                }
            }
        },
        # Live Monday tick: [ticker, live_price, live_pct]
        {"result": {"result": {"value": {"d": [["NVDA", "136.06", "8.39%"]]}}}},
        # Price-only micro-tick where rounded % stays 8.39%
        {"result": {"result": {"value": {"d": [["NVDA", "136.09", "8.39%"]]}}}},
    ]
    idx = 0

    async def fake_call(method, params=None, session_id=None):
        nonlocal idx
        r = responses[idx]
        idx += 1
        return r

    client.call = fake_call  # type: ignore[method-assign]

    it1 = asyncio.run(client._extract_tab(tab))
    assert it1[0].price == 125.53 and it1[0].pct_1d == -14.01

    it2 = asyncio.run(client._extract_tab(tab))
    assert tab.last_changed is True
    assert it2[0].price == 136.06
    assert it2[0].pct_1d == 8.39
    assert it2[0].change is not None and abs(it2[0].change - (136.06 - 136.06 / 1.0839)) < 1e-4

    it3 = asyncio.run(client._extract_tab(tab))
    assert tab.last_changed is True
    assert it3[0].price == 136.09
    assert it3[0].pct_1d == 8.39
