from __future__ import annotations

import asyncio
import csv
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from cachetools import TTLCache
from fastapi.testclient import TestClient
from imga_core import AnalysisPipeline, AnalysisResult, CategoryClassifier
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import (
    AnalyzeBatchJob,
    AuditLog,
    CustomerAccount,
    CustomerObservation,
    DataConnection,
    DataSyncRun,
    Review,
    Tenant,
    User,
)
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

# isort: split
from imga_api.cli import provision_sources
from imga_api.routes.admin import data_connections
from imga_api.services.connection_sync import new_internal_run
from imga_api.services.internal_connections import (
    SourceAccountConflictError,
    SourceConnectionInput,
    ensure_connection,
)
from imga_api.settings import Settings
from imga_api.workers.batch_analyzer import build_worker_context
from imga_api.workers.connection_sync import process_connection_run

from .conftest import E2ESeed
from .e2e_helpers import auth_header, login

if TYPE_CHECKING:
    from tests.internal_source_fixture import SourceFixture

pytest_plugins = ("tests.internal_source_fixture",)


@pytest_asyncio.fixture
async def super_headers(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> dict[str, str]:
    async with admin_session.begin():
        user = await admin_session.get(User, e2e_seed.bob.user_id)
        assert user is not None
        user.is_super_admin = True
    return auth_header(login(e2e_client, e2e_seed.bob.email, e2e_seed.bob.password))


async def test_management_authorization_and_history(
    sources: SourceFixture,
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    super_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    admin_session: AsyncSession,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    prefix = f"/admin/tenants/{tenant}/data-connections"
    foreign = f"/admin/tenants/{e2e_seed.beta_tenant_id}/data-connections"
    member = auth_header(
        login(e2e_client, e2e_seed.alice.email, e2e_seed.alice.password, active_tenant_id=tenant)
    )
    async with sources.seed("asakai") as source_db:
        await source_db.execute(text("INSERT INTO tenants (id) VALUES (101)"))
    dispatch = AsyncMock()
    monkeypatch.setattr(data_connections, "dispatch_connection_run", dispatch)
    body = {"kind": "asakai", "external_account_id": "101", "streams": ["review"]}
    assert e2e_client.post(prefix, json=body, headers=member).status_code == 403
    created = e2e_client.post(prefix, headers=super_headers, json=body)
    assert created.status_code == 201, created.text
    item = created.json()
    path = f"{prefix}/{item['id']}"
    assert (
        item["tenant_id"] == str(tenant)
        and item["streams"] == ["review"]
        and item["last_run"] is None
    )
    for method, url, payload in [
        ("GET", prefix, None),
        ("PATCH", path, {"status": "paused"}),
        ("DELETE", path, None),
        ("GET", f"{path}/runs", None),
        ("POST", f"{path}/sync", None),
    ]:
        assert e2e_client.request(method, url, headers=member, json=payload).status_code == 403
    assert e2e_client.get(foreign, headers=super_headers).json() == []
    conflict = e2e_client.post(foreign, headers=super_headers, json=body)
    assert conflict.status_code == 409 and conflict.json()["code"] == "source_account_conflict"
    second_account = {**body, "external_account_id": "102"}
    rejected = e2e_client.post(prefix, headers=super_headers, json=second_account)
    assert rejected.status_code == 409 and rejected.json()["code"] == "connection_exists"
    for method, suffix, payload in [
        ("GET", "/runs", None),
        ("POST", "/sync", None),
        ("PATCH", "", {"status": "paused"}),
        ("DELETE", "", None),
    ]:
        assert (
            e2e_client.request(
                method, f"{foreign}/{item['id']}{suffix}", headers=super_headers, json=payload
            ).status_code
            == 404
        )
    changed = e2e_client.patch(
        path, headers=super_headers, json={"streams": ["ticket"], "sync_interval_minutes": 120}
    )
    assert changed.status_code == 200 and changed.json()["streams"] == ["ticket"]
    repeated = e2e_client.patch(
        path, headers=super_headers, json={"streams": ["ticket"], "sync_interval_minutes": 120}
    )
    assert repeated.status_code == 200
    assert (
        e2e_client.patch(path, headers=super_headers, json={"status": "paused"}).status_code == 200
    )
    assert e2e_client.delete(path, headers=super_headers).status_code == 204
    assert (
        e2e_client.patch(path, headers=super_headers, json={"status": "active"}).status_code == 200
    )
    submitted = e2e_client.post(f"{path}/sync", headers=super_headers)
    assert submitted.status_code == 202 and submitted.json()["job_id"]
    assert e2e_client.post(f"{path}/sync", headers=super_headers).status_code == 409
    dispatch.assert_awaited_once()
    history = e2e_client.get(f"{path}/runs?limit=1", headers=super_headers)
    assert history.status_code == 200 and len(history.json()) == 1
    listed = e2e_client.get(prefix, headers=super_headers)
    assert listed.json()[0]["last_run"] is not None
    assert e2e_client.delete(path, headers=super_headers).status_code == 204
    assert e2e_client.delete(path, headers=super_headers).status_code == 204
    assert e2e_client.post(prefix, headers=super_headers, json=second_account).status_code == 409
    paused = e2e_client.get(prefix, headers=super_headers)
    assert paused.json()[0]["status"] == "paused"
    assert len(e2e_client.get(f"{path}/runs", headers=super_headers).json()) == 1
    for response in [created, changed, submitted, history, listed, paused]:
        assert sources.password_marker not in response.text
        assert sources.dsn.get_secret_value() not in response.text
    assert sources.password_marker not in caplog.text
    async with admin_session.begin():
        events = (
            await admin_session.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tenant, AuditLog.resource_type == "data_connection"
                )
            )
        ).all()
        assert sorted(e.action for e in events) == [
            "data_connection.activate",
            "data_connection.create",
            "data_connection.delete",
            "data_connection.delete",
            "data_connection.delete",
            "data_connection.pause",
            "data_connection.sync",
            "data_connection.update",
        ]
        assert all(
            e.actor_user_id == e2e_seed.bob.user_id
            and e.resource_id == UUID(item["id"])
            and e.details == {"kind": "asakai", "external_account_id": "101"}
            for e in events
        )


async def test_simultaneous_source_bindings_allow_one_account_per_kind(
    e2e_seed: E2ESeed, admin_engine: AsyncEngine, admin_session: AsyncSession
) -> None:
    tenant_id = e2e_seed.acme_tenant_id
    factory = create_session_factory(admin_engine)
    barrier = asyncio.Barrier(2)

    async def create(candidate: str) -> str:
        async with factory() as db, db.begin():
            await barrier.wait()
            try:
                _, created = await ensure_connection(
                    db,
                    tenant_id,
                    SourceConnectionInput(kind="messai", external_account_id=candidate),
                )
            except SourceAccountConflictError as exc:
                return exc.code
            assert created
            return "created"

    outcomes = await asyncio.gather(create(str(uuid4())), create(str(uuid4())))
    assert sorted(outcomes) == ["connection_exists", "created"]
    async with admin_session.begin():
        with pytest.raises(IntegrityError) as rejected:
            async with admin_session.begin_nested():
                await admin_session.execute(
                    text("""INSERT INTO data_connections (id, tenant_id, kind, external_account_id, display_name)
                            VALUES (:id, :tenant, 'messai', :external, 'Test')"""),
                    {"id": uuid4(), "tenant": tenant_id, "external": str(uuid4())},
                )
        assert getattr(rejected.value.orig, "sqlstate", None) == "23505"
        assert "uq_internal_source_tenant_kind" in str(rejected.value.orig)
        _, created = await ensure_connection(
            admin_session,
            tenant_id,
            SourceConnectionInput(kind="asakai", external_account_id="202"),
        )
        assert created
        kinds = await admin_session.scalars(
            select(DataConnection.kind).where(DataConnection.tenant_id == tenant_id)
        )
        assert sorted(kinds) == ["asakai", "messai"]


async def test_worker_persists_cursor_reviews_and_single_daily_observation(
    sources: SourceFixture,
    _batch_env: None,
    stub_batch_pipeline: AnalysisPipeline,
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    super_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with sources.seed("asakai") as source_db:
        await source_db.execute(text("INSERT INTO tenants (id) VALUES (101), (102)"))
        await source_db.execute(
            text("""INSERT INTO reviews
            (id, tenant_id, body, product_name, rating, created_at_platform, synced_at) VALUES
            (1, 101, 'Kupa güzel', 'Kupa demo@example.invalid', 0, now() - interval '1 day', now() - interval '1 day'),
            (2, 102, 'Diğer kurum', NULL, 2, now() - interval '1 day', now() - interval '1 day'),
            (3, 101, 'Kargo gecikti', 'Defter', 5, now() - interval '1 day', now() - interval '1 day')""")
        )
        await source_db.execute(
            text("""INSERT INTO customers (tenant_id, platform_native_id) VALUES
                (101, '123456'), (101, '223456'), (102, '323456')""")
        )
        await source_db.execute(
            text("""INSERT INTO orders (tenant_id, customer_native_id, ordered_at, status_canonical)
            VALUES (101, '123456', now() - interval '1 day', 'delivered'),
                   (101, '223456', now() - interval '2 days', 'delivered'),
                   (102, '323456', now() - interval '1 day', 'delivered')""")
        )
    tenant = e2e_seed.acme_tenant_id
    url = f"/admin/tenants/{tenant}/data-connections"
    monkeypatch.setattr(data_connections, "dispatch_connection_run", AsyncMock())
    created = e2e_client.post(
        url,
        headers=super_headers,
        json={"kind": "asakai", "external_account_id": "101", "streams": ["review", "customers"]},
    )
    assert created.status_code == 201, created.text
    connection_id = UUID(created.json()["id"])
    context = await build_worker_context(
        pipeline=stub_batch_pipeline,
        settings=Settings.from_env().batch,
        tenant_config_cache=TTLCache(8, 60),
    )
    try:
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            await db.execute(
                text("""INSERT INTO customer_accounts (tenant_id, external_id, revision, profile)
                SELECT :tenant, 'local-' || n, 1,
                  jsonb_build_object('external_id', 'local-' || n, 'name', 'Sentetik', 'source', 'csv',
                                     'observed_on', CURRENT_DATE)
                FROM generate_series(1,4999) n"""),
                {"tenant": tenant},
            )
        for attempt in range(2):
            submitted = e2e_client.post(f"{url}/{connection_id}/sync", headers=super_headers)
            assert submitted.status_code == 202, submitted.text
            run_id = UUID(submitted.json()["job_id"])
            await process_connection_run(tenant, run_id, context)
            async with context.app_session_factory() as db, db.begin():
                await set_current_tenant(db, tenant)
                run = await db.get(DataSyncRun, run_id)
                assert run is not None and run.status in ("done", "empty"), run and run.error_code
                link = await db.get(DataConnection, connection_id)
                assert link is not None and link.cursor.get("review")
                assert run.new_count == (2 if attempt == 0 else 0)
                assert run.fetched_count == 2 and run.skipped_existing_count == 2 * attempt
                reviews = await db.scalars(
                    select(Review).where(Review.connection_id == connection_id)
                )
                assert {r.external_id: (r.product_line, r.star_rating) for r in reviews} == {
                    "rv:1": ("Kupa [e-posta]", None),
                    "rv:3": ("Defter", 5),
                }
                batch = (
                    await db.scalars(
                        select(AnalyzeBatchJob).where(
                            AnalyzeBatchJob.connection_id == connection_id
                        )
                    )
                ).one()
                assert not batch.auto_create_tickets
                assert batch.succeeded_rows == 2
                with Path(batch.file_path).open(encoding="utf-8", newline="") as data:
                    assert {
                        r["dış_kimlik"]: (r["ürün"], r["yıldız"]) for r in csv.DictReader(data)
                    } == {"rv:1": ("Kupa [e-posta]", ""), "rv:3": ("Defter", "5")}
                assert await db.scalar(select(func.count()).select_from(CustomerAccount)) == 5000
                assert (await db.scalars(select(CustomerObservation.external_id))).all() == [
                    "ak-123456"
                ]
            async with context.app_session_factory() as db, db.begin():
                await set_current_tenant(db, e2e_seed.beta_tenant_id)
                assert await db.get(DataConnection, connection_id) is None
                assert await db.get(DataSyncRun, run_id) is None
                assert await db.scalar(select(func.count()).select_from(Review)) == 0
    finally:
        await context.dispose()


async def test_partial_batch_replays_old_row_without_rewinding_watermark(
    sources: SourceFixture,
    _batch_env: None,
    stub_batch_pipeline: AnalysisPipeline,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tenant, _ = semi_auto_tenant
    async with sources.seed("asakai") as source_db:
        await source_db.execute(text("INSERT INTO tenants (id) VALUES (101)"))
        await source_db.execute(
            text("""INSERT INTO reviews (id, tenant_id, body, created_at_platform, synced_at)
            VALUES (1, 101, 'Kırık ürün geldi', now() - interval '4 days', now() - interval '4 days'),
                   (2, 101, 'Son ürün iyi', now() - interval '1 hour', now() - interval '1 hour')""")
        )
        await source_db.execute(
            text("""INSERT INTO tickets (id, tenant_id, subject, status_canonical,
            created_at_platform, synced_at) VALUES (7, 101, 'Talebim var', 'closed',
            now() - interval '1 day', now() - interval '1 day')""")
        )
    context = await build_worker_context(
        pipeline=stub_batch_pipeline,
        tenant_config_cache=TTLCache(8, 60),
        settings=replace(Settings.from_env().batch, chunk_size=1),
    )
    analyze = stub_batch_pipeline.analyze_batch_async

    async def fail_review(
        texts: list[str],
        *,
        classifier: CategoryClassifier | None = None,
        classifier_stats_sink: dict[str, int] | None = None,
    ) -> list[AnalysisResult]:
        if "Kırık ürün geldi" in texts:
            raise RuntimeError("temporary analysis failure")
        return await analyze(
            texts, classifier=classifier, classifier_stats_sink=classifier_stats_sink
        )

    try:
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            connection = DataConnection(
                tenant_id=tenant,
                kind="asakai",
                external_account_id="101",
                display_name="Örnek",
                config={"streams": ["review", "ticket"], "backfill_days": 5},
            )
            db.add(connection)
            await db.flush()
            first = await new_internal_run(db, connection, "manual", user.id)
        with monkeypatch.context() as patch:
            patch.setattr(stub_batch_pipeline, "analyze_batch_async", fail_review)
            await process_connection_run(tenant, first.id, context)
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            saved = await db.get(DataConnection, connection.id)
            run = await db.get(DataSyncRun, first.id)
            assert saved and run and run.stats["unreviewed_kinds"] == ["review"]
            review_cursor, ticket_cursor = saved.cursor["review"], saved.cursor["ticket"]
            assert isinstance(review_cursor, dict) and review_cursor["id"] == "2"
            assert "retry_from" in review_cursor
            assert isinstance(ticket_cursor, dict) and "retry_from" not in ticket_cursor
            assert set(await db.scalars(select(Review.external_id))) == {"rv:2", "tk:7"}
            second = await new_internal_run(db, saved, "manual", user.id)
        await process_connection_run(tenant, second.id, context)
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            completed = await db.get(DataSyncRun, second.id)
            assert completed and completed.new_count == 1 and completed.status == "done"
            link = await db.get(DataConnection, connection.id)
            assert link and link.cursor["review"] == {"ts": review_cursor["ts"], "id": "2"}
            assert set(
                await db.scalars(select(Review.external_id).where(Review.external_id.is_not(None)))
            ) == {"rv:1", "rv:2", "tk:7"}
    finally:
        await context.dispose()


async def test_oversized_conversation_and_short_comment_reach_the_same_batch(
    sources: SourceFixture,
    _batch_env: None,
    stub_batch_pipeline: AnalysisPipeline,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    source_id, conversation, comment = uuid4(), uuid4(), uuid4()
    async with sources.seed("messai") as source:
        await source.execute(text("INSERT INTO tenants (id) VALUES (:t)"), {"t": source_id})
        await source.execute(
            text("INSERT INTO conversations (id, tenant_id) VALUES (:c, :t)"),
            {"c": conversation, "t": source_id},
        )
        await source.execute(
            text("""INSERT INTO messages (id, tenant_id, conversation_id, direction, source,
                                         body, created_at, sent_at)
                SELECT gen_random_uuid(), :t, :c, 'in', 'customer',
                       'deneme@example.invalid' || chr(9) || repeat('Güzel ürün. ', 450),
                       now() - interval '3 days', now() - interval '3 days'
                FROM generate_series(1, 27)"""),
            {"c": conversation, "t": source_id},
        )
        await source.execute(
            text("""INSERT INTO social_comments (id, tenant_id, platform, text, created_at,
                                                 is_hidden, status, permalink)
                    VALUES (:id, :t, 'instagram', 'Kısa yorum', now() - interval '1 hour',
                            false, 'open', 'https://comments.example.invalid/post/12?to=deneme@example.invalid#private')"""),
            {"id": comment, "t": source_id},
        )
    context = await build_worker_context(
        pipeline=stub_batch_pipeline,
        settings=Settings.from_env().batch,
        tenant_config_cache=TTLCache(8, 60),
    )
    try:
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant_id)
            link = DataConnection(
                tenant_id=tenant_id,
                kind="messai",
                external_account_id=str(source_id),
                display_name="Örnek",
                config={"streams": ["conversation_day", "social_comment"]},
            )
            db.add(link)
            await db.flush()
            run = await new_internal_run(db, link, "manual", user.id)
        await process_connection_run(tenant_id, run.id, context)
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant_id)
            completed = await db.get(DataSyncRun, run.id)
            assert completed and completed.status == "done" and completed.new_count == 2
            batch = await db.get(AnalyzeBatchJob, completed.batch_job_id)
            assert batch and batch.succeeded_rows == 2
            canonical = Path(batch.file_path).read_text(encoding="utf-8")
            assert "deneme@example.invalid" not in canonical and "[e-posta]" in canonical
            assert "#private" not in canonical
            assert "https://comments.example.invalid/post/12," in canonical
            reviews = list(await db.scalars(select(Review).where(Review.connection_id == link.id)))
            short, long = sorted(reviews, key=lambda row: len(row.text))
            assert short.text == "Kısa yorum" and short.external_id == f"sc:{comment}"
            assert short.source_url == "https://comments.example.invalid/post/12"
            assert long.text.startswith("[e-posta] Güzel ürün.") and len(long.text) <= 5000
    finally:
        await context.dispose()


async def test_first_review_includes_messages_visible_at_six_in_istanbul(
    sources: SourceFixture,
    _batch_env: None,
    stub_batch_pipeline: AnalysisPipeline,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tenant_id, _ = semi_auto_tenant
    source_id, conversation = uuid4(), uuid4()
    cutoff = datetime(2025, 5, 15, 3, tzinfo=UTC)
    async with sources.seed("messai") as source:
        await source.execute(text("INSERT INTO tenants (id) VALUES (:id)"), {"id": source_id})
        await source.execute(
            text("INSERT INTO conversations (id, tenant_id) VALUES (:c, :t)"),
            {"c": conversation, "t": source_id},
        )
        await source.execute(
            text("""INSERT INTO messages (id, tenant_id, conversation_id, direction, source, body, created_at, sent_at)
                    VALUES (:id, :t, :c, 'in', 'customer', :body, :received, :sent)"""),
            [
                {
                    "id": uuid4(),
                    "t": source_id,
                    "c": conversation,
                    "body": body,
                    "received": cutoff + delta,
                    "sent": cutoff - timedelta(hours=hours),
                }
                for body, delta, hours in (
                    ("İlk mesaj.", timedelta(hours=-1), 10),
                    ("Tam sınır.", timedelta(0), 9),
                    ("Sonradan.", timedelta(microseconds=1), 8),
                )
            ],
        )
    context = await build_worker_context(
        pipeline=stub_batch_pipeline,
        settings=Settings.from_env().batch,
        tenant_config_cache=TTLCache(8, 60),
    )
    try:
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant_id)
            link = DataConnection(
                tenant_id=tenant_id,
                kind="messai",
                external_account_id=str(source_id),
                display_name="Örnek",
                config={"streams": ["conversation_day"]},
            )
            db.add(link)
            await db.flush()
            first = await new_internal_run(db, link, "manual", user.id)
            first.started_at = cutoff
        await process_connection_run(tenant_id, first.id, context)
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant_id)
            link = await db.get_one(DataConnection, link.id)
            first_review = (
                await db.scalars(select(Review).where(Review.connection_id == link.id))
            ).one()
            assert first_review.text == "İlk mesaj. Tam sınır."
            second = await new_internal_run(db, link, "manual", user.id)
            second.started_at = cutoff + timedelta(minutes=1)
        await process_connection_run(tenant_id, second.id, context)
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant_id)
            run = await db.get_one(DataSyncRun, second.id)
            assert run.new_count == 0 and run.skipped_existing_count == 1
            saved = (await db.scalars(select(Review).where(Review.connection_id == link.id))).one()
            assert (saved.id, saved.text) == (first_review.id, "İlk mesaj. Tam sınır.")
    finally:
        await context.dispose()


async def test_cli_plan_is_idempotent_and_queues_only_initial_sync(
    _e2e_env: None,
    admin_session: AsyncSession,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    slug = f"sentetik-{uuid4().hex[:12]}"
    path = tmp_path / "plan.json"
    payload = {
        "tenants": [
            {
                "slug": slug,
                "name": "Sentetik Atölye",
                "industry": "e_commerce",
                "business_description": "Örnek ürünler",
                "connections": [
                    {
                        "kind": "messai",
                        "external_account_id": str(uuid4()),
                        "streams": ["social_comment"],
                        "sync_interval_minutes": 120,
                    }
                ],
            }
        ]
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    try:
        for args in ([], [], ["--sync"], ["--sync"]):
            await asyncio.to_thread(provision_sources.main, ["--plan", str(path), *args])
        async with admin_session.begin():
            tenant = (await admin_session.scalars(select(Tenant).where(Tenant.slug == slug))).one()
            assert tenant.name == "Sentetik Atölye"
            connection = (
                await admin_session.scalars(
                    select(DataConnection).where(DataConnection.tenant_id == tenant.id)
                )
            ).one()
            assert connection.config["streams"] == ["social_comment"]
            runs = (
                await admin_session.scalars(
                    select(DataSyncRun).where(DataSyncRun.connection_id == connection.id)
                )
            ).all()
            assert len(runs) == 1 and runs[0].status == "queued"
            events = (
                await admin_session.scalars(
                    select(AuditLog).where(
                        AuditLog.tenant_id == tenant.id, AuditLog.resource_type == "data_connection"
                    )
                )
            ).all()
            assert sorted(e.action for e in events) == [
                "data_connection.create",
                "data_connection.sync",
            ]
            assert all(
                e.actor_user_id is None
                and e.resource_id == connection.id
                and e.details
                == {"kind": "messai", "external_account_id": connection.external_account_id}
                for e in events
            )
        other_slug = slug + "-other"
        path.write_text(
            json.dumps({"tenants": [{**payload["tenants"][0], "slug": other_slug}]}),
            encoding="utf-8",
        )
        with pytest.raises(SystemExit) as failed:
            await asyncio.to_thread(provision_sources.main, ["--plan", str(path)])
        assert failed.value.code == 1
        assert capsys.readouterr().err.strip() == "source_account_conflict"
        async with admin_session.begin():
            assert (
                await admin_session.scalar(select(Tenant.id).where(Tenant.slug == other_slug))
                is None
            )
        replacement = {
            **payload["tenants"][0],
            "connections": [{"kind": "messai", "external_account_id": str(uuid4())}],
        }
        path.write_text(json.dumps({"tenants": [replacement]}), encoding="utf-8")
        with pytest.raises(SystemExit) as failed:
            await asyncio.to_thread(provision_sources.main, ["--plan", str(path), "--sync"])
        assert failed.value.code == 1 and capsys.readouterr().err.strip() == "connection_exists"
    finally:
        async with admin_session.begin():
            await admin_session.execute(delete(Tenant).where(Tenant.slug == slug))
