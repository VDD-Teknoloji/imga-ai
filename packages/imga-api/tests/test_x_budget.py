"""X daily budgets and the queued/running lease, without a live Redis or X API."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import fakeredis.aioredis
import httpx
import pytest
from fastapi import HTTPException

from imga_api.cache.redis_client import set_redis_client
from imga_api.routes import tenant_twitter as route
from imga_api.services import x_budget
from imga_api.services.twitter_import import fetch_tweets
from imga_api.services.x_api import TwitterFetchError, XApi
from imga_api.services.x_budget import BudgetError, ReadBudget, claim_fetch, release_fetch
from imga_api.settings import Settings


@pytest.fixture
def redis() -> Any:
    fake = fakeredis.aioredis.FakeRedis()
    set_redis_client(fake)
    try:
        yield fake
    finally:
        set_redis_client(None)


def _request(limit: int = 100) -> Any:
    settings = SimpleNamespace(
        x_api_bearer_token="fixture",
        x_api_price_per_post_usd=0.005,
        x_api_price_per_user_usd=0.01,
        x_daily_read_limit=limit,
    )
    state = SimpleNamespace(settings=settings, arq_pool=AsyncMock())
    return SimpleNamespace(app=SimpleNamespace(state=state), client=None)


async def test_two_concurrent_starts_dispatch_once_and_only_owner_can_release(redis: Any) -> None:
    request = _request()
    user = SimpleNamespace(active_tenant_id=uuid4(), user_id=uuid4())
    body = route.TwitterImportRequest(term="örnek")

    async def start() -> Any:
        try:
            return await route.import_from_twitter(request, body, user)
        except HTTPException as exc:
            assert exc.status_code == 409 and exc.detail == {"code": "fetch_active"}
            return None

    results = await asyncio.gather(start(), start())
    assert results.count(None) == 1
    request.app.state.arq_pool.enqueue_job.assert_awaited_once()
    winner = next(result for result in results if result)
    tid = user.active_tenant_id
    await release_fetch(tid, uuid4())
    assert await start() is None
    other = uuid4()
    await claim_fetch(other, uuid4())
    await release_fetch(tid, winner.job_id)
    assert await start() is not None


async def test_no_usable_balance_returns_reset_and_releases_lease(redis: Any) -> None:
    request = _request(9)
    user = SimpleNamespace(active_tenant_id=uuid4(), user_id=uuid4())
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            await route.import_from_twitter(request, route.TwitterImportRequest(term="örnek"), user)
        assert exc.value.status_code == 429
        assert exc.value.detail["code"] == "daily_limit_reached"
        reset = datetime.fromisoformat(exc.value.detail["reset_at"])
        assert reset == (datetime.now(UTC) + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    request.app.state.arq_pool.enqueue_job.assert_not_awaited()


async def test_redis_down_refuses_config_start_and_worker_reads(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request()
    user = SimpleNamespace(active_tenant_id=uuid4(), user_id=uuid4())
    monkeypatch.setattr(x_budget, "get_redis_client", Mock(side_effect=ConnectionError()))
    with pytest.raises(HTTPException) as config:
        await route.twitter_config(request, user)
    assert config.value.status_code == 503
    with pytest.raises(HTTPException) as start:
        await route.import_from_twitter(request, route.TwitterImportRequest(term="örnek"), user)
    assert start.value.status_code == 503 and start.value.detail == {"code": "budget_unavailable"}
    request.app.state.arq_pool.enqueue_job.assert_not_awaited()
    send = AsyncMock()
    with pytest.raises(TwitterFetchError, match="budget_unavailable"):
        await fetch_tweets(
            provider=XApi("stub", transport=httpx.MockTransport(send)),
            term="örnek",
            count=20,
            period_days=7,
            budget=ReadBudget(100, user.active_tenant_id, uuid4()),
        )
    send.assert_not_awaited()


async def test_rejected_page_refunds_reservation(redis: Any) -> None:
    budget = ReadBudget(20)
    transport = httpx.MockTransport(lambda _: httpx.Response(403))
    with pytest.raises(TwitterFetchError, match="access_denied"):
        await fetch_tweets(
            provider=XApi("stub", transport=transport),
            term="örnek",
            count=10,
            period_days=7,
            budget=budget,
        )
    assert (await budget.balance()).remaining == 20


async def test_stop_if_redis_fails_after_returning_a_paid_page(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert "next_token" not in request.url.params
        monkeypatch.setattr(x_budget, "get_redis_client", Mock(side_effect=ConnectionError()))
        return httpx.Response(
            200, json={"data": [{"id": "10", "text": "örnek yorum"}], "meta": {"next_token": "2"}}
        )

    result = await fetch_tweets(
        provider=XApi("stub", transport=httpx.MockTransport(respond)),
        term="örnek",
        count=10,
        period_days=7,
        budget=ReadBudget(30),
    )
    assert result.fetched_total == len(result.tweets) == 1
    assert result.provider_error == "budget_unavailable"


async def test_concurrent_trials_reserve_before_spending(redis: Any) -> None:
    budget = ReadBudget(30)
    a, b = await asyncio.gather(budget.reserve(20), budget.reserve(20))
    assert sorted([a.size, b.size]) == [10, 20]
    with pytest.raises(BudgetError, match="daily_limit_reached"):
        await budget.reserve(10)
    await asyncio.gather(a.settle(1), b.settle(4))
    assert (await budget.balance()).remaining == 25
    assert 48 * 3600 - 10 <= await redis.ttl(a.key) <= 48 * 3600


async def test_partial_pages_charge_returned_posts_including_filtered_ones(redis: Any) -> None:
    tid, job = uuid4(), uuid4()
    await claim_fetch(tid, job)
    budget = ReadBudget(21, tid, job)
    sizes: list[int] = []

    def page(request: httpx.Request) -> httpx.Response:
        sizes.append(int(request.url.params["max_results"]))
        count = 6 if len(sizes) == 1 else 15
        return httpx.Response(
            200,
            json={
                "data": [{"id": str(i), "text": "diğer gönderi"} for i in range(count)],
                "meta": {"next_token": str(len(sizes))},
            },
        )

    result = await fetch_tweets(
        provider=XApi("stub", transport=httpx.MockTransport(page)),
        term="örnek",
        count=20,
        period_days=7,
        budget=budget,
    )
    meta = result.accounting(20, 0, 0.005, 0.01)
    assert sizes == [20, 15]
    assert meta["daily_limit_reached"] and not meta["bound_reached"]
    assert meta["fetched"] == 21 == meta["accepted"] + sum(meta["dropped"].values())
    assert (await budget.balance()).remaining == 0
    assert (await ReadBudget(21, uuid4()).balance()).remaining == 21
    assert (await ReadBudget(21).balance()).remaining == 21
    with pytest.raises(BudgetError, match="daily_limit_reached"):
        await budget.require_available()


async def test_reset_uses_utc_and_refunds_the_original_day(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    monkeypatch.setattr(x_budget, "datetime", SimpleNamespace(now=lambda tz: clock))
    budget = ReadBudget(20)
    page = await budget.reserve(20)
    assert page.reset_at == datetime(2027, 1, 1, tzinfo=UTC)
    clock += timedelta(minutes=2)
    await page.settle(4)
    assert await redis.get(page.key) == b"4"
    assert (await budget.balance()).remaining == 20


@pytest.mark.parametrize("name", ["IMGA_X_DAILY_READ_LIMIT", "IMGA_X_TRIAL_DAILY_READ_LIMIT"])
def test_read_settings(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(name, "")
    field = name.removeprefix("IMGA_").lower()
    assert getattr(Settings.from_env(), field) == (2000 if "TRIAL" in name else 10000)
    monkeypatch.setenv(name, "41")
    assert getattr(Settings.from_env(), field) == 41
    for invalid in ["-1", "1.5", "NaN"]:
        monkeypatch.setenv(name, invalid)
        with pytest.raises(ValueError):
            Settings.from_env()


@pytest.mark.parametrize(
    ("name", "default"),
    [("IMGA_X_API_PRICE_PER_POST_USD", 0.005), ("IMGA_X_API_PRICE_PER_USER_USD", 0.01)],
)
def test_x_price_settings(name: str, default: float, monkeypatch: pytest.MonkeyPatch) -> None:
    field = name.removeprefix("IMGA_").lower()
    for value, expected in [("", default), ("0", 0), ("0.0125", 0.0125)]:
        monkeypatch.setenv(name, value)
        assert getattr(Settings.from_env(), field) == expected
    for invalid in ["-0.001", "NaN", "inf", "-inf"]:
        monkeypatch.setenv(name, invalid)
        with pytest.raises(ValueError, match=name):
            Settings.from_env()
