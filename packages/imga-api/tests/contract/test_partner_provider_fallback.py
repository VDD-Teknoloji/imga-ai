from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from fakeredis.aioredis import FakeRedis
from fastapi import FastAPI
from imga_core.llm import gemini
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import ApiRequestLog, Tenant
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

# isort: split
from imga_api.auth_deps import get_settings
from imga_api.db_deps import get_app_session
from imga_api.services import partner_analyze, partner_provider, provider_health
from imga_api.settings import Settings
from imga_api.v1 import analyze, health, idempotency, ratelimit, stream
from imga_api.v1.auth import ApiPrincipal, require_tenant
from imga_api.v1.envelope import compute_cost_try
from imga_api.v1.errors import PartnerApiError, partner_api_exception_handler
from imga_api.v1.stream import sse_stream

_ANSWER = {"answer_markdown": "Rapor hazır.", "follow_up_prompts": []}
_ANSWER_JSON = json.dumps(_ANSWER)
_UPSTREAM_DETAIL = "internal upstream detail"


class SdkError(Exception):
    def __init__(self, code: int) -> None:
        self.code = code
        self.status = {429: "RESOURCE_EXHAUSTED"}.get(code, "ERROR")
        super().__init__(_UPSTREAM_DETAIL)


@dataclass
class Upstreams:
    generate: AsyncMock
    stream: AsyncMock
    requests: list[httpx.Request]
    platform_status: int | None = 200
    platform_error: int | None = None
    platform_content: str = _ANSWER_JSON
    usage: dict[str, int] | None = field(
        default_factory=lambda: {"prompt_tokens": 21, "completion_tokens": 8, "total_tokens": 29}
    )

    async def platform_response(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        self.requests.append(request)
        if self.platform_status is None:
            raise httpx.ReadTimeout("timed out", request=request)
        if self.platform_status != 200:
            return httpx.Response(self.platform_status, text=_UPSTREAM_DETAIL)
        if self.platform_error is not None:
            return httpx.Response(200, json={"error": {"code": self.platform_error}})
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "stop", "message": {"content": self.platform_content}}
                ],
                **({"usage": self.usage} if self.usage is not None else {}),
            },
        )


@pytest.fixture
def upstreams(monkeypatch: pytest.MonkeyPatch) -> Upstreams:
    monkeypatch.setenv("GEMINI_API_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "private-platform-model")
    monkeypatch.delenv("IMGA_PARTNER_LLM_PROVIDER", raising=False)
    monkeypatch.delenv("IMGA_PARTNER_LLM_MODEL", raising=False)
    monkeypatch.delenv("IMGA_PARTNER_LLM_REASONING", raising=False)
    monkeypatch.setattr(partner_provider, "_circuit", partner_provider._GeminiCircuit())
    monkeypatch.setattr(provider_health, "_platform_result", None)
    monkeypatch.setattr(provider_health, "_platform_production", None)
    monkeypatch.setattr(provider_health, "_next_platform_probe", 0.0)
    monkeypatch.setattr(gemini, "_TRANSIENT_RETRY_BASE_SECONDS", 0)
    sdk = MagicMock()
    models = sdk.Client.return_value.aio.models
    models.generate_content = AsyncMock(
        return_value=SimpleNamespace(
            text=json.dumps(_ANSWER),
            usage_metadata=SimpleNamespace(prompt_token_count=10, candidates_token_count=4),
        )
    )
    models.generate_content_stream = AsyncMock()
    monkeypatch.setattr(gemini, "_genai_module", sdk)
    monkeypatch.setattr(
        gemini,
        "_genai_types",
        SimpleNamespace(GenerateContentConfig=SimpleNamespace, HttpOptions=SimpleNamespace),
    )
    monkeypatch.setattr(gemini, "_genai_errors", SimpleNamespace(APIError=SdkError))
    upstream = Upstreams(models.generate_content, models.generate_content_stream, [])
    transport = httpx.MockTransport(upstream.platform_response)
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        MagicMock(side_effect=AssertionError("unexpected sync HTTP")),
    )
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        lambda self, req: transport.handle_async_request(req),
    )
    return upstream


@dataclass
class Endpoint:
    app: FastAPI
    client: httpx.AsyncClient
    tenant_id: UUID
    session: MagicMock
    redis: FakeRedis

    async def post(
        self, request_id: UUID | None = None, *, use_case: str = "free-analyze"
    ) -> httpx.Response:
        return await self.client.post(
            f"/v1/analyze/{use_case}",
            json={
                "tenant_id": str(self.tenant_id),
                "use_case": use_case,
                "period": "custom",
                "period_start": "2026-01-01",
                "period_end": "2026-01-02",
                "context": {},
                "user_prompt": "Özetle.",
                "client_request_id": str(request_id or uuid4()),
            },
        )

    async def health_status(self) -> str:
        response = await self.client.get("/v1/health")
        assert response.status_code == 200
        return health.HealthResponse.model_validate(response.json()).status


@pytest.fixture
async def endpoint(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> AsyncIterator[Endpoint]:
    redis = FakeRedis(decode_responses=True)
    for module in (idempotency, ratelimit, stream):
        monkeypatch.setattr(module, "get_redis_client", lambda: redis)
    tenant_id = uuid4()
    principal = ApiPrincipal(kind="tenant", token_id=uuid4(), tenant_id=tenant_id)
    session = MagicMock(spec=AsyncSession)
    session.execute.return_value = MagicMock()
    session.execute.return_value.scalar_one_or_none.return_value = None
    app = FastAPI()
    app.include_router(analyze.router)
    app.include_router(health.router)
    app.include_router(stream.router)
    app.exception_handler(PartnerApiError)(partner_api_exception_handler)
    app.dependency_overrides[require_tenant] = lambda: principal
    app.dependency_overrides[get_app_session] = lambda: session
    settings = Settings(environment=getattr(request, "param", "production"))
    app.dependency_overrides[get_settings] = lambda: settings
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        yield Endpoint(app, client, tenant_id, session, redis)
    await redis.aclose()


@pytest.mark.parametrize("status", [None, 401, 402, 403, 429])
async def test_analyze_response_and_charge(
    endpoint: Endpoint, upstreams: Upstreams, status: int | None
) -> None:
    if status:
        upstreams.generate.side_effect = SdkError(status)
    request_id = uuid4()
    response = await endpoint.post(request_id)
    assert response.status_code == 200
    payload = response.json()
    incoming, outgoing, price = (21, 8, Decimal("0.0145")) if status else (10, 4, Decimal("0.0070"))
    assert payload["response"] == _ANSWER
    if status is None:
        assert payload["meta"]["model"] == "prov_a"
    assert payload["meta"]["processed_in"] == "outbound"
    assert payload["meta"]["cached"] is False
    assert payload["meta"]["tokens"] == {
        "prompt": incoming,
        "completion": outgoing,
        "total": incoming + outgoing,
    }
    assert payload["meta"]["cost_try"] == float(price)
    assert (await endpoint.post(request_id)).headers["Idempotency-Replayed"] == "true"
    upstreams.generate.assert_awaited_once()
    assert len(upstreams.requests) == int(status is not None)
    endpoint.session.add.assert_called_once()
    row = endpoint.session.add.call_args.args[0]
    assert (row.tenant_id, row.client_request_id, row.status) == (
        endpoint.tenant_id,
        request_id,
        "ok",
    )
    assert (row.tokens_prompt, row.tokens_completion, row.tokens_total, row.cost_try) == (
        incoming,
        outgoing,
        incoming + outgoing,
        price,
    )
    (quota_key,) = await endpoint.redis.keys(f"imgav1:q:{endpoint.tenant_id}:*")
    assert await endpoint.redis.get(quota_key) == str(incoming + outgoing)


@pytest.mark.usefixtures("_e2e_env")
async def test_fallback_billing_row_is_tenant_scoped(
    endpoint: Endpoint, upstreams: Upstreams, admin_session: AsyncSession
) -> None:
    tenant_ids = (endpoint.tenant_id, uuid4())
    async with admin_session.begin():
        admin_session.add_all(
            [Tenant(id=tid, slug=f"fallback-{tid.hex}", name="Fallback test") for tid in tenant_ids]
        )
    try:
        del endpoint.app.dependency_overrides[get_app_session]
        upstreams.generate.side_effect = SdkError(402)
        request_id = uuid4()
        response = await endpoint.post(request_id)
        assert response.status_code == 200
        assert response.json()["response"] == _ANSWER
        assert (await endpoint.post(request_id)).headers["Idempotency-Replayed"] == "true"
        factory = create_session_factory(endpoint.app.state.app_db_engine)
        query = select(ApiRequestLog).where(ApiRequestLog.client_request_id == request_id)
        async with factory.begin() as reader:
            await set_current_tenant(reader, tenant_ids[0])
            row = (await reader.scalars(query)).one()
            assert (row.tenant_id, row.use_case, row.status) == (
                tenant_ids[0],
                "free-analyze",
                "ok",
            )
            assert (row.tokens_prompt, row.tokens_completion, row.tokens_total, row.cost_try) == (
                21,
                8,
                29,
                Decimal("0.0145"),
            )
        async with factory.begin() as other_reader:
            await set_current_tenant(other_reader, tenant_ids[1])
            assert (await other_reader.scalars(query)).one_or_none() is None
    finally:
        async with admin_session.begin():
            await admin_session.execute(delete(Tenant).where(Tenant.id.in_(tenant_ids)))
        if hasattr(endpoint.app.state, "app_db_engine"):
            await endpoint.app.state.app_db_engine.dispose()


@pytest.mark.parametrize(
    ("endpoint", "primary_label", "platform_label"),
    [("production", "prov_a", "prov_a"), ("staging", "fixture-primary", "prov_b")],
    indirect=["endpoint"],
)
async def test_platform_model_stays_opaque(
    endpoint: Endpoint,
    upstreams: Upstreams,
    primary_label: str,
    platform_label: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IMGA_GEMINI_MODEL", "fixture-primary")
    assert (await endpoint.post()).json()["meta"]["model"] == primary_label
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "platform")
    response = await endpoint.post()
    assert response.status_code == 200
    assert response.json()["meta"]["model"] == platform_label
    assert "private-platform-model" not in response.text


@pytest.mark.parametrize("mode", ["platform", "auto"])
async def test_partner_model_and_reasoning_settings_reach_the_platform(
    endpoint: Endpoint, upstreams: Upstreams, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    upstreams.generate.side_effect = SdkError(402)
    assert (await endpoint.post()).status_code == 200
    sent = json.loads(upstreams.requests[-1].content)
    assert sent["model"] == "private-platform-model"
    assert "reasoning" not in sent
    monkeypatch.setenv("IMGA_PARTNER_LLM_MODEL", "partner-only-model")
    monkeypatch.setenv("IMGA_PARTNER_LLM_REASONING", "off")
    response = await endpoint.post()
    assert response.status_code == 200
    sent = json.loads(upstreams.requests[-1].content)
    assert sent["model"] == "partner-only-model"
    assert sent["reasoning"] == {"enabled": False}
    assert "partner-only-model" not in response.text
    monkeypatch.setenv("IMGA_PARTNER_LLM_REASONING", "on")
    assert (await endpoint.post()).status_code == 200
    assert json.loads(upstreams.requests[-1].content)["reasoning"] == {"enabled": True}
    assert len(upstreams.requests) == 3


async def test_partner_settings_apply_when_gemini_fails_in_the_same_request(
    endpoint: Endpoint, upstreams: Upstreams, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_MODEL", "partner-only-model")
    monkeypatch.setenv("IMGA_PARTNER_LLM_REASONING", "off")
    upstreams.generate.side_effect = SdkError(402)
    assert (await endpoint.post()).status_code == 200
    upstreams.generate.assert_awaited_once()
    sent = json.loads(upstreams.requests[0].content)
    assert (sent["model"], sent["reasoning"]) == ("partner-only-model", {"enabled": False})


@pytest.mark.parametrize("mode", ["platform", "auto", "gemini"])
async def test_unknown_reasoning_setting_fails_before_any_provider_call(
    endpoint: Endpoint, upstreams: Upstreams, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    monkeypatch.setenv("IMGA_PARTNER_LLM_REASONING", "sometimes")
    response = await endpoint.post()
    assert (response.status_code, response.json()["error"]["code"]) == (502, "provider_error")
    upstreams.generate.assert_not_awaited()
    assert not upstreams.requests


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_tokens": 13, "completion_tokens": 5, "total_tokens": 41}, (13, 5)),
        ({"prompt_tokens": 13, "total_tokens": 41}, (13, 28)),
        ({"completion_tokens": 5, "total_tokens": 41}, (36, 5)),
        ({"total_tokens": 41}, (41, 0)),
        ({"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}, None),
        (None, None),
    ],
    ids=["both", "prompt-and-total", "completion-and-total", "total-only", "all-zero", "omitted"],
)
async def test_forced_platform_maps_usage(
    endpoint: Endpoint,
    upstreams: Upstreams,
    usage: dict[str, int] | None,
    expected: tuple[int, int] | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "platform")
    upstreams.usage = usage
    if expected is None:
        upstreams.platform_content = json.dumps(
            {**_ANSWER, "extra_field": "x" * 80}, ensure_ascii=False, separators=(",", ":")
        )
    response = await endpoint.post()
    assert response.status_code == 200
    meta = response.json()["meta"]
    assert len(upstreams.requests) == 1
    upstreams.generate.assert_not_awaited()
    if expected is None:
        messages = json.loads(upstreams.requests[0].content)["messages"]
        prompt_length = sum(len(message["content"]) for message in messages)
        incoming = max(1, (prompt_length + 3) // 4)
        outgoing = max(1, (len(upstreams.platform_content) + 3) // 4)
    else:
        incoming, outgoing = expected
    assert meta["tokens"] == {
        "prompt": incoming,
        "completion": outgoing,
        "total": incoming + outgoing,
    }
    row = endpoint.session.add.call_args.args[0]
    assert (row.tokens_prompt, row.tokens_completion, row.tokens_total) == (
        incoming,
        outgoing,
        incoming + outgoing,
    )
    cost = compute_cost_try(incoming + outgoing)
    assert (row.cost_try, meta["cost_try"]) == (cost, float(cost))


@pytest.mark.parametrize(
    ("use_case", "allowed", "extra_field"),
    [
        (
            "free-analyze",
            {**_ANSWER, "charts_suggested": [{"kind": "bar", "series": ["A"]}]},
            "analysis",
        ),
        (
            "anomaly-explain",
            {"analysis": "Özet", "root_causes": [], "actions": []},
            "answer_markdown",
        ),
    ],
)
async def test_only_platform_filters_fields_for_the_requested_use_case(
    endpoint: Endpoint,
    upstreams: Upstreams,
    monkeypatch: pytest.MonkeyPatch,
    use_case: str,
    allowed: dict[str, object],
    extra_field: str,
) -> None:
    supplied = {**allowed, extra_field: "other use case"}
    upstreams.generate.return_value.text = upstreams.platform_content = json.dumps(supplied)
    primary = await endpoint.post(use_case=use_case)
    assert primary.status_code == 200
    assert primary.json()["response"] == supplied
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "platform")
    backup = await endpoint.post(use_case=use_case)
    assert backup.status_code == 200
    assert backup.json()["response"] == allowed
    upstreams.generate.assert_awaited_once()
    assert len(upstreams.requests) == 1


@pytest.mark.parametrize(
    ("status", "expected", "code"), [(401, 502, "provider_error"), (429, 429, "rate_limit")]
)
async def test_gemini_error_without_platform_stays_consistent(
    endpoint: Endpoint,
    upstreams: Upstreams,
    status: int,
    expected: int,
    code: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    upstreams.generate.side_effect = SdkError(status)
    for _ in range(2):
        response = await endpoint.post()
        assert response.status_code == expected
        assert response.json()["error"]["code"] == code
        if status == 429:
            assert response.headers["Retry-After"] == "30"
    assert not upstreams.requests


async def test_auto_without_gemini_key_and_forced_gemini(
    endpoint: Endpoint, upstreams: Upstreams, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY")
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 29
    upstreams.generate.assert_not_awaited()
    monkeypatch.setenv("GEMINI_API_KEY", uuid4().hex)
    upstreams.generate.side_effect = SdkError(429)
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 29
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "gemini")
    response = await endpoint.post()
    assert (response.status_code, response.json()["error"]["code"]) == (429, "rate_limit")
    assert upstreams.generate.await_count == 2
    assert len(upstreams.requests) == 2


@pytest.mark.parametrize(
    "platform_status,expected,code",
    [
        (401, 502, "provider_error"),
        (429, 429, "rate_limit"),
        (503, 502, "provider_error"),
        (None, 504, "timeout"),
    ],
)
async def test_failed_backup_uses_existing_taxonomy(
    endpoint: Endpoint, upstreams: Upstreams, platform_status: int | None, expected: int, code: str
) -> None:
    upstreams.generate.side_effect = SdkError(402)
    upstreams.platform_status = platform_status
    response = await endpoint.post()
    assert (response.status_code, response.json()["error"]["code"]) == (expected, code)
    assert _UPSTREAM_DETAIL not in response.text
    assert len(upstreams.requests) == 1


@pytest.mark.parametrize("failure", ["500", "transport", "timeout"])
async def test_other_gemini_errors_do_not_switch_or_open_the_circuit(
    endpoint: Endpoint, upstreams: Upstreams, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stalled(**_: object) -> None:
        await asyncio.Event().wait()

    if failure == "timeout":
        upstreams.generate.side_effect = stalled
        monkeypatch.setattr(partner_analyze, "_DEADLINE_SECONDS", 0.2)
    elif failure == "transport":
        upstreams.generate.side_effect = httpx.ConnectError("socket 429 disconnected")
    else:
        upstreams.generate.side_effect = SdkError(500)
    response = await endpoint.post()
    expected = (504, "timeout") if failure == "timeout" else (502, "provider_error")
    assert (response.status_code, response.json()["error"]["code"]) == expected
    upstreams.generate.side_effect = None
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 14
    assert not upstreams.requests


@pytest.mark.parametrize(
    ("fallback_finishes_at", "expected_status"),
    [(None, 200), (28.20, 200), (28.40, 504)],
    ids=["gemini-at-28.12", "fallback-within-budget", "fallback-after-budget"],
)
async def test_gemini_budget_starts_after_setup_and_is_shared_with_fallback(
    endpoint: Endpoint,
    upstreams: Upstreams,
    monkeypatch: pytest.MonkeyPatch,
    fallback_finishes_at: float | None,
    expected_status: int,
) -> None:
    loop = asyncio.get_running_loop()
    started = now = loop.time()
    monkeypatch.setattr(loop, "time", lambda: now)
    build_client = gemini._build_client

    def timed_setup(api_key: str, timeout_seconds: float) -> object:
        nonlocal now
        if now == started:
            now += 0.303
        return build_client(api_key, timeout_seconds)

    async def advance_to(elapsed: float) -> None:
        nonlocal now
        now = started + elapsed
        ready = asyncio.Event()
        loop.call_soon(ready.set)
        await ready.wait()

    async def gemini_reply(**_: object) -> object:
        for elapsed in (6.0, 12.0, 18.0, 24.0, 28.12):
            await advance_to(elapsed)
        if fallback_finishes_at is not None:
            raise SdkError(402)
        return upstreams.generate.return_value

    async def platform_reply(_: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        assert fallback_finishes_at is not None
        response = await upstreams.platform_response(request)
        await advance_to(fallback_finishes_at)
        return response

    monkeypatch.setattr(gemini, "_build_client", timed_setup)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", platform_reply)
    upstreams.generate.side_effect = gemini_reply
    upstreams.generate.return_value.usage_metadata = SimpleNamespace(
        prompt_token_count=21, candidates_token_count=8
    )
    response = await endpoint.post()
    assert response.status_code == expected_status
    assert len(upstreams.requests) == int(fallback_finishes_at is not None)
    if expected_status == 200:
        assert response.json()["meta"]["tokens"]["total"] == 29
        assert response.json()["meta"]["cost_try"] == 0.0145
    else:
        assert response.json()["error"]["code"] == "timeout"


@pytest.mark.parametrize("outcome", ["success", "cancelled", "timeout"])
async def test_only_one_half_open_request_and_recovery(
    endpoint: Endpoint, upstreams: Upstreams, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(partner_provider, "monotonic", lambda: now)
    upstreams.generate.side_effect = SdkError(402)
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 29
    now += 599.99
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 29
    upstreams.generate.assert_awaited_once()

    entered, release = asyncio.Event(), asyncio.Event()

    async def hold_probe(**_: object) -> object:
        entered.set()
        await release.wait()
        return upstreams.generate.return_value

    upstreams.generate.side_effect = hold_probe
    now = 700.0
    if outcome == "timeout":
        monkeypatch.setattr(partner_analyze, "_DEADLINE_SECONDS", 0.2)
    probe = asyncio.create_task(endpoint.post())
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        if outcome == "success":
            competitor = await asyncio.wait_for(endpoint.post(), timeout=3)
            assert competitor.json()["meta"]["tokens"]["total"] == 29
            release.set()
            assert (await probe).json()["meta"]["tokens"]["total"] == 14
            assert not partner_provider.gemini_circuit_open()
        elif outcome == "cancelled":
            probe.cancel()
            with pytest.raises(asyncio.CancelledError):
                await probe
        else:
            assert (await probe).status_code == 504
    finally:
        release.set()
        await asyncio.gather(probe, return_exceptions=True)
    assert upstreams.generate.await_count == 2
    upstreams.generate.side_effect = None
    assert (await endpoint.post()).json()["meta"]["tokens"]["total"] == 14


@pytest.mark.parametrize(
    ("usage", "expected"),
    [
        ({"prompt_tokens": 21, "completion_tokens": 8}, (21, 8)),
        ({"prompt_tokens": 21, "total_tokens": 32}, (21, 11)),
        ({"completion_tokens": 8, "total_tokens": 32}, (24, 8)),
        ({"total_tokens": 32}, (32, 0)),
    ],
)
async def test_sse_platform_emits_one_delta(
    upstreams: Upstreams, usage: dict[str, int], expected: tuple[int, int]
) -> None:
    upstreams.stream.side_effect = SdkError(402)
    upstreams.usage = usage
    frames = [
        frame.splitlines()
        async for frame in sse_stream(
            partner_analyze.stream_free_analyze("Özetle."),
            is_disconnected=AsyncMock(return_value=False),
        )
    ]
    assert [frame[0] for frame in frames] == [
        ": ping",
        "event: partial",
        "event: meta",
        "event: done",
    ]
    assert json.loads(frames[1][1].removeprefix("data: ")) == {"delta": _ANSWER["answer_markdown"]}
    assert json.loads(frames[2][1].removeprefix("data: "))["tokens"] == {
        "prompt": expected[0],
        "completion": expected[1],
    }


@pytest.mark.parametrize(
    ("mode", "embedded_code", "error_status"), [("auto", 429, 429), ("platform", 402, 502)]
)
async def test_health_tracks_platform_completions(
    endpoint: Endpoint,
    upstreams: Upstreams,
    mode: str,
    embedded_code: int,
    error_status: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    upstreams.generate.side_effect = SdkError(401)
    for status, embedded, expected, health_status in (
        (200, None, 200, "ok"),
        (402, None, 502, "degraded"),
        (200, None, 200, "ok"),
        (200, embedded_code, error_status, "degraded"),
    ):
        upstreams.platform_status = status
        upstreams.platform_error = embedded
        assert (await endpoint.post()).status_code == expected
        assert await endpoint.health_status() == health_status
    assert len(upstreams.requests) == 4
    assert upstreams.generate.await_count == (1 if mode == "auto" else 0)


@pytest.mark.parametrize("mode", ["gemini", "auto"])
async def test_first_gemini_stream_chunk_restores_health_before_close(
    endpoint: Endpoint, upstreams: Upstreams, mode: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 100.0
    monkeypatch.setattr(partner_provider, "monotonic", lambda: now)
    monkeypatch.setattr(provider_health, "monotonic", lambda: now)
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", mode)
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    monkeypatch.setattr(gemini.GeminiProvider, "health_check", lambda self: False)
    await provider_health.probe_provider()
    upstreams.generate.side_effect = SdkError(429)
    assert (await endpoint.post()).status_code == 429
    assert await endpoint.health_status() == "degraded"
    now += 600 if mode == "auto" else 1
    first_sent, finish = asyncio.Event(), asyncio.Event()

    async def chunks() -> AsyncIterator[SimpleNamespace]:
        yield SimpleNamespace(text="İlk parça.")
        first_sent.set()
        await finish.wait()
        yield SimpleNamespace(text=" Son parça.")

    upstreams.stream.return_value = chunks()
    ticket = await endpoint.client.post(
        "/v1/analyze/free-analyze/stream-token",
        json={
            "tenant_id": str(endpoint.tenant_id),
            "use_case": "free-analyze",
            "user_prompt": "Özetle.",
            "client_request_id": str(uuid4()),
        },
    )
    assert ticket.status_code == 200
    pending = asyncio.create_task(
        endpoint.client.get("/v1/analyze/stream", params={"token": ticket.json()["stream_token"]})
    )
    try:
        await asyncio.wait_for(first_sent.wait(), timeout=3)
        assert not pending.done()
        assert await endpoint.health_status() == "ok"
    finally:
        finish.set()
        response = await asyncio.wait_for(pending, timeout=3)
    assert response.status_code == 200
    assert response.text.count("event: partial") == 2
    assert "event: done" in response.text
    assert not upstreams.requests


@pytest.mark.parametrize("probe_finishes_first", [True, False])
async def test_health_after_both_providers_reject_a_half_open_request(
    endpoint: Endpoint,
    upstreams: Upstreams,
    monkeypatch: pytest.MonkeyPatch,
    probe_finishes_first: bool,
) -> None:
    now = 100.0
    monkeypatch.setattr(partner_provider, "monotonic", lambda: now)
    monkeypatch.setattr(provider_health, "monotonic", lambda: now)
    upstreams.generate.side_effect = SdkError(402)
    assert (await endpoint.post()).status_code == 200
    assert await endpoint.health_status() == "ok"

    generating, probed = asyncio.Event(), asyncio.Event()
    finish_production, finish_probe = asyncio.Event(), asyncio.Event()

    async def reject(**_: object) -> None:
        generating.set()
        await finish_production.wait()
        raise SdkError(402)

    async def healthy_probe(*_: object) -> bool:
        probed.set()
        await finish_probe.wait()
        return True

    now += 600
    upstreams.generate.side_effect = reject
    upstreams.platform_status = 402
    monkeypatch.setattr(provider_health, "_probe", healthy_probe)
    production = asyncio.create_task(endpoint.post())
    probe = asyncio.create_task(provider_health.probe_provider())
    try:
        await asyncio.wait_for(asyncio.gather(generating.wait(), probed.wait()), timeout=3)
        now += 1
        if probe_finishes_first:
            finish_probe.set()
            await asyncio.wait_for(probe, timeout=3)
            assert not partner_provider.gemini_circuit_open()
            now += 1
        finish_production.set()
        response = await asyncio.wait_for(production, timeout=3)
        assert (response.status_code, response.json()["error"]["code"]) == (502, "provider_error")
        now += 1
        finish_probe.set()
        await asyncio.wait_for(probe, timeout=3)
        assert len(upstreams.requests) == 2
        assert partner_provider.gemini_circuit_open()
        assert await endpoint.health_status() == "degraded"
    finally:
        finish_production.set()
        finish_probe.set()
        await asyncio.gather(production, probe, return_exceptions=True)
