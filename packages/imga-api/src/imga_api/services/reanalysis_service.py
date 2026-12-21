"""Start and observe re-analysis from HTTP handlers and the operator CLI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from arq.connections import ArqRedis
from imga_db import set_current_tenant
from imga_db.models import AnalyzeBatchJob, BatchJobStatus, Review
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.decision_audit_service import (
    DECISION_REANALYSIS_STARTED,
    DecisionAuditService,
)
from imga_api.workers import reanalyzer
from imga_api.workers.scheduler import enqueue_reanalysis_job


class ReanalysisActiveError(Exception):
    """Another re-analysis is queued or processing in this Kurum."""


async def lock_for_start(db: AsyncSession, tenant_id: UUID) -> None:
    # The worker's asyncio lock cannot serialize submissions from separate
    # processes. Hold this lock until the new job (or retry) is committed.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"reanalysis:{tenant_id}"},
    )
    active = await db.scalar(
        select(AnalyzeBatchJob.id)
        .where(
            AnalyzeBatchJob.tenant_id == tenant_id,
            AnalyzeBatchJob.file_path.startswith(reanalyzer.REANALYSIS_PATH_PREFIX),
            AnalyzeBatchJob.status.in_((BatchJobStatus.QUEUED, BatchJobStatus.PROCESSING)),
        )
        .limit(1)
    )
    if active is not None:
        raise ReanalysisActiveError("Bu kurum için sırada veya devam eden bir yeniden analiz var.")


async def create_run(
    db: AsyncSession,
    tenant_id: UUID,
    actor_user_id: UUID,
    *,
    source_batch_job_id: UUID | None = None,
    review_id: UUID | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> UUID:
    """Create the job and both audit entries in the caller's transaction."""
    await lock_for_start(db, tenant_id)
    job = await reanalyzer.create_reanalysis_job(
        db,
        AuditService(db),
        tenant_id=tenant_id,
        triggered_by_user_id=actor_user_id,
        source_batch_job_id=source_batch_job_id,
        review_id=review_id,
        ip_address=ip_address,
    )
    job_id: UUID = job.id
    # As before, the decision timeline records whole-Kurum and single-review runs.
    if source_batch_job_id is None:
        payload = {"scope": "all", "row_count": job.total_rows}
        if review_id is not None:
            payload.update(scope="review", review_id=str(review_id))
        await DecisionAuditService(db).record_decision(
            tenant_id=tenant_id,
            decision_type=DECISION_REANALYSIS_STARTED,
            related_entity_type="batch_job",
            related_entity_id=job_id,
            actor_user_id=actor_user_id,
            payload=payload,
            request_id=request_id,
        )
    return job_id


async def fail_dispatch(db: AsyncSession, tenant_id: UUID, job_id: UUID) -> None:
    """A failed local launch must not leave the Kurum blocked by a queued job."""
    async with db.begin():
        await set_current_tenant(db, tenant_id)
        await BatchAnalyzeService(db, AuditService(db)).mark_failed(
            job_id, reason="Yeniden analiz işçisi başlatılamadı."
        )


async def dispatch(
    db: AsyncSession,
    tenant_id: UUID,
    job_id: UUID,
    pool: ArqRedis | None,
    schedule_local: Callable[[UUID], None],
    *,
    attempt: int = 0,
) -> None:
    """Dispatch only after commit so a worker can immediately claim the job."""
    try:
        worker_job_id, queued_at = await enqueue_reanalysis_job(
            pool, schedule_local, job_id=job_id, tenant_id=tenant_id, attempt=attempt
        )
    except Exception:
        await fail_dispatch(db, tenant_id, job_id)
        raise
    if worker_job_id is not None or queued_at is not None:
        async with db.begin():
            await set_current_tenant(db, tenant_id)
            await db.execute(
                update(AnalyzeBatchJob)
                .where(AnalyzeBatchJob.tenant_id == tenant_id, AnalyzeBatchJob.id == job_id)
                .values(worker_job_id=worker_job_id, queued_at=queued_at)
            )


@dataclass(frozen=True)
class RunProgress:
    job_id: UUID
    status: BatchJobStatus
    processed: int
    total: int
    failed: int


async def latest_run(
    db: AsyncSession, tenant_id: UUID, *, job_id: UUID | None = None
) -> RunProgress | None:
    # Select counters directly so polling never reuses a cached ORM instance.
    job = AnalyzeBatchJob
    query = select(job.id, job.status, job.processed_rows, job.total_rows, job.failed_rows).where(
        job.tenant_id == tenant_id,
        job.deleted_at.is_(None),
        job.file_path.startswith(reanalyzer.REANALYSIS_PATH_PREFIX),
    )
    if job_id is not None:
        query = query.where(job.id == job_id)
    row = (
        await db.execute(query.order_by(job.created_at.desc(), job.id.desc()).limit(1))
    ).one_or_none()
    if row is None:
        return None
    return RunProgress(
        row.id, BatchJobStatus(row.status), row.processed_rows, row.total_rows, row.failed_rows
    )


@dataclass(frozen=True)
class ReviewCounts:
    categories: dict[str, int]
    employee: int
    question: int
    general_other: int


async def summary(db: AsyncSession, tenant_id: UUID) -> ReviewCounts:
    """Operator inventory of all visible rows, including flags, in a single snapshot."""
    rows = await db.execute(
        select(
            Review.primary_category,
            func.count(),
            func.count().filter(Review.quality_flag == "employee"),
            func.count().filter(Review.content_type == "question"),
            func.count().filter(
                Review.primary_category == "musteri_hizmetleri",
                Review.company_perspective_code == "general_other",
            ),
        )
        .where(Review.tenant_id == tenant_id, Review.deleted_at.is_(None))
        .group_by(Review.primary_category)
        .order_by(Review.primary_category)
    )
    categories: dict[str, int] = {}
    employee = question = general_other = 0
    for code, count, staff, questions, other in rows:
        categories[code] = count
        employee += staff
        question += questions
        general_other += other
    return ReviewCounts(categories, employee, question, general_other)
