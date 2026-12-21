"""Postgres coverage of classification, correction and customer reporting."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_core.llm.unified_classifier import UnifiedBatchStats, UnifiedPrediction
from imga_core.models import AnalysisResult, CategoryClassification, LLMClassificationResult
from imga_core.pipeline import AnalysisPipeline
from imga_db.models import Review, Tenant, User
from imga_db.session import set_current_tenant
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.data_quality import quality_flag_for_text
from imga_api.services.trial_analysis_service import TRIAL_TENANT_ID, run_trial_analysis
from tests.batch_helpers import login_token, run_worker, upload_csv, write_csv
from tests.conftest import E2ESeed
from tests.test_reanalysis import (
    _fake_unified,
    _fetch_review,
    _no_embeddings,
    _seed_review,
    run_reanalysis_worker,
)
from tests.test_reviews_summary import _insert_review

OTHER = "baska_marka_konu_disi"
ARCHIVE = "/tenants/me/reviews"


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["batch", "reanalysis", "manual"])
@pytest.mark.parametrize("description", ['  Ev\n"ürünleri"  ', ""])
async def test_tenant_context_reaches_unified_engine(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Callable[..., Awaitable[UUID]],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    entry: str,
    description: str,
) -> None:
    user, tid, password = semi_auto_tenant
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.business_description = description
        expected = f"{tenant.name} — Ev ürünleri" if description else None
    await mock_gemini_credential(tid, "fake-context-key", provider="openrouter")
    monkeypatch.setenv("IMGA_UNIFIED_CLASSIFIER_ENABLED", "true")
    monkeypatch.setattr(
        "imga_api.services.embedding_service.embed_text", AsyncMock(return_value=None)
    )
    _no_embeddings(monkeypatch)
    prediction = UnifiedPrediction("NÖTR", 0.0, "diger", 0.9, perspective_code=OTHER)
    classify = AsyncMock(return_value=([prediction], UnifiedBatchStats(calls=1)))
    engine = Mock(
        model_name="fake",
        provider="openrouter",
        analysis_profile="tr",
        classify_unified_batch_async=classify,
    )
    factory = Mock(return_value=engine)
    monkeypatch.setattr("imga_api.workers.batch_analyzer.GeminiUnifiedEngine", factory)
    monkeypatch.setattr("imga_api.routes.tenant_analyze.GeminiUnifiedEngine", factory)
    token = login_token(batch_client, user.email, password, tid)
    headers = {"Authorization": f"Bearer {token}"}
    message = "Başka bir mağazanın duyurusu."
    if entry == "batch":
        path = write_csv(tmp_path / "context.csv", ["text"], [[message]])
        upload = upload_csv(batch_client, token=token, path=path)
        assert upload.status_code == 201, upload.text
        await run_worker(batch_client, UUID(upload.json()["job_id"]))
    elif entry == "reanalysis":
        await _seed_review(admin_session, tenant_id=tid, text_value=message)
        queued = batch_client.post(ARCHIVE + "/reanalyze-all", headers=headers)
        assert queued.status_code == 201, queued.text
        await run_reanalysis_worker(batch_client, UUID(queued.json()["job_id"]))
    else:
        response = batch_client.post("/tenants/me/analyze", headers=headers, json={"text": message})
        assert response.status_code == 200, response.text
    factory.assert_called_once()
    assert factory.call_args.kwargs["tenant_context"] == expected
    classify.assert_awaited_once()
    assert classify.await_args.args[0] == [message]


@pytest_asyncio.fixture
async def classified_tenant(
    batch_client: TestClient,
    full_auto_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Callable[..., Awaitable[UUID]],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[UUID, str]:
    user, tid, password = full_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    monkeypatch.setattr("imga_api.routes.tenant_reviews.embed_text", AsyncMock(return_value=None))
    monkeypatch.setenv("IMGA_UNIFIED_CLASSIFIER_ENABLED", "true")
    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(category="diger", perspective=OTHER),
    )
    return tid, login_token(batch_client, user.email, password, tid)


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_create", [False, True])
async def test_batch_flags_and_live_quality_report(
    batch_client: TestClient,
    classified_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    auto_create: bool,
) -> None:
    tid, token = classified_tenant
    headers = {"Authorization": f"Bearer {token}"}
    message = "Başka bir firmanın destek hattına ulaşamadım."
    path = write_csv(tmp_path / "other.csv", ["text"], [[message], [message]])
    upload = upload_csv(batch_client, token=token, path=path, auto_create_tickets=auto_create)
    assert upload.status_code == 201, upload.text
    job_id = UUID(upload.json()["job_id"])
    await run_worker(batch_client, job_id)
    async with admin_session.begin():
        rows = (
            await admin_session.scalars(select(Review).where(Review.batch_job_id == job_id))
        ).all()
        assert sorted(r.quality_flag or "" for r in rows) == ["duplicate", "off_topic"]
        assert all(r.tenant_id == tid and r.company_perspective_code == OTHER for r in rows)
        review_id = next(r.id for r in rows if r.quality_flag == "off_topic")

    url = f"/tenants/me/analyze/batch/{job_id}/quality-report"
    report = batch_client.get(url, headers=headers).json()
    assert report["counts"]["off_topic"] == report["counts"]["duplicate"] == 1
    assert report["entered_by_breakdown"][0]["off_topic"] == 1
    changed = batch_client.post(
        f"{ARCHIVE}/{review_id}/correct", headers=headers, json={"primary_category": "kargo"}
    )
    assert changed.status_code == 200, changed.text
    admin_session.expunge_all()
    row = await _fetch_review(admin_session, review_id)
    assert row.quality_flag is None and row.company_perspective_code is None
    assert batch_client.get(url, headers=headers).json()["counts"]["off_topic"] == 0


@pytest.mark.asyncio
async def test_manual_analysis_and_perspective_corrections(
    batch_client: TestClient,
    classified_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
) -> None:
    _, token = classified_tenant
    headers = {"Authorization": f"Bearer {token}"}
    response = batch_client.post(
        "/tenants/me/analyze", headers=headers, json={"text": "Başka bir mağazadan aldım."}
    )
    assert response.status_code == 200, response.text
    review_id = UUID(response.json()["review_id"])
    assert (await _fetch_review(admin_session, review_id)).quality_flag == "off_topic"
    for code, expected in (("marka_itibari", None), (OTHER, "off_topic")):
        changed = batch_client.post(
            f"{ARCHIVE}/{review_id}/correct", headers=headers, json={"perspective_code": code}
        )
        assert changed.status_code == 200, changed.text
        assert (await _fetch_review(admin_session, review_id)).quality_flag == expected


@pytest.mark.asyncio
async def test_reanalysis_recomputes_off_topic_and_keeps_higher_priorities(
    batch_client: TestClient,
    classified_tenant: tuple[UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tid, token = classified_tenant
    headers = {"Authorization": f"Bearer {token}"}
    review_id = await _seed_review(admin_session, tenant_id=tid, text_value="Tamam")
    duplicate_id = await _seed_review(
        admin_session, tenant_id=tid, text_value="Tekrar eden mesaj", quality_flag="duplicate"
    )
    for perspective, employee, expected in (
        (OTHER, False, "off_topic"),
        ("genel_yorum", False, "meaningless"),
        (OTHER, True, "employee"),
    ):
        monkeypatch.setattr(
            AnalysisPipeline,
            "analyze_batch_unified_async",
            _fake_unified(category="diger", perspective=perspective, employee=employee),
        )
        queued = batch_client.post(ARCHIVE + "/reanalyze-all", headers=headers)
        assert queued.status_code == 201, queued.text
        await run_reanalysis_worker(batch_client, UUID(queued.json()["job_id"]))
        assert (await _fetch_review(admin_session, review_id)).quality_flag == expected
        assert (await _fetch_review(admin_session, duplicate_id)).quality_flag == "duplicate"
    marked = batch_client.post(f"{ARCHIVE}/{review_id}/mark-customer", headers=headers)
    assert marked.status_code == 200, marked.text
    assert marked.json()["quality_flag"] == "off_topic"


@pytest.mark.parametrize("existing", [None, "empty", "duplicate", "informational", "meaningless"])
@pytest.mark.parametrize("profile", ["tr", "mena"])
def test_off_topic_priority(existing: str | None, profile: str) -> None:
    assert quality_flag_for_text(
        "Değerli müşterimiz, doğrulama kodu 0000",
        employee_voice=False,
        primary_category="diger",
        perspective_code=OTHER,
        analysis_profile=profile,
        existing=existing,
    ) == (existing if existing in {"empty", "duplicate"} else "off_topic")


@pytest.mark.asyncio
async def test_summary_switch_includes_off_topic_but_never_staff(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, password = semi_auto_tenant
    token = login_token(batch_client, user.email, password, tid)
    headers = {"Authorization": f"Bearer {token}"}
    when = datetime.now(UTC) - timedelta(hours=1)
    async with admin_session.begin():
        for code, flag in (("kargo", None), ("diger", "off_topic"), ("diger", "employee")):
            row = await _insert_review(
                admin_session,
                tenant_id=tid,
                text_value=f"Yorum {code} {flag}",
                category=code,
                quality_flag=flag,
                sentiment="NEGATIF",
                score=-0.8,
                review_date=when,
                nps_score=1 if flag else 10,
            )
            if code == "diger":
                row.company_perspective_code = OTHER
            row.employee_voice = flag == "employee"

    day, previous = when.date().isoformat(), (when.date() - timedelta(days=1)).isoformat()
    for params, expected in (({}, 1), ({"include_flagged": "true"}, 2)):
        heatmap = batch_client.get(
            "/tenants/me/analytics/sentiment-by-category", headers=headers, params=params
        ).json()
        assert sum(heatmap["totals_by_category"]) == expected
        assert ("diger" in heatmap["categories"]) == (expected == 2)
        overview = batch_client.get(
            "/tenants/me/executive/overview", headers=headers, params=params
        ).json()
        assert overview["sentiment"]["NEGATIF"] == expected
        assert overview["nps_score"] == (100 if expected == 1 else 0)
        assert overview["top_problems"][0]["share_pct"] == 100 / expected
        root = batch_client.get(
            "/tenants/me/insights/root-cause/overview", headers=headers, params=params
        ).json()
        (card,) = root["cards"]
        assert card["primary_category_code"] == "kargo"
        assert card["window_negative_total"] == expected
        assert card["share_pct"] == 100 / expected
        comparison = batch_client.get(
            "/tenants/me/analytics/period-comparison",
            headers=headers,
            params={**params, "a_from": day, "a_to": day, "b_from": previous, "b_to": previous},
        ).json()
        assert comparison["period_a"]["total_reviews"] == expected
        assert comparison["period_a"]["category_counts"].get("diger", 0) == expected - 1


@pytest.mark.asyncio
async def test_archive_exposes_off_topic_to_all_members_in_their_own_tenant(
    e2e_seed: E2ESeed, batch_client: TestClient, admin_session: AsyncSession
) -> None:
    acme, beta = e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id
    ids = {}
    for tid in (acme, beta):
        ids[tid] = await _seed_review(
            admin_session,
            tenant_id=tid,
            text_value="Başka bir firmanın hizmeti.",
            primary_category="diger",
            perspective=OTHER,
            quality_flag="off_topic",
        )
        await _seed_review(admin_session, tenant_id=tid, text_value="Normal yorum")
    for member, tid in ((e2e_seed.alice, acme), (e2e_seed.bob, acme), (e2e_seed.bob, beta)):
        token = login_token(batch_client, member.email, member.password, tid)
        headers = {"Authorization": f"Bearer {token}"}
        query = "?quality_flags=off_topic&include_flagged=false"
        response = batch_client.get(ARCHIVE + query, headers=headers)
        assert response.status_code == 200, response.text
        (item,) = response.json()["items"]
        assert item["id"] == str(ids[tid]) and item["quality_flag"] == "off_topic"
        summary = batch_client.get(ARCHIVE + "/summary" + query, headers=headers).json()
        assert summary["total"] == summary["quality"]["off_topic"] == 1
        detail = batch_client.get(f"{ARCHIVE}/{ids[tid]}", headers=headers).json()
        assert detail["quality_flag"] == "off_topic"


@pytest.mark.asyncio
async def test_trial_omits_off_topic_and_staff_but_keeps_general_comments(
    admin_session: AsyncSession,
    stub_batch_pipeline: AnalysisPipeline,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    results = []
    for code, employee in ((OTHER, False), ("genel_yorum", True), ("marka_itibari", False)):
        results.append(
            AnalysisResult(
                text=f"Yorum {code}",
                employee_voice=employee,
                sentiment_label="NEGATIF" if employee or code == OTHER else "POZITIF",
                sentiment_score=-0.8 if employee or code == OTHER else 0.8,
                categorization=CategoryClassification(
                    primary="diger",
                    primary_confidence=1,
                    llm_result=LLMClassificationResult(
                        primary="diger",
                        confidence=1,
                        reasoning="",
                        provider="fake",
                        model="fake",
                        perspective_code=code,
                    ),
                ),
            )
        )
    classic = AsyncMock(return_value=results)
    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_async", classic)
    path = write_csv(tmp_path / "trial.csv", ["yorum"], [[row.text] for row in results])
    async with admin_session.begin():
        await set_current_tenant(admin_session, TRIAL_TENANT_ID)
        trial = await run_trial_analysis(
            admin_session,
            pipeline=stub_batch_pipeline,
            file_path=path,
            file_name=path.name,
            email=f"trial-{uuid4().hex}@example.com",
            trial_user_id=None,
        )
        classic.assert_awaited_once_with([row.text for row in results])
        assert trial.total_rows == 1 and trial.nps_estimate == 100
        assert trial.sentiment_distribution == {"POZITIF": 1, "NÖTR": 0, "NEGATIF": 0}
        assert [sample["text"] for sample in trial.sample_reviews] == ["Yorum marka_itibari"]
        await admin_session.delete(trial)
