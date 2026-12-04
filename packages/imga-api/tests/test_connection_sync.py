from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from arq.connections import ArqRedis
from arq.constants import in_progress_key_prefix, job_key_prefix, result_key_prefix
from arq.jobs import Job, JobStatus
from cachetools import TTLCache
from fakeredis.aioredis import FakeRedis
from imga_core import AnalysisPipeline
from imga_core.security.encryption import encrypt
from imga_db import set_current_tenant
from imga_db.models import (
    AnalyzeBatchJob,
    BatchJobStatus,
    DataConnection,
    DataSourceRecord,
    DataSyncRun,
    Review,
    Tenant,
    User,
)
from sqlalchemy import func, select

# isort: split
from imga_api.services import trendyol_connector
from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.connection_sync import create_manual_run, new_internal_run
from imga_api.services.connector_adapter import ConnectorResult
from imga_api.services.source_record import SourceRecord
from imga_api.services.tenant_service import TenantService
from imga_api.services.trendyol_connector import TrendyolError, TrendyolResult
from imga_api.settings import Settings
from imga_api.workers import connection_sync as worker
from imga_api.workers.batch_analyzer import WorkerContext, build_worker_context, process_batch_job


@pytest_asyncio.fixture
async def context(
    _batch_env: None, stub_batch_pipeline: AnalysisPipeline
) -> AsyncIterator[WorkerContext]:
    ctx = await build_worker_context(
        pipeline=stub_batch_pipeline,
        settings=Settings.from_env().batch,
        tenant_config_cache=TTLCache(8, 60),
    )
    try:
        yield ctx
    finally:
        await ctx.dispose()


@pytest_asyncio.fixture
async def linked(
    context: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    master_key_path: Path,
) -> tuple[UUID, UUID, UUID]:
    user, tenant_id, _ = semi_auto_tenant
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant_id)
        link = DataConnection(
            tenant_id=tenant_id,
            kind="trendyol",
            display_name="Test",
            external_account_id="12345",
            created_by_user_id=user.id,
            secret_encrypted=encrypt(
                json.dumps({"api_key": "fake-key", "api_secret": "fake-value"})
            ),
        )
        db.add(link)
        await db.flush()
        return tenant_id, link.id, user.id


async def _manual(
    ctx: WorkerContext, tenant: UUID, user: UUID, kinds: list[str] | None = None
) -> UUID:
    async with ctx.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await create_manual_run(
            db,
            tenant,
            user,
            kinds=kinds or ["questions"],
            lookback_days=7,
            auto_create_tickets=False,
        )
        return run.id


def _result() -> TrendyolResult:
    row = SourceRecord("questions", "q:123", "Ürünün rengi nasıl?", None, "Trendyol Soru", "Gömlek")
    return TrendyolResult([row, row], partial=True)


async def test_repeat_fetch_only_analyzes_one_review(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, connection_id, user = linked
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=_result()))
    first = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, first, context)
    second = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, second, context)
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await db.get(DataSyncRun, first)
        assert run and run.status == "done" and run.stats["partial"] is True
        assert (run.fetched_count, run.new_count, run.skipped_existing_count) == (2, 1, 1)
        reviews = (
            await db.scalars(select(Review).where(Review.connection_id == connection_id))
        ).all()
        assert [(r.external_id, r.channel, r.product_line) for r in reviews] == [
            ("q:123", "Trendyol Soru", "Gömlek")
        ]
        other = await db.get(DataSyncRun, second)
        assert other and other.status == "empty" and other.error_code == "no_new_records"
        assert other.batch_job_id is None and other.skipped_existing_count == 2
        assert await db.scalar(select(func.count()).select_from(AnalyzeBatchJob)) == 1


async def test_ledger_rolls_back_when_batch_creation_fails(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _, user = linked
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=_result()))
    monkeypatch.setattr(BatchAnalyzeService, "create_job", AsyncMock(side_effect=RuntimeError))
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "failed" and run.batch_job_id is None
        assert await db.scalar(select(func.count()).select_from(DataSourceRecord)) == 0
        assert await db.scalar(select(func.count()).select_from(AnalyzeBatchJob)) == 0
        assert not list(context.settings.upload_dir.rglob("*.csv"))


async def test_retry_delivery_keeps_batch_and_does_not_refetch(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _, user = linked
    fetch = AsyncMock(return_value=_result())
    monkeypatch.setattr(worker, "fetch_trendyol", fetch)
    pool = AsyncMock()
    context.arq_pool = pool
    pool.enqueue_job.side_effect = ConnectionError
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "delivering" and run.batch_job_id
        batch_id = run.batch_job_id
        connection = await db.get(DataConnection, run.connection_id)
        assert connection
        connection.secret_encrypted = None
        connection.status = "paused"
    pool.enqueue_job.reset_mock(side_effect=True)
    monkeypatch.setattr(worker, "_batch_delivery_state", AsyncMock(return_value="missing"))
    await worker.connector_sync_tick({"worker_context": context})
    pool.enqueue_job.assert_awaited_once_with(
        "process_connection_sync_task", str(tenant), str(run_id), _queue_name="imga-batch"
    )
    await worker.process_connection_sync_task({"worker_context": context}, str(tenant), str(run_id))
    pool.enqueue_job.assert_awaited_with(
        "process_batch_task",
        str(batch_id),
        str(tenant),
        _job_id=f"batch:{batch_id}:1",
        _queue_name="imga-batch",
    )
    fetch.assert_awaited_once()
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "done" and run.batch_job_id == batch_id
        assert await db.scalar(select(func.count()).select_from(AnalyzeBatchJob)) == 1


async def test_lost_queued_connector_batch_reuses_batch_and_excludes_manual_upload(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, connection_id, user = linked
    fetch = AsyncMock(return_value=_result())
    monkeypatch.setattr(worker, "fetch_trendyol", fetch)
    ctx = {"worker_context": context}
    queue = "imga-batch"
    async with FakeRedis() as fake, ArqRedis(connection_pool=fake.connection_pool) as pool:
        context.arq_pool = pool
        run_id = await _manual(context, tenant, user)
        await worker.process_connection_run(tenant, run_id, context)
        now = datetime.now(UTC)
        async with worker._session(context, tenant) as db:
            run = await db.get(DataSyncRun, run_id)
            assert run and run.status == "done" and run.batch_job_id
            batch_id = run.batch_job_id
            batch = await db.get(AnalyzeBatchJob, batch_id)
            original = f"batch:{batch_id}:1"
            assert (
                batch and batch.worker_job_id == original and batch.status == BatchJobStatus.QUEUED
            )
            batch.created_at = batch.queued_at = now - timedelta(minutes=14)
            manual = await BatchAnalyzeService(db, AuditService(db)).create_job(
                tenant_id=tenant,
                triggered_by_user_id=user,
                file_name="manual.csv",
                file_path="manual.csv",
                file_size_bytes=10,
                text_column="yorum",
                source_column=None,
                auto_create_tickets=False,
                total_rows=1,
            )
            manual.created_at = now - timedelta(hours=1)
            manual_id = manual.id
        await pool.delete(job_key_prefix + original)
        await worker.connector_sync_tick(ctx)
        assert not await pool.exists(job_key_prefix + original)
        async with worker._session(context, tenant) as db:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            assert batch
            # Old connector deliveries recorded their ARQ identity only in run stats.
            batch.worker_job_id = batch.queued_at = None
            batch.created_at = now - timedelta(minutes=16)
        await asyncio.gather(worker.connector_sync_tick(ctx), worker.connector_sync_tick(ctx))
        assert await Job(original, pool, _queue_name=queue).status() == JobStatus.queued
        assert await pool.exists(job_key_prefix + original)
        assert await pool.zrange(queue, 0, -1) == [original.encode()]
        async with worker._session(context, tenant) as db:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            assert batch and batch.worker_job_id == original
            batch.queued_at = now - timedelta(minutes=16)
        await worker.connector_sync_tick(ctx)
        assert await pool.zrange(queue, 0, -1) == [original.encode()]
        await pool.set(in_progress_key_prefix + original, b"1")
        await pool.delete(job_key_prefix + original)
        await pool.zrem(queue, original)
        await worker.connector_sync_tick(ctx)
        assert not await pool.exists(job_key_prefix + original)
        assert not await pool.zcard(queue)
        await pool.delete(in_progress_key_prefix + original)
        await pool.set(result_key_prefix + original, b"completed")
        await asyncio.gather(worker.connector_sync_tick(ctx), worker.connector_sync_tick(ctx))
        retry = f"batch:{batch_id}:2"
        assert await pool.zrange(queue, 0, -1) == [retry.encode()]
        async with worker._session(context, tenant) as db:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            assert batch and batch.worker_job_id == retry
            batch.queued_at = now - timedelta(minutes=16)
        await pool.delete(result_key_prefix + original)
        await worker.connector_sync_tick(ctx)
        assert await pool.zrange(queue, 0, -1) == [retry.encode()]
        await pool.set(in_progress_key_prefix + retry, b"1")
        await pool.delete(job_key_prefix + retry)
        await pool.zrem(queue, retry)
        await worker.connector_sync_tick(ctx)
        assert not await pool.zcard(queue) and not await pool.exists(job_key_prefix + original)
    context.arq_pool = None
    await process_batch_job(batch_id, context)
    await process_batch_job(batch_id, context)
    async with worker._session(context, tenant) as db:
        assert (
            await db.scalars(
                select(Review.external_id).where(Review.connection_id == connection_id)
            )
        ).all() == ["q:123"]
        manual_job = await db.get(AnalyzeBatchJob, manual_id)
        assert manual_job and manual_job.status == BatchJobStatus.QUEUED
        assert manual_job.worker_job_id is None and manual_job.queued_at is None
    fetch.assert_awaited_once()


async def test_legacy_recovery_checks_the_recorded_original_and_retry_ids() -> None:
    batch = AnalyzeBatchJob(id=uuid4(), tenant_id=uuid4())
    original = f"batch:{batch.id}:3"
    legacy_retry = f"batch:{batch.id}:retry:20240101000000"
    batch.worker_job_id = legacy_retry
    queue = "imga-batch"
    async with FakeRedis() as fake, ArqRedis(connection_pool=fake.connection_pool) as pool:
        await pool.enqueue_job(
            "process_batch_task",
            str(batch.id),
            str(batch.tenant_id),
            _job_id=legacy_retry,
            _queue_name=queue,
            _defer_by=60,
        )
        assert await worker._confirm_batch_delivery(pool, batch, 3)
        assert await pool.zrange(queue, 0, -1) == [legacy_retry.encode()]
        await pool.delete(job_key_prefix + legacy_retry)
        await pool.zrem(queue, legacy_retry)
        await pool.set(in_progress_key_prefix + original, b"1")
        assert await worker._confirm_batch_delivery(pool, batch, 3)
        assert not await pool.zcard(queue)
        await pool.delete(in_progress_key_prefix + original)
        await pool.set(job_key_prefix + original, b"detached")
        await pool.set(result_key_prefix + original, b"completed")
        assert not await worker._confirm_batch_delivery(pool, batch, 3)
        assert not await pool.zcard(queue)
        await pool.delete(job_key_prefix + original, result_key_prefix + original)
        assert await worker._confirm_batch_delivery(pool, batch, 3)
        assert batch.worker_job_id == original
        assert await pool.zrange(queue, 0, -1) == [original.encode()]


async def test_soft_delete_stops_fetch_before_staging(
    context: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant, _ = semi_auto_tenant
    entered, resume = asyncio.Event(), asyncio.Event()

    async def wait_for_deletion(*args: object, **kwargs: object) -> ConnectorResult:
        entered.set()
        await resume.wait()
        return ConnectorResult(
            records=[SourceRecord("review", "rv:1", "Yorum", None, "Mağaza Yorumu")]
        )

    monkeypatch.setattr(worker, "fetch_internal", wait_for_deletion)
    async with worker._session(context, tenant) as db:
        link = DataConnection(
            tenant_id=tenant,
            kind="asakai",
            external_account_id="927951",
            display_name="Örnek",
            config={"streams": ["review"]},
            sync_interval_minutes=60,
        )
        db.add(link)
        await db.flush()
        run = await new_internal_run(db, link, "manual", user.id)
    async with asyncio.TaskGroup() as group:
        group.create_task(worker.process_connection_run(tenant, run.id, context))
        try:
            await asyncio.wait_for(entered.wait(), timeout=10)
            async with context.admin_session_factory() as db, db.begin():
                await TenantService(db, AuditService(db)).soft_delete(tenant, actor_user_id=user.id)
        finally:
            resume.set()
    async with worker._session(context, tenant) as db:
        saved = await db.get(DataSyncRun, run.id)
        connection = await db.get(DataConnection, link.id)
        assert saved and saved.status == "failed" and saved.error_code == "tenant_deleted"
        assert saved.finished_at is not None and saved.batch_job_id is None
        assert connection and connection.status == "paused" and connection.next_sync_at is None
        assert await db.scalar(select(func.count()).select_from(DataSourceRecord)) == 0


async def test_deleted_tenant_excluded_from_tick_and_preexisting_queued_run(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, connection_id, user = linked
    run_id = await _manual(context, tenant, user)
    async with context.admin_session_factory() as db, db.begin():
        tenant_row = await db.get(Tenant, tenant)
        connection = await db.get(DataConnection, connection_id)
        assert tenant_row and connection
        tenant_row.deleted_at = datetime.now(UTC)
        connection.next_sync_at = datetime.now(UTC) - timedelta(hours=1)
        connection.sync_interval_minutes = 60
        connection.lease_until = None
    pool = AsyncMock()
    context.arq_pool = pool
    fetch = AsyncMock(return_value=_result())
    monkeypatch.setattr(worker, "fetch_trendyol", fetch)
    await worker.connector_sync_tick({"worker_context": context})
    pool.enqueue_job.assert_not_awaited()
    await worker.process_connection_run(tenant, run_id, context)
    fetch.assert_not_awaited()
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "failed" and run.error_code == "tenant_deleted"


async def test_soft_delete_cancels_queued_delivery_and_stale_worker_claim(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _, user = linked
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=_result()))
    pool = AsyncMock()
    pool.enqueue_job.side_effect = ConnectionError
    context.arq_pool = pool
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "delivering" and run.batch_job_id
        batch_id = run.batch_job_id
        batch = await db.get(AnalyzeBatchJob, batch_id)
        assert batch and batch.status == BatchJobStatus.QUEUED
        async with context.admin_session_factory() as deletion, deletion.begin():
            await TenantService(deletion, AuditService(deletion)).soft_delete(tenant)
        claim = await BatchAnalyzeService(db, AuditService(db)).mark_processing(batch_id)
        assert claim.status == BatchJobStatus.CANCELLED and claim.last_error == "tenant_deleted"
    pool.enqueue_job.reset_mock()
    await worker.connector_sync_tick({"worker_context": context})
    await worker.process_connection_run(tenant, run_id, context)
    pool.enqueue_job.assert_not_awaited()
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "failed" and run.error_code == "tenant_deleted"
        assert await db.scalar(select(func.count()).select_from(DataSourceRecord)) == 0
        assert await db.scalar(select(func.count()).select_from(Review)) == 0


async def test_upload_rollback_discards_csv_and_ledger(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
) -> None:
    tenant, _, user = linked
    async with context.app_session_factory() as db:
        async with db.begin() as transaction:
            await set_current_tenant(db, tenant)
            run = await create_manual_run(
                db,
                tenant,
                user,
                kinds=["reviews"],
                lookback_days=90,
                auto_create_tickets=False,
                reviews=[SourceRecord("reviews", "r:123", "Ürün sağlam.", None, "Trendyol Yorum")],
                upload_dir=context.settings.upload_dir,
            )
            assert run.batch_job_id
            assert list(context.settings.upload_dir.rglob("*.csv"))
            await transaction.rollback()
        async with db.begin():
            await set_current_tenant(db, tenant)
            assert await db.scalar(select(func.count()).select_from(DataSourceRecord)) == 0
            assert await db.scalar(select(func.count()).select_from(AnalyzeBatchJob)) == 0
    assert not list(context.settings.upload_dir.rglob("*.csv"))


async def test_cron_schedules_only_due_internal_connection(
    context: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    now = datetime.now(UTC)
    streams = ["social_comment", "contacts"]
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant_id)
        links = [
            DataConnection(
                tenant_id=tenant_id,
                kind=kind,
                display_name="Örnek",
                external_account_id=str(uuid4()) if kind == "messai" else "77951",
                secret_encrypted=b"fixture" if kind == "trendyol" else None,
                status=status,
                sync_interval_minutes=120,
                next_sync_at=now + timedelta(hours=delta),
                created_by_user_id=user.id,
                config={
                    "streams": streams if kind == "messai" else ["review"],
                    "backfill_days": 47,
                },
            )
            for kind, status, delta in [
                ("messai", "active", -1),
                ("trendyol", "paused", -1),
                ("asakai", "active", 1),
            ]
        ]
        db.add_all(links)
    pool = AsyncMock()
    context.arq_pool = pool
    await worker.connector_sync_tick({"worker_context": context})
    await worker.connector_sync_tick({"worker_context": context})
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant_id)
        run = (await db.scalars(select(DataSyncRun))).one()
        assert (run.connection_id, run.status, run.trigger, run.triggered_by_user_id) == (
            links[0].id,
            "queued",
            "schedule",
            user.id,
        )
        assert run.stats["kinds"] == streams and run.stats["lookback_days"] == 47
        assert run.stats["auto_create_tickets"] is False
        pool.enqueue_job.assert_awaited_once_with(
            "process_connection_sync_task", str(tenant_id), str(run.id), _queue_name="imga-batch"
        )


async def test_cron_skip_locked_and_lease_recovery(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, connection_id, user = linked
    pool = AsyncMock()
    context.arq_pool = pool
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        link = await db.get(DataConnection, connection_id)
        assert link
        link.sync_interval_minutes = 60
        link.next_sync_at = datetime.now(UTC) - timedelta(minutes=1)
    ctx = {"worker_context": context}
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        await db.get(DataConnection, connection_id, with_for_update=True)
        await worker.connector_sync_tick(ctx)
        pool.enqueue_job.assert_not_awaited()
    await asyncio.gather(worker.connector_sync_tick(ctx), worker.connector_sync_tick(ctx))
    pool.enqueue_job.assert_awaited_once()
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        link = await db.get(DataConnection, connection_id)
        assert (
            link
            and link.lease_until
            and link.lease_until > datetime.now(UTC) + timedelta(minutes=29)
        )
        run = (await db.scalars(select(DataSyncRun))).one()
        run_id = run.id
        assert run.trigger == "schedule" and run.triggered_by_user_id == user
        run.status = "fetching"
        link.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    await worker.connector_sync_tick(ctx)
    assert pool.enqueue_job.await_count == 2
    monkeypatch.setattr(
        worker, "fetch_trendyol", AsyncMock(side_effect=TrendyolError("trendyol_forbidden"))
    )
    await worker.process_connection_run(tenant, run_id, context)
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = (await db.scalars(select(DataSyncRun))).one()
        assert (
            run.id == run_id and run.status == "failed" and run.error_code == "trendyol_forbidden"
        )
        assert run.finished_at is not None


async def test_retained_arq_result_requeues_batch_once(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, _, user = linked
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=_result()))
    context.arq_pool = AsyncMock()
    context.arq_pool.enqueue_job.side_effect = ConnectionError
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.batch_job_id and run.status == "delivering"
        batch_id = run.batch_job_id
    async with FakeRedis() as fake, ArqRedis(connection_pool=fake.connection_pool) as pool:
        old = f"batch:{batch_id}:1"
        await pool.set(result_key_prefix + old, b"finished")
        context.arq_pool = pool
        await worker.process_connection_run(tenant, run_id, context)
        await worker.connector_sync_tick({"worker_context": context})
        await worker.process_connection_run(tenant, run_id, context)
        async with worker._session(context, tenant) as db:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            next_id = f"batch:{batch_id}:2"
            assert batch and batch.status == BatchJobStatus.QUEUED
            assert batch.worker_job_id == next_id
            assert await Job(next_id, pool, _queue_name="imga-batch").status() == JobStatus.queued
            assert await pool.zrange("imga-batch", 0, -1) == [next_id.encode()]
            run = await db.get(DataSyncRun, run_id)
            assert run and run.status == "done" and run.stats["delivery_attempt"] == 1
    context.arq_pool = None


@pytest.mark.parametrize(
    ("batch_status", "run_status"),
    [
        (BatchJobStatus.PROCESSING, "done"),
        (BatchJobStatus.COMPLETED, "done"),
        (BatchJobStatus.CANCELLED, "failed"),
        (BatchJobStatus.FAILED, "failed"),
    ],
)
async def test_tick_reconciles_delivery_without_restarting_batch(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    batch_status: BatchJobStatus,
    run_status: str,
) -> None:
    tenant, _, user = linked
    fetch = AsyncMock(return_value=_result())
    monkeypatch.setattr(worker, "fetch_trendyol", fetch)
    pool = AsyncMock()
    pool.enqueue_job.side_effect = ConnectionError
    context.arq_pool = pool
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "delivering" and run.batch_job_id
        batch_id = run.batch_job_id
        batch = await db.get(AnalyzeBatchJob, batch_id)
        assert batch
        batch.status = batch_status
        batch.last_checkpoint_row = 1
    pool.enqueue_job.reset_mock(side_effect=True)
    await worker.connector_sync_tick({"worker_context": context})
    pool.enqueue_job.assert_awaited_once_with(
        "process_connection_sync_task", str(tenant), str(run_id), _queue_name="imga-batch"
    )
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        batch = await db.get(AnalyzeBatchJob, batch_id)
        assert batch and batch.status == batch_status and batch.last_checkpoint_row == 1
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == run_status
    assert pool.enqueue_job.await_count == 1
    fetch.assert_awaited_once()


async def test_review_file_preserves_api_schedule_cursor_and_health(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID]
) -> None:
    tenant, cid, user = linked
    context.arq_pool = AsyncMock()
    old = datetime.now(UTC) - timedelta(days=3)
    cursor: dict[str, object] = {"questions": old.isoformat()}
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.sync_interval_minutes = 60
        connection.last_sync_at = connection.last_success_at = connection.next_sync_at = old
        connection.cursor, connection.status, connection.last_error = (
            cursor,
            "error",
            "trendyol_auth_failed",
        )
    for status in ("done", "empty"):
        async with worker._session(context, tenant) as db:
            run = await create_manual_run(
                db,
                tenant,
                user,
                kinds=["reviews"],
                lookback_days=7,
                auto_create_tickets=False,
                reviews=[SourceRecord("reviews", "r:1", "Güzel", old, "Trendyol Yorum")],
                upload_dir=context.settings.upload_dir,
            )
            run_id = run.id
        await worker.process_connection_run(tenant, run_id, context)
        async with worker._session(context, tenant) as db:
            finished = await db.get(DataSyncRun, run_id)
            connection = await db.get(DataConnection, cid)
            assert finished and finished.status == status and connection
            assert (
                connection.last_sync_at
                == connection.next_sync_at
                == connection.last_success_at
                == old
            )
            assert (connection.cursor, connection.status, connection.last_error) == (
                cursor,
                "error",
                "trendyol_auth_failed",
            )


@pytest.mark.parametrize(("age", "expected"), [(1, 30), (76, 78), (500, 365)])
def test_schedule_covers_backlog_and_overlap(age: int, expected: int) -> None:
    now = datetime.now(UTC)
    oldest = now - timedelta(days=age)
    link = DataConnection(created_at=oldest, last_success_at=oldest, cursor={})
    assert worker._scheduled_days(link, now) == expected
    link.cursor = {"questions": now.isoformat(), "claims": oldest.isoformat()}
    assert worker._scheduled_days(link, now) == expected


async def test_resume_uses_saved_page_and_original_window(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, cid, user = linked
    requests: list[tuple[str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        page, end = request.url.params["page"], request.url.params["endDate"]
        requests.append((page, end))
        if len(requests) == 2:
            raise asyncio.CancelledError
        ids = [1] if page == "0" else [1, 2]
        return httpx.Response(
            200,
            json={
                "totalPages": 2,
                "content": [
                    {"id": n, "text": f"Soru {n}", "creationDate": int(end) - n} for n in ids
                ],
            },
        )

    monkeypatch.setattr(trendyol_connector, "_pace", AsyncMock())
    monkeypatch.setattr(
        worker,
        "fetch_trendyol",
        partial(trendyol_connector.fetch_trendyol, transport=httpx.MockTransport(respond)),
    )
    context.arq_pool = AsyncMock()
    run_id = await _manual(context, tenant, user)
    with pytest.raises(asyncio.CancelledError):
        await worker.process_connection_run(tenant, run_id, context)
    assert list(context.settings.upload_dir.rglob("pages.sqlite"))
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    await worker.connector_sync_tick({"worker_context": context})
    await worker.process_connection_run(tenant, run_id, context)
    assert [p for p, _ in requests] == ["0", "1", "1"]
    assert len({end for _, end in requests}) == 1
    assert not list(context.settings.upload_dir.rglob("pages.sqlite"))
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "done" and run.fetched_count == run.new_count == 2


async def test_short_manual_fetch_preserves_older_api_backlog(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, cid, user = linked
    old = datetime.now(UTC) - timedelta(days=74)
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.last_success_at = old
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=TrendyolResult()))
    run_id = await _manual(context, tenant, user)
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection and connection.last_success_at and connection.last_success_at > old
        assert connection.cursor == dict.fromkeys(("questions", "claims"), old.isoformat())
        assert worker._scheduled_days(connection, old + timedelta(days=74)) == 76


@pytest.mark.parametrize("outcome", ["both_failed", "empty_sibling", "with_records", "claims_only"])
async def test_partial_and_failed_fetch_preserve_last_full_success(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    tenant, cid, user = linked
    context.arq_pool = AsyncMock()
    old = datetime.now(UTC) - timedelta(days=15)
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.last_success_at = old
    errors = {"claims": "trendyol_forbidden"}
    if outcome == "both_failed":
        errors["questions"] = "trendyol_forbidden"
    if outcome == "with_records":
        result = _result()
        result.errors = errors
        fetch = AsyncMock(return_value=result)
    else:
        fetch = AsyncMock(side_effect=TrendyolError("trendyol_forbidden", errors))
    monkeypatch.setattr(worker, "fetch_trendyol", fetch)
    kinds = ["claims", "claims"] if outcome == "claims_only" else ["questions", "claims"]
    run_id = await _manual(context, tenant, user, kinds)
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        connection = await db.get(DataConnection, cid)
        assert run and connection and run.stats["errors"] == errors
        assert run.status == ("done" if outcome == "with_records" else "failed")
        assert run.stats["partial"] is (outcome in ("empty_sibling", "with_records"))
        assert connection.last_success_at == old and connection.last_error == "trendyol_forbidden"
        assert connection.status == (
            "error" if outcome in ("both_failed", "claims_only") else "active"
        )


@pytest.mark.parametrize("reverse", [False, True])
async def test_mixed_forbidden_and_unavailable_keeps_next_schedule_active(
    context: WorkerContext,
    linked: tuple[UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
    reverse: bool,
) -> None:
    tenant, cid, user = linked
    context.arq_pool = AsyncMock()
    items = [("questions", "trendyol_forbidden"), ("claims", "trendyol_unavailable")]
    errors = dict(reversed(items) if reverse else items)
    old = datetime.now(UTC) - timedelta(days=5)
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.sync_interval_minutes, connection.last_success_at = 60, old
    monkeypatch.setattr(
        worker,
        "fetch_trendyol",
        AsyncMock(side_effect=TrendyolError(next(iter(errors.values())), errors)),
    )
    run_id = await _manual(context, tenant, user, list(errors))
    await worker.process_connection_run(tenant, run_id, context)
    async with worker._session(context, tenant) as db:
        run = await db.get(DataSyncRun, run_id)
        connection = await db.get(DataConnection, cid)
        assert run and run.error_code == "trendyol_forbidden" and run.stats["errors"] == errors
        assert run.status == "failed" and connection and connection.status == "active"
        assert connection.last_error == "trendyol_forbidden" and connection.last_success_at == old
        assert connection.next_sync_at and connection.next_sync_at > datetime.now(UTC)
        connection.next_sync_at = datetime.now(UTC) - timedelta(seconds=1)
    await worker.connector_sync_tick({"worker_context": context})
    async with worker._session(context, tenant) as db:
        scheduled = await db.scalar(select(DataSyncRun).where(DataSyncRun.trigger == "schedule"))
        assert scheduled and scheduled.status == "queued"


async def test_row_cap_defers_only_new_records_oldest_first(
    context: WorkerContext, linked: tuple[UUID, UUID, UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, cid, user = linked
    context.arq_pool = AsyncMock()
    context.settings = replace(context.settings, max_rows=2)
    now = datetime.now(UTC)
    rows = [
        SourceRecord(
            "questions", f"q:{n}", f"Soru {n}", now + timedelta(seconds=n), "Trendyol Soru"
        )
        for n in (4, 1, 3, 2)
    ]
    monkeypatch.setattr(worker, "fetch_trendyol", AsyncMock(return_value=TrendyolResult(rows)))
    async with worker._session(context, tenant) as db:
        connection = await db.get(DataConnection, cid)
        assert connection
        connection.sync_interval_minutes, connection.next_sync_at = 60, now
    for i, expected in enumerate(({"q:1", "q:2"}, {"q:3", "q:4"})):
        run_id = await _manual(context, tenant, user)
        await worker.process_connection_run(tenant, run_id, context)
        async with worker._session(context, tenant) as db:
            run = await db.get(DataSyncRun, run_id)
            assert run and run.stats["truncated"] is (i == 0)
            assert (run.new_count, run.skipped_existing_count, run.stats["deferred_count"]) == (
                2,
                2 * i,
                2 - 2 * i,
            )
            assert (
                set(
                    await db.scalars(
                        select(DataSourceRecord.external_id).where(
                            DataSourceRecord.run_id == run_id
                        )
                    )
                )
                == expected
            )
            connection = await db.get(DataConnection, cid)
            assert connection and connection.next_sync_at == now
