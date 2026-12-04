import asyncio
import os
from collections.abc import AsyncIterator
from copy import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
import pytest_asyncio
from cachetools import TTLCache
from fastapi.testclient import TestClient
from imga_core import AnalysisPipeline, AnalysisResult
from imga_db import set_current_tenant
from imga_db.models import (
    AnalyzeBatchJob,
    AuditLog,
    BatchJobStatus,
    DataConnection,
    DataSourceRecord,
    DataSyncRun,
    Review,
    Ticket,
    User,
)
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

# isort: split
from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.connection_sync import create_manual_run, finish_run, stage_records
from imga_api.services.connector_batch import (
    insert_connector_review,
    release_unreviewed,
    written_connector_ids,
)
from imga_api.services.source_record import SourceRecord, canonical_csv
from imga_api.settings import BatchSettings
from imga_api.workers import batch_analyzer
from imga_api.workers.batch_analyzer import WorkerContext
from imga_api.workers.cleanup import reap_stale_uploads
from imga_api.workers.connection_sync import _scheduled_days, process_connection_run
from imga_api.workers.file_parser import ParsedRow, iter_rows

from .batch_helpers import fetch_job, login_token, run_worker, upload_csv, write_csv


def _records() -> list[SourceRecord]:
    return [
        SourceRecord(
            kind="reviews",
            external_id=external_id,
            text="Kargo, teslimat ve takip kodu sorunlu.\nHâlâ bekliyorum.",
            occurred_at=datetime(2026, 10, 3, 8, 23, tzinfo=UTC),
            channel="Trendyol Yorum",
            product="Fincan",
            url="https://example.invalid/product",
            customer_external_id="synthetic-customer",
            star_rating=5,
        )
        for external_id in ("r:one", "r:two")
    ]


def test_fixed_profile_and_manual_csv_read_the_same_file_differently(tmp_path: Path) -> None:
    path = tmp_path / "connector.csv"
    records = _records()
    path.write_bytes(canonical_csv(records, source="trendyol"))
    options = {"channel": "ürün", "product_line": "kanal"}
    fixed = list(
        iter_rows(
            path, text_column="unused", dimension_mapping=options, import_profile="connector_v1"
        )
    )
    assert [row.external_id for row in fixed] == [record.external_id for record in records]
    row = fixed[0]
    assert (row.text, row.review_date, row.source, row.source_url) == (
        records[0].text,
        records[0].occurred_at,
        "trendyol",
        records[0].url,
    )
    assert (row.channel, row.product_line, row.customer_external_id) == (
        records[0].channel,
        records[0].product,
        records[0].customer_external_id,
    )
    assert row.star_rating == 5 and row.nps_score is None
    manual = next(iter_rows(path, text_column="yorum", dimension_mapping=options))
    assert (manual.channel, manual.product_line) == (records[0].product, records[0].channel)
    assert manual.external_id is None and manual.star_rating is None


@pytest.mark.parametrize("auto_create", [False, True])
async def test_worker_persists_source_identity_and_disconnect_preserves_reviews(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    auto_create: bool,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    path = tmp_path / "reviews.csv"
    records = _records()
    path.write_bytes(canonical_csv(records, source="trendyol"))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        connection = DataConnection(
            tenant_id=tenant_id, kind="trendyol", display_name="Test", external_account_id="123"
        )
        admin_session.add(connection)
        await admin_session.flush()
        connection_id = connection.id
        service = BatchAnalyzeService(admin_session, AuditService(admin_session))
        job = await service.create_job(
            tenant_id=tenant_id,
            triggered_by_user_id=user.id,
            file_name=path.name,
            file_path=str(path),
            file_size_bytes=path.stat().st_size,
            text_column="yorum",
            source_column="kaynak",
            date_column="tarih",
            total_rows=len(records),
            auto_create_tickets=auto_create,
            connection_id=connection_id,
            import_profile="connector_v1",
        )
        job_id = job.id
        admin_session.expunge(job)
    await run_worker(batch_client, job_id)
    completed = await fetch_job(admin_session, job_id)
    assert completed.status == BatchJobStatus.COMPLETED
    assert completed.succeeded_rows == 2
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        reviews = (
            await admin_session.scalars(
                select(Review).where(Review.batch_job_id == job_id).order_by(Review.external_id)
            )
        ).all()
        assert len(reviews) == len(records)
        for review, record in zip(reviews, records, strict=True):
            assert (review.external_id, review.connection_id) == (record.external_id, connection_id)
            assert (review.text, review.review_date) == (record.text, record.occurred_at)
            assert (review.source, review.channel, review.product_line) == (
                "trendyol",
                record.channel,
                record.product,
            )
            assert (review.source_url, review.customer_external_id) == (
                record.url,
                record.customer_external_id,
            )
            assert review.star_rating == 5 and review.nps_score is None
        await admin_session.delete(connection)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        assert list(
            await admin_session.scalars(
                select(Review.connection_id).where(Review.batch_job_id == job_id)
            )
        ) == [None, None]


@pytest.mark.parametrize("already_processing", [False, True])
async def test_manual_upload_cannot_activate_connector_profile(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    already_processing: bool,
) -> None:
    user, tenant_id, password = semi_auto_tenant
    path = tmp_path / "connector-looking.csv"
    path.write_bytes(canonical_csv(_records(), source="trendyol"))
    token = login_token(batch_client, user.email, password, tenant_id)
    response = upload_csv(
        batch_client, token=token, path=path, text_column="yorum", source_column="kaynak"
    )
    assert response.status_code == 201, response.text
    job_id = UUID(response.json()["job_id"])
    if already_processing:
        async with admin_session.begin():
            await set_current_tenant(admin_session, tenant_id)
            service = BatchAnalyzeService(admin_session, AuditService(admin_session))
            started = await service.mark_processing(job_id)
            assert started.status == BatchJobStatus.PROCESSING
            admin_session.expunge(started)
    await run_worker(batch_client, job_id)
    job = await fetch_job(admin_session, job_id)
    assert job.status == BatchJobStatus.COMPLETED
    assert job.import_profile is None and job.duplicates_skipped == 1
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        reviews = (
            await admin_session.scalars(select(Review).where(Review.batch_job_id == job_id))
        ).all()
        assert len(reviews) == 2
        assert all(
            row.connection_id is None and row.star_rating is None and row.external_id is None
            for row in reviews
        )


@pytest_asyncio.fixture
async def connector_worker(
    _batch_env: None, stub_batch_pipeline: AnalysisPipeline
) -> AsyncIterator[WorkerContext]:
    context = await batch_analyzer.build_worker_context(
        pipeline=stub_batch_pipeline,
        tenant_config_cache=TTLCache(maxsize=10, ttl=60),
        settings=BatchSettings(chunk_size=1),
    )
    try:
        yield context
    finally:
        await context.dispose()


async def _import_reviews(
    db: AsyncSession,
    tenant_id: UUID,
    user_id: UUID,
    records: list[SourceRecord],
    directory: Path,
    *,
    tickets: bool = False,
) -> tuple[UUID, UUID]:
    async with db.begin():
        await set_current_tenant(db, tenant_id)
        if not await db.scalar(
            select(DataConnection.id).where(DataConnection.tenant_id == tenant_id)
        ):
            db.add(
                DataConnection(
                    tenant_id=tenant_id,
                    kind="trendyol",
                    display_name="Test",
                    external_account_id="123",
                    secret_encrypted=b"test-only",
                )
            )
            await db.flush()
        run = await create_manual_run(
            db,
            tenant_id,
            user_id,
            kinds=["reviews"],
            lookback_days=30,
            auto_create_tickets=tickets,
            reviews=records,
            upload_dir=directory,
        )
        assert run.batch_job_id is not None
        return run.id, run.batch_job_id


async def test_two_worker_contexts_claim_the_same_connector_batch_once(
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    records = _records()
    _, job_id = await _import_reviews(admin_session, tenant_id, user.id, records, tmp_path)
    second_worker = await batch_analyzer.build_worker_context(
        pipeline=copy(connector_worker.pipeline),
        tenant_config_cache=TTLCache(maxsize=10, ttl=60),
        settings=connector_worker.settings,
    )
    queued_reads = asyncio.Barrier(2)
    get_job = BatchAnalyzeService.get_job

    async def read_together(
        service: BatchAnalyzeService, target: UUID, *, lock: bool = False
    ) -> AnalyzeBatchJob:
        job = await get_job(service, target, lock=lock)
        if job.id == job_id and job.status == BatchJobStatus.QUEUED and not lock:
            await asyncio.wait_for(queued_reads.wait(), timeout=10)
        return job

    entered, resume = asyncio.Event(), asyncio.Event()
    model = connector_worker.pipeline.analyze_batch_async

    async def hold_analysis(texts: list[str], **kwargs: Any) -> list[AnalysisResult]:
        entered.set()
        await resume.wait()
        return await model(texts, **kwargs)

    analyze = AsyncMock(side_effect=hold_analysis)
    monkeypatch.setattr(BatchAnalyzeService, "get_job", read_together)
    workers = [connector_worker, second_worker]
    for context in workers:
        monkeypatch.setattr(context.pipeline, "analyze_batch_async", analyze)
    deliveries = [asyncio.create_task(batch_analyzer.process_batch_job(job_id, c)) for c in workers]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        returned, _ = await asyncio.wait(
            deliveries, return_when=asyncio.FIRST_COMPLETED, timeout=10
        )
        assert len(returned) == 1 and analyze.await_count == 1
        ongoing = await fetch_job(admin_session, job_id)
        assert ongoing.status == BatchJobStatus.PROCESSING and ongoing.processed_rows == 0
    finally:
        resume.set()
        try:
            await asyncio.wait_for(asyncio.gather(*deliveries), timeout=20)
        finally:
            await second_worker.dispose()
    assert analyze.await_count == len(records)
    completed = await fetch_job(admin_session, job_id)
    assert completed.status == BatchJobStatus.COMPLETED and completed.failed_rows == 0
    assert completed.processed_rows == completed.succeeded_rows == len(records)
    async with admin_session.begin():
        reviews = await admin_session.scalars(
            select(Review.external_id)
            .where(Review.batch_job_id == job_id)
            .order_by(Review.external_id)
        )
        assert list(reviews) == [record.external_id for record in records]
        transitions = await admin_session.scalars(
            select(AuditLog.action).where(AuditLog.resource_id == job_id)
        )
        assert sorted(transitions) == ["batch.completed", "batch.created", "batch.processing"]


async def test_cancel_during_inference_then_reimport_writes_one_review(
    batch_client: TestClient,
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant, password = semi_auto_tenant
    records = [_records()[0]]
    run_id, old_job = await _import_reviews(admin_session, tenant, user.id, records, tmp_path)
    connector_worker.arq_pool = AsyncMock()
    await process_connection_run(tenant, run_id, connector_worker)
    entered, resume = asyncio.Event(), asyncio.Event()
    analyze = connector_worker.pipeline.analyze_batch_async

    async def pause_first(texts: list[str], **kwargs: Any) -> list[AnalysisResult]:
        if not entered.is_set():
            entered.set()
            await asyncio.wait_for(resume.wait(), timeout=20)
        return await analyze(texts, **kwargs)

    monkeypatch.setattr(connector_worker.pipeline, "analyze_batch_async", pause_first)
    old_worker = asyncio.create_task(batch_analyzer.process_batch_job(old_job, connector_worker))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        token = login_token(batch_client, user.email, password, tenant)
        cancelled = batch_client.delete(
            f"/tenants/me/analyze/batch/{old_job}", headers={"Authorization": f"Bearer {token}"}
        )
        assert cancelled.status_code == 200
        _, new_job = await _import_reviews(admin_session, tenant, user.id, records, tmp_path)
        await asyncio.wait_for(run_worker(batch_client, new_job), timeout=10)
    finally:
        resume.set()
        await asyncio.wait_for(old_worker, timeout=10)
    old = await fetch_job(admin_session, old_job)
    new = await fetch_job(admin_session, new_job)
    assert old.status == BatchJobStatus.CANCELLED and old.duplicates_skipped == 1
    assert new.status == BatchJobStatus.COMPLETED and new.processed_rows == new.total_rows == 1
    async with admin_session.begin():
        assert list(
            await admin_session.scalars(
                select(Review.batch_job_id).where(Review.tenant_id == tenant)
            )
        ) == [new_job]
        assert list(
            await admin_session.scalars(
                select(DataSourceRecord.external_id).where(DataSourceRecord.tenant_id == tenant)
            )
        ) == [records[0].external_id]


@pytest.mark.parametrize("tickets", [False, True])
async def test_write_time_unique_conflict_keeps_sibling_and_rolls_back_side_effects(
    tickets: bool,
    batch_client: TestClient,
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant, _ = semi_auto_tenant
    shared = replace(
        _records()[0],
        text="Kargom kargocu gelmedi, teslimat ulaşmadı, takip kodu yanlış, çok kötü hizmet",
    )
    assert shared.occurred_at is not None
    earlier = replace(
        shared, external_id="r:second", occurred_at=shared.occurred_at - timedelta(days=1)
    )
    other = replace(_records()[1], text=shared.text + " Bir kez daha gelmedi.")
    _, job_id = await _import_reviews(
        admin_session, tenant, user.id, [earlier, shared, other], tmp_path, tickets=tickets
    )
    job = await fetch_job(admin_session, job_id)
    path = tmp_path / "competing.csv"
    path.write_bytes(
        canonical_csv([replace(shared, text="Başka kaynak metni"), earlier], source="trendyol")
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant)
        competing = await BatchAnalyzeService(
            admin_session, AuditService(admin_session)
        ).create_job(
            tenant_id=tenant,
            triggered_by_user_id=user.id,
            connection_id=job.connection_id,
            import_profile="connector_v1",
            file_name=path.name,
            file_path=str(path),
            file_size_bytes=path.stat().st_size,
            text_column="yorum",
            source_column="kaynak",
            total_rows=2,
            auto_create_tickets=False,
        )
        competing_id = competing.id
    connector_worker.settings = replace(connector_worker.settings, chunk_size=3)
    checked, resume = asyncio.Event(), asyncio.Event()
    write_order: dict[UUID | None, list[str | None]] = {}

    async def observe_write(db: AsyncSession, review: Review) -> bool:
        write_order.setdefault(review.batch_job_id, []).append(review.external_id)
        return await insert_connector_review(db, review)

    async def pause_after_lookup(
        db: AsyncSession, tenant_id: UUID, connection_id: UUID, rows: list[ParsedRow]
    ) -> set[str | None]:
        result = await written_connector_ids(db, tenant_id, connection_id, rows)
        if len(rows) == 3:
            assert result == set()
            assert [row.external_id for row in rows] == [
                earlier.external_id,
                shared.external_id,
                other.external_id,
            ]
            checked.set()
            await asyncio.wait_for(resume.wait(), timeout=20)
        return result

    monkeypatch.setattr(batch_analyzer, "written_connector_ids", pause_after_lookup)
    monkeypatch.setattr(batch_analyzer, "insert_connector_review", observe_write)
    work = asyncio.create_task(batch_analyzer.process_batch_job(job_id, connector_worker))
    try:
        await asyncio.wait_for(checked.wait(), timeout=10)
        await asyncio.wait_for(run_worker(batch_client, competing_id), timeout=10)
    finally:
        resume.set()
        await asyncio.wait_for(work, timeout=10)
    finished = await fetch_job(admin_session, job_id)
    assert finished.status == BatchJobStatus.COMPLETED
    assert finished.processed_rows == finished.succeeded_rows == 3
    assert finished.failed_rows == 0 and finished.duplicates_skipped == 2
    assert write_order[competing_id] == [shared.external_id, earlier.external_id]
    if not tickets:
        assert write_order[job_id] == [shared.external_id, earlier.external_id, other.external_id]
    async with admin_session.begin():
        rows = (await admin_session.scalars(select(Review).where(Review.tenant_id == tenant))).all()
        assert {row.external_id: row.batch_job_id for row in rows} == {
            shared.external_id: competing_id,
            earlier.external_id: competing_id,
            other.external_id: job_id,
        }
        assert len(rows) == 3
        ticket_reviews = list(
            await admin_session.scalars(select(Ticket.review_id).where(Ticket.tenant_id == tenant))
        )
        sibling = next(row for row in rows if row.external_id == other.external_id)
        assert ticket_reviews == ([sibling.id] if tickets else [])
        assert finished.tickets_created == len(ticket_reviews)
        audited = await admin_session.scalars(
            select(AuditLog.resource_id).where(
                AuditLog.tenant_id == tenant, AuditLog.action == "review.analyzed"
            )
        )
        assert list(audited) == ([sibling.id] if tickets else [])


@pytest.mark.parametrize("previous_successes", [0, 1])
async def test_queued_job_counts_reviewed_rows_once_across_checkpoint(
    previous_successes: int,
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    records = [
        replace(_records()[0], external_id=f"r:{i}", text=f"Ürün için yorum {i}") for i in range(3)
    ]
    earlier_run, earlier_job = await _import_reviews(
        admin_session, tenant_id, user.id, records[1:], tmp_path
    )
    await process_connection_run(tenant_id, earlier_run, connector_worker)
    service = BatchAnalyzeService(admin_session, AuditService(admin_session))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        await admin_session.execute(
            delete(DataSourceRecord).where(DataSourceRecord.run_id == earlier_run)
        )
    _, job_id = await _import_reviews(admin_session, tenant_id, user.id, records, tmp_path)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        job = await service.get_job(job_id)
        # A crash can leave a committed Review ahead of its progress write.
        owned = await admin_session.scalar(
            select(Review).where(Review.batch_job_id == earlier_job, Review.external_id == "r:1")
        )
        assert owned is not None
        owned.batch_job_id = job_id
        job.processed_rows = job.succeeded_rows = previous_successes
        job.last_checkpoint_row = 2 if previous_successes else 0
        await admin_session.flush()
        admin_session.expunge(job)
    model = connector_worker.pipeline.analyze_batch_async

    async def check_progress(texts: list[str], **kwargs: Any) -> list[AnalysisResult]:
        resumed = await fetch_job(admin_session, job_id)
        assert (resumed.processed_rows, resumed.succeeded_rows, resumed.duplicates_skipped) == (
            2,
            2,
            1,
        )
        return await model(texts, **kwargs)

    analyze = AsyncMock(side_effect=check_progress)
    monkeypatch.setattr(connector_worker.pipeline, "analyze_batch_async", analyze)
    await batch_analyzer.process_batch_job(job_id, connector_worker)
    analyze.assert_awaited_once()
    assert analyze.await_args is not None and analyze.await_args.args[0] == [records[0].text]
    completed = await fetch_job(admin_session, job_id)
    assert completed.status == BatchJobStatus.COMPLETED
    assert completed.processed_rows == completed.succeeded_rows == completed.total_rows == 3
    assert (completed.failed_rows, completed.duplicates_skipped, completed.last_checkpoint_row) == (
        0,
        1,
        3,
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        rows = (
            await admin_session.execute(
                select(Review.external_id, Review.batch_job_id)
                .where(Review.tenant_id == tenant_id)
                .order_by(Review.external_id)
            )
        ).all()
        assert list(rows) == [("r:0", job_id), ("r:1", job_id), ("r:2", earlier_job)]


async def test_cancel_cleanup_missing_file_allows_fresh_import(
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    records = _records()
    run_id, job_id = await _import_reviews(admin_session, tenant_id, user.id, records, tmp_path)
    service = BatchAnalyzeService(admin_session, AuditService(admin_session))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        cancelled = await service.cancel_job(job_id=job_id, actor_user_id=user.id)
        os.utime(cancelled.file_path, (1, 1))
        assert reap_stale_uploads(root=tmp_path, retention_hours=1) == 1
        assert not Path(cancelled.file_path).exists()
        admin_session.expunge(cancelled)
    await process_connection_run(tenant_id, run_id, connector_worker)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.CANCELLED
    _, fresh_job = await _import_reviews(admin_session, tenant_id, user.id, records, tmp_path)
    await batch_analyzer.process_batch_job(fresh_job, connector_worker)
    fresh = await fetch_job(admin_session, fresh_job)
    assert fresh.status == BatchJobStatus.COMPLETED and fresh.succeeded_rows == len(records)


@pytest.mark.parametrize("handoff_first", [False, True])
@pytest.mark.parametrize("provider_error", [False, True])
async def test_completed_model_failure_releases_only_missing_review_for_next_fetch(
    handoff_first: bool,
    provider_error: bool,
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    sample = _records()[0]
    question = replace(sample, kind="questions", external_id="q:old", text="Kargom ne zaman gelir?")
    claim = replace(sample, kind="claims", external_id="c:old", text="Kargo iade edildi.")
    now = datetime.now(UTC)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        connection = DataConnection(
            tenant_id=tenant_id,
            kind="trendyol",
            display_name="Test",
            external_account_id="123",
            secret_encrypted=b"test-only",
            cursor={"questions": now.isoformat(), "claims": now.isoformat()},
        )
        admin_session.add(connection)
        await admin_session.flush()
        run = await create_manual_run(
            admin_session,
            tenant_id,
            user.id,
            kinds=["questions", "claims"],
            lookback_days=90,
            auto_create_tickets=False,
        )
        await stage_records(
            admin_session,
            connection,
            run,
            [question, claim],
            tmp_path,
            partial=provider_error,
            errors={"claims": "trendyol_unavailable"} if provider_error else {},
        )
        assert run.batch_job_id is not None
        run_id, job_id, run_start = run.id, run.batch_job_id, run.started_at
        if handoff_first:
            finish_run(connection, run, "done")
        await admin_session.flush()
        admin_session.expunge_all()

    analyze = connector_worker.pipeline.analyze_batch_async

    async def fail_question(texts: list[str], **kwargs: Any) -> list[AnalysisResult]:
        if question.text in texts:
            raise RuntimeError("temporary model error")
        return await analyze(texts, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(connector_worker.pipeline, "analyze_batch_async", fail_question)
        if handoff_first:
            await batch_analyzer.process_batch_job(job_id, connector_worker)
        else:
            await process_connection_run(tenant_id, run_id, connector_worker)

    job = await fetch_job(admin_session, job_id)
    assert job.status == BatchJobStatus.COMPLETED and (job.succeeded_rows, job.failed_rows) == (
        1,
        1,
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        saved_run = await admin_session.get(DataSyncRun, run_id)
        assert saved_run is not None and saved_run.status == "done" and saved_run.stats["partial"]
        saved_conn = await admin_session.get(DataConnection, saved_run.connection_id)
        assert saved_conn is not None
        persisted_job = await BatchAnalyzeService(
            admin_session, AuditService(admin_session)
        ).get_job(job_id)
        await release_unreviewed(admin_session, persisted_job)
        assert (persisted_job.succeeded_rows, persisted_job.failed_rows) == (1, 1)
        window_start = (run_start - timedelta(days=90)).isoformat()
        assert saved_conn.cursor["questions"] == window_start
        assert saved_conn.cursor["claims"] == (
            window_start if provider_error else run_start.isoformat()
        )
        assert list(
            await admin_session.scalars(
                select(DataSourceRecord.external_id).where(DataSourceRecord.run_id == run_id)
            )
        ) == [claim.external_id]
        next_run = await create_manual_run(
            admin_session,
            tenant_id,
            user.id,
            kinds=["questions", "claims"],
            lookback_days=90,
            auto_create_tickets=False,
        )
        await stage_records(
            admin_session, saved_conn, next_run, [question, claim], tmp_path, partial=False
        )
        assert next_run.new_count == next_run.skipped_existing_count == 1
        next_id = next_run.id
    await process_connection_run(tenant_id, next_id, connector_worker)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        ids = await admin_session.scalars(
            select(Review.external_id).where(Review.tenant_id == tenant_id)
        )
        assert set(ids) == {claim.external_id, question.external_id}


@pytest.mark.parametrize("credential_changed", [False, True])
@pytest.mark.parametrize("terminal", ["cancelled", "failed"])
async def test_cancelled_long_api_fetch_reopens_only_released_kind_for_scheduled_sync(
    credential_changed: bool,
    terminal: str,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    old_date = datetime.now(UTC) - timedelta(days=65)
    record = replace(_records()[0], kind="questions", external_id="q:old", occurred_at=old_date)
    service = BatchAnalyzeService(admin_session, AuditService(admin_session))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        connection = DataConnection(
            tenant_id=tenant_id,
            kind="trendyol",
            display_name="Test",
            external_account_id="123",
            secret_encrypted=b"test-only",
        )
        admin_session.add(connection)
        await admin_session.flush()
        run = await create_manual_run(
            admin_session,
            tenant_id,
            user.id,
            kinds=["questions", "claims"],
            lookback_days=90,
            auto_create_tickets=False,
        )
        await stage_records(admin_session, connection, run, [record], tmp_path, partial=False)
        assert run.batch_job_id is not None
        job_id = run.batch_job_id
        await service.mark_processing(job_id)
        finish_run(connection, run, "done")
        assert run.status == "done" and _scheduled_days(connection, datetime.now(UTC)) == 30
        before = dict(connection.cursor)
        last_success = connection.last_success_at
        if credential_changed:
            connection.credential_version += 1
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        if terminal == "cancelled":
            await service.cancel_job(job_id=job_id, actor_user_id=user.id)
        else:
            await service.mark_failed(job_id, reason="test interruption")
        assert not await admin_session.scalar(
            select(DataSourceRecord.external_id).where(DataSourceRecord.run_id == run.id)
        )
        await admin_session.refresh(connection)
        now = datetime.now(UTC)
        next_start = now - timedelta(days=_scheduled_days(connection, now))
        assert (
            connection.last_success_at == last_success
            and connection.cursor["claims"] == before["claims"]
        )
        assert connection.cursor["questions"] == (run.started_at - timedelta(days=90)).isoformat()
        assert next_start <= old_date


@pytest.mark.parametrize("connector_first", [False, True])
async def test_manual_and_connector_share_ticket_but_keep_both_reviews(
    connector_first: bool,
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tenant_id, password = semi_auto_tenant
    record = replace(
        _records()[0],
        text="kargom kargocu gelmedi, teslimat ulaşmadı, takip kodu yanlış, çok kötü hizmet",
    )
    _, connector_id = await _import_reviews(
        admin_session, tenant_id, user.id, [record], tmp_path, tickets=True
    )
    if connector_first:
        await run_worker(batch_client, connector_id)
    response = upload_csv(
        batch_client,
        token=login_token(batch_client, user.email, password, tenant_id),
        path=write_csv(tmp_path / "repeat.csv", ["yorum"], [[record.text]]),
        text_column="yorum",
        auto_create_tickets=True,
    )
    assert response.status_code == 201, response.text
    manual_id = UUID(response.json()["job_id"])
    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"ticket-dedup:{tenant_id}"},
        )
        await asyncio.wait_for(run_worker(batch_client, manual_id), timeout=10)
    if not connector_first:
        await run_worker(batch_client, connector_id)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        reviews = list(
            await admin_session.scalars(select(Review).where(Review.tenant_id == tenant_id))
        )
        tickets = list(
            await admin_session.scalars(select(Ticket.id).where(Ticket.tenant_id == tenant_id))
        )
        assert len(reviews) == 2 and len(tickets) == 1
        assert {r.external_id for r in reviews} == {None, record.external_id}
        assert {r.ticket_id for r in reviews} == set(tickets)


async def test_connector_uses_configured_parallel_chunks(
    connector_worker: WorkerContext,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    _, job_id = await _import_reviews(admin_session, tenant_id, user.id, _records(), tmp_path)
    connector_worker.chunk_concurrency = 2
    connector_worker.chunk_pool_semaphore = asyncio.Semaphore(2)
    connector_worker.pipeline_pool = [connector_worker.pipeline, copy(connector_worker.pipeline)]
    model_calls = []
    for pipeline in connector_worker.pipeline_pool:
        analyze = AsyncMock(wraps=pipeline.analyze_batch_async)
        monkeypatch.setattr(pipeline, "analyze_batch_async", analyze)
        model_calls.append(analyze)
    both_started = asyncio.Event()
    indices: list[int] = []
    process_chunk = batch_analyzer._process_chunk

    async def observe(**kwargs: Any) -> None:
        indices.append(kwargs["chunk_index"])
        if len(indices) == 2:
            both_started.set()
        await asyncio.wait_for(both_started.wait(), timeout=10)
        await process_chunk(**kwargs)

    monkeypatch.setattr(batch_analyzer, "_process_chunk", observe)
    await batch_analyzer.process_batch_job(job_id, connector_worker)
    job = await fetch_job(admin_session, job_id)
    assert job.status == BatchJobStatus.COMPLETED
    assert sorted(indices) == [0, 1] and job.succeeded_rows == 2
    assert [call.await_count for call in model_calls] == [1, 1]
