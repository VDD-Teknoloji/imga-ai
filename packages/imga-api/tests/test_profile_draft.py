"""Drafting uses one platform web search and persists only audit metadata."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_db.models import AuditLog, LlmCallAudit, Tenant, User
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.routes.profile_draft import DRAFTS_PER_WINDOW
from imga_api.services import AuditService, UserService
from tests.conftest import E2ESeed, SeededUser
from tests.e2e_helpers import auth_header, login

_ADMIN = "/admin/tenants/profile-draft"
_PROFILE = "/tenants/me/profile"
_DRAFT = f"{_PROFILE}/draft"
_DESCRIPTION = "Kurum, mağazalarında tüketicilere ev tekstili ürünleri satar."


def _completion(content: str, **fields: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content, **fields}}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 16},
        },
    )


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", "test-platform-key")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "test/platform-model")
    handler = Mock(return_value=_completion(f"BULUNDU\n\n{_DESCRIPTION}"))
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        httpx.AsyncHTTPTransport,
        "handle_async_request",
        lambda self, request: transport.handle_async_request(request),
    )
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        Mock(side_effect=AssertionError("unexpected sync HTTP")),
    )
    return handler


@pytest.fixture
def tenant_headers(e2e_client: TestClient, e2e_seed: E2ESeed) -> dict[str, str]:
    alice = e2e_seed.alice
    return auth_header(
        login(e2e_client, alice.email, alice.password, active_tenant_id=e2e_seed.acme_tenant_id)
    )


@pytest_asyncio.fixture
async def super_admin(admin_session: AsyncSession) -> AsyncIterator[SeededUser]:
    # No memberships: /auth/login cannot auto-select an existing Kurum for the wizard.
    password = "Root-Password-123!"
    async with admin_session.begin():
        user = await UserService(admin_session, AuditService(admin_session)).create(
            email=f"draft-{uuid4().hex}@example.com",
            password=password,
            full_name="Draft Admin",
            is_super_admin=True,
        )
    yield SeededUser(user.id, user.email, password)
    async with admin_session.begin():
        await admin_session.execute(
            delete(AuditLog).where(
                AuditLog.actor_user_id == user.id, AuditLog.action == "llm.profile_draft"
            )
        )
        await admin_session.execute(delete(User).where(User.id == user.id))


async def test_wizard_search_and_sources_without_creating_tenant(
    e2e_client: TestClient, super_admin: SeededUser, upstream: Mock, admin_session: AsyncSession
) -> None:
    headers = auth_header(login(e2e_client, super_admin.email, super_admin.password))
    body = {"name": f"Kumaş {uuid4().hex}", "industry": "Tekstil", "website": "https://shop.test"}
    sources = [{"title": f"Kaynak {n}", "url": f"https://shop.test/{n}"} for n in range(6)]
    citations = [
        {"type": "url_citation", "url_citation": {**source, "content": "excerpt"}}
        for source in [sources[0], *sources]
    ]
    annotations = [
        {"type": "text"},
        {"type": "url_citation", "url_citation": {"url": "data:text/plain,unsafe"}},
        *citations,
    ]
    upstream.return_value = _completion(f"BULUNDU\n\n{_DESCRIPTION}", annotations=annotations)

    response = e2e_client.post(_ADMIN, headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert response.json() == {"found": True, "draft": _DESCRIPTION, "sources": sources[:5]}
    upstream.assert_called_once()
    request = upstream.call_args.args[0]
    assert request.method == "POST"
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer test-platform-key"
    assert request.headers["HTTP-Referer"] == "https://app.imga.ai"
    assert request.headers["X-Title"] == "imga.ai"
    assert request.extensions["timeout"]["read"] == 60
    payload = json.loads(request.content)
    assert payload["model"] == "test/platform-model"
    assert payload["plugins"] == [{"id": "web", "engine": "exa", "max_results": 5}]
    assert "response_format" not in payload
    system, prompt = payload["messages"]
    assert system["role"] == "system" and "BULUNAMADI" in system["content"]
    assert prompt["role"] == "user" and all(value in prompt["content"] for value in body.values())

    async with admin_session.begin():
        assert (
            await admin_session.scalar(select(Tenant.id).where(Tenant.name == body["name"])) is None
        )
        audit = (
            await admin_session.scalars(
                select(AuditLog).where(
                    AuditLog.actor_user_id == super_admin.user_id,
                    AuditLog.action == "llm.profile_draft",
                )
            )
        ).one()
        assert audit.tenant_id is None
        assert audit.details["success"] and audit.details["call_type"] == "onboarding_suggest"
        assert body["website"] not in str(audit.details)
        assert _DESCRIPTION not in str(audit.details)


async def test_current_tenant_uses_saved_context_and_platform_key_without_saving(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    tenant_headers: dict[str, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Callable[[UUID, str], Awaitable[UUID]],
    upstream: Mock,
) -> None:
    await mock_gemini_credential(e2e_seed.acme_tenant_id, "tenant-key")
    before = e2e_client.patch(
        _PROFILE,
        headers=tenant_headers,
        json={
            "industry": "other",
            "industry_other_text": "Ev tekstili",
            "business_description": "Elle yazılmış açıklama.",
        },
    )
    assert before.status_code == 200, before.text
    response = e2e_client.post(_DRAFT, headers=tenant_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"found": True, "draft": _DESCRIPTION, "sources": []}
    assert e2e_client.get(_PROFILE, headers=tenant_headers).json() == before.json()
    upstream.assert_called_once()
    request = upstream.call_args.args[0]
    assert request.headers["Authorization"] == "Bearer test-platform-key"
    payload = json.loads(request.content)
    assert payload["model"] == "test/platform-model"
    prompt = payload["messages"][1]["content"]
    assert "Acme Inc." in prompt and "Ev tekstili" in prompt
    async with admin_session.begin():
        audit = (
            await admin_session.scalars(
                select(LlmCallAudit).where(LlmCallAudit.tenant_id == e2e_seed.acme_tenant_id)
            )
        ).one()
        assert audit.success and audit.call_type == "onboarding_suggest"
        assert audit.prompt_template_key == "profile_draft"
        assert audit.actor_user_id == e2e_seed.alice.user_id
        assert (audit.model_provider, audit.model_name) == ("openrouter", "test/platform-model")
        assert (audit.input_tokens, audit.output_tokens) == (40, 16)


def test_super_admin_can_draft_for_active_tenant_without_membership(
    e2e_client: TestClient, e2e_seed: E2ESeed, super_admin: SeededUser, upstream: Mock
) -> None:
    headers = auth_header(
        login(
            e2e_client,
            super_admin.email,
            super_admin.password,
            active_tenant_id=e2e_seed.beta_tenant_id,
        )
    )
    response = e2e_client.post(_DRAFT, headers=headers, json={"website": "https://beta.test"})
    assert response.status_code == 200, response.text
    upstream.assert_called_once()
    prompt = json.loads(upstream.call_args.args[0].content)["messages"][1]["content"]
    assert "Beta Co." in prompt and "https://beta.test" in prompt


def test_only_authorized_roles_can_search(
    e2e_client: TestClient, e2e_seed: E2ESeed, tenant_headers: dict[str, str], upstream: Mock
) -> None:
    body = {"name": "Acme Inc."}
    assert e2e_client.post(_ADMIN, headers=tenant_headers, json=body).status_code == 403
    # Bob is an analyst in Acme and a viewer in Beta.
    bob = e2e_seed.bob
    for tenant in (e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id):
        headers = auth_header(login(e2e_client, bob.email, bob.password, active_tenant_id=tenant))
        assert e2e_client.post(_ADMIN, headers=headers, json=body).status_code == 403
        assert e2e_client.post(_DRAFT, headers=headers).status_code == 403
    upstream.assert_not_called()


@pytest.mark.parametrize(
    "content",
    [
        "BULUNAMADI",
        "BULUNAMADI\n\nBirden fazla Kurum var.",
        "Sonuç:\nBULUNDU\n\nYanlış.",
        "BULUNDU\nEksik boş satır.",
        "BULUNDU\n\n  ",
    ],
)
def test_negative_or_malformed_reply_is_not_found(
    e2e_client: TestClient, tenant_headers: dict[str, str], upstream: Mock, content: str
) -> None:
    upstream.return_value = _completion(content)
    response = e2e_client.post(_DRAFT, headers=tenant_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"found": False, "draft": "", "sources": []}


def test_overlong_draft_keeps_only_whole_sentences(
    e2e_client: TestClient, tenant_headers: dict[str, str], upstream: Mock
) -> None:
    text = f"{_DESCRIPTION} " + "ürün " * 100 + "satar."
    upstream.return_value = _completion(f"BULUNDU\n\n{text}")
    response = e2e_client.post(_DRAFT, headers=tenant_headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"found": True, "draft": _DESCRIPTION, "sources": []}


@pytest.mark.parametrize(
    ("upstream_status", "status", "code"),
    [
        (402, 402, "credit_exhausted"),
        (200, 402, "credit_exhausted"),
        (429, 429, "rate_limit"),
        (200, 429, "rate_limit"),
        (500, 502, "provider_error"),
        (504, 504, "timeout"),
        (None, 504, "timeout"),
    ],
)
async def test_errors_are_audited_without_retry(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    tenant_headers: dict[str, str],
    upstream: Mock,
    admin_session: AsyncSession,
    upstream_status: int | None,
    status: int,
    code: str,
) -> None:
    if upstream_status is None:
        upstream.side_effect = httpx.ReadTimeout("private provider detail")
    else:
        upstream.return_value = httpx.Response(
            upstream_status, json={"error": {"code": status, "message": "private provider detail"}}
        )
    response = e2e_client.post(_DRAFT, headers=tenant_headers)
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert "private provider detail" not in response.text
    upstream.assert_called_once()
    async with admin_session.begin():
        audit = (
            await admin_session.scalars(
                select(LlmCallAudit).where(LlmCallAudit.tenant_id == e2e_seed.acme_tenant_id)
            )
        ).one()
        assert not audit.success and audit.error_type


def test_repeat_drafts_by_one_user_stop_spending_platform_credit(
    e2e_client: TestClient, tenant_headers: dict[str, str], upstream: Mock
) -> None:
    for _ in range(DRAFTS_PER_WINDOW):
        assert e2e_client.post(_DRAFT, headers=tenant_headers).status_code == 200
    assert e2e_client.post(_DRAFT, headers=tenant_headers).status_code == 429
    assert upstream.call_count == DRAFTS_PER_WINDOW


@pytest.mark.parametrize(("key", "provider"), [("", "openrouter"), ("test-key", "gemini")])
def test_requires_platform_openrouter(
    e2e_client: TestClient,
    tenant_headers: dict[str, str],
    upstream: Mock,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    provider: str,
) -> None:
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", key)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", provider)
    response = e2e_client.post(_DRAFT, headers=tenant_headers)
    assert response.status_code == 412, response.text
    assert response.json()["detail"]["code"] == "no_llm_credentials"
    upstream.assert_not_called()
