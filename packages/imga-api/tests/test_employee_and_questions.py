"""Postgres coverage for customer-only analysis and the restricted archive."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from imga_db.models import AnalyzeBatchJob, AuditLog, Category, CategoryTaxonomy, ReportType, User
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.routes.tenant_executive import _make_scoped, _sentiment_totals, _top_problems
from imga_api.services.analytics_service import AnalyticsFilters, AnalyticsService
from imga_api.services.audit_service import AuditService
from imga_api.services.customer_profiles import list_candidates, review_signals
from imga_api.services.executive_briefing_service import ExecutiveBriefingService
from imga_api.services.report_service import ReportFilters, ReportService
from imga_api.services.root_cause_service import pick_top_categories
from imga_api.settings import ReportSettings
from imga_api.workers.report_generator import _fetch_rows
from tests.batch_helpers import login_token
from tests.conftest import E2ESeed
from tests.test_batch_quality_report import _seed_completed_job
from tests.test_reviews_summary import _insert_review

ARCHIVE = "/tenants/me/reviews"


@pytest.mark.asyncio
@pytest.mark.parametrize("include_flagged", [False, True])
async def test_employee_never_contributes_to_customer_metrics(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    include_flagged: bool,
) -> None:
    _, tid, _ = semi_auto_tenant
    db = admin_session
    when = datetime.now(UTC) - timedelta(hours=1)
    today = when.date()
    async with db.begin():
        for code, flag, employee in (
            ("kargo", None, False),
            ("diger", None, False),
            ("kargo", "duplicate", False),
            ("teknik_destek", "employee", True),
            ("teknik_destek", "duplicate", True),
        ):
            row = await _insert_review(
                db,
                tenant_id=tid,
                text_value=f"{code} {flag} {employee}",
                quality_flag=flag,
                review_date=when,
                category=code,
                sentiment="NEGATIF",
                score=-0.8,
                nps_score=1 if employee else 9,
            )
            row.employee_voice = employee
            row.journey_stage = "ayrilma" if employee else "teslimat"
            row.customer_external_id = "staff" if employee else "customer"
        await db.flush()

        analytics = AnalyticsService(db)
        filters = AnalyticsFilters(include_flagged=include_flagged)
        expected = 2 + int(include_flagged)
        heatmap = await analytics.sentiment_by_category(tenant_id=tid, filters=filters)
        assert set(heatmap.categories) == {"kargo", "diger"}
        assert sum(heatmap.totals_by_category) == expected
        journey = await analytics.journey_distribution(tenant_id=tid, filters=filters)
        assert journey.total == expected
        assert all(not stage.total for stage in journey.stages if stage.stage == "ayrilma")
        comparison = await analytics.period_comparison(
            tenant_id=tid,
            a_from=today,
            a_to=today,
            b_from=today - timedelta(days=1),
            b_to=today - timedelta(days=1),
            include_flagged=include_flagged,
        )
        assert comparison.period_a.category_counts == {"kargo": expected - 1, "diger": 1}
        assert comparison.period_a.nps.score == 100
        assert comparison.period_b.total_reviews == 0
        report = ReportService(db, AuditService(db), ReportSettings())
        estimate = await report.estimate_rows(
            tenant_id=tid,
            report_type=ReportType.REVIEWS_ONLY,
            filters=ReportFilters(include_flagged=include_flagged),
        )
        assert estimate.review_rows == expected

        # Fixed clean-only endpoints deliberately have no include_flagged switch.
        picks = await pick_top_categories(db, tid, date_from=None, date_to=None, limit=10)
        assert [(p.primary_category_code, p.negative_count) for p in picks] == [("kargo", 1)]
        scoped = _make_scoped(None, None, None)
        assert (await _sentiment_totals(db, tid, scoped))["total"] == 2
        top = await _top_problems(db, tid, total_negative=2, scoped=scoped)
        assert [(item.code, item.count, item.share_pct) for item in top] == [("kargo", 1, 50)]
        stats = await ExecutiveBriefingService(db, tid, None)._compute_stats(today, today, None)
        assert stats.total_reviews == stats.nps_bearing_count == 2
        assert stats.nps_score == 100
        assert [category["count"] for category in stats.top_categories] == [1]
        signals = await review_signals(db, tid)
        assert set(signals) == {"customer"}
        assert signals["customer"].total == 2
        candidates = await list_candidates(
            db, tid, when - timedelta(days=1), when + timedelta(days=1), 1, 10, True
        )
        assert candidates["total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("super_admin", [False, True])
async def test_employee_archive_is_opt_in_and_scoped(
    e2e_seed: E2ESeed, batch_client: TestClient, admin_session: AsyncSession, super_admin: bool
) -> None:
    alice, bob = e2e_seed.alice, e2e_seed.bob
    tid, other = e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id
    job_id = await _seed_completed_job(
        admin_session, tenant_id=tid, triggered_by_user_id=alice.user_id
    )
    other_job_id = await _seed_completed_job(
        admin_session, tenant_id=other, triggered_by_user_id=bob.user_id
    )
    async with admin_session.begin():
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job is not None
        job.quality_summary = {
            "assessment": "Previously visible text",
            "model_provider": "fixture",
            "model_name": "fixture",
            "generated_at": datetime.now(UTC).isoformat(),
        }
        job.quality_meaningless_rows = 1
        if super_admin:
            await admin_session.execute(
                update(User).where(User.id == bob.user_id).values(is_super_admin=True)
            )
        ids: dict[UUID, UUID] = {}
        for tenant in (tid, other):
            row = await _insert_review(
                admin_session,
                tenant_id=tenant,
                text_value="Vardiya ücretimiz ne zaman ödenecek?",
                quality_flag="employee",
                content_type="question",
                entered_by="staff",
            )
            row.batch_job_id = job_id if tenant == tid else other_job_id
            row.employee_voice = True
            ids[tenant] = row.id
        duplicate = await _insert_review(
            admin_session,
            tenant_id=tid,
            text_value="Vardiya ücretimiz ne zaman ödenecek?",
            quality_flag="duplicate",
        )
        duplicate.employee_voice = True
        await _insert_review(admin_session, tenant_id=tid, text_value="Müşteri yorumu")

    actor = bob if super_admin else alice
    token = login_token(batch_client, actor.email, actor.password, tid)
    headers = {"Authorization": f"Bearer {token}"}
    for query in ("", "?include_flagged=true", "?include_flagged=false"):
        body = batch_client.get(ARCHIVE + query, headers=headers).json()
        assert [item["text"] for item in body["items"]] == ["Müşteri yorumu"]
    explicit = batch_client.get(ARCHIVE + "?quality_flags=employee", headers=headers)
    assert [item["id"] for item in explicit.json()["items"]] == [str(ids[tid])]
    assert explicit.json()["items"][0]["is_employee"] is True
    assert (
        batch_client.get(ARCHIVE + "?quality_flags=duplicate", headers=headers).json()["total"] == 0
    )
    assert batch_client.get(f"{ARCHIVE}/{ids[tid]}", headers=headers).status_code == 200
    assert batch_client.get(f"{ARCHIVE}/{ids[other]}", headers=headers).status_code == 404
    assert (
        batch_client.post(f"{ARCHIVE}/{ids[tid]}/create-ticket", headers=headers).status_code == 404
    )
    summary = batch_client.get(ARCHIVE + "/summary?quality_flags=employee", headers=headers).json()
    assert summary["total"] == 0 and not summary["top_questions"]
    report = batch_client.get(
        f"/tenants/me/analyze/batch/{job_id}/quality-report", headers=headers
    ).json()
    assert report["counts"]["employee"] == 1
    assert report["counts"]["meaningless"] == 0
    assert report["summary"] is None
    assert not report["entered_by_breakdown"]

    if not super_admin:
        # Bob is an analyst in Acme and a viewer in Beta.
        for tenant, job_id_for_role in ((tid, job_id), (other, other_job_id)):
            token = login_token(batch_client, bob.email, bob.password, tenant)
            restricted = {"Authorization": f"Bearer {token}"}
            for path in (ARCHIVE, ARCHIVE + "/summary"):
                r = batch_client.get(
                    path + "?quality_flags=duplicate,%20employee", headers=restricted
                )
                assert r.status_code == 403
            url = f"{ARCHIVE}/{ids[tenant]}"
            assert batch_client.get(url, headers=restricted).status_code == 404
            assert batch_client.post(url + "/mark-customer", headers=restricted).status_code == 403
            quality = batch_client.get(
                f"/tenants/me/analyze/batch/{job_id_for_role}/quality-report", headers=restricted
            )
            assert quality.status_code == 200, quality.text
            assert "employee" not in quality.json()["counts"]

    foreign = batch_client.post(f"{ARCHIVE}/{ids[other]}/mark-customer", headers=headers)
    assert foreign.status_code == 404
    url = f"{ARCHIVE}/{ids[tid]}"
    blocked = batch_client.post(url + "/reanalyze", headers=headers)
    assert blocked.status_code == 409 and "Çalışan" in blocked.json()["detail"]
    changed = batch_client.post(url + "/mark-customer", headers=headers)
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"review_id": str(ids[tid]), "quality_flag": None}
    assert batch_client.post(url + "/mark-customer", headers=headers).status_code == 404
    assert (
        batch_client.get(ARCHIVE + "?quality_flags=employee", headers=headers).json()["total"] == 0
    )
    assert batch_client.get(ARCHIVE + "/summary", headers=headers).json()["total"] == 2
    report = batch_client.get(
        f"/tenants/me/analyze/batch/{job_id}/quality-report", headers=headers
    ).json()
    assert report["counts"]["employee"] == report["counts"]["meaningless"] == 0
    assert report["summary"] is None
    async with admin_session.begin():
        audit = (
            await admin_session.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tid,
                    AuditLog.resource_id == ids[tid],
                    AuditLog.action == "review.mark_customer",
                )
            )
        ).one()
        assert audit.actor_user_id == actor.user_id
        assert audit.details == {"old_quality_flag": "employee", "quality_flag": None}


@pytest.mark.asyncio
async def test_archived_category_labels_stay_scoped_in_distribution_and_export(
    e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    tid = e2e_seed.acme_tenant_id
    async with admin_session.begin():
        category = Category(tenant_id=tid, code="yerel", label_tr="Eski ad")
        admin_session.add_all(
            [
                category,
                Category(tenant_id=e2e_seed.beta_tenant_id, code="yerel", label_tr="Başka Kurum"),
            ]
        )
        row = await _insert_review(
            admin_session, tenant_id=tid, text_value="Hizmet çok iyi.", category="yerel"
        )
        category.deleted_at = datetime.now(UTC)
        category.is_active = False
        await admin_session.flush()
        distribution = await AnalyticsService(admin_session).category_distribution(
            tenant_id=tid, filters=AnalyticsFilters()
        )
        assert [(item.category_label_tr, item.count) for item in distribution.data] == [
            ("Eski ad", 1)
        ]
        reviews, _, labels = await _fetch_rows(
            service=ReportService(admin_session, AuditService(admin_session), ReportSettings()),
            session=admin_session,
            tenant_id=tid,
            report_type=ReportType.REVIEWS_ONLY,
            filters=ReportFilters(),
        )
        assert [review.id for review in reviews] == [row.id]
        assert labels[row.primary_category] == "Eski ad"


@pytest.mark.asyncio
async def test_questions_rank_categories_before_limiting_examples(
    batch_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    alice = e2e_seed.alice
    tid = e2e_seed.acme_tenant_id
    async with admin_session.begin():
        for tenant, label in ((tid, "Yerel"), (e2e_seed.beta_tenant_id, "Başka Kurum")):
            admin_session.add(Category(tenant_id=tenant, code="yerel", label_tr=label))
            admin_session.add(
                CategoryTaxonomy(
                    tenant_id=tenant,
                    code="detay",
                    primary_category_code="yerel",
                    label_tr=label + " alt",
                )
            )
        for index, frequency in enumerate((4, 3, 2, 1)):
            for _ in range(frequency):
                row = await _insert_review(
                    admin_session,
                    tenant_id=tid,
                    text_value=f"Seçenek {index} nerede?",
                    category="yerel",
                    content_type="question",
                )
                row.company_perspective_code = "detay"
        for code in ("diger", "kargo", "faturalama", "siparis_sureci", "teknik_destek"):
            await _insert_review(
                admin_session,
                tenant_id=tid,
                text_value="Seçenek 0 nerede?",
                category=code,
                content_type="question",
            )
        await _insert_review(
            admin_session,
            tenant_id=tid,
            text_value="Ücret ne zaman ödenir?",
            category="yerel",
            content_type="question",
            quality_flag="employee",
        )
        await _insert_review(
            admin_session,
            tenant_id=e2e_seed.beta_tenant_id,
            text_value="Seçenek 0 nerede?",
            category="yerel",
            content_type="question",
        )

    token = login_token(batch_client, alice.email, alice.password, tid)
    headers = {"Authorization": f"Bearer {token}"}
    body = batch_client.get(ARCHIVE + "/summary", headers=headers).json()
    assert body["question_count"] == 15
    groups = body["top_questions"]
    assert [g["category_code"] for g in groups] == [
        "yerel",
        "diger",
        "faturalama",
        "kargo",
        "siparis_sureci",
    ]
    assert groups[0]["category_label"] == "Yerel"
    assert groups[0]["count"] == 10
    assert groups[0]["questions"] == [
        {"text": f"Seçenek {i} nerede?", "count": 4 - i, "subcategory_label": "Yerel alt"}
        for i in range(3)
    ]
    assert groups[1]["category_label"] == "Diğer"
    assert groups[1]["questions"][0]["count"] == 1
    narrowed = batch_client.get(
        ARCHIVE + "?content_types=question&primary_categories=yerel", headers=headers
    ).json()
    assert narrowed["total"] == groups[0]["count"]
