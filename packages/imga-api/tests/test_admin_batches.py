"""Upload visibility, reversible removal, and operator commands against PostgreSQL."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, call
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import (
    AnalyzeBatchJob,
    AuditLog,
    BatchJobStatus,
    ExecutiveSnapshot,
    Review,
    Tenant,
    User,
    UserTenantLink,
    UserTenantRole,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from imga_api.cli import batches as cli
from imga_api.workers import reanalyzer
from tests.e2e_helpers import auth_header, login
from tests.test_admin_x_reviews import _seed_review

_HISTORY = "/tenants/me/analyze/batch"
_CUTOFF = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def bust(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", mock)
    return mock


@pytest_asyncio.fixture
async def admin_headers(
    batch_client: TestClient,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
) -> dict[str, str]:
    actor, _, password = manual_tenant
    _, tid, _ = semi_auto_tenant
    async with admin_session.begin():
        actor.is_super_admin = True
    return auth_header(login(batch_client, actor.email, password, active_tenant_id=tid))


async def _upload(
    db: AsyncSession,
    tid: UUID,
    *,
    status: BatchJobStatus = BatchJobStatus.COMPLETED,
    identifier: UUID | None = None,
    name: str = "upload.csv",
    count: int = 0,
) -> UUID:
    await set_current_tenant(db, tid)
    job = AnalyzeBatchJob(
        id=identifier or uuid4(),
        tenant_id=tid,
        file_name=name,
        file_path=name,
        file_size_bytes=100,
        text_column="text",
        total_rows=count,
        processed_rows=count,
        succeeded_rows=count,
        created_at=datetime.now(UTC),
        status=status,
    )
    db.add(job)
    await db.flush()
    return job.id


async def _row(db: AsyncSession, tid: UUID, batch: UUID, offset: int) -> Review:
    identifier = _seed_review(db, tid, str(uuid4().int))
    await db.flush()
    row = await db.get(Review, identifier)
    assert row
    row.batch_job_id = batch
    row.review_date = _CUTOFF + timedelta(seconds=offset)
    return row


@pytest.mark.parametrize("move", [False, True])
async def test_remove_restore(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    bust: AsyncMock,
    move: bool,
) -> None:
    actor, other, _ = manual_tenant
    user, tid, password = semi_auto_tenant
    member = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    db = admin_session
    async with db.begin():
        foreign = await _upload(db, other, count=1)
        untouched = await _row(db, other, foreign, 0)
        await db.flush()
        source = await _upload(db, tid, count=6)
        target = await _upload(db, tid, count=1)
        destination = await db.get(AnalyzeBatchJob, target)
        assert destination
        destination.import_meta = {"accepted": 1, "moved_in": [{"count": 1}]}
        old, stale, wrong, boundary, new, hidden = [
            await _row(db, tid, source, offset) for offset in (-3, -2, -1, 0, 1, 2)
        ]
        stale.source_meta = None
        hidden.deleted_at = _CUTOFF
        hidden.author_handle = "HiddenFirst"
        hidden_meta = {"like_count": 12, "x": {"hidden_at": _CUTOFF.isoformat()}}
        hidden.source_meta = hidden_meta
        db.add(ExecutiveSnapshot(tenant_id=tid, snapshot_date=date(2024, 1, 1), period="daily"))

    base = f"/admin/tenants/{tid}/batches"
    body = {"move_from": _CUTOFF.isoformat(), "move_into": str(target)} if move else {}
    response = batch_client.post(f"{base}/{source}/remove", headers=admin_headers, json=body)
    assert response.status_code == 200, response.text
    removed, moved = (3, 2) if move else (5, 0)
    assert response.json()["removed"] == removed and response.json()["moved"] == moved
    bust.assert_awaited_once_with(tid)
    assert batch_client.post(f"{base}/{source}/remove", headers=admin_headers).status_code == 409
    author_restore = batch_client.post(
        f"/admin/tenants/{tid}/reviews/restore-by-author",
        headers=admin_headers,
        json={"handle": "HiddenFirst"},
    )
    assert author_restore.status_code == 200 and author_restore.json()["count"] == 0

    history = batch_client.get(_HISTORY, headers=member).json()
    assert history["total"] == 1
    assert history["jobs"][0]["job_id"] == str(target)
    assert history["jobs"][0]["import_meta"] == {"accepted": 1}
    assert batch_client.get(f"{_HISTORY}/{source}", headers=admin_headers).status_code == 200
    all_jobs = {j["id"]: j for j in batch_client.get(base, headers=admin_headers).json()}
    assert set(all_jobs) == {str(source), str(target)}
    assert all_jobs[str(source)]["deleted_at"] and not all_jobs[str(target)]["deleted_at"]
    assert all_jobs[str(target)]["total_rows"] == 1 + moved

    async with db.begin():
        await set_current_tenant(db, tid)
        job = await db.get(AnalyzeBatchJob, source, populate_existing=True)
        assert job and job.deleted_at and job.deleted_by_user_id == actor.id
        for row in (old, stale, wrong, boundary, new, hidden):
            await db.refresh(row)
        assert old.source_meta == {"like_count": 12, "removed_with_batch": str(source)}
        assert stale.source_meta == {"removed_with_batch": str(source)}
        assert old.deleted_at == stale.deleted_at == wrong.deleted_at == job.deleted_at
        for row in (boundary, new):
            assert row.batch_job_id == (target if move else source)
            assert row.deleted_at == (None if move else job.deleted_at)
        assert hidden.deleted_at == _CUTOFF and hidden.batch_job_id == source
        assert hidden.source_meta == hidden_meta
        assert not await db.scalar(
            select(ExecutiveSnapshot.id).where(ExecutiveSnapshot.tenant_id == tid)
        )
        await db.refresh(destination)
        assert destination.total_rows == destination.succeeded_rows == 1 + moved
        assert destination.import_meta and destination.import_meta["accepted"] == 1
        entries = destination.import_meta["moved_in"]
        assert isinstance(entries, list) and entries[0] == {"count": 1}
        assert len(entries) == (2 if move else 1)
        if move:
            assert entries[1] == {
                "source_batch_id": str(source),
                "count": 2,
                "actor_id": str(actor.id),
                "moved_at": job.deleted_at.isoformat(),
            }
        stale.deleted_at = _CUTOFF
        wrong.source_meta = {"removed_with_batch": str(target)}

    response = batch_client.post(f"{base}/{source}/restore", headers=admin_headers)
    assert response.status_code == 200 and response.json()["restored"] == removed - 2
    assert response.json()["moved_rows_stay_moved"] is True
    assert batch_client.get(_HISTORY, headers=member).json()["total"] == 2
    assert bust.await_args_list == [call(tid), call(tid)]
    async with db.begin():
        await set_current_tenant(db, tid)
        for item in (job, old, stale, wrong, boundary, new, hidden, destination):
            await db.refresh(item)
        assert job.deleted_at is None and job.deleted_by_user_id is None
        assert old.deleted_at is None and old.source_meta == {"like_count": 12}
        assert stale.deleted_at == hidden.deleted_at == _CUTOFF
        assert wrong.deleted_at is not None
        assert destination.total_rows == destination.succeeded_rows == 1 + moved
        for row in (boundary, new):
            assert row.deleted_at is None and row.batch_job_id == (target if move else source)
            assert row.source_meta == {"like_count": 12}
        events = {
            e.action: e
            for e in await db.scalars(
                select(AuditLog).where(AuditLog.tenant_id == tid, AuditLog.resource_id == source)
            )
        }
        assert events["batch.removed"].actor_user_id == actor.id
        details = events["batch.removed"].details
        assert details["removed"] == removed and details["moved"] == moved
        assert details["target"] == (str(target) if move else None)
        assert events["batch.restored"].details["restored"] == removed - 2
        await set_current_tenant(db, other)
        await db.refresh(untouched)
        assert untouched.deleted_at is None and untouched.batch_job_id == foreign


@pytest.mark.parametrize("role", list(UserTenantRole))
async def test_member_access(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    role: UserTenantRole,
    bust: AsyncMock,
) -> None:
    user, tid, password = semi_auto_tenant
    async with admin_session.begin():
        job = await _upload(admin_session, tid, status=BatchJobStatus.FAILED)
        membership = await admin_session.get(UserTenantLink, (user.id, tid))
        assert membership
        membership.role = role
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    base = f"/admin/tenants/{tid}/batches"
    assert batch_client.get(base, headers=headers).status_code == 403
    assert batch_client.post(f"{base}/{job}/remove", headers=headers, json={}).status_code == 403
    assert batch_client.get(f"{_HISTORY}/{job}", headers=headers).status_code == 200
    assert batch_client.post(f"{base}/{job}/remove", headers=admin_headers).status_code == 200
    assert batch_client.post(f"{base}/{job}/restore", headers=headers).status_code == 403
    assert batch_client.get(_HISTORY, headers=headers).json()["jobs"] == []
    for suffix in ("", "/progress", "/quality-report"):
        assert batch_client.get(f"{_HISTORY}/{job}{suffix}", headers=headers).status_code == 404
    if role == UserTenantRole.TENANT_ADMIN:
        for action in ("retry", "reanalyze"):
            assert (
                batch_client.post(f"{_HISTORY}/{job}/{action}", headers=headers).status_code == 404
            )


async def test_invalid_move_does_not_remove_source(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    bust: AsyncMock,
) -> None:
    _, tid, _ = semi_auto_tenant
    _, other, _ = manual_tenant
    async with admin_session.begin():
        foreign = await _upload(admin_session, other)
        source = await _upload(admin_session, tid, status=BatchJobStatus.CANCELLED)
        running = await _upload(admin_session, tid, status=BatchJobStatus.PROCESSING)
        queued = await _upload(admin_session, tid, status=BatchJobStatus.QUEUED)
        removed = await _upload(admin_session, tid)
    base = f"/admin/tenants/{tid}/batches"
    assert batch_client.post(f"{base}/{removed}/remove", headers=admin_headers).status_code == 200
    bust.reset_mock()
    for job in (running, queued):
        assert batch_client.post(f"{base}/{job}/remove", headers=admin_headers).status_code == 409
    for action in ("remove", "restore"):
        assert (
            batch_client.post(f"{base}/{foreign}/{action}", headers=admin_headers).status_code
            == 404
        )
    for dest in (running, queued, removed, source, foreign):
        response = batch_client.post(
            f"{base}/{source}/remove",
            headers=admin_headers,
            json={"move_from": _CUTOFF.isoformat(), "move_into": str(dest)},
        )
        assert response.status_code == (404 if dest == foreign else 409)
    response = batch_client.post(
        f"{base}/{source}/remove", headers=admin_headers, json={"move_into": str(running)}
    )
    assert response.status_code == 422
    bust.assert_not_awaited()
    assert batch_client.post(f"{base}/{source}/remove", headers=admin_headers).status_code == 200


async def _invoke(engine: AsyncEngine, *argv: str) -> int:
    args = cli.build_parser().parse_args(argv)
    async with create_session_factory(engine)() as db:
        return await cli.execute(db, args)


@pytest.mark.usefixtures("_e2e_env")
async def test_cli_scoped_prefix_and_actor(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    capsys: pytest.CaptureFixture[str],
    bust: AsyncMock,
) -> None:
    actor, other, _ = manual_tenant
    user, tid, _ = semi_auto_tenant
    db = admin_session
    prefix = uuid4().hex[:8]

    def identifier(suffix: str) -> UUID:
        return UUID(hex=prefix + suffix + uuid4().hex[10:])

    async with db.begin():
        actor.is_super_admin = True
        foreign = await _upload(db, other, identifier=identifier("aa"), name="foreign.csv")
        source = await _upload(
            db, tid, identifier=identifier("ab"), name="bad\n\x1b[31m.csv", count=1
        )
        target = await _upload(db, tid, identifier=identifier("cd"))
        await _row(db, tid, source, 0)
        tenant = await db.get(Tenant, tid)
        assert tenant
    scope = ["--tenant-slug", tenant.slug]
    assert await _invoke(admin_engine, "list", *scope) == 0
    output = capsys.readouterr().out
    assert str(source) in output and str(foreign) not in output and "foreign.csv" not in output
    assert "\x1b" not in output and len(output.splitlines()) == 2
    op = [*scope, "--actor-email", actor.email.upper()]
    bad = [*scope, "--actor-email", user.email, "--batch", str(source)]
    assert await _invoke(admin_engine, "remove", *bad) == 1
    assert "super_admin_required" in capsys.readouterr().err
    assert await _invoke(admin_engine, "remove", *op, "--batch", prefix) == 1
    assert "ambiguous_batch" in capsys.readouterr().err
    assert await _invoke(admin_engine, "remove", *op, "--batch", str(foreign)) == 1
    assert "batch_not_found" in capsys.readouterr().err
    move = [
        "remove",
        *op,
        "--batch",
        str(source)[:11],
        "--move-from",
        _CUTOFF.isoformat(),
        "--move-into",
    ]
    assert await _invoke(admin_engine, *move, prefix) == 1
    bust.assert_not_awaited()
    assert await _invoke(admin_engine, *move, target.hex[:10].upper()) == 0
    assert "removed=0 moved=1" in capsys.readouterr().out
    assert await _invoke(admin_engine, "remove", *op, "--batch", str(source)) == 3
    assert await _invoke(admin_engine, "list", *scope) == 0
    assert "removed" in capsys.readouterr().out
    async with db.begin():
        actor.is_active = False
    assert await _invoke(admin_engine, "restore", *op, "--batch", str(source)) == 1
    async with db.begin():
        actor.is_active = True
    assert await _invoke(admin_engine, "restore", *op, "--batch", str(source)) == 0
    assert "restored=0 moved_rows_stay_moved=true" in capsys.readouterr().out
    assert bust.await_args_list == [call(tid), call(tid)]
