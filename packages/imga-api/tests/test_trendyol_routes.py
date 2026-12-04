import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from cachetools import TTLCache
from fastapi.testclient import TestClient
from imga_core import AnalysisPipeline
from imga_core.security.encryption import decrypt
from imga_db import create_engine, create_session_factory, set_current_tenant
from imga_db.models import DataConnection, DataSourceRecord, DataSyncRun, UserTenantRole
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.main import app
from imga_api.routes import tenant_trendyol as routes
from imga_api.services import AuditService, UserService
from imga_api.services.connection_sync import create_manual_run
from imga_api.services.trendyol_connection_lock import lock_trendyol_connection
from imga_api.services.trendyol_connector import TrendyolError, fetch_trendyol, parse_reviews_export
from imga_api.settings import Settings
from imga_api.workers import connection_sync as worker
from imga_api.workers.batch_analyzer import build_worker_context
from tests.conftest import E2ESeed
from tests.e2e_helpers import auth_header, login

PREFIX = "/tenants/me/analyze/trendyol-import"
BODY = {"seller_id": "12345", "api_key": "local-key-fixture", "api_secret": "local-secret-fixture"}


async def test_roles_credentials_and_isolation(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    master_key_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, seed = e2e_client, e2e_seed
    async with admin_session.begin():
        await set_current_tenant(admin_session, seed.beta_tenant_id)
        users = UserService(admin_session, AuditService(admin_session))
        await users.attach_to_tenant(
            user_id=seed.alice.user_id,
            tenant_id=seed.beta_tenant_id,
            role=UserTenantRole.TENANT_ADMIN,
        )
    admin = auth_header(
        login(client, seed.alice.email, seed.alice.password, active_tenant_id=seed.acme_tenant_id)
    )
    analyst = auth_header(
        login(client, seed.bob.email, seed.bob.password, active_tenant_id=seed.acme_tenant_id)
    )
    viewer = auth_header(
        login(client, seed.bob.email, seed.bob.password, active_tenant_id=seed.beta_tenant_id)
    )
    foreign = auth_header(
        login(client, seed.alice.email, seed.alice.password, active_tenant_id=seed.beta_tenant_id)
    )
    url = PREFIX + "/connection"
    probe = AsyncMock()
    dispatch = AsyncMock()
    monkeypatch.setattr(routes, "verify_connection", probe)
    monkeypatch.setattr(routes, "dispatch_connection_run", dispatch)
    assert client.get(url, headers=admin).json()["connected"] is False
    assert client.get(url, headers=viewer).status_code == 403
    assert client.put(url, headers=analyst, json=BODY).status_code == 403
    assert client.delete(url, headers=analyst).status_code == 403
    probe.assert_not_awaited()
    assert client.post(PREFIX, headers=analyst, json={}).status_code == 404
    invalid = client.put(
        url, headers=admin, json={"api_key": BODY["api_key"], "api_secret": BODY["api_secret"]}
    )
    assert invalid.status_code == 422 and invalid.json() == {"code": "invalid_request"}
    response = client.put(url, headers=admin, json={**BODY, "sync_interval_minutes": 60})
    assert response.status_code == 200
    info = response.json()
    assert info == {
        "connected": True,
        "seller_id": BODY["seller_id"],
        "display_name": "Trendyol 12345",
        "sync_interval_minutes": 60,
        "last_sync_at": None,
        "last_success_at": None,
        "last_error": None,
    }
    assert client.get(url, headers=analyst).json() == info
    assert client.get(url, headers=foreign).json()["connected"] is False
    async with admin_session.begin():
        await set_current_tenant(admin_session, seed.acme_tenant_id)
        connection = (
            await admin_session.scalars(
                select(DataConnection).where(
                    DataConnection.tenant_id == seed.acme_tenant_id,
                    DataConnection.kind == "trendyol",
                )
            )
        ).one()
        connection_id = connection.id
        assert connection.secret_encrypted is not None
        assert BODY["api_key"].encode() not in connection.secret_encrypted
        assert json.loads(decrypt(connection.secret_encrypted)) == {
            "api_key": BODY["api_key"],
            "api_secret": BODY["api_secret"],
        }
    probe.side_effect = TrendyolError("trendyol_auth_failed")
    failed = client.put(url, headers=admin, json={**BODY, "seller_id": "2"})
    assert failed.status_code == 422 and failed.json() == {"code": "trendyol_auth_failed"}
    assert client.get(url, headers=admin).json() == info
    submitted = client.post(PREFIX, headers=analyst, json={"kinds": ["claims"], "lookback_days": 7})
    assert submitted.status_code == 202
    job_id = UUID(submitted.json()["job_id"])
    dispatch.assert_awaited_once_with(seed.acme_tenant_id, job_id, app.state)
    assert client.post(PREFIX, headers=admin, json={}).json() == {"code": "sync_busy"}
    status_url = PREFIX + f"/jobs/{job_id}"
    assert client.get(status_url, headers=analyst).json() == {
        "status": "queued",
        "stage": "queued",
        "fetched": {"questions": 0, "claims": 0},
        "new_count": 0,
        "skipped_existing_count": 0,
        "batch_job_id": None,
        "error_code": None,
        "partial": False,
        "stats": {"truncated": False, "errors": {}},
    }
    history = client.get(PREFIX + "/runs?limit=1", headers=admin).json()
    assert len(history) == 1 and history[0]["job_id"] == str(job_id)
    assert history[0]["stats"] == {"truncated": False, "errors": {}}
    assert client.get(status_url, headers=foreign).status_code == 404
    assert client.get(PREFIX + "/runs", headers=foreign).json() == []
    engine = create_engine("app")
    try:
        async with create_session_factory(engine)() as db, db.begin():
            await set_current_tenant(db, seed.beta_tenant_id)
            assert await db.get(DataConnection, connection_id) is None
            assert await db.get(DataSyncRun, job_id) is None
    finally:
        await engine.dispose()
    async with admin_session.begin():
        await set_current_tenant(admin_session, seed.acme_tenant_id)
        run = await admin_session.get(DataSyncRun, job_id)
        assert run is not None
        run.status = "fetching"
    assert client.delete(url, headers=admin).status_code == 204
    assert client.delete(url, headers=admin).status_code == 204
    assert client.get(url, headers=admin).json()["connected"] is False
    revoked = client.get(status_url, headers=analyst).json()
    assert revoked["status"] == "failed" and revoked["error_code"] == "connection_removed"
    assert client.post(PREFIX, headers=admin, json={}).status_code == 404
    async with admin_session.begin():
        await set_current_tenant(admin_session, seed.acme_tenant_id)
        await admin_session.refresh(connection)
        assert connection.secret_encrypted is None
        assert connection.status == "paused" and connection.sync_interval_minutes is None
        assert connection.next_sync_at is None
    probe.side_effect = None
    assert client.put(url, headers=admin, json={**BODY, "seller_id": "54321"}).status_code == 200
    assert client.put(url, headers=admin, json=BODY).status_code == 200
    async with admin_session.begin():
        await set_current_tenant(admin_session, seed.acme_tenant_id)
        accounts = (
            await admin_session.scalars(
                select(DataConnection)
                .where(DataConnection.tenant_id == seed.acme_tenant_id)
                .execution_options(populate_existing=True)
            )
        ).all()
        assert connection.id == connection_id and connection.status == "active"
        assert connection.secret_encrypted is not None
        assert all(row.secret_encrypted is None for row in accounts if row.id != connection_id)
        assert len(accounts) == 2
    for key in ("api_key", "api_secret"):
        assert BODY[key] not in invalid.text + response.text + failed.text + caplog.text


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        (
            {
                "truncated": True,
                "errors": {"claims": "trendyol_forbidden", "reviews": "internal"},
                "deferred_count": 3,
                "released": [["questions", "q:fixture"]],
            },
            {"truncated": True, "errors": {"claims": "trendyol_forbidden"}},
        ),
        (
            {"errors": {"questions": "trendyol_auth_failed", "claims": "trendyol_unavailable"}},
            {
                "truncated": False,
                "errors": {"questions": "trendyol_auth_failed", "claims": "trendyol_unavailable"},
            },
        ),
    ],
)
async def test_job_and_history_expose_only_public_run_stats(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    stored: dict[str, object],
    expected: dict[str, object],
) -> None:
    tenant = e2e_seed.acme_tenant_id
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant)
        connection = DataConnection(
            tenant_id=tenant, kind="trendyol", external_account_id="42", display_name="Test"
        )
        admin_session.add(connection)
        await admin_session.flush()
        run = DataSyncRun(
            tenant_id=tenant,
            connection_id=connection.id,
            trigger="manual",
            status="done",
            stats=stored,
        )
        admin_session.add(run)
        await admin_session.flush()
        job_id = str(run.id)
    auth = auth_header(
        login(e2e_client, e2e_seed.alice.email, e2e_seed.alice.password, active_tenant_id=tenant)
    )
    job = e2e_client.get(f"{PREFIX}/jobs/{job_id}", headers=auth)
    history = e2e_client.get(f"{PREFIX}/runs", headers=auth)
    assert job.status_code == history.status_code == 200
    assert job.json()["stats"] == expected
    (item,) = history.json()
    assert item["job_id"] == job_id and item["stats"] == expected


def test_review_upload(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    master_key_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings: Settings = app.state.settings
    monkeypatch.setattr(
        app.state, "settings", replace(settings, batch=replace(settings.batch, upload_dir=tmp_path))
    )
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    monkeypatch.setattr(routes, "dispatch_connection_run", AsyncMock())
    auth = auth_header(
        login(
            e2e_client,
            e2e_seed.alice.email,
            e2e_seed.alice.password,
            active_tenant_id=e2e_seed.acme_tenant_id,
        )
    )
    assert e2e_client.put(PREFIX + "/connection", headers=auth, json=BODY).status_code == 200
    url = PREFIX + "/reviews-file"
    bad = e2e_client.post(url, headers=auth, files={"file": ("bad.txt", b"invalid")})
    assert bad.status_code == 422 and bad.json() == {"code": "trendyol_bad_file"}
    csv = "yorum;tarih;puan;ürün adı\nKulp sağlam.;2026-12-01;5;Fincan\n".encode()
    ok = e2e_client.post(url, headers=auth, files={"file": ("yorum.csv", csv, "text/csv")})
    assert ok.status_code == 202
    job = e2e_client.get(PREFIX + f"/jobs/{ok.json()['job_id']}", headers=auth).json()
    assert job["status"] == "delivering"
    assert job["new_count"] == 1 and job["batch_job_id"]
    assert e2e_client.delete(PREFIX + "/connection", headers=auth).status_code == 204
    preserved = e2e_client.get(PREFIX + f"/jobs/{ok.json()['job_id']}", headers=auth).json()
    assert preserved == job


def test_connection_schedule_bound_and_credential_version(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    master_key_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = auth_header(
        login(
            e2e_client,
            e2e_seed.alice.email,
            e2e_seed.alice.password,
            active_tenant_id=e2e_seed.acme_tenant_id,
        )
    )
    probe = AsyncMock()
    monkeypatch.setattr(routes, "verify_connection", probe)
    url = PREFIX + "/connection"
    assert (
        e2e_client.put(url, headers=auth, json={**BODY, "sync_interval_minutes": 10081}).status_code
        == 422
    )
    probe.assert_not_awaited()
    assert (
        e2e_client.put(url, headers=auth, json={**BODY, "sync_interval_minutes": 10080}).status_code
        == 200
    )
    monkeypatch.setattr(routes, "dispatch_connection_run", AsyncMock())
    run = e2e_client.post(PREFIX, headers=auth, json={})
    assert run.status_code == 202
    assert (
        e2e_client.put(
            url, headers=auth, json={**BODY, "api_secret": "rotated-fixture"}
        ).status_code
        == 200
    )
    status = e2e_client.get(f"{PREFIX}/jobs/{run.json()['job_id']}", headers=auth).json()
    assert status["status"] == "failed" and status["error_code"] == "credential_changed"
    assert e2e_client.get(url, headers=auth).json()["last_error"] is None


@pytest.mark.parametrize("health", ["active", "error"])
async def test_schedule_only_put_preserves_connection_health(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    master_key_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    health: str,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    auth = auth_header(
        login(e2e_client, e2e_seed.alice.email, e2e_seed.alice.password, active_tenant_id=tenant)
    )
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    url = PREFIX + "/connection"
    assert e2e_client.put(url, headers=auth, json={**BODY, "sync_interval_minutes": 60}).is_success
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant)
        query = select(DataConnection).where(DataConnection.tenant_id == tenant)
        connection = (await admin_session.scalars(query)).one()
        connection.status = health
        connection.last_error = "trendyol_forbidden"
        version = connection.credential_version
        old_due = connection.next_sync_at

    updated = e2e_client.put(url, headers=auth, json={**BODY, "sync_interval_minutes": 120})
    assert updated.status_code == 200
    assert updated.json()["last_error"] == "trendyol_forbidden"
    assert e2e_client.get(url, headers=auth).json() == updated.json()
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant)
        await admin_session.refresh(connection)
        assert connection.status == health and connection.credential_version == version
        assert connection.sync_interval_minutes == 120
        assert old_due is not None and connection.next_sync_at is not None
        assert connection.next_sync_at > old_due


@pytest.mark.parametrize("change", ["rotate", "delete", "schedule"])
async def test_worker_checks_credentials_during_pagination(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    stub_batch_pipeline: AnalysisPipeline,
    master_key_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    auth = auth_header(
        login(e2e_client, e2e_seed.alice.email, e2e_seed.alice.password, active_tenant_id=tenant)
    )
    url = PREFIX + "/connection"
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    monkeypatch.setattr(routes, "dispatch_connection_run", AsyncMock())
    assert e2e_client.put(url, headers=auth, json=BODY).status_code == 200
    run = e2e_client.post(PREFIX, headers=auth, json={"kinds": ["questions"], "lookback_days": 7})
    assert run.status_code == 202
    run_id = UUID(run.json()["job_id"])
    pages: list[str] = []
    first_page, resume = asyncio.Event(), asyncio.Event()

    async def provider(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        pages.append(params["page"])
        first_page.set()
        await resume.wait()
        if change == "schedule" and params["page"] == "1":
            return httpx.Response(403)
        row = {"id": 10, "text": "Kupa uygun mu?", "creationDate": int(params["endDate"])}
        return httpx.Response(200, json={"content": [row], "totalPages": 2})

    monkeypatch.setattr(
        worker, "fetch_trendyol", partial(fetch_trendyol, transport=httpx.MockTransport(provider))
    )
    context = await build_worker_context(
        pipeline=stub_batch_pipeline,
        settings=replace(Settings.from_env().batch, upload_dir=tmp_path),
        tenant_config_cache=TTLCache(8, 60),
    )
    context.arq_pool = AsyncMock()

    async def connection_state() -> tuple[object, ...]:
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            state = await db.execute(
                select(
                    DataConnection.status,
                    DataConnection.credential_version,
                    DataConnection.last_sync_at,
                    DataConnection.last_success_at,
                    DataConnection.last_error,
                    DataConnection.next_sync_at,
                    DataConnection.lease_until,
                    DataConnection.cursor,
                    DataConnection.updated_at,
                ).where(DataConnection.tenant_id == tenant)
            )
            return tuple(state.one())

    task = asyncio.create_task(worker.process_connection_run(tenant, run_id, context))
    try:
        await asyncio.wait_for(first_page.wait(), timeout=10)
        assert e2e_client.get(f"{PREFIX}/jobs/{run_id}", headers=auth).json()["stage"] == "fetching"
        if change == "delete":
            assert e2e_client.delete(url, headers=auth).status_code == 204
        else:
            replacement = {**BODY, "sync_interval_minutes": 120}
            if change == "rotate":
                replacement["api_secret"] = "rotated-fixture"
            assert e2e_client.put(url, headers=auth, json=replacement).status_code == 200
        after_change = await connection_state()
        assert after_change[:2] == (
            "paused" if change == "delete" else "active",
            1 if change == "schedule" else 2,
        )
        resume.set()
        await asyncio.wait_for(task, timeout=10)
        status = e2e_client.get(f"{PREFIX}/jobs/{run_id}", headers=auth).json()
        if change == "schedule":
            assert pages == ["0", "1"]
            assert status["status"] == "done" and status["partial"] and status["batch_job_id"]
            assert status["new_count"] == 1 and status["error_code"] == "trendyol_forbidden"
            assert status["stats"]["errors"] == {"questions": "trendyol_forbidden"}
            assert e2e_client.get(url, headers=auth).json()["sync_interval_minutes"] == 120
            assert (await connection_state())[:2] == ("error", 1)
            return
        assert pages == ["0"]
        assert await connection_state() == after_change
        assert status["status"] == "failed" and status["batch_job_id"] is None
        assert status["error_code"] == (
            "connection_removed" if change == "delete" else "credential_changed"
        )
        async with context.app_session_factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            assert await db.scalar(select(DataSourceRecord.run_id).limit(1)) is None
    finally:
        resume.set()
        try:
            await asyncio.wait_for(task, timeout=10)
        finally:
            await context.dispose()


def test_review_file_checks_connection_again_after_parsing(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    master_key_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = auth_header(
        login(
            e2e_client,
            e2e_seed.alice.email,
            e2e_seed.alice.password,
            active_tenant_id=e2e_seed.acme_tenant_id,
        )
    )
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    dispatch = AsyncMock()
    monkeypatch.setattr(routes, "dispatch_connection_run", dispatch)
    url = PREFIX + "/connection"

    def change_seller(data: bytes, filename: str, *, max_rows: int) -> object:
        assert (
            e2e_client.put(url, headers=auth, json={**BODY, "seller_id": "5555"}).status_code == 200
        )
        return parse_reviews_export(data, filename, max_rows=max_rows)

    assert e2e_client.put(url, headers=auth, json=BODY).status_code == 200
    monkeypatch.setattr(routes, "parse_reviews_export", change_seller)
    csv = "yorum;tarih;puan;ürün\nGüzel.;2026-12-01;5;Kupa\n".encode()
    result = e2e_client.post(
        PREFIX + "/reviews-file", headers=auth, files={"file": ("yorum.csv", csv)}
    )
    assert result.status_code == 409
    assert e2e_client.get(PREFIX + "/runs", headers=auth).json() == []
    dispatch.assert_not_awaited()


def test_upload_limits_declared_and_streamed_multipart_before_parsing(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    master_key_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth = auth_header(
        login(
            e2e_client,
            e2e_seed.alice.email,
            e2e_seed.alice.password,
            active_tenant_id=e2e_seed.acme_tenant_id,
        )
    )
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    assert e2e_client.put(PREFIX + "/connection", headers=auth, json=BODY).status_code == 200
    monkeypatch.setattr(routes, "MAX_REVIEW_FILE_BYTES", 256)
    called = []
    url = PREFIX + "/reviews-file"

    async def body() -> AsyncIterator[bytes]:
        yield b'--limit\r\nContent-Disposition: form-data; name="file"; filename="r.csv"\r\n\r\n'
        yield b"A" * 1024
        called.append(True)
        yield b"\r\n--limit--\r\n"

    async def upload() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            headers = {**auth, "Content-Type": "multipart/form-data; boundary=limit"}
            declared = await client.post(
                url, headers={**headers, "Content-Length": "100000"}, content=body()
            )
            assert declared.status_code == 422 and declared.json() == {"code": "trendyol_bad_file"}
            chunked = await client.post(url, headers=headers, content=body())
            assert chunked.status_code == 422 and chunked.json() == {"code": "trendyol_bad_file"}
            assert not called

    assert e2e_client.portal
    e2e_client.portal.call(upload)


async def test_manual_start_waits_for_inflight_seller_switch(
    _e2e_env: None,
    e2e_seed: E2ESeed,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    engine = create_engine("app")
    factory = create_session_factory(engine)
    started: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def manual() -> UUID:
        async with factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            started.set_result((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())
            run = await create_manual_run(
                db,
                tenant,
                e2e_seed.alice.user_id,
                kinds=["questions"],
                lookback_days=30,
                auto_create_tickets=False,
            )
            return run.connection_id

    first, second = uuid4(), uuid4()
    try:
        async with factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            db.add(
                DataConnection(
                    id=first,
                    tenant_id=tenant,
                    kind="trendyol",
                    external_account_id="11",
                    secret_encrypted=b"fixture",
                    display_name="A",
                )
            )
        async with factory() as db, db.begin():
            await set_current_tenant(db, tenant)
            await lock_trendyol_connection(db, tenant)
            old = await db.get(DataConnection, first, with_for_update=True)
            assert old is not None
            old.secret_encrypted = None
            old.status = "paused"
            db.add(
                DataConnection(
                    id=second,
                    tenant_id=tenant,
                    kind="trendyol",
                    external_account_id="22",
                    secret_encrypted=b"fixture",
                    display_name="B",
                )
            )
            await db.flush()
            task = asyncio.create_task(manual())
            pid = await asyncio.wait_for(started, timeout=5)
            async with asyncio.timeout(5):
                while not await db.scalar(
                    text("SELECT EXISTS (SELECT FROM pg_locks WHERE pid=:pid AND NOT granted)"),
                    {"pid": pid},
                ):
                    await asyncio.sleep(0.01)
        assert await asyncio.wait_for(task, timeout=5) == second
    finally:
        await engine.dispose()


def test_connector_batch_retry_returns_conflict_without_dispatch(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    master_key_path: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed = e2e_seed
    auth = auth_header(
        login(
            e2e_client, seed.alice.email, seed.alice.password, active_tenant_id=seed.acme_tenant_id
        )
    )
    settings: Settings = app.state.settings
    monkeypatch.setattr(
        app.state, "settings", replace(settings, batch=replace(settings.batch, upload_dir=tmp_path))
    )
    monkeypatch.setattr(routes, "verify_connection", AsyncMock())
    monkeypatch.setattr(routes, "dispatch_connection_run", AsyncMock())
    dispatch = AsyncMock()
    monkeypatch.setattr(app.state, "batch_scheduler", None, raising=False)
    monkeypatch.setattr("imga_api.routes.tenant_batch.enqueue_batch_job", dispatch)
    assert e2e_client.put(f"{PREFIX}/connection", headers=auth, json=BODY).status_code == 200
    csv = "yorum;tarih;puan;ürün adı\nKulp sağlam.;2026-12-01;5;Fincan\n".encode()
    upload = e2e_client.post(
        f"{PREFIX}/reviews-file", headers=auth, files={"file": ("yorum.csv", csv, "text/csv")}
    )
    assert upload.status_code == 202
    run = e2e_client.get(f"{PREFIX}/jobs/{upload.json()['job_id']}", headers=auth).json()
    url = f"/tenants/me/analyze/batch/{run['batch_job_id']}"
    for state in ("queued", "cancelled"):
        if state == "cancelled":
            assert e2e_client.delete(url, headers=auth).status_code == 200
        response = e2e_client.post(f"{url}/retry", headers=auth)
        assert response.status_code == 409
        assert response.json() == {"code": "connector_batch_not_retryable"}
        job = e2e_client.get(url, headers=auth).json()
        assert job["status"] == state and job["retry_count"] == 0
    dispatch.assert_not_awaited()
