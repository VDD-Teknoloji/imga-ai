from __future__ import annotations

import asyncio
import logging
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from itertools import islice
from pathlib import Path
from uuid import UUID, uuid4

from imga_db.models import AnalyzeBatchJob, DataConnection, DataSourceRecord, DataSyncRun
from sqlalchemy import event, func, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.connector_adapter import ConnectorResult
from imga_api.services.connector_page_store import ConnectorPageStore
from imga_api.services.customer_profiles import import_profiles
from imga_api.services.internal_connector import RECORD_STREAMS
from imga_api.services.source_record import SourceRecord, write_canonical_csv
from imga_api.services.trendyol_connection_lock import lock_trendyol_connection
from imga_api.services.trendyol_connector import AUTH_ERRORS, preferred_error
from imga_api.settings import BatchSettings

ACTIVE_STATES = ("queued", "fetching", "delivering")
LEASE = timedelta(minutes=30)
log = logging.getLogger(__name__)

# Keep the sync history, but offer a link only while its upload is visible.
visible_batch_id = (
    select(AnalyzeBatchJob.id)
    .where(
        AnalyzeBatchJob.tenant_id == DataSyncRun.tenant_id,
        AnalyzeBatchJob.id == DataSyncRun.batch_job_id,
        AnalyzeBatchJob.deleted_at.is_(None),
    )
    .correlate(DataSyncRun)
    .scalar_subquery()
)


class ConnectionMissingError(Exception):
    pass


class SyncBusyError(Exception):
    pass


async def active_run(db: AsyncSession, connection: DataConnection) -> DataSyncRun | None:
    rows = await db.scalars(
        select(DataSyncRun).where(
            DataSyncRun.tenant_id == connection.tenant_id,
            DataSyncRun.connection_id == connection.id,
            DataSyncRun.status.in_(ACTIVE_STATES),
        )
    )
    return rows.one_or_none()


async def new_run(
    db: AsyncSession,
    connection: DataConnection,
    trigger: str,
    user_id: UUID | None,
    *,
    kinds: list[str],
    lookback_days: int,
    auto_create_tickets: bool,
) -> DataSyncRun:
    now = datetime.now(UTC)
    run = DataSyncRun(
        tenant_id=connection.tenant_id,
        connection_id=connection.id,
        trigger=trigger,
        triggered_by_user_id=user_id,
        status="queued",
        started_at=now,
        stats={
            "kinds": list(dict.fromkeys(kinds)),
            "lookback_days": lookback_days,
            "auto_create_tickets": auto_create_tickets,
            "credential_version": connection.credential_version,
        },
    )
    db.add(run)
    connection.lease_until = now + LEASE
    if kinds != ["reviews"]:
        connection.last_sync_at = now
    await db.flush()
    return run


async def new_internal_run(
    db: AsyncSession, connection: DataConnection, trigger: str, user_id: UUID | None
) -> DataSyncRun:
    streams = connection.config.get("streams", list(RECORD_STREAMS[connection.kind]))
    if not isinstance(streams, list) or not all(isinstance(s, str) for s in streams):
        raise ValueError("invalid internal streams")
    return await new_run(
        db,
        connection,
        trigger,
        user_id,
        kinds=streams,
        lookback_days=int(str(connection.config.get("backfill_days", 365))),
        auto_create_tickets=False,
    )


async def apply_internal_result(
    db: AsyncSession,
    connection: DataConnection,
    run: DataSyncRun,
    result: ConnectorResult,
    before: dict[str, object],
) -> None:
    imported = 0
    if result.profiles:
        imported = await import_profiles(
            db, run.tenant_id, run.triggered_by_user_id, result.profiles, daily_snapshot=True
        )
    # An older batch can release records and request a replay while this fetch is in flight.
    cursor = dict(connection.cursor)
    for stream, position in result.cursors.items():
        if cursor.get(stream) == before.get(stream):
            cursor[stream] = position
    connection.cursor = cursor
    run.stats = {
        **run.stats,
        "cursor_before": before,
        "has_more": result.has_more,
        "profiles_fetched": len(result.profiles),
        "profiles_imported": imported,
    }


async def create_manual_run(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID,
    *,
    kinds: list[str],
    lookback_days: int,
    auto_create_tickets: bool,
    reviews: list[SourceRecord] | None = None,
    upload_dir: Path | None = None,
    expected_connection_id: UUID | None = None,
    expected_seller_id: str | None = None,
    max_rows: int = BatchSettings().max_rows,
    skipped_invalid: int = 0,
) -> DataSyncRun:
    await lock_trendyol_connection(db, tenant_id)
    connection = await db.scalar(
        select(DataConnection)
        .where(
            DataConnection.tenant_id == tenant_id,
            DataConnection.kind == "trendyol",
            DataConnection.secret_encrypted.is_not(None),
        )
        .with_for_update()
    )
    if expected_connection_id is not None and (
        connection is None
        or connection.id != expected_connection_id
        or connection.external_account_id != expected_seller_id
    ):
        raise SyncBusyError
    if connection is None:
        raise ConnectionMissingError
    if await active_run(db, connection) is not None:
        raise SyncBusyError
    run = await new_run(
        db,
        connection,
        "manual",
        user_id,
        kinds=kinds,
        lookback_days=lookback_days,
        auto_create_tickets=auto_create_tickets,
    )
    if reviews is not None:
        if upload_dir is None:
            raise ValueError("upload directory required")
        await stage_records(
            db,
            connection,
            run,
            reviews,
            upload_dir,
            partial=False,
            max_rows=max_rows,
            skipped_invalid=skipped_invalid,
        )
    return run


def _update_cursors(connection: DataConnection, run: DataSyncRun, kinds: list[str]) -> None:
    cursor = dict(connection.cursor)
    baseline = connection.last_success_at or connection.created_at
    days = int(str(run.stats["lookback_days"]))
    start = run.started_at - timedelta(days=days)
    errors = run.stats.get("errors")
    unreviewed = run.stats.get("unreviewed_kinds")
    for kind in ("questions", "claims"):
        value = cursor.get(kind)
        prior = datetime.fromisoformat(value) if isinstance(value, str) else baseline
        if kind in kinds and not (isinstance(unreviewed, list) and kind in unreviewed):
            if run.stats.get("truncated") or (isinstance(errors, dict) and kind in errors):
                if run.trigger != "schedule" or value is None:
                    prior = min(prior, start)
            elif start <= prior or days == 365:
                prior = run.started_at
        cursor[kind] = prior.isoformat()
    connection.cursor = cursor


def finish_run(
    connection: DataConnection, run: DataSyncRun, status: str, error: str | None = None
) -> None:
    now = datetime.now(UTC)
    kinds = run.stats.get("kinds", [])
    stored_errors = run.stats.get("errors")
    errors = stored_errors if isinstance(stored_errors, dict) else {}
    provider_error = preferred_error(errors.values()) if errors else None
    if provider_error:
        if status == "done":
            run.stats = {**run.stats, "partial": True}
        elif status == "empty":
            status = "failed"
        if error is None or error == "no_new_records" or error in errors.values():
            error = provider_error
    run.status = status
    run.error_code = error
    run.error_message = error
    run.finished_at = now
    if run.stats.get("credential_version") != connection.credential_version:
        return
    connection.lease_until = None
    if kinds == ["reviews"] or connection.status == "paused":
        return
    if connection.kind in ("messai", "asakai"):
        connection.last_error = error if status == "failed" else None
        connection.status = (
            "error" if error in ("source_not_configured", "source_tenant_not_found") else "active"
        )
        if status != "failed":
            connection.last_success_at = now
        if connection.sync_interval_minutes is not None:
            connection.next_sync_at = (
                now
                if run.stats.get("has_more") and status != "failed"
                else now + timedelta(minutes=connection.sync_interval_minutes)
            )
        return
    connection.last_error = provider_error or (error if status == "failed" else None)
    complete = (
        status != "failed" and not run.stats.get("partial") and not run.stats.get("truncated")
    )
    both_kinds = isinstance(kinds, list) and set(kinds) == {"questions", "claims"}
    if isinstance(kinds, list) and (
        complete or errors or run.stats.get("truncated") or run.stats.get("unreviewed_kinds")
    ):
        _update_cursors(connection, run, kinds)
    if complete:
        connection.last_success_at = now
    connection.status = (
        "error"
        if isinstance(kinds, list)
        and kinds
        and all(errors.get(kind) in AUTH_ERRORS for kind in kinds)
        else "active"
    )
    if connection.sync_interval_minutes is not None and (run.trigger == "schedule" or both_kinds):
        connection.next_sync_at = now + timedelta(minutes=connection.sync_interval_minutes)


async def known_record_ids(
    db: AsyncSession, tenant_id: UUID, connection_id: UUID, kind: str, ids: list[str]
) -> set[str]:
    return set(
        await db.scalars(
            select(DataSourceRecord.external_id).where(
                DataSourceRecord.tenant_id == tenant_id,
                DataSourceRecord.connection_id == connection_id,
                DataSourceRecord.record_kind == kind,
                DataSourceRecord.external_id.in_(ids),
            )
        )
    )


async def _reserve_oldest(
    db: AsyncSession,
    run: DataSyncRun,
    ordered: Iterator[SourceRecord],
    max_rows: int,
    path: Path,
) -> tuple[int, int, Counter[str]]:
    new_count = 0
    deferred = 0
    counts: Counter[str] = Counter()
    while True:
        remaining = max_rows - new_count
        records = list(islice(ordered, min(remaining, 500) if remaining > 0 else 500))
        if not records:
            break
        chunk = [(r.kind, r.external_id) for r in records]
        counts.update(r.kind for r in records)
        if remaining <= 0:
            existing = await db.scalar(
                select(func.count())
                .select_from(DataSourceRecord)
                .where(
                    DataSourceRecord.tenant_id == run.tenant_id,
                    DataSourceRecord.connection_id == run.connection_id,
                    tuple_(DataSourceRecord.record_kind, DataSourceRecord.external_id).in_(chunk),
                )
            )
            deferred += len(chunk) - (existing or 0)
            continue
        insert_rows = [
            {
                "tenant_id": run.tenant_id,
                "connection_id": run.connection_id,
                "run_id": run.id,
                "record_kind": kind,
                "external_id": external_id,
            }
            for kind, external_id in chunk
        ]
        stmt = (
            insert(DataSourceRecord)
            .values(insert_rows)
            .on_conflict_do_nothing(
                index_elements=["tenant_id", "connection_id", "record_kind", "external_id"]
            )
            .returning(DataSourceRecord.record_kind, DataSourceRecord.external_id)
        )
        accepted = set((await db.execute(stmt)).tuples())
        if accepted:
            fresh = [r for r in records if (r.kind, r.external_id) in accepted]
            await asyncio.to_thread(_write_csv, path, fresh, header=new_count == 0)
            new_count += len(fresh)
    return new_count, deferred, counts


def _write_csv(path: Path, records: list[SourceRecord], *, header: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w" if header else "a", encoding="utf-8", newline="") as stream:
        write_canonical_csv(stream, records, source=path.stem, header=header)


def _remove_on_rollback(db: AsyncSession, path: Path) -> None:
    transaction = db.sync_session.get_transaction()

    def discard(session: Session, previous: SessionTransaction) -> None:
        if previous is transaction:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                log.warning("Rolled-back connector file pending scheduled upload cleanup")

    event.listen(db.sync_session, "after_soft_rollback", discard)


async def stage_records(
    db: AsyncSession,
    connection: DataConnection,
    run: DataSyncRun,
    records: Sequence[SourceRecord] | ConnectorPageStore,
    upload_dir: Path,
    *,
    partial: bool,
    max_rows: int = BatchSettings().max_rows,
    errors: dict[str, str] | None = None,
    skipped_invalid: int = 0,
    known_counts: dict[str, int] | None = None,
) -> None:
    path = upload_dir / str(run.tenant_id) / str(uuid4()) / f"{connection.kind}.csv"
    if isinstance(records, ConnectorPageStore):
        ordered = records.ordered_records()
    else:
        unique: dict[tuple[str, str], SourceRecord] = {}
        for record in records:
            unique.setdefault((record.kind, record.external_id), record)
        ordered = iter(
            sorted(
                unique.values(),
                key=lambda r: (
                    r.occurred_at or datetime.min.replace(tzinfo=UTC),
                    r.kind,
                    r.external_id,
                ),
            )
        )
    _remove_on_rollback(db, path)
    try:
        new_count, deferred, counts = await _reserve_oldest(db, run, ordered, max_rows, path)
        if not isinstance(records, ConnectorPageStore):
            counts = Counter(r.kind for r in records)
        counts.update(known_counts or {})
        run.stats = {
            **run.stats,
            "fetched": dict(counts),
            "partial": partial,
            "errors": errors or {},
            "truncated": deferred > 0,
            "deferred_count": deferred,
            "skipped_invalid": skipped_invalid,
        }
        run.fetched_count = counts.total()
        run.new_count = new_count
        run.skipped_existing_count = run.fetched_count - new_count - deferred
        if not new_count:
            if run.stats.get("profiles_imported"):
                finish_run(connection, run, "done")
            else:
                finish_run(connection, run, "empty", "no_new_records")
            return
        batch = await BatchAnalyzeService(db, AuditService(db)).create_job(
            tenant_id=run.tenant_id,
            triggered_by_user_id=run.triggered_by_user_id,
            file_name=path.name,
            file_size_bytes=path.stat().st_size,
            file_path=str(path),
            text_column="yorum",
            date_column="tarih",
            source_column="kaynak",
            auto_create_tickets=run.stats["auto_create_tickets"] is True,
            total_rows=new_count,
            import_profile="connector_v1",
            connection_id=connection.id,
        )
    except Exception:
        path.unlink(missing_ok=True)
        raise
    run.batch_job_id = batch.id
    run.status = "delivering"
    connection.lease_until = None
