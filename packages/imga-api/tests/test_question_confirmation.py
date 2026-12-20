"""Postgres coverage through the real unified pipeline, with only the HTTP transport faked."""

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_core.llm import unified_classifier
from imga_db.models import LlmCallAudit, Review, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.batch_helpers import login_token, run_worker, upload_csv, write_csv
from tests.test_reanalysis import _fetch_review, _seed_review, run_reanalysis_worker

GENUINE = "Teslimat hangi saatlerde yapılıyor?"
REPROACH = "Bir paketi zamanında getirmek bu kadar mı zor?"
COMPLAINT = "Paketim hasarlı teslim edildi."


@pytest_asyncio.fixture
async def question_tenant(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Callable[..., Awaitable[UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[UUID, str]:
    user, tid, password = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-question-key", provider="openrouter")
    monkeypatch.delenv("IMGA_EMBEDDING_FALLBACK_KEY", raising=False)
    monkeypatch.setenv("IMGA_UNIFIED_CLASSIFIER_ENABLED", "true")
    monkeypatch.setenv("IMGA_QUESTION_CONFIRM", "true")
    monkeypatch.setattr(unified_classifier, "_ROTATION_RETRY_DELAYS", ())
    return tid, login_token(batch_client, user.email, password, tid)


def _mock_provider(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> list[list[str]]:
    confirmations: list[list[str]] = []

    def respond(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer fake-question-key"
        body = json.loads(request.content)
        schema = body["response_format"]["json_schema"]["schema"]
        prompt = body["messages"][0]["content"]
        texts = re.findall(r"^\d+: (.+)$", prompt, re.MULTILINE)
        rows: list[dict[str, object]]
        if "g" in schema["items"]["properties"]:
            confirmations.append(texts)
            if fail:
                return httpx.Response(503)
            rows = [{"i": i, "g": text == GENUINE} for i, text in enumerate(texts)]
            usage = {"prompt_tokens": 40, "completion_tokens": 7}
        else:
            # The main pass gets both candidates wrong, in opposite directions.
            rows = [
                {"i": i, "s": "NÖTR", "sc": 0, "c": "kargo", "cc": 0.9, "q": text == REPROACH}
                for i, text in enumerate(texts)
            ]
            usage = {"prompt_tokens": 100, "completion_tokens": 20}
        choice = {"message": {"content": json.dumps(rows)}, "finish_reason": "stop"}
        return httpx.Response(200, json={"choices": [choice], "usage": usage})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    return confirmations


async def _check_audit(db: AsyncSession, tid: UUID, *, failed: bool) -> None:
    async with db.begin():
        audits = (
            await db.scalars(
                select(LlmCallAudit).where(
                    LlmCallAudit.tenant_id == tid, LlmCallAudit.call_type == "classification"
                )
            )
        ).all()
        assert len(audits) == 2
        (second,) = (a for a in audits if a.prompt_template_key == "question_confirm")
        (main,) = (a for a in audits if a is not second)
        assert second.model_provider == main.model_provider == "openrouter"
        assert second.model_name == main.model_name
        assert second.fallback_used is failed
        if not failed:
            assert (second.input_tokens, second.output_tokens) == (40, 7)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_batch_stores_confirmed_questions_or_main_decisions_on_failure(
    batch_client: TestClient,
    question_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fail: bool,
) -> None:
    tid, token = question_tenant
    confirmations = _mock_provider(monkeypatch, fail=fail)
    path = write_csv(tmp_path / "questions.csv", ["text"], [[GENUINE], [COMPLAINT], [REPROACH]])
    upload = upload_csv(batch_client, token=token, path=path)
    assert upload.status_code == 201, upload.text
    job_id = UUID(upload.json()["job_id"])
    await run_worker(batch_client, job_id)
    assert confirmations == [[GENUINE, REPROACH]]
    async with admin_session.begin():
        rows = await admin_session.execute(
            select(Review.text, Review.content_type).where(
                Review.tenant_id == tid, Review.batch_job_id == job_id
            )
        )
        assert dict(rows.all()) == {
            GENUINE: None if fail else "question",
            REPROACH: "question" if fail else None,
            COMPLAINT: None,
        }
    await _check_audit(admin_session, tid, failed=fail)


@pytest.mark.asyncio
async def test_reanalysis_recomputes_stale_question_flags(
    batch_client: TestClient,
    question_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, token = question_tenant
    confirmations = _mock_provider(monkeypatch)
    genuine = await _seed_review(admin_session, tenant_id=tid, text_value=GENUINE)
    reproach = await _seed_review(
        admin_session, tenant_id=tid, text_value=REPROACH, content_type="question"
    )
    response = batch_client.post(
        "/tenants/me/reviews/reanalyze-all", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 201, response.text
    await run_reanalysis_worker(batch_client, UUID(response.json()["job_id"]))
    (sent,) = confirmations
    assert sorted(sent) == sorted([GENUINE, REPROACH])
    assert (await _fetch_review(admin_session, genuine)).content_type == "question"
    assert (await _fetch_review(admin_session, reproach)).content_type is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_single_analyze_confirms_before_persisting(
    batch_client: TestClient,
    question_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
) -> None:
    tid, token = question_tenant
    confirmations = _mock_provider(monkeypatch, fail=fail)
    response = batch_client.post(
        "/tenants/me/analyze",
        headers={"Authorization": f"Bearer {token}"},
        json={"text": REPROACH},
    )
    assert response.status_code == 200, response.text
    assert confirmations == [[REPROACH]]
    review = await _fetch_review(admin_session, UUID(response.json()["review_id"]))
    assert review.tenant_id == tid
    assert review.content_type == ("question" if fail else None)
    await _check_audit(admin_session, tid, failed=fail)
