from __future__ import annotations

import asyncio
import time

from scanner.models import AssetCategory, AssetItem
from scanner.te_client import (
    CategoryTab,
    PollResult,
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
    client = _prepared_client(set(AssetCategory))

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        await asyncio.sleep(0.08)
        return _mk_items(tab.category, 3)

    client._extract_tab = fake_extract  # type: ignore[method-assign]

    t0 = time.perf_counter()
    result = asyncio.run(client.poll_categories(set(AssetCategory)))
    elapsed = time.perf_counter() - t0

    assert isinstance(result, PollResult)
    expected_total = 3 * len(AssetCategory)
    assert len(result.items) == expected_total
    assert result.status.startswith(f"LIVE · {expected_total} assets")
    assert all(h.ok and h.item_count == 3 for h in result.health.values())
    # Sequential 5 x 0.08s would be >= 0.40s; gathered must land far below
    assert elapsed < 0.25


def test_one_failing_tab_does_not_zero_out_the_rest():
    client = _prepared_client(set(AssetCategory))

    async def fake_extract(tab: CategoryTab) -> list[AssetItem]:
        if tab.category == AssetCategory.CRYPTOS:
            raise RuntimeError("CDP read error")
        return _mk_items(tab.category, 2)

    client._extract_tab = fake_extract  # type: ignore[method-assign]

    result = asyncio.run(client.poll_categories(set(AssetCategory)))

    assert len(result.items) == 2 * (len(AssetCategory) - 1)  # remaining tabs still contribute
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

    # All categories land in the FIRST snapshot together
    n_cats = len(AssetCategory)
    assert len(result.items) == n_cats
    assert all(h.ok for h in result.health.values())
    # Overlapping waits: ~0.5*(n-1) stagger + 0.6s wait ≈ 2.6s for 5 tabs.
    # Sequential opens (stagger + full wait per tab) would take >= 5.0s.
    assert elapsed < 3.6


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

    n_cats = len(AssetCategory)
    assert len(result.items) == n_cats
    # One milestone per tab, in completion order: 1..N of N
    assert [o for o, _ in events] == list(range(1, n_cats + 1))
    assert all(t == n_cats for _, t in events)
