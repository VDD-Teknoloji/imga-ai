from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from imga_db.models import DataConnection, DataSyncRun, Tenant
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, require_super_admin
from imga_api.db_deps import get_admin_session
from imga_api.routes.trendyol_common import ErrorBody, RouteError, TrendyolRoute
from imga_api.services.connection_sync import active_run, finish_run, visible_batch_id
from imga_api.services.internal_connections import (
    Interval,
    SourceAccountConflictError,
    SourceConnectionInput,
    audit_connection,
    ensure_connection,
    lock_source_tenant,
    next_sync_at,
    queue_manual_sync,
    validate_streams,
)
from imga_api.services.internal_connector import RECORD_STREAMS
from imga_api.services.tenant_service import TenantNotFoundError
from imga_api.workers.connection_sync import dispatch_connection_run

router = APIRouter(
    prefix="/admin/tenants/{tenant_id}/data-connections",
    tags=["Admin: Data Connections"],
    route_class=TrendyolRoute,
    responses={422: {"model": ErrorBody}},
)
Admin = Annotated[CurrentUser, Depends(require_super_admin)]
Session = Annotated[AsyncSession, Depends(get_admin_session)]


class ConnectionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sync_interval_minutes: Interval | None = None
    status: Literal["active", "paused"] | None = None
    streams: list[str] | None = None


class RunSummary(BaseModel):
    job_id: UUID
    trigger: str
    status: str
    started_at: datetime
    finished_at: datetime | None
    fetched_count: int
    new_count: int
    skipped_existing_count: int
    profiles_fetched: int
    profiles_imported: int
    has_more: bool
    batch_job_id: UUID | None
    error_code: str | None


class ConnectionSummary(BaseModel):
    id: UUID
    tenant_id: UUID
    kind: str
    display_name: str
    external_account_id: str
    streams: list[str]
    backfill_days: int
    status: str
    sync_interval_minutes: int | None
    next_sync_at: datetime | None
    last_sync_at: datetime | None
    last_success_at: datetime | None
    last_error: str | None
    last_run: RunSummary | None


class RunAccepted(BaseModel):
    job_id: UUID


def _run(row: DataSyncRun, batch_id: UUID | None) -> RunSummary:
    fetched = row.stats.get("profiles_fetched")
    imported = row.stats.get("profiles_imported")
    return RunSummary(
        job_id=row.id,
        trigger=row.trigger,
        status=row.status,
        started_at=row.started_at,
        finished_at=row.finished_at,
        fetched_count=row.fetched_count,
        new_count=row.new_count,
        skipped_existing_count=row.skipped_existing_count,
        profiles_fetched=fetched if isinstance(fetched, int) else 0,
        profiles_imported=imported if isinstance(imported, int) else 0,
        has_more=row.stats.get("has_more") is True,
        batch_job_id=batch_id,
        error_code=row.error_code,
    )


def _summary(
    row: DataConnection, run: DataSyncRun | None = None, batch_id: UUID | None = None
) -> ConnectionSummary:
    streams = row.config.get("streams")
    days = row.config.get("backfill_days")
    return ConnectionSummary(
        id=row.id,
        tenant_id=row.tenant_id,
        kind=row.kind,
        display_name=row.display_name,
        external_account_id=row.external_account_id,
        streams=list(streams) if isinstance(streams, list) else list(RECORD_STREAMS[row.kind]),
        backfill_days=days if isinstance(days, int) else 365,
        status=row.status,
        sync_interval_minutes=row.sync_interval_minutes,
        next_sync_at=row.next_sync_at,
        last_sync_at=row.last_sync_at,
        last_success_at=row.last_success_at,
        last_error=row.last_error,
        last_run=_run(run, batch_id) if run else None,
    )


async def _require_tenant(db: AsyncSession, tenant_id: UUID) -> None:
    if not await db.scalar(
        select(Tenant.id).where(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
    ):
        raise RouteError(404, "tenant_not_found")


async def _connection(
    db: AsyncSession, tenant_id: UUID, connection_id: UUID, *, lock: bool = True
) -> DataConnection:
    query = (
        select(DataConnection)
        .join(Tenant)
        .where(
            DataConnection.tenant_id == tenant_id,
            DataConnection.id == connection_id,
            DataConnection.kind.in_(tuple(RECORD_STREAMS)),
            Tenant.deleted_at.is_(None),
        )
    )
    if lock:
        try:
            await lock_source_tenant(db, tenant_id)
        except TenantNotFoundError:
            raise RouteError(404, "connection_not_found") from None
        query = query.with_for_update(of=DataConnection)
    row = await db.scalar(query)
    if row is None:
        raise RouteError(404, "connection_not_found")
    return row


async def _pause(db: AsyncSession, connection: DataConnection) -> None:
    connection.status = "paused"
    connection.next_sync_at = None
    run = await active_run(db, connection)
    if run is not None and run.status in ("queued", "fetching"):
        finish_run(connection, run, "failed", "connection_paused")
        connection.lease_until = None


@router.get("")
async def list_connections(tenant_id: UUID, current: Admin, db: Session) -> list[ConnectionSummary]:
    await _require_tenant(db, tenant_id)
    latest = (
        select(DataSyncRun.id)
        .where(
            DataSyncRun.connection_id == DataConnection.id,
            DataSyncRun.tenant_id == DataConnection.tenant_id,
        )
        .order_by(DataSyncRun.started_at.desc(), DataSyncRun.id.desc())
        .limit(1)
        .correlate(DataConnection)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(DataConnection, DataSyncRun, visible_batch_id)
        .outerjoin(DataSyncRun, DataSyncRun.id == latest)
        .where(
            DataConnection.tenant_id == tenant_id, DataConnection.kind.in_(tuple(RECORD_STREAMS))
        )
        .order_by(DataConnection.created_at, DataConnection.id)
    )
    return [_summary(connection, run, batch_id) for connection, run, batch_id in rows.tuples()]


@router.post("", status_code=201)
async def create_connection(
    tenant_id: UUID, body: SourceConnectionInput, current: Admin, db: Session
) -> ConnectionSummary:
    try:
        connection, created = await ensure_connection(db, tenant_id, body, current.user_id)
    except TenantNotFoundError:
        raise RouteError(404, "tenant_not_found") from None
    except SourceAccountConflictError as exc:
        raise RouteError(409, exc.code) from None
    if not created:
        raise RouteError(409, "connection_exists")
    return _summary(connection)


@router.patch("/{connection_id}")
async def patch_connection(
    tenant_id: UUID, connection_id: UUID, body: ConnectionPatch, current: Admin, db: Session
) -> ConnectionSummary:
    connection = await _connection(db, tenant_id, connection_id)
    if "status" in body.model_fields_set and body.status is None:
        raise RouteError(422, "invalid_request")
    previous_status = connection.status
    previous_settings = (connection.config, connection.sync_interval_minutes)
    if "streams" in body.model_fields_set:
        try:
            streams = validate_streams(connection.kind, body.streams or [])
        except ValueError:
            raise RouteError(422, "invalid_streams") from None
        connection.config = {**connection.config, "streams": streams}
    reschedule = (
        "sync_interval_minutes" in body.model_fields_set
        and connection.sync_interval_minutes != body.sync_interval_minutes
    )
    if reschedule:
        connection.sync_interval_minutes = body.sync_interval_minutes
    if body.status == "paused":
        await _pause(db, connection)
    elif body.status == "active" and connection.status != "active":
        connection.status = "active"
        reschedule = True
    if reschedule and connection.status == "active":
        connection.next_sync_at = next_sync_at(connection.sync_interval_minutes)
    if connection.status != previous_status:
        await audit_connection(
            db,
            connection,
            "pause" if connection.status == "paused" else "activate",
            current.user_id,
        )
    elif previous_settings != (connection.config, connection.sync_interval_minutes):
        await audit_connection(db, connection, "update", current.user_id)
    rows = await db.execute(
        select(DataSyncRun, visible_batch_id)
        .where(DataSyncRun.tenant_id == tenant_id, DataSyncRun.connection_id == connection_id)
        .order_by(DataSyncRun.started_at.desc(), DataSyncRun.id.desc())
        .limit(1)
    )
    latest = rows.one_or_none()
    return _summary(connection, latest[0], latest[1]) if latest else _summary(connection)


@router.post("/{connection_id}/sync", status_code=202)
async def sync_connection(
    tenant_id: UUID, connection_id: UUID, request: Request, current: Admin, db: Session
) -> RunAccepted:
    connection = await _connection(db, tenant_id, connection_id)
    if connection.status == "paused":
        raise RouteError(409, "connection_paused")
    if await active_run(db, connection) is not None:
        raise RouteError(409, "sync_busy")
    run = await queue_manual_sync(db, connection, current.user_id)
    run_id = run.id
    await db.commit()
    await dispatch_connection_run(tenant_id, run_id, request.app.state)
    return RunAccepted(job_id=run_id)


@router.get("/{connection_id}/runs")
async def list_runs(
    tenant_id: UUID,
    connection_id: UUID,
    current: Admin,
    db: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[RunSummary]:
    await _connection(db, tenant_id, connection_id, lock=False)
    runs = await db.execute(
        select(DataSyncRun, visible_batch_id)
        .where(DataSyncRun.tenant_id == tenant_id, DataSyncRun.connection_id == connection_id)
        .order_by(DataSyncRun.started_at.desc(), DataSyncRun.id.desc())
        .limit(limit)
    )
    return [_run(row, batch_id) for row, batch_id in runs.tuples()]


@router.delete("/{connection_id}", status_code=204)
async def delete_connection(
    tenant_id: UUID, connection_id: UUID, current: Admin, db: Session
) -> Response:
    connection = await _connection(db, tenant_id, connection_id)
    if connection.status != "paused":
        await _pause(db, connection)
    await audit_connection(db, connection, "delete", current.user_id)
    return Response(status_code=204)
