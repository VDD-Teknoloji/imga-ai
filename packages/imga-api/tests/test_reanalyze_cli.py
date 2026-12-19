"""Re-analysis CLI against PostgreSQL. Only the queue is mocked."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import AnalyzeBatchJob, AuditLog, BatchJobStatus, DecisionAuditLog, Tenant, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from imga_api.cli import reanalyze as cli
from tests.batch_helpers import login_token
from tests.conftest import E2ESeed
from tests.test_batch_quality_report import _seed_completed_job
from tests.test_reviews_summary import _insert_review

pytestmark = pytest.mark.usefixtures("_e2e_env")


async def _invoke(engine: AsyncEngine, *args: str) -> int:
    parsed = cli.build_parser().parse_args(args)
    async with create_session_factory(engine)() as db:
        return await cli.execute(db, parsed)


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    broker = AsyncMock()
    broker.enqueue_job.return_value = SimpleNamespace(job_id="worker-id")
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=broker))
    return broker


async def test_rejected_actors_leave_no_job_or_audit(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    e2e_seed: E2ESeed,
    pool: AsyncMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tid, other = e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id
    async with admin_session.begin():
        acme = await admin_session.get(Tenant, tid)
        beta = await admin_session.get(Tenant, other)
        alice = await admin_session.get(User, e2e_seed.alice.user_id)
        bob = await admin_session.get(User, e2e_seed.bob.user_id)
        assert acme and beta and alice and bob
        for tenant_id in (tid, other):
            await set_current_tenant(admin_session, tenant_id)
            await _insert_review(admin_session, tenant_id=tenant_id, text_value="Review")

    async def rejected(slug: str, email: str) -> None:
        args = ("start", "--tenant-slug", slug, "--actor-email", email)
        assert await _invoke(admin_engine, *args) == 1
        output = capsys.readouterr()
        assert not output.out and "admin_required" in output.err
        assert email not in output.err

    await rejected(acme.slug, f"{uuid4().hex}@example.invalid")
    await rejected(acme.slug, bob.email)  # Analyst.
    await rejected(beta.slug, bob.email)  # Viewer.
    await rejected(beta.slug, alice.email)  # Admin of another Kurum.
    async with admin_session.begin():
        alice.is_active = False
        bob.is_super_admin = True
        bob.is_active = False
    await rejected(acme.slug, alice.email)
    await rejected(beta.slug, bob.email)
    async with admin_session.begin():
        bob.is_active = True
        bob.deleted_at = datetime.now(UTC)
    await rejected(beta.slug, bob.email)
    pool.enqueue_job.assert_not_awaited()
    async with admin_session.begin():
        for tenant_id in (tid, other):
            await set_current_tenant(admin_session, tenant_id)
            assert not await admin_session.scalar(
                select(AnalyzeBatchJob.id).where(AnalyzeBatchJob.tenant_id == tenant_id)
            )
            assert not await admin_session.scalar(
                select(AuditLog.id).where(
                    AuditLog.tenant_id == tenant_id, AuditLog.action == "batch.created"
                )
            )
            assert not await admin_session.scalar(
                select(DecisionAuditLog.id).where(
                    DecisionAuditLog.tenant_id == tenant_id,
                    DecisionAuditLog.decision_type == "reanalysis_started",
                )
            )


async def test_competing_starts_share_one_job_and_both_audits_with_http(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    batch_client: TestClient,
    pool: AsyncMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    user, tid, password = manual_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        await _insert_review(admin_session, tenant_id=tid, text_value="Kargom nerede?")
        await _insert_review(
            admin_session, tenant_id=tid, text_value="Vardiya ücreti", quality_flag="employee"
        )
        corrected = await _insert_review(admin_session, tenant_id=tid, text_value="Ürün")
        corrected.overrides_applied = [{"layer": "user_correction"}]

    args = ("start", "--tenant-slug", tenant.slug, "--actor-email", user.email.upper())
    results = await asyncio.gather(_invoke(admin_engine, *args), _invoke(admin_engine, *args))
    assert sorted(results) == [0, 3]
    output = capsys.readouterr()
    assert "already_running" in output.err
    job_id = UUID(output.out.strip().removeprefix("job_id="))
    pool.enqueue_job.assert_awaited_once_with(
        "process_reanalysis_task",
        str(job_id),
        str(tid),
        _job_id=f"reanalyze:{job_id}",
        _queue_name="imga-batch",
    )
    token = login_token(batch_client, user.email, password, tid)
    headers = {"Authorization": f"Bearer {token}"}
    url = "/tenants/me/reviews/reanalyze-all"
    assert batch_client.post(url, headers=headers).status_code == 409

    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        jobs = select(AnalyzeBatchJob).where(AnalyzeBatchJob.tenant_id == tid)
        job = (await admin_session.scalars(jobs)).one()
        assert job.id == job_id and job.triggered_by_user_id == user.id
        assert job.file_path == "reanalysis:all" and job.status == BatchJobStatus.QUEUED
        assert job.total_rows == 1 and not job.auto_create_tickets
        assert job.worker_job_id == "worker-id" and job.queued_at is not None
        audit = select(AuditLog).where(
            AuditLog.tenant_id == tid, AuditLog.action == "batch.created"
        )
        event = (await admin_session.scalars(audit)).one()
        assert event.resource_id == job_id and event.actor_user_id == user.id
        decisions = select(DecisionAuditLog).where(
            DecisionAuditLog.tenant_id == tid,
            DecisionAuditLog.decision_type == "reanalysis_started",
        )
        decision = (await admin_session.scalars(decisions)).one()
        assert decision.related_entity_id == job_id and decision.actor_user_id == user.id
        assert decision.payload == {"scope": "all", "row_count": 1}
        job.status = BatchJobStatus.PROCESSING
        job.started_at = datetime.now(UTC)

    assert await _invoke(admin_engine, *args) == 3
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        job.status = BatchJobStatus.COMPLETED
        job.processed_rows = job.succeeded_rows = job.total_rows
        job.completed_at = datetime.now(UTC)
    started = batch_client.post(url, headers=headers)
    assert started.status_code == 201, started.text
    assert await _invoke(admin_engine, *args) == 3
    pool.enqueue_job.assert_awaited_once()
    capsys.readouterr()
    assert await _invoke(admin_engine, "status", "--tenant-slug", tenant.slug) == 0
    assert f"job_id={started.json()['job_id']}" in capsys.readouterr().out


async def test_super_admin_start_and_status_are_scoped_to_one_kurum(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    e2e_seed: E2ESeed,
    pool: AsyncMock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tid, other = e2e_seed.beta_tenant_id, e2e_seed.acme_tenant_id
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        foreign = await admin_session.get(Tenant, other)
        actor = await admin_session.get(User, e2e_seed.alice.user_id)
        assert tenant and foreign and actor
        actor.is_super_admin = True  # Alice has no membership in Beta.
        for tenant_id in (tid, other):
            await set_current_tenant(admin_session, tenant_id)
            await _insert_review(admin_session, tenant_id=tenant_id, text_value="Review")

    by_actor = ("--actor-email", actor.email)
    assert await _invoke(admin_engine, "start", "--tenant-slug", tenant.slug, *by_actor) == 0
    job_id = UUID(capsys.readouterr().out.strip().removeprefix("job_id="))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job and job.triggered_by_user_id == actor.id
        assert job.tenant_id == tid and job.total_rows == 1
        job.status = BatchJobStatus.PROCESSING
        job.started_at = datetime.now(UTC)
        job.processed_rows = job.failed_rows = 1
        job.last_error = "do-not-print"

    # A newer upload and another Kurum's newer re-analysis must not win.
    await _seed_completed_job(admin_session, tenant_id=tid, triggered_by_user_id=actor.id)
    assert await _invoke(admin_engine, "start", "--tenant-slug", foreign.slug, *by_actor) == 0
    assert pool.enqueue_job.await_count == 2
    capsys.readouterr()
    assert await _invoke(admin_engine, "status", "--tenant-slug", tenant.slug) == 0
    assert capsys.readouterr().out.split() == [
        f"job_id={job_id}",
        "status=processing",
        "processed=1",
        "total=1",
        "failed=1",
    ]
    assert await _invoke(admin_engine, "status", "--tenant-slug", f"test-{uuid4().hex}") == 1
    assert "tenant_not_found" in capsys.readouterr().err


async def test_summary_counts_visible_rows_by_code_only(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    e2e_seed: E2ESeed,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tid, other = e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id
    support = "musteri_hizmetleri"
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        for tenant_id, category, subcategory, flag, content_type, hidden in (
            (tid, support, "general_other", None, "question", False),
            (tid, support, "other", None, None, False),
            (tid, "diger", "general_other", "duplicate", "question", False),
            (tid, "diger", None, "employee", None, False),
            (tid, support, "general_other", "employee", "question", True),
            (other, support, "general_other", "employee", "question", False),
        ):
            await set_current_tenant(admin_session, tenant_id)
            review = await _insert_review(
                admin_session,
                tenant_id=tenant_id,
                text_value="Private review text",
                category=category,
                quality_flag=flag,
                content_type=content_type,
            )
            review.company_perspective_code = subcategory
            review.employee_voice = flag == "employee"
            if hidden:
                review.deleted_at = datetime.now(UTC)
            await admin_session.flush()

    assert await _invoke(admin_engine, "summary", "--tenant-slug", tenant.slug) == 0
    assert sorted(capsys.readouterr().out.splitlines()) == [
        "category=diger count=2",
        "category=musteri_hizmetleri count=2",
        "employee=1",
        "musteri_hizmetleri.general_other=1",
        "question=2",
    ]
