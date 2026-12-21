"""Reversible upload removal for operators using an admin session."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from imga_db.models import AnalyzeBatchJob, BatchJobStatus, Review
from pydantic import BaseModel
from sqlalchemy import case, func, literal, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchJobNotFoundError
from imga_api.services.x_authors import commit_review_changes
from imga_api.services.x_reviews import lock_x_reviews

_TERMINAL = {BatchJobStatus.COMPLETED, BatchJobStatus.FAILED, BatchJobStatus.CANCELLED}
_MARKER = "removed_with_batch"


class BatchConflictError(Exception):
    pass


class BatchSummary(BaseModel):
    id: UUID
    file_name: str
    total_rows: int
    succeeded_rows: int
    created_at: datetime
    status: BatchJobStatus
    deleted_at: datetime | None


class BatchChange(BaseModel):
    removed: int = 0
    moved: int = 0
    target: UUID | None = None
    restored: int = 0
    moved_rows_stay_moved: bool = True


async def list_batches(session: AsyncSession, tenant_id: UUID) -> list[BatchSummary]:
    job = AnalyzeBatchJob
    rows = await session.execute(
        select(
            job.id,
            job.file_name,
            job.total_rows,
            job.succeeded_rows,
            job.created_at,
            job.status,
            job.deleted_at,
        )
        .where(job.tenant_id == tenant_id)
        .order_by(job.created_at.desc(), job.id.desc())
    )
    return [BatchSummary.model_validate(row) for row in rows.mappings()]


async def _locked_batch(
    session: AsyncSession, tenant_id: UUID, batch_id: UUID, *, removed: bool = False
) -> AnalyzeBatchJob:
    job = await session.scalar(
        select(AnalyzeBatchJob)
        .where(AnalyzeBatchJob.tenant_id == tenant_id, AnalyzeBatchJob.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:
        raise BatchJobNotFoundError("batch_not_found")
    if job.status not in _TERMINAL or (job.deleted_at is not None) != removed:
        raise BatchConflictError("batch_state_conflict")
    return job


async def _record(
    session: AsyncSession, job: AnalyzeBatchJob, actor_id: UUID, action: str, result: BatchChange
) -> BatchChange:
    await AuditService(session).log(
        action=action,
        resource_type="batch_job",
        resource_id=job.id,
        tenant_id=job.tenant_id,
        actor_user_id=actor_id,
        details=result.model_dump(mode="json"),
    )
    await commit_review_changes(session, job.tenant_id)
    return result


async def remove_batch(
    session: AsyncSession,
    tenant_id: UUID,
    batch_id: UUID,
    actor_id: UUID,
    *,
    move_from: datetime | None = None,
    move_into: UUID | None = None,
) -> BatchChange:
    if (move_from is None) != (move_into is None) or move_into == batch_id:
        raise BatchConflictError("invalid_batch_move")

    # Serialize with author hides, imports and other moves before locking either job.
    await lock_x_reviews(session, tenant_id)
    job = await _locked_batch(session, tenant_id, batch_id)
    now = datetime.now(UTC)
    visible = update(Review).where(
        Review.tenant_id == tenant_id, Review.batch_job_id == batch_id, Review.deleted_at.is_(None)
    )
    moved = 0
    if move_into is not None and move_from is not None:
        target = await _locked_batch(session, tenant_id, move_into)
        meta = target.import_meta or {}
        previous = meta.get("moved_in", [])
        if not isinstance(previous, list):
            raise BatchConflictError("invalid_move_history")
        cutoff = move_from if move_from.tzinfo else move_from.replace(tzinfo=UTC)
        transfer = await session.execute(
            visible.where(Review.review_date >= cutoff).values(batch_job_id=move_into)
        )
        moved = transfer.rowcount
        target.total_rows += moved
        target.succeeded_rows += moved
        entry = {
            "source_batch_id": str(batch_id),
            "count": moved,
            "moved_at": now.isoformat(),
            "actor_id": str(actor_id),
        }
        target.import_meta = {**meta, "moved_in": [*previous, entry]}

    # JSON null and SQL NULL both occur on older uploads.
    metadata = case(
        (func.jsonb_typeof(Review.source_meta) == "object", Review.source_meta),
        else_=literal({}, type_=JSONB),
    )
    hidden = await session.execute(
        visible.values(
            deleted_at=now,
            source_meta=metadata.op("||")(literal({_MARKER: str(batch_id)}, type_=JSONB)),
        )
    )
    job.deleted_at = now
    job.deleted_by_user_id = actor_id
    result = BatchChange(removed=hidden.rowcount, moved=moved, target=move_into)
    return await _record(session, job, actor_id, "batch.removed", result)


async def restore_batch(
    session: AsyncSession, tenant_id: UUID, batch_id: UUID, actor_id: UUID
) -> BatchChange:
    await lock_x_reviews(session, tenant_id)
    job = await _locked_batch(session, tenant_id, batch_id, removed=True)
    restored = await session.execute(
        update(Review)
        .where(
            Review.tenant_id == tenant_id,
            Review.batch_job_id == batch_id,
            Review.deleted_at == job.deleted_at,
            Review.source_meta[_MARKER].astext == str(batch_id),
        )
        .values(deleted_at=None, source_meta=Review.source_meta.op("-")(_MARKER))
    )
    job.deleted_at = None
    job.deleted_by_user_id = None
    return await _record(
        session, job, actor_id, "batch.restored", BatchChange(restored=restored.rowcount)
    )
