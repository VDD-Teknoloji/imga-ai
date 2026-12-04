from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
import pytest_asyncio
from arq.connections import ArqRedis
from arq.constants import result_key_prefix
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
    User,
)
from sqlalchemy import func, select

from imga_api.services import trendyol_connector
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.connection_sync import create_manual_run
from imga_api.services.source_record import SourceRecord
from imga_api.services.trendyol_connector import TrendyolError, TrendyolResult
from imga_api.settings import Settings
from imga_api.workers import connection_sync as worker
from imga_api.workers.batch_analyzer import WorkerContext, build_worker_context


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
    await worker.connector_sync_tick({"worker_context": context})
    pool.enqueue_job.assert_awaited_once_with(
        "process_connection_sync_task", str(tenant), str(run_id), _queue_name="imga-batch"
    )
    await worker.process_connection_sync_task({"worker_context": context}, str(tenant), str(run_id))
    pool.enqueue_job.assert_awaited_with(
        "process_batch_task",
        str(batch_id),
        str(tenant),
        _job_id=f"batch:{batch_id}:2",
        _queue_name="imga-batch",
    )
    fetch.assert_awaited_once()
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant)
        run = await db.get(DataSyncRun, run_id)
        assert run and run.status == "done" and run.batch_job_id == batch_id
        assert await db.scalar(select(func.count()).select_from(AnalyzeBatchJob)) == 1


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
        old = f"batch:{batch_id}:2"
        await pool.set(result_key_prefix + old, b"finished")
        context.arq_pool = pool
        await worker.process_connection_run(tenant, run_id, context)
        async with worker._session(context, tenant) as db:
            run = await db.get(DataSyncRun, run_id)
            assert run and run.status == "delivering" and run.stats["delivery_attempt"] == 2
        await worker.connector_sync_tick({"worker_context": context})
        await worker.process_connection_sync_task(
            {"worker_context": context}, str(tenant), str(run_id)
        )
        await worker.process_connection_run(tenant, run_id, context)
        async with worker._session(context, tenant) as db:
            batch = await db.get(AnalyzeBatchJob, batch_id)
            assert batch and batch.status == BatchJobStatus.QUEUED
            assert (
                await Job(f"batch:{batch_id}:3", pool, _queue_name="imga-batch").status()
                == JobStatus.queued
            )
            assert (
                len(
                    [
                        job
                        for job in await pool.queued_jobs(queue_name="imga-batch")
                        if job.function == "process_batch_task"
                    ]
                )
                == 1
            )
            run = await db.get(DataSyncRun, run_id)
            assert run and run.status == "done" and run.stats["delivery_attempt"] == 3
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
