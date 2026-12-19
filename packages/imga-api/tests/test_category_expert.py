"""Kurum-scoped category expert through real auth, Postgres and mocked HTTP."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_db.models import Category, LlmCallAudit, Review, ReviewDecision, TenantCategory, User
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api import rate_limit
from imga_api.services import AuditService, UserService
from tests.conftest import E2ESeed
from tests.e2e_helpers import auth_header, login

_TEXT = "Kargom gelmedi. İade talebimi ornek@example.test adresine gönderdim."
_FIT = "Yorumda teslimat gecikmesi anlatılıyor. Bu nedenle kargo kategorisi uygun."
_ANSWER = {
    "verdict": "supported",
    "explanation": _FIT,
    "quotes": ["Kargom gelmedi", "İade talebimi ornek@example.test", "Teslimat yapılmadı"],
    "alternative_code": "iade",
    "alternative_reason": "İade, gecikmenin bir sonucudur.",
    "suggested_category": "",
}
_SENTIMENT = "Son 7 günde kategori bazında olumlu, nötr ve olumsuz yorum sayıları nedir?"
_CHURN = "Son 7 günde kategori başına kaç müşteri ayrılmakla tehdit etti?"


def _completion(**fields: object) -> httpx.Response:
    content = json.dumps({**_ANSWER, **fields}, ensure_ascii=False)
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 80, "completion_tokens": 24},
        },
    )


def _review(
    tenant_id: UUID, category: str = "kargo", sentiment: str = "NEGATIF", **fields: object
) -> Review:
    return Review(
        tenant_id=tenant_id,
        text=_TEXT,
        text_hash=review_text_hash(_TEXT),
        primary_category=category,
        primary_confidence=0.8,
        sentiment_label=sentiment,
        sentiment_score={"NEGATIF": -0.7, "POZITIF": 0.7, "NÖTR": 0.0}[sentiment],
        automation_mode="semi_auto",
        decision=ReviewDecision.SKIPPED_THRESHOLD,
        analyzed_at=datetime.now(UTC),
        **fields,
    )


def _why(prefix: str) -> str:
    return f"#{prefix} Bu yorum neden bu kategoride?"


@dataclass
class Expert:
    client: TestClient
    headers: dict[str, str]
    tenant_id: UUID
    user_id: UUID
    review_id: UUID
    upstream: Mock

    def explain(self, *, force: bool = False, review_id: UUID | None = None) -> httpx.Response:
        return self.client.post(
            f"/tenants/me/reviews/{review_id or self.review_id}/category-explanation",
            json={"force": force},
            headers=self.headers,
        )

    def ask(self, question: str) -> dict[str, Any]:
        response = self.client.post(
            "/tenants/me/assistant/ask", json={"question": question}, headers=self.headers
        )
        assert response.status_code == 200, response.text
        return dict(response.json())


@pytest_asyncio.fixture
async def expert(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Expert]:
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", "test-platform-key")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "test/platform-model")
    monkeypatch.delenv("IMGA_EMBEDDING_FALLBACK_KEY", raising=False)
    handler = Mock(return_value=_completion())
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
    tenant_id = e2e_seed.acme_tenant_id
    password = "Test-Admin-Password-123!"
    review_id = uuid4()
    async with admin_session.begin():
        user = await UserService(admin_session, AuditService(admin_session)).create(
            email=f"expert-{uuid4().hex}@example.com",
            password=password,
            full_name="Test Admin",
            is_super_admin=True,
        )
        admin_session.add(_review(tenant_id, id=review_id))
    headers = auth_header(login(e2e_client, user.email, password, active_tenant_id=tenant_id))
    yield Expert(e2e_client, headers, tenant_id, user.id, review_id, handler)
    async with admin_session.begin():
        await admin_session.execute(delete(User).where(User.id == user.id))


def _error(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert detail["message_tr"] and detail["message_en"]
    assert detail["message_tr"] != detail["message_en"]


async def _audit(session: AsyncSession, expert: Expert) -> LlmCallAudit:
    async with session.begin():
        row = (
            await session.scalars(
                select(LlmCallAudit).where(LlmCallAudit.tenant_id == expert.tenant_id)
            )
        ).one()
        assert row.call_type == "category_explanation"
        assert row.related_entity_id == expert.review_id
        assert row.actor_user_id == expert.user_id
        return row


async def test_explanation_is_grounded_masked_cached_and_audited(
    expert: Expert, admin_session: AsyncSession
) -> None:
    response = expert.explain()
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["verdict"] == "supported" and body["explanation"] == _FIT
    assert body["quotes"] == ["Kargom gelmedi", "İade talebimi [e-posta]"]
    assert "Teslimat yapılmadı" not in response.text and "ornek@" not in response.text
    assert body["alternative"]["code"] == "iade" and body["alternative"]["label"]
    assert body["alternative"]["reason"] == _ANSWER["alternative_reason"]
    assert not body.get("suggested_category")
    assert body["model"] == "test/platform-model" and not body["cached"]
    assert datetime.fromisoformat(body["created_at"]).tzinfo is not None
    assert expert.explain().json() == {**body, "cached": True}
    expert.upstream.assert_called_once()
    request = expert.upstream.call_args.args[0]
    assert request.headers["Authorization"] == "Bearer test-platform-key"
    assert request.extensions["timeout"]["read"] == 40
    prompt = json.loads(request.content)["messages"][1]["content"]
    assert "Kargom gelmedi" in prompt and "ornek@" not in prompt
    audit = await _audit(admin_session, expert)
    assert audit.success and (audit.input_tokens, audit.output_tokens) == (80, 24)
    assert audit.model_name == body["model"] and audit.model_provider == "openrouter"
    async with admin_session.begin():
        cache = await admin_session.scalar(
            select(Review.category_explanation).where(Review.id == expert.review_id)
        )
    assert cache and isinstance(cache["classification"], dict) and isinstance(cache["answer"], dict)
    assert cache["classification"]["primary_category"] == "kargo"
    assert cache["answer"]["explanation"] == _FIT
    assert cache["answer"]["model"] == body["model"]
    assert cache["answer"]["created_at"] == body["created_at"]
    assert "ornek@" not in str(cache) and "Teslimat yapılmadı" not in str(cache)


async def test_refresh_and_reclassification_invalidate_cache(
    expert: Expert, admin_session: AsyncSession
) -> None:
    assert expert.explain().status_code == 200
    expert.upstream.return_value = _completion(
        verdict="better_fit",
        suggested_category="iade",
        explanation="İade talebi öne çıkıyor. Kargo yalnızca talebin gerekçesi.",
    )
    refreshed = expert.explain(force=True).json()
    assert not refreshed["cached"] and refreshed["verdict"] == "better_fit"
    assert refreshed["suggested_category"] == "iade" and refreshed["suggested_label"]
    assert expert.upstream.call_count == 2
    expert.upstream.return_value = _completion()
    for change in (
        {"company_perspective_code": "shipment_not_arrived"},
        {"primary_category": "faturalama"},
    ):
        async with admin_session.begin():
            await admin_session.execute(
                update(Review).where(Review.id == expert.review_id).values(**change)
            )
        answer = expert.explain().json()
        assert answer["cached"] is False and answer["verdict"] == "supported"
    assert expert.upstream.call_count == 4


async def test_only_active_category_codes_survive(
    expert: Expert, admin_session: AsyncSession
) -> None:
    assert expert.explain().json()["alternative"]["code"] == "iade"
    async with admin_session.begin():
        await admin_session.execute(
            update(TenantCategory)
            .where(
                TenantCategory.tenant_id == expert.tenant_id,
                TenantCategory.category_id.in_(select(Category.id).where(Category.code == "iade")),
            )
            .values(is_enabled=False)
        )
    cached = expert.explain().json()
    assert cached["cached"] and not cached.get("alternative")
    expert.upstream.assert_called_once()
    expert.upstream.return_value = _completion(
        verdict="better_fit", alternative_code="unknown", suggested_category="iade"
    )
    response = expert.explain(force=True)
    assert response.status_code == 200, response.text
    body = response.json()
    assert not body.get("alternative") and not body.get("suggested_category")
    assert not body.get("suggested_label") and "unknown" not in response.text
    expert.upstream.return_value = _completion(
        verdict="weak", alternative_code="iade", suggested_category="faturalama"
    )
    second = expert.explain(force=True).json()
    assert second["verdict"] == "weak"
    assert not second.get("alternative") and not second.get("suggested_category")


def test_manual_category_correction_is_distinct_from_sentiment_change(expert: Expert) -> None:
    url = f"/tenants/me/reviews/{expert.review_id}/correct"
    for fields, corrected in [
        ({"sentiment_label": "POZITIF"}, False),
        ({"primary_category": "faturalama"}, True),
    ]:
        response = expert.client.post(
            url, headers=expert.headers, json={**fields, "reason": "Denetim notu"}
        )
        assert response.status_code == 200, response.text
        body = expert.explain().json()
        assert body["explanation"].endswith(_FIT)
        assert body["explanation"].startswith("Bu kategoriyi bir kullanıcı düzeltti.") is corrected
        prompt = json.loads(expert.upstream.call_args.args[0].content)["messages"][1]["content"]
        assert "Denetim notu" not in prompt and "Kullanıcı düzeltmesi:" not in prompt
    assert expert.upstream.call_count == 2


@pytest.mark.parametrize(
    ("layer", "preface"),
    [
        ("user_correction_kb", "Kategori, önceki bir kullanıcı düzeltmesine"),
        ("critical", "Bu yorumun analizinde bir kural uygulandı."),
    ],
)
async def test_override_alone_invalidates_the_cache_and_gets_a_stored_trace_preface(
    expert: Expert, admin_session: AsyncSession, layer: str, preface: str
) -> None:
    assert expert.explain().json()["explanation"] == _FIT
    async with admin_session.begin():
        await admin_session.execute(
            update(Review)
            .where(Review.id == expert.review_id)
            .values(overrides_applied=[{"layer": layer, "detail": "Özel not"}])
        )
    body = expert.explain().json()
    assert body["explanation"].startswith(preface)
    assert body["explanation"].endswith(_FIT)
    assert expert.upstream.call_count == 2
    prompt = json.loads(expert.upstream.call_args.args[0].content)["messages"][1]["content"]
    assert "Özel not" not in prompt


async def test_gemini_credential_for_this_kurum_wins_over_platform(
    expert: Expert,
    admin_session: AsyncSession,
    mock_gemini_credential: Callable[[UUID, str], Awaitable[UUID]],
) -> None:
    await mock_gemini_credential(expert.tenant_id, "test-kurum-key")
    expert.upstream.return_value = httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"parts": [{"text": json.dumps(_ANSWER)}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {"promptTokenCount": 70, "candidatesTokenCount": 20},
        },
    )
    response = expert.explain()
    assert response.status_code == 200, response.text
    assert response.json()["explanation"] == _FIT
    expert.upstream.assert_called_once()
    request = expert.upstream.call_args.args[0]
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.headers["x-goog-api-key"] == "test-kurum-key"
    assert request.extensions["timeout"]["read"] == 40
    audit = await _audit(admin_session, expert)
    assert audit.success and audit.model_provider == "gemini"
    assert (audit.input_tokens, audit.output_tokens) == (70, 20)


@pytest.mark.parametrize(
    ("upstream_status", "status", "code"),
    [
        (402, 402, "credit_exhausted"),
        (200, 402, "credit_exhausted"),
        (429, 429, "rate_limited"),
        (200, 429, "rate_limited"),
        (500, 502, "provider_error"),
        (504, 504, "timeout"),
        (None, 504, "timeout"),
    ],
)
async def test_provider_errors_do_not_retry_and_preserve_the_failed_audit(
    expert: Expert,
    admin_session: AsyncSession,
    upstream_status: int | None,
    status: int,
    code: str,
) -> None:
    if upstream_status is None:
        expert.upstream.side_effect = httpx.ReadTimeout("private provider detail")
    else:
        expert.upstream.return_value = httpx.Response(
            upstream_status,
            json={"error": {"code": status, "message": "private provider detail"}},
        )
    response = expert.explain()
    _error(response, status, code)
    assert "private provider detail" not in response.text
    expert.upstream.assert_called_once()
    audit = await _audit(admin_session, expert)
    assert not audit.success and audit.error_type
    async with admin_session.begin():
        assert (
            await admin_session.scalar(
                select(Review.category_explanation).where(Review.id == expert.review_id)
            )
            is None
        )


def test_missing_credentials_do_not_call_provider(
    expert: Expert, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    _error(expert.explain(), 503, "not_configured")
    expert.upstream.assert_not_called()


async def test_ineligible_reviews_and_kurum_isolation(
    expert: Expert, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    tid = expert.tenant_id
    cases = [
        (_review(tid, quality_flag="employee"), 422, "excluded"),
        (_review(tid, quality_flag="duplicate"), 422, "excluded"),
        (_review(tid, deleted_at=datetime.now(UTC)), 422, "deleted"),
        (_review(tid, " "), 422, "uncategorized"),
        (_review(e2e_seed.beta_tenant_id), 404, "not_found"),
    ]
    async with admin_session.begin():
        admin_session.add_all([review for review, _, _ in cases])
    for review, status, code in cases:
        _error(expert.explain(review_id=review.id), status, code)
    expert.upstream.assert_not_called()


def test_member_roles_cannot_use_explanations_or_expert_intents(
    expert: Expert, e2e_seed: E2ESeed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    for user, tid in [
        (e2e_seed.alice, expert.tenant_id),
        (e2e_seed.bob, expert.tenant_id),
        (e2e_seed.bob, e2e_seed.beta_tenant_id),
    ]:
        expert.headers = auth_header(
            login(expert.client, user.email, user.password, active_tenant_id=tid)
        )
        assert expert.explain(force=True).status_code == 403
        for question in [_SENTIMENT, _CHURN, _why(expert.review_id.hex[:8])]:
            body = expert.ask(question)
            assert "current" in body["evidence"] and "kind" not in body["evidence"]
            assert "uzman" not in str(body).lower() and "süper" not in str(body).lower()
    expert.upstream.assert_not_called()


async def test_shared_per_user_limit_charges_only_actual_calls(
    expert: Expert, admin_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Mock()
    clock.monotonic.return_value = 0
    monkeypatch.setattr(rate_limit, "time", clock)
    other = _review(expert.tenant_id)
    async with admin_session.begin():
        admin_session.add(other)
    for _ in range(20):
        assert expert.explain(force=True).status_code == 200
    clock.monotonic.return_value = 599
    assert expert.explain().json()["cached"] is True
    _error(expert.explain(force=True), 429, "rate_limited")
    response = expert.client.post(
        "/tenants/me/assistant/ask", headers=expert.headers, json={"question": _why(other.id.hex)}
    )
    _error(response, 429, "rate_limited")
    assert expert.upstream.call_count == 20
    clock.monotonic.return_value = 600
    assert expert.explain(force=True).status_code == 200
    assert expert.upstream.call_count == 21


async def test_reference_is_unique_among_visible_reviews_and_shares_the_cache(
    expert: Expert, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    rid = expert.review_id
    prefix = rid.hex[:8]
    async with admin_session.begin():
        admin_session.add_all(
            [
                _review(e2e_seed.beta_tenant_id, id=UUID(int=rid.int ^ 1)),
                _review(expert.tenant_id, id=UUID(int=rid.int ^ 2), quality_flag="employee"),
                _review(expert.tenant_id, id=UUID(int=rid.int ^ 3), deleted_at=datetime.now(UTC)),
            ]
        )
    for ref, message in [
        (prefix[:7], "en az 8"),
        (UUID(int=rid.int ^ 1).hex, "eşleşen yorum bulunamadı"),
        (UUID(int=rid.int ^ 2).hex, "eşleşen yorum bulunamadı"),
    ]:
        answer = expert.ask(_why(ref))
        assert answer["evidence"]["kind"] == "category_reference"
        assert message in answer["answer"].lower()
    expert.upstream.assert_not_called()
    first = expert.ask(_why(prefix.upper()))
    evidence = first["evidence"]
    assert evidence["kind"] == "category_explanation" and evidence["review_id"] == str(rid)
    assert first["answer"] == evidence["explanation"]["explanation"] == _FIT
    assert "ornek@" not in str(first)
    assert expert.explain().json()["cached"]
    assert expert.ask(_why(rid.hex[:12]))["evidence"]["explanation"]["cached"]
    async with admin_session.begin():
        admin_session.add(_review(expert.tenant_id, id=UUID(int=rid.int ^ (1 << 95))))
    ambiguous = expert.ask(_why(prefix))
    assert ambiguous["evidence"]["kind"] == "category_reference"
    assert "birden fazla yorum" in ambiguous["answer"].lower()
    expert.upstream.assert_called_once()


async def test_tables_include_all_clean_categories_and_distinct_customers_per_category(
    expert: Expert, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    tid = expert.tenant_id
    now = datetime.now(UTC)
    async with admin_session.begin():
        admin_session.add_all(
            [
                _review(tid, journey_stage="ayrilma", customer_external_id="c1"),
                _review(tid, journey_stage="ayrilma", customer_external_id="c1"),
                _review(tid, "kargo", "NÖTR", journey_stage="ayrilma"),
                _review(tid, "kargo", "POZITIF", journey_stage="destek", customer_external_id="c3"),
                _review(tid, "iade", journey_stage="ayrilma", customer_external_id="c1"),
                _review(tid, "iade", journey_stage="ayrilma", customer_external_id="c2"),
                _review(tid, "iade", "NÖTR", journey_stage="ayrilma"),
                _review(tid, "iade", "NÖTR", journey_stage="ayrilma"),
                _review(tid, "faturalama"),
                _review(tid, journey_stage="ayrilma", quality_flag="employee"),
                _review(tid, journey_stage="ayrilma", quality_flag="informational"),
                _review(tid, journey_stage="ayrilma", deleted_at=now),
                _review(tid, journey_stage="ayrilma", review_date=now - timedelta(days=10)),
                _review(e2e_seed.beta_tenant_id, journey_stage="ayrilma"),
            ]
        )
        # More than the analytics endpoint's default top ten.
        categories = [
            Category(tenant_id=tid, code=f"custom_{i}", label_tr=f"Konu {i}") for i in range(8)
        ]
        admin_session.add_all(categories)
        await admin_session.flush()
        for category in categories:
            admin_session.add(TenantCategory(tenant_id=tid, category_id=category.id))
            admin_session.add(_review(tid, category.code, "POZITIF"))

    sentiment = expert.ask(_SENTIMENT)
    assert sentiment["scope"]["window_days"] == 7
    assert sentiment["evidence"]["kind"] == "category_sentiment"
    rows = sentiment["evidence"]["rows"]
    assert len(rows) == 11
    assert [row["code"] for row in rows[:3]] == ["kargo", "iade", "faturalama"]
    assert all(row["label"] in sentiment["answer"] for row in rows[:3])
    assert [row["negative"] for row in rows] == [3, 2, 1] + [0] * 8
    assert (rows[0]["positive"], rows[0]["neutral"], rows[0]["negative_share"]) == (1, 1, 60)
    assert (rows[1]["positive"], rows[1]["neutral"], rows[1]["negative_share"]) == (0, 2, 50)

    churn = expert.ask(_CHURN)
    assert churn["scope"]["window_days"] == 7 and churn["evidence"]["kind"] == "category_churn"
    assert churn["evidence"]["unattributed_total"] == 3 and "3" in churn["answer"]
    assert [
        (row["code"], row["customers"], row["unattributed"])
        for row in churn["evidence"]["rows"][:2]
    ] == [
        ("iade", 2, 2),
        ("kargo", 1, 1),
    ]
    assert "c1" not in str(churn["evidence"])
    expert.upstream.assert_not_called()
