import asyncio
from collections.abc import Awaitable
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from imga_db.models import (
    AnalyzeBatchJob,
    BatchJobStatus,
    DataConnection,
    DataSourceRecord,
    DataSyncRun,
    Review,
    ReviewDecision,
)
from sqlalchemy import String, any_, bindparam, delete, func, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.internal_connector import scan_floor
from imga_api.services.review_service import ReviewBridgeResult
from imga_api.workers.file_parser import ParsedRow, iter_rows


async def written_connector_ids(
    db: AsyncSession, tenant_id: UUID, connection_id: UUID, rows: list[ParsedRow]
) -> set[str | None]:
    ids = [row.external_id for row in rows if row.external_id is not None]
    return set(
        await db.scalars(
            select(Review.external_id).where(
                Review.tenant_id == tenant_id,
                Review.connection_id == connection_id,
                Review.external_id == any_(bindparam("ids", ids, type_=ARRAY(String))),
            )
        )
    )


def _source_id_conflict(error: IntegrityError) -> bool:
    cause = error.orig.__cause__ if error.orig is not None else None
    return (
        getattr(cause, "sqlstate", None) == "23505"
        and getattr(cause, "constraint_name", None) == "uq_reviews_connection_external"
    )


async def insert_connector_review(db: AsyncSession, review: Review) -> bool:
    try:
        async with db.begin_nested():
            db.add(review)
    except IntegrityError as exc:
        if not _source_id_conflict(exc):
            raise
        return False
    return True


async def create_connector_review(
    db: AsyncSession, row: ParsedRow, create: Awaitable[ReviewBridgeResult]
) -> ReviewBridgeResult | None:
    try:
        async with db.begin_nested():
            result = await create
            # The bridge creates its ticket and audit entries before attaching the source identity.
            await db.execute(
                update(Review).where(Review.id == result.review_id).values(**row.connector_fields)
            )
    except IntegrityError as exc:
        if not _source_id_conflict(exc):
            raise
        return None
    return result


async def release_unreviewed(db: AsyncSession, job: AnalyzeBatchJob) -> None:
    connection = await db.scalar(
        select(DataConnection)
        .where(DataConnection.tenant_id == job.tenant_id, DataConnection.id == job.connection_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    run = await db.scalar(
        select(DataSyncRun)
        .where(
            DataSyncRun.batch_job_id == job.id,
            DataSyncRun.tenant_id == job.tenant_id,
            DataSyncRun.connection_id == job.connection_id,
        )
        .execution_options(populate_existing=True)
    )
    if connection is None or run is None:
        return
    has_review = (
        select(Review.id)
        .where(
            Review.tenant_id == DataSourceRecord.tenant_id,
            Review.connection_id == DataSourceRecord.connection_id,
            Review.external_id == DataSourceRecord.external_id,
        )
        .exists()
    )
    released = (
        delete(DataSourceRecord)
        .where(
            DataSourceRecord.tenant_id == job.tenant_id,
            DataSourceRecord.connection_id == job.connection_id,
            DataSourceRecord.run_id == run.id,
            ~has_review,
        )
        .returning(DataSourceRecord.record_kind)
        .cte("released")
    )
    missing = dict(
        (
            await db.execute(
                select(released.c.record_kind, func.count()).group_by(released.c.record_kind)
            )
        )
        .tuples()
        .all()
    )
    if job.status == BatchJobStatus.COMPLETED and not run.stats.get("unreviewed_kinds"):
        job.processed_rows = job.last_checkpoint_row = job.total_rows
        job.failed_rows = sum(missing.values())
        job.succeeded_rows = job.total_rows - job.failed_rows
        if missing:
            run.stats = {**run.stats, "partial": True, "unreviewed_kinds": sorted(missing)}
    if missing and connection.kind in ("messai", "asakai"):
        before = run.stats.get("cursor_before")
        if not isinstance(before, dict):
            before = {}
        lower = run.started_at - timedelta(days=int(str(run.stats["lookback_days"])))
        cursor = dict(connection.cursor)
        for kind in missing:
            floor = scan_floor(before.get(kind), lower)
            position = cursor.get(kind)
            if not isinstance(position, dict):
                position = {"ts": lower.isoformat(), "id": ""}
            pending = position.get("retry_from")
            if isinstance(pending, str):
                floor = min(floor, datetime.fromisoformat(pending))
            # Distinguish two releases at the same floor during an in-flight replay.
            cursor[kind] = {
                **position,
                "retry_from": floor.isoformat(),
                "retry_token": str(uuid4()),
            }
        connection.cursor = cursor
        return
    kinds = missing.keys() & {"questions", "claims"}
    if kinds:
        start = run.started_at - timedelta(days=int(str(run.stats["lookback_days"])))
        cursor = dict(connection.cursor)
        baseline = (
            connection.created_at
            if cursor
            else (connection.last_success_at or connection.created_at)
        )
        for kind in kinds:
            previous = cursor.get(kind)
            watermark = datetime.fromisoformat(previous) if isinstance(previous, str) else baseline
            cursor[kind] = min(watermark, start).isoformat()
        connection.cursor = cursor


async def reconcile_reviewed_rows(
    db: AsyncSession, job: AnalyzeBatchJob, path: Path
) -> set[str | None]:
    def read_ids() -> list[str | None]:
        return [
            row.external_id
            for row in iter_rows(path, text_column="yorum", import_profile="connector_v1")
        ]

    ids = await asyncio.to_thread(read_ids)
    matches = (
        await db.execute(
            select(Review.external_id, Review.batch_job_id, Review.decision).where(
                Review.tenant_id == job.tenant_id,
                Review.connection_id == job.connection_id,
                Review.connection_id.is_not(None),
                Review.external_id == any_(bindparam("ids", ids, type_=ARRAY(String))),
            )
        )
    ).all()
    existing = {row.external_id for row in matches}
    if existing or job.processed_rows:
        skipped = {
            row.external_id
            for row in matches
            if row.batch_job_id != job.id or row.decision == ReviewDecision.SKIPPED_DEDUP
        }
        await db.execute(
            update(AnalyzeBatchJob)
            .where(
                AnalyzeBatchJob.id == job.id, AnalyzeBatchJob.status == BatchJobStatus.PROCESSING
            )
            .values(
                processed_rows=len(existing),
                succeeded_rows=len(existing),
                failed_rows=0,
                duplicates_skipped=len(skipped),
                last_checkpoint_row=max(
                    (i for i, key in enumerate(ids, 1) if key in existing), default=0
                ),
            )
        )
    return existing
