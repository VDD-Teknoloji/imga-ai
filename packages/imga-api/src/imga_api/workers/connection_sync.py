from __future__ import annotations

import asyncio
import json
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast
from uuid import UUID, uuid4

from arq.connections import ArqRedis
from arq.constants import in_progress_key_prefix, job_key_prefix, result_key_prefix
from imga_core.security.encryption import decrypt
from imga_db import set_current_tenant
from imga_db.models import AnalyzeBatchJob, BatchJobStatus, DataConnection, DataSyncRun, Tenant
from pydantic import SecretStr
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from imga_api.services.category_setup import category_setup_pending
from imga_api.services.connection_sync import (
    ACTIVE_STATES,
    LEASE,
    active_run,
    apply_internal_result,
    finish_run,
    known_record_ids,
    new_internal_run,
    new_run,
    stage_records,
)
from imga_api.services.connector_adapter import ConnectorAdapter, ConnectorResult
from imga_api.services.connector_page_store import ConnectorPageStore
from imga_api.services.internal_connector import InternalSourceError, fetch_internal
from imga_api.services.trendyol_connector import (
    TrendyolCredentials,
    TrendyolError,
    fetch_trendyol,
)
from imga_api.settings import Settings
from imga_api.workers.batch_analyzer import WorkerContext, process_batch_job

log = logging.getLogger(__name__)
QUEUE_RETRY_DELAY = timedelta(minutes=15)


@asynccontextmanager
async def _session(context: WorkerContext, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant_id)
        yield db


async def _lock_active_tenant(db: AsyncSession, tenant_id: UUID, *, shared: bool) -> bool:
    stmt = select(Tenant.id).where(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
    # A profile writer needs NO KEY UPDATE before locking the connection. A shared lock fences deletion.
    lock = stmt.with_for_update(read=True) if shared else stmt.with_for_update(key_share=True)
    return await db.scalar(lock) is not None


async def _locked(
    db: AsyncSession, tenant_id: UUID, run_id: UUID
) -> tuple[DataConnection, DataSyncRun] | None:
    active_tenant = await _lock_active_tenant(db, tenant_id, shared=False)
    connection = await db.scalar(
        select(DataConnection)
        .where(
            DataConnection.tenant_id == tenant_id,
            DataConnection.id
            == select(DataSyncRun.connection_id)
            .where(DataSyncRun.id == run_id, DataSyncRun.tenant_id == tenant_id)
            .scalar_subquery(),
        )
        .with_for_update()
    )
    if connection is None:
        return None
    run = await db.get(DataSyncRun, run_id)
    if not active_tenant:
        connection.status = "paused"
        connection.next_sync_at = connection.lease_until = None
        if run is not None and run.status in ACTIVE_STATES:
            finish_run(connection, run, "failed", "tenant_deleted")
        return None
    return (connection, run) if run is not None else None


@dataclass(frozen=True)
class _Fetch:
    adapter: ConnectorAdapter
    kinds: list[str]
    token: str
    use_store: bool
    cursor: dict[str, object]


async def _read_trendyol(
    credentials: TrendyolCredentials,
    kinds: list[str],
    days: int,
    end_at: datetime,
    store: ConnectorPageStore,
    ensure_current: Callable[[], Awaitable[None]],
) -> ConnectorResult:
    await asyncio.to_thread(store.initialize)
    return await fetch_trendyol(
        credentials,
        kinds,
        days,
        end_at=end_at,
        ensure_current=ensure_current,
        require_date=True,
        page_store=store,
    )


async def _read_internal(
    context: WorkerContext,
    tenant_id: UUID,
    connection_id: UUID,
    kind: str,
    external_id: str,
    kinds: list[str],
    cursor: dict[str, object],
    days: int,
    end_at: datetime,
    max_rows: int,
    store: ConnectorPageStore,
    ensure_current: Callable[[], Awaitable[None]],
) -> ConnectorResult:
    async def existing_records(stream: str, ids: list[str]) -> set[str]:
        await ensure_current()
        async with _session(context, tenant_id) as db:
            return await known_record_ids(db, tenant_id, connection_id, stream, ids)

    await ensure_current()
    settings = Settings.from_env()
    dsn = settings.source_messai_dsn if kind == "messai" else settings.source_asakai_dsn
    return await fetch_internal(
        kind,
        dsn,
        external_id,
        kinds,
        cursor,
        backfill_days=days,
        end_at=end_at,
        max_rows=max_rows,
        existing_records=existing_records,
    )


class _FetchSupersededError(Exception):
    pass


async def _start(context: WorkerContext, tenant_id: UUID, run_id: UUID) -> _Fetch | None:
    async with _session(context, tenant_id) as db:
        rows = await _locked(db, tenant_id, run_id)
        if rows is None:
            return None
        connection, run = rows
        if run.status != "queued":
            return None
        if run.stats.get("credential_version") != connection.credential_version:
            finish_run(connection, run, "failed", "credential_changed")
            return None
        kinds = cast(list[str], run.stats["kinds"])
        days = cast(int, run.stats["lookback_days"])
        cursor = dict(connection.cursor)
        adapter: ConnectorAdapter
        if connection.kind == "trendyol":
            if connection.secret_encrypted is None:
                finish_run(connection, run, "failed", "connection_removed")
                return None
            try:
                values = json.loads(decrypt(connection.secret_encrypted))
                credentials = TrendyolCredentials(
                    seller_id=connection.external_account_id,
                    api_key=SecretStr(values["api_key"]),
                    api_secret=SecretStr(values["api_secret"]),
                )
            except Exception:
                finish_run(connection, run, "failed", "sync_failed")
                log.warning("Could not read stored credentials for run %s", run_id)
                return None
            adapter = partial(_read_trendyol, credentials, kinds, days, run.started_at)
        elif connection.kind in ("messai", "asakai"):
            if connection.status == "paused":
                finish_run(connection, run, "failed", "connection_paused")
                return None
            adapter = partial(
                _read_internal,
                context,
                tenant_id,
                connection.id,
                connection.kind,
                connection.external_account_id,
                kinds,
                cursor,
                days,
                run.started_at,
                context.settings.max_rows,
            )
        else:
            finish_run(connection, run, "failed", "source_not_configured")
            return None
        token = str(uuid4())
        run.stats = {**run.stats, "fetch_token": token}
        run.status = "fetching"
        connection.lease_until = datetime.now(UTC) + LEASE
        return _Fetch(adapter, kinds, token, connection.kind == "trendyol", cursor)


async def _fetch(
    context: WorkerContext,
    tenant_id: UUID,
    run_id: UUID,
    fetch: _Fetch,
    store: ConnectorPageStore,
) -> ConnectorResult:
    async def ensure_current() -> None:
        async with _session(context, tenant_id) as db:
            rows = await _locked(db, tenant_id, run_id)
            if rows is None:
                raise _FetchSupersededError
            connection, run = rows
            if (
                run.status != "fetching"
                or run.stats.get("fetch_token") != fetch.token
                or (fetch.use_store and connection.secret_encrypted is None)
                or run.stats.get("credential_version") != connection.credential_version
            ):
                raise _FetchSupersededError
            now = datetime.now(UTC)
            if connection.lease_until is None or connection.lease_until < now + LEASE / 2:
                connection.lease_until = now + LEASE

    return await fetch.adapter(store, ensure_current)


async def _settle_delivery(db: AsyncSession, connection: DataConnection, run: DataSyncRun) -> bool:
    status = await db.scalar(
        select(AnalyzeBatchJob.status).where(
            AnalyzeBatchJob.id == run.batch_job_id,
            AnalyzeBatchJob.tenant_id == run.tenant_id,
        )
    )
    if status == BatchJobStatus.QUEUED:
        return False
    if status in (BatchJobStatus.PROCESSING, BatchJobStatus.COMPLETED):
        finish_run(connection, run, "done")
    else:
        finish_run(
            connection, run, "failed", "batch_missing" if status is None else "batch_not_completed"
        )
    return True


async def _batch_delivery_state(pool: ArqRedis, job_id: str) -> str:
    async with pool.pipeline(transaction=True) as pipe:
        pipe.exists(in_progress_key_prefix + job_id)
        pipe.exists(job_key_prefix + job_id)
        pipe.zscore("imga-batch", job_id)
        pipe.exists(result_key_prefix + job_id)
        running, payload, score, completed = await pipe.execute()
    if running or (payload and score is not None):
        return "active"
    # A detached payload still reserves this ID in ARQ. Do not enqueue a second job.
    if payload:
        return "reserved"
    return "terminal" if completed else "missing"


async def _confirm_batch_delivery(
    pool: ArqRedis, batch: AnalyzeBatchJob, original_attempt: int, *, first: bool = False
) -> bool:
    prefix = f"batch:{batch.id}:"
    original = prefix + str(original_attempt)

    async def enqueue(job_id: str) -> bool:
        placed = await pool.enqueue_job(
            "process_batch_task",
            str(batch.id),
            str(batch.tenant_id),
            _job_id=job_id,
            _queue_name="imga-batch",
        )
        if placed is None:
            return False
        batch.worker_job_id = job_id
        batch.queued_at = datetime.now(UTC)
        return True

    try:
        if first and (
            await pool.exists(in_progress_key_prefix + original) == 1 or await enqueue(original)
        ):
            return True
        current = batch.worker_job_id or original
        states = {
            key: await _batch_delivery_state(pool, key)
            for key in dict.fromkeys((original, current))
        }
        if "active" in states.values():
            return True
        if "reserved" in states.values():
            return False
        # Deterministic successors also recover a Redis acceptance preceding a lost DB commit.
        suffix = current.removeprefix(prefix)
        attempt = max(original_attempt, int(suffix) if suffix.isdecimal() else 0)
        while True:
            attempt += 1
            next_id = prefix + str(attempt)
            state = await _batch_delivery_state(pool, next_id)
            if state == "active":
                batch.worker_job_id = next_id
                return True
            if state == "reserved":
                return False
            if state == "missing":
                break
        target = next((key for key, state in states.items() if state == "missing"), next_id)
        return await enqueue(target)
    except Exception:
        return False


async def _deliver(context: WorkerContext, tenant_id: UUID, run_id: UUID) -> None:
    async with _session(context, tenant_id) as db:
        rows = await _locked(db, tenant_id, run_id)
        if rows is None or rows[1].status != "delivering":
            return
        connection, run = rows
        if await _settle_delivery(db, connection, run):
            return
        batch_id = run.batch_job_id
        assert batch_id is not None
        if context.arq_pool is not None:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            assert batch is not None
            first = "delivery_attempt" not in run.stats and batch.worker_job_id is None
            attempt = max(1, int(str(run.stats.get("delivery_attempt", 1))))
            run.stats = {**run.stats, "delivery_attempt": attempt}
            if not await _confirm_batch_delivery(context.arq_pool, batch, attempt, first=first):
                connection.lease_until = None
                log.warning("Batch delivery deferred for run %s", run_id)
            else:
                finish_run(connection, run, "done")
            return
        now = datetime.now(UTC)
        if (
            run.stats.get("local_delivery")
            and connection.lease_until
            and connection.lease_until > now
        ):
            return
        run.stats = {**run.stats, "local_delivery": True}
        connection.lease_until = now + LEASE

    try:
        await process_batch_job(batch_id, context)
    except Exception:
        log.warning("Local batch delivery interrupted for run %s", run_id)
    async with _session(context, tenant_id) as db:
        rows = await _locked(db, tenant_id, run_id)
        if rows and rows[1].status == "delivering" and not await _settle_delivery(db, *rows):
            rows[0].lease_until = None


async def process_connection_run(tenant_id: UUID, run_id: UUID, context: WorkerContext) -> None:
    fetch = await _start(context, tenant_id, run_id)
    if fetch is not None:
        store = ConnectorPageStore(
            context.settings.upload_dir / str(tenant_id) / str(run_id) / "pages.sqlite"
        )
        try:
            result = await _fetch(context, tenant_id, run_id, fetch, store)
            async with _session(context, tenant_id) as db:
                rows = await _locked(db, tenant_id, run_id)
                if rows is None or rows[1].status != "fetching":
                    if rows is None or rows[1].status != "queued":
                        store.discard()
                    return
                if rows[1].stats.get("fetch_token") != fetch.token:
                    return
                if rows[1].stats.get("credential_version") != rows[0].credential_version:
                    finish_run(*rows, "failed", "credential_changed")
                    store.discard()
                    return
                if not fetch.use_store:
                    await apply_internal_result(db, *rows, result, fetch.cursor)
                await stage_records(
                    db,
                    *rows,
                    store if fetch.use_store and not result.records else result.records,
                    context.settings.upload_dir,
                    partial=result.partial,
                    max_rows=context.settings.max_rows,
                    errors=result.errors,
                    skipped_invalid=result.skipped_invalid,
                    known_counts=result.known_counts,
                )
        except Exception as exc:
            code = (
                exc.code if isinstance(exc, TrendyolError | InternalSourceError) else "sync_failed"
            )
            async with _session(context, tenant_id) as db:
                rows = await _locked(db, tenant_id, run_id)
                if (
                    rows
                    and rows[1].status == "fetching"
                    and rows[1].stats.get("fetch_token") == fetch.token
                ):
                    if rows[1].stats.get("credential_version") != rows[0].credential_version:
                        code = "credential_changed"
                    elif isinstance(exc, TrendyolError):
                        errors = exc.errors or dict.fromkeys(fetch.kinds, code)
                        rows[1].stats = {
                            **rows[1].stats,
                            "errors": errors,
                            "partial": len(errors) < len(fetch.kinds),
                            "skipped_invalid": exc.skipped_invalid,
                        }
                    finish_run(*rows, "failed", code)
                else:
                    if rows is None or rows[1].status not in ("queued", "fetching"):
                        store.discard()
                    return
            store.discard()
            log.warning("Connection sync failed for run %s (%s)", run_id, code)
            return
        store.discard()
    await _deliver(context, tenant_id, run_id)


async def process_connection_sync_task(ctx: dict[str, Any], tenant_id: str, run_id: str) -> None:
    await process_connection_run(UUID(tenant_id), UUID(run_id), ctx["worker_context"])


async def _dispatch(
    tenant_id: UUID, run_id: UUID, pool: Any, scheduler: Any, context: WorkerContext
) -> None:
    if pool is not None:
        try:
            await pool.enqueue_job(
                "process_connection_sync_task",
                str(tenant_id),
                str(run_id),
                _queue_name="imga-batch",
            )
            return
        except Exception:
            log.warning("Sync queue unavailable for run %s", run_id)
    if scheduler is not None:
        try:
            scheduler.add_job(
                process_connection_run,
                trigger="date",
                args=[tenant_id, run_id, context],
                id=f"connection-{run_id}",
                replace_existing=True,
            )
            return
        except Exception:
            log.warning("Local sync dispatch deferred for run %s", run_id)
    async with _session(context, tenant_id) as db:
        rows = await _locked(db, tenant_id, run_id)
        if rows and rows[1].status in ("queued", "delivering"):
            rows[0].lease_until = None


async def dispatch_connection_run(tenant_id: UUID, run_id: UUID, state: State) -> None:
    await _dispatch(
        tenant_id,
        run_id,
        getattr(state, "arq_pool", None),
        state.batch_scheduler,
        state.batch_worker_context,
    )


async def _retry_queued_batches(context: WorkerContext, now: datetime) -> None:
    if context.arq_pool is None:
        return
    cutoff = now - QUEUE_RETRY_DELAY
    eligible = (
        AnalyzeBatchJob.connection_id.is_not(None),
        AnalyzeBatchJob.status == BatchJobStatus.QUEUED,
        func.coalesce(AnalyzeBatchJob.queued_at, AnalyzeBatchJob.created_at) < cutoff,
    )
    async with context.admin_session_factory() as scan:
        candidates = (
            await scan.execute(
                select(AnalyzeBatchJob.tenant_id, AnalyzeBatchJob.id)
                .join(Tenant, Tenant.id == AnalyzeBatchJob.tenant_id)
                .where(*eligible, Tenant.deleted_at.is_(None))
            )
        ).all()
    for tenant_id, batch_id in candidates:
        try:
            async with _session(context, tenant_id) as db:
                if not await _lock_active_tenant(db, tenant_id, shared=True):
                    continue
                batch = await db.scalar(
                    select(AnalyzeBatchJob)
                    .where(
                        AnalyzeBatchJob.tenant_id == tenant_id,
                        AnalyzeBatchJob.id == batch_id,
                        *eligible,
                    )
                    .with_for_update(skip_locked=True)
                )
                if batch is None:
                    continue
                # A held batch would only burn delivery attempts; the decision endpoint releases it.
                if await category_setup_pending(db, tenant_id):
                    continue
                # Earlier deliveries persisted the original numeric suffix only in run stats.
                stats = await db.scalar(
                    select(DataSyncRun.stats).where(
                        DataSyncRun.tenant_id == tenant_id,
                        DataSyncRun.connection_id == batch.connection_id,
                        DataSyncRun.batch_job_id == batch.id,
                    )
                )
                attempt = max(1, int(str((stats or {}).get("delivery_attempt", 1))))
                if not await _confirm_batch_delivery(context.arq_pool, batch, attempt):
                    log.warning("Batch recovery deferred for batch %s", batch_id)
        except Exception:
            log.warning("Could not recover queued batch %s", batch_id)


async def connector_sync_tick(ctx: dict[str, Any]) -> None:
    context: WorkerContext = ctx["worker_context"]
    now = datetime.now(UTC)
    scheduled = and_(
        DataConnection.status == "active",
        or_(DataConnection.kind != "trendyol", DataConnection.secret_encrypted.is_not(None)),
        DataConnection.sync_interval_minutes.is_not(None),
        DataConnection.next_sync_at <= now,
    )
    pending = (
        select(DataSyncRun.id)
        .where(
            DataSyncRun.tenant_id == DataConnection.tenant_id,
            DataSyncRun.connection_id == DataConnection.id,
            DataSyncRun.status.in_(ACTIVE_STATES),
        )
        .exists()
    )
    due = (
        DataConnection.kind.in_(("trendyol", "messai", "asakai")),
        select(Tenant.id)
        .where(Tenant.id == DataConnection.tenant_id, Tenant.deleted_at.is_(None))
        .exists(),
        or_(DataConnection.lease_until.is_(None), DataConnection.lease_until <= now),
        or_(scheduled, pending),
    )
    async with context.admin_session_factory() as scan:
        candidates = (
            await scan.execute(select(DataConnection.tenant_id, DataConnection.id).where(*due))
        ).all()
    for tenant_id, connection_id in candidates:
        try:
            async with _session(context, tenant_id) as db:
                if not await _lock_active_tenant(db, tenant_id, shared=True):
                    continue
                connection = await db.scalar(
                    select(DataConnection)
                    .where(
                        DataConnection.tenant_id == tenant_id,
                        DataConnection.id == connection_id,
                        *due,
                    )
                    .with_for_update(skip_locked=True)
                )
                if connection is None:
                    continue
                run = await active_run(db, connection)
                if run is None and connection.kind != "trendyol":
                    run = await new_internal_run(
                        db, connection, "schedule", connection.created_by_user_id
                    )
                elif run is None:
                    run = await new_run(
                        db,
                        connection,
                        "schedule",
                        connection.created_by_user_id,
                        kinds=["questions", "claims"],
                        lookback_days=_scheduled_days(connection, now),
                        auto_create_tickets=False,
                    )
                else:
                    if run.status == "fetching":
                        run.status = "queued"
                    run.stats = {**run.stats, "local_delivery": False}
                    connection.lease_until = now + LEASE
                run_id = run.id
            await _dispatch(tenant_id, run_id, context.arq_pool, ctx.get("scheduler"), context)
        except Exception:
            log.warning("Could not schedule connection %s", connection_id)
    await _retry_queued_batches(context, now)


def _scheduled_days(connection: DataConnection, now: datetime) -> int:
    anchors = []
    for kind in ("questions", "claims"):
        watermark = connection.cursor.get(kind)
        if isinstance(watermark, str):
            anchors.append(datetime.fromisoformat(watermark))
        else:
            anchors.append(
                connection.created_at
                if connection.cursor
                else (connection.last_success_at or connection.created_at)
            )
    elapsed = math.ceil((now - min(anchors)).total_seconds() / 86400)
    return min(365, max(30, elapsed + 2))
