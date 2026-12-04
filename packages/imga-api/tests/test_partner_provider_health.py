from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from imga_core.llm.errors import RateLimitError

# isort: split
from imga_api.services import partner_analyze, partner_provider, provider_health
from imga_api.settings import Settings
from imga_api.v1.errors import PartnerApiError
from imga_api.v1.health import HealthResponse, router


@pytest.fixture
def probes(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, Mock]:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "auto")
    monkeypatch.setenv("GEMINI_API_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "test-model")
    monkeypatch.setattr(partner_provider, "_circuit", partner_provider._GeminiCircuit())
    monkeypatch.setattr(provider_health, "_platform_result", None)
    monkeypatch.setattr(provider_health, "_platform_production", None)
    monkeypatch.setattr(provider_health, "_next_platform_probe", 0)
    gemini = Mock()
    monkeypatch.setattr(provider_health, "GeminiProvider", Mock(return_value=gemini))
    send = Mock()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return gemini.health_check, send


async def _get_health() -> HealthResponse:
    app = FastAPI()
    app.state.settings = Settings()
    app.include_router(router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"status", "version", "region", "providers"}
    assert len(body["providers"]) == 1
    assert set(body["providers"][0]) == {"zone", "healthy", "last_checked_at"}
    return HealthResponse.model_validate(body)


@pytest.mark.parametrize(
    ("mode", "gemini_up", "platform_status", "expected", "gemini_calls", "platform_calls"),
    [
        ("auto", True, 503, "ok", 1, 0),
        ("auto", False, 200, "ok", 1, 1),
        ("auto", False, 402, "degraded", 1, 1),
        ("gemini", False, 200, "degraded", 1, 0),
        ("gemini", True, 503, "ok", 1, 0),
        ("platform", False, 200, "ok", 0, 1),
        ("platform", True, 401, "degraded", 0, 1),
        ("platform", True, 503, "degraded", 0, 1),
        ("invalid", True, 200, "degraded", 0, 0),
    ],
)
async def test_effective_outbound_health(
    monkeypatch: pytest.MonkeyPatch,
    probes: tuple[Mock, Mock],
    mode: str,
    gemini_up: bool,
    platform_status: int,
    expected: str,
    gemini_calls: int,
    platform_calls: int,
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    gemini, send = probes
    gemini.return_value = gemini_up
    send.return_value = httpx.Response(platform_status)

    await provider_health.probe_provider()
    health = await _get_health()

    assert health.region == "outbound"
    assert health.status == expected
    outbound = health.providers[0]
    assert outbound.zone == "outbound"
    assert outbound.healthy is (expected == "ok")
    assert datetime.fromisoformat(outbound.last_checked_at).utcoffset() is not None
    assert gemini.call_count == gemini_calls
    assert send.call_count == platform_calls
    if platform_calls:
        request = send.call_args.args[0]
        assert request.method == "GET"
        assert request.url.path == "/api/v1/key"


async def test_open_circuit_probes_platform_at_most_once_per_minute(
    monkeypatch: pytest.MonkeyPatch, probes: tuple[Mock, Mock]
) -> None:
    now = 1.0
    monkeypatch.setattr(provider_health, "monotonic", lambda: now)
    monkeypatch.setattr(provider_health, "gemini_circuit_open", lambda: True)
    gemini, send = probes
    gemini.return_value = False
    send.side_effect = [httpx.ConnectError("unavailable"), httpx.Response(200)]

    await asyncio.gather(provider_health.probe_provider(), provider_health.probe_provider())
    assert (await _get_health()).status == "degraded"
    now += 59
    await provider_health.probe_provider()
    assert (await _get_health()).status == "degraded"
    send.assert_called_once()

    now += 1
    await provider_health.probe_provider()
    assert (await _get_health()).status == "ok"
    assert send.call_count == 2
    assert gemini.call_count == 4


async def test_recent_platform_success_is_visible_before_the_next_probe(
    monkeypatch: pytest.MonkeyPatch, probes: tuple[Mock, Mock]
) -> None:
    gemini, send = probes
    gemini.return_value = True
    await provider_health.probe_provider()
    monkeypatch.setattr(provider_health, "gemini_circuit_open", lambda: True)

    provider_health.record_platform_production(True)
    health = await _get_health()

    assert health.status == "ok"
    assert (True, health.providers[0].last_checked_at) == provider_health.get_provider_health()
    send.assert_not_called()


@pytest.mark.parametrize("mode", ["auto", "platform"])
@pytest.mark.parametrize("production_healthy", [False, True])
@pytest.mark.parametrize("production_first", [False, True])
async def test_recent_platform_production_precedes_scheduled_probe_for_ten_minutes(
    monkeypatch: pytest.MonkeyPatch,
    probes: tuple[Mock, Mock],
    mode: str,
    production_healthy: bool,
    production_first: bool,
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    monkeypatch.delenv("GEMINI_API_KEY")
    now = 100.0
    monkeypatch.setattr(provider_health, "monotonic", lambda: now)
    _, send = probes
    send.return_value = httpx.Response(503 if production_healthy else 200)
    produced_at = now if production_first else now + 20
    if production_first:
        provider_health.record_platform_production(production_healthy)
        now += 20
    await provider_health.probe_provider()
    if not production_first:
        now = produced_at
        provider_health.record_platform_production(production_healthy)

    observed = (await _get_health()).providers[0]
    assert observed.healthy is production_healthy
    now = produced_at + 599
    assert (await _get_health()).providers[0] == observed
    now += 1
    scheduled = (await _get_health()).providers[0]
    assert scheduled.healthy is not production_healthy
    assert provider_health._platform_result == (scheduled.healthy, scheduled.last_checked_at)
    send.assert_called_once()


async def test_unclassified_platform_failure_restores_the_scheduled_result(
    monkeypatch: pytest.MonkeyPatch, probes: tuple[Mock, Mock]
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "platform")
    _, send = probes
    send.return_value = httpx.Response(503)
    await provider_health.probe_provider()
    provider_health.record_platform_production(True)
    assert (await _get_health()).status == "ok"
    provider_health.record_platform_production(None)
    assert (await _get_health()).status == "degraded"


@pytest.mark.parametrize("platform_configured", [False, True])
async def test_successful_gemini_probe_closes_circuit_but_real_failure_has_priority(
    monkeypatch: pytest.MonkeyPatch, probes: tuple[Mock, Mock], platform_configured: bool
) -> None:
    if not platform_configured:
        monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    now = 100.0
    monkeypatch.setattr(partner_provider, "monotonic", lambda: now)
    monkeypatch.setattr(provider_health, "monotonic", lambda: now)
    gemini, send = probes
    gemini.return_value = True
    send.return_value = httpx.Response(200)
    failure = httpx.HTTPStatusError(
        "unavailable",
        request=httpx.Request("POST", "https://test.invalid"),
        response=httpx.Response(402),
    )
    with partner_provider.partner_route() as route:
        assert route.can_switch_after_failure(failure) is platform_configured
    assert partner_provider.gemini_circuit_open()
    if platform_configured:
        provider_health.record_platform_production(True)
    assert (await _get_health()).providers[0].healthy is platform_configured
    failed = partner_provider.gemini_health_observation()
    assert failed is not None and not failed[0]

    now += 599
    await provider_health.probe_provider()
    assert not partner_provider.gemini_circuit_open()
    active = (await _get_health()).providers[0]
    assert (active.healthy, active.last_checked_at) == failed
    now += 1
    assert (await _get_health()).status == "ok"
    gemini.assert_called_once()


@pytest.mark.parametrize("configured", [False, True])
async def test_gemini_boot_health_matches_key_presence(
    monkeypatch: pytest.MonkeyPatch, probes: tuple[Mock, Mock], configured: bool
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "gemini")
    if not configured:
        monkeypatch.delenv("GEMINI_API_KEY")
    health = await _get_health()
    assert health.providers[0].healthy is configured
    assert health.status == ("ok" if configured else "degraded")


@pytest.mark.parametrize("probe_finishes_first", [False, True])
@pytest.mark.parametrize("probe_starts_first", [False, True])
async def test_overlapping_probe_preserves_real_quota_failure(
    monkeypatch: pytest.MonkeyPatch,
    probes: tuple[Mock, Mock],
    probe_starts_first: bool,
    probe_finishes_first: bool,
) -> None:
    now = 0.0
    monkeypatch.setattr(partner_provider, "monotonic", lambda: now)
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    rejected = httpx.HTTPStatusError(
        "quota", request=httpx.Request("POST", "https://test.invalid"), response=httpx.Response(429)
    )
    with partner_provider.partner_route() as route:
        assert not route.can_switch_after_failure(rejected)
    now = 600.0
    probe_started, finish_probe = asyncio.Event(), asyncio.Event()
    request_started, finish_request = asyncio.Event(), asyncio.Event()

    async def probe(*args: object) -> bool:
        probe_started.set()
        await finish_probe.wait()
        return True

    async def generate(**kwargs: object) -> None:
        request_started.set()
        await finish_request.wait()
        raise RateLimitError() from rejected

    monkeypatch.setattr(provider_health, "_probe", probe)
    client = Mock()
    client._generate_structured = AsyncMock(side_effect=generate)
    monkeypatch.setattr(partner_analyze, "GeminiProvider", Mock(return_value=client))

    async def request() -> None:
        with pytest.raises(PartnerApiError) as caught:
            await partner_analyze.run_use_case(use_case="free-analyze", user_prompt="test")
        assert (caught.value.status_code, caught.value.code) == (429, "rate_limit")

    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        if probe_starts_first:
            scheduled = tasks.create_task(provider_health.probe_provider())
            await probe_started.wait()
            now += 1
        production = tasks.create_task(request())
        await request_started.wait()
        if not probe_starts_first:
            scheduled = tasks.create_task(provider_health.probe_provider())
            await probe_started.wait()
        if probe_finishes_first:
            finish_probe.set()
            await scheduled
            assert not partner_provider.gemini_circuit_open()
        finish_request.set()
        await production
        finish_probe.set()

    health = await _get_health()
    assert health.status == "degraded"
    assert not health.providers[0].healthy
    assert partner_provider.gemini_circuit_open()
    real, scheduled_result = partner_provider.gemini_health_records()
    assert real == (False, health.providers[0].last_checked_at)
    assert scheduled_result is not None and scheduled_result[0]
    now += 600
    assert (await _get_health()).status == "ok"
