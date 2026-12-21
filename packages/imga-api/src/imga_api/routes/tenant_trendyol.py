import hmac
import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from imga_core.security.encryption import EncryptionError, decrypt, encrypt
from imga_db.models import DataConnection, DataSyncRun, UserTenantRole
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from typing_extensions import TypedDict

from imga_api.auth_deps import CurrentUser, bind_tenant, require_role
from imga_api.db_deps import get_app_session
from imga_api.routes.tenant_batch import _require_active_tenant
from imga_api.routes.trendyol_common import (
    CredentialsInput,
    ErrorBody,
    FetchedCounts,
    FetchKinds,
    RouteError,
    TrendyolRoute,
    default_kinds,
)
from imga_api.services.connection_sync import (
    ConnectionMissingError,
    SyncBusyError,
    active_run,
    create_manual_run,
    finish_run,
    visible_batch_id,
)
from imga_api.services.source_record import SourceRecord
from imga_api.services.trendyol_connection_lock import lock_trendyol_connection
from imga_api.services.trendyol_connector import (
    MAX_REVIEW_FILE_BYTES,
    parse_reviews_export,
    verify_connection,
)
from imga_api.settings import Settings
from imga_api.workers.connection_sync import dispatch_connection_run

router = APIRouter(
    prefix="/tenants/me/analyze/trendyol-import",
    tags=["Analyze"],
    route_class=TrendyolRoute,
    responses={422: {"model": ErrorBody}},
)
Member = Annotated[
    CurrentUser, Depends(require_role(UserTenantRole.TENANT_ADMIN, UserTenantRole.ANALYST))
]
Admin = Annotated[CurrentUser, Depends(require_role(UserTenantRole.TENANT_ADMIN))]
Session = Annotated[AsyncSession, Depends(get_app_session)]


class PutConnection(CredentialsInput):
    sync_interval_minutes: int | None = Field(default=None, ge=60, le=10080)


class ConnectionInfo(BaseModel):
    connected: bool
    seller_id: str | None = None
    display_name: str | None = None
    sync_interval_minutes: int | None = None
    last_sync_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None


class FetchRequest(BaseModel):
    kinds: FetchKinds = Field(default_factory=default_kinds)
    lookback_days: int = Field(default=90, ge=7, le=365)
    auto_create_tickets: bool = False


class RunAccepted(BaseModel):
    job_id: UUID


class RunErrors(TypedDict, total=False):
    questions: str
    claims: str


class RunStats(BaseModel):
    truncated: bool
    errors: RunErrors


class RunStatus(BaseModel):
    status: str
    stage: str
    fetched: FetchedCounts
    new_count: int
    skipped_existing_count: int
    batch_job_id: UUID | None
    error_code: str | None
    partial: bool
    stats: RunStats


class RunHistoryItem(RunStatus):
    job_id: UUID
    trigger: str
    started_at: datetime
    finished_at: datetime | None


async def _connection(
    db: AsyncSession,
    tenant_id: UUID,
    *,
    lock: bool = False,
) -> DataConnection | None:
    query = select(DataConnection).where(
        DataConnection.tenant_id == tenant_id,
        DataConnection.kind == "trendyol",
        DataConnection.secret_encrypted.is_not(None),
    )
    if lock:
        await lock_trendyol_connection(db, tenant_id)
        query = query.with_for_update()
    return (await db.scalars(query)).one_or_none()


def _info(connection: DataConnection | None) -> ConnectionInfo:
    if connection is None:
        return ConnectionInfo(connected=False)
    return ConnectionInfo(
        connected=True,
        seller_id=connection.external_account_id,
        display_name=connection.display_name,
        sync_interval_minutes=connection.sync_interval_minutes,
        last_sync_at=connection.last_sync_at,
        last_success_at=connection.last_success_at,
        last_error=connection.last_error,
    )


async def _change_version(db: AsyncSession, connection: DataConnection, code: str) -> None:
    connection.credential_version += 1
    run = await active_run(db, connection)
    if run is not None and run.status in ("queued", "fetching"):
        finish_run(connection, run, "failed", code)
        connection.lease_until = None


async def _disconnect(db: AsyncSession, connection: DataConnection) -> None:
    await _change_version(db, connection, "connection_removed")
    connection.secret_encrypted = None
    connection.status = "paused"
    connection.sync_interval_minutes = None
    connection.next_sync_at = None


@router.get("/connection")
async def get_connection(current: Member, db: Session) -> ConnectionInfo:
    tenant_id = _require_active_tenant(current)
    async with db.begin():
        await bind_tenant(db, current)
        return _info(await _connection(db, tenant_id))


@router.put("/connection")
async def put_connection(body: PutConnection, current: Admin, db: Session) -> ConnectionInfo:
    tenant_id = _require_active_tenant(current)
    await verify_connection(body.credentials())
    credentials = json.dumps(
        {
            "api_key": body.api_key.get_secret_value(),
            "api_secret": body.api_secret.get_secret_value(),
        },
        sort_keys=True,
    )
    async with db.begin():
        await bind_tenant(db, current)
        connection = await _connection(db, tenant_id, lock=True)
        if connection is not None and connection.external_account_id != body.seller_id:
            await _disconnect(db, connection)
            connection = None
        if connection is None:
            connection = await db.scalar(
                select(DataConnection)
                .where(
                    DataConnection.tenant_id == tenant_id,
                    DataConnection.kind == "trendyol",
                    DataConnection.external_account_id == body.seller_id,
                )
                .with_for_update()
            )
        credentials_changed = connection is None or not _same_credentials(
            connection.secret_encrypted, credentials
        )
        if connection is None:
            connection = DataConnection(
                tenant_id=tenant_id,
                kind="trendyol",
                external_account_id=body.seller_id,
                display_name=f"Trendyol {body.seller_id}",
                created_by_user_id=current.user_id,
            )
            db.add(connection)
        elif credentials_changed:
            await _change_version(db, connection, "credential_changed")
        if credentials_changed:
            connection.secret_encrypted = encrypt(credentials)
            connection.status = "active"
            connection.last_error = None
        if credentials_changed or connection.sync_interval_minutes != body.sync_interval_minutes:
            connection.sync_interval_minutes = body.sync_interval_minutes
            connection.next_sync_at = (
                datetime.now(UTC) + timedelta(minutes=body.sync_interval_minutes)
                if body.sync_interval_minutes is not None
                else None
            )
        await db.flush()
        return _info(connection)


def _same_credentials(encrypted: bytes | None, candidate: str) -> bool:
    if encrypted is None:
        return False
    try:
        stored = json.dumps(json.loads(decrypt(encrypted)), sort_keys=True)
    except (EncryptionError, ValueError):
        return False
    return hmac.compare_digest(stored, candidate)


@router.delete("/connection", status_code=204)
async def delete_connection(current: Admin, db: Session) -> Response:
    tenant_id = _require_active_tenant(current)
    async with db.begin():
        await bind_tenant(db, current)
        connection = await _connection(db, tenant_id, lock=True)
        if connection is not None:
            await _disconnect(db, connection)
    return Response(status_code=204)


async def _start(
    request: Request,
    current: CurrentUser,
    db: AsyncSession,
    *,
    kinds: list[str],
    lookback_days: int,
    auto_create_tickets: bool,
    reviews: list[SourceRecord] | None = None,
    expected_connection_id: UUID | None = None,
    expected_seller_id: str | None = None,
    skipped_invalid: int = 0,
) -> RunAccepted:
    tenant_id = _require_active_tenant(current)
    settings: Settings = request.app.state.settings
    try:
        async with db.begin():
            await bind_tenant(db, current)
            run = await create_manual_run(
                db,
                tenant_id,
                current.user_id,
                kinds=kinds,
                lookback_days=lookback_days,
                auto_create_tickets=auto_create_tickets,
                reviews=reviews,
                expected_connection_id=expected_connection_id,
                expected_seller_id=expected_seller_id,
                skipped_invalid=skipped_invalid,
                max_rows=settings.batch.max_rows,
                upload_dir=settings.batch.upload_dir,
            )
            run_id = run.id
    except ConnectionMissingError as exc:
        raise RouteError(404, "connection_not_found") from exc
    except SyncBusyError as exc:
        raise RouteError(409, "sync_busy") from exc
    await dispatch_connection_run(tenant_id, run_id, request.app.state)
    return RunAccepted(job_id=run_id)


@router.post("", status_code=202, responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}})
async def start_fetch(
    request: Request, body: FetchRequest, current: Member, db: Session
) -> RunAccepted:
    return await _start(
        request,
        current,
        db,
        kinds=list(dict.fromkeys(body.kinds)),
        lookback_days=body.lookback_days,
        auto_create_tickets=body.auto_create_tickets,
    )


@router.post(
    "/reviews-file",
    status_code=202,
    responses={404: {"model": ErrorBody}, 409: {"model": ErrorBody}},
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {"file": {"type": "string", "format": "binary"}},
                    }
                }
            },
        }
    },
)
async def upload_reviews(request: Request, current: Member, db: Session) -> RunAccepted:
    tenant_id = _require_active_tenant(current)
    settings: Settings = request.app.state.settings
    body_limit = MAX_REVIEW_FILE_BYTES + 64 * 1024
    declared = request.headers.get("content-length")
    if declared is not None and (
        not declared.isascii()
        or not declared.isdecimal()
        or len(declared) > 20
        or int(declared) > body_limit
    ):
        raise RouteError(422, "trendyol_bad_file")
    async with db.begin():
        await bind_tenant(db, current)
        connection = await _connection(db, tenant_id)
        if connection is None:
            raise RouteError(404, "connection_not_found")
        connection_id, seller_id = connection.id, connection.external_account_id

    async def bounded_stream() -> AsyncGenerator[bytes, None]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > body_limit:
                raise MultiPartException("Upload exceeds limit")
            yield chunk

    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "multipart/form-data":
        raise RouteError(422, "trendyol_bad_file")
    try:
        form = await _ReviewMultipart(
            request.headers, bounded_stream(), max_files=1, max_fields=0
        ).parse()
    except (MultiPartException, ValueError):
        raise RouteError(422, "trendyol_bad_file") from None
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise RouteError(422, "trendyol_bad_file")
        data = await file.read(MAX_REVIEW_FILE_BYTES + 1)
        export = await run_in_threadpool(
            parse_reviews_export, data, file.filename or "", max_rows=settings.batch.max_rows
        )
    finally:
        await form.close()
    return await _start(
        request,
        current,
        db,
        kinds=["reviews"],
        lookback_days=90,
        auto_create_tickets=False,
        reviews=export.records,
        expected_connection_id=connection_id,
        expected_seller_id=seller_id,
        skipped_invalid=export.skipped_invalid,
    )


class _ReviewMultipart(MultiPartParser):
    received = 0

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        self.received += end - start
        if self.received > MAX_REVIEW_FILE_BYTES:
            raise MultiPartException("Review file exceeds limit")
        super().on_part_data(data, start, end)


def _status(run: DataSyncRun, batch_id: UUID | None) -> RunStatus:
    return RunStatus(
        status=run.status,
        stage=run.status,
        fetched=FetchedCounts.model_validate(run.stats.get("fetched", {})),
        new_count=run.new_count,
        skipped_existing_count=run.skipped_existing_count,
        batch_job_id=batch_id,
        error_code=run.error_code,
        partial=bool(run.stats.get("partial", False)),
        stats=RunStats.model_validate(
            {"truncated": run.stats.get("truncated", False), "errors": run.stats.get("errors", {})}
        ),
    )


@router.get("/jobs/{job_id}", responses={404: {"model": ErrorBody}})
async def read_run(job_id: UUID, current: Member, db: Session) -> RunStatus:
    tenant_id = _require_active_tenant(current)
    async with db.begin():
        await bind_tenant(db, current)
        rows = await db.execute(
            select(DataSyncRun, visible_batch_id)
            .join(DataConnection)
            .where(
                DataSyncRun.id == job_id,
                DataSyncRun.tenant_id == tenant_id,
                DataConnection.kind == "trendyol",
                DataConnection.tenant_id == tenant_id,
            )
        )
        row = rows.one_or_none()
        if row is None:
            raise RouteError(404, "run_not_found")
        return _status(row[0], row[1])


@router.get("/runs")
async def list_runs(
    current: Member,
    db: Session,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> list[RunHistoryItem]:
    tenant_id = _require_active_tenant(current)
    async with db.begin():
        await bind_tenant(db, current)
        runs = await db.execute(
            select(DataSyncRun, visible_batch_id)
            .join(DataConnection)
            .where(
                DataSyncRun.tenant_id == tenant_id,
                DataConnection.kind == "trendyol",
                DataConnection.tenant_id == tenant_id,
            )
            .order_by(DataSyncRun.started_at.desc(), DataSyncRun.id.desc())
            .limit(limit)
        )
        return [
            RunHistoryItem(
                **_status(run, batch_id).model_dump(),
                job_id=run.id,
                trigger=run.trigger,
                started_at=run.started_at,
                finished_at=run.finished_at,
            )
            for run, batch_id in runs.tuples()
        ]
