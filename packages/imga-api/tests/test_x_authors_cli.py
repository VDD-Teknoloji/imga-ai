"""X author CLI against PostgreSQL. Each invocation gets a fresh admin session."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, call
from uuid import UUID, uuid4

import pytest
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import AuditLog, Review, Tenant, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from imga_api.cli import x_authors as cli
from imga_api.workers import reanalyzer, x_backfill
from tests.test_admin_x_reviews import _seed_review

pytestmark = pytest.mark.usefixtures("_e2e_env")


async def _invoke(engine: AsyncEngine, *args: str) -> int:
    parsed = cli.build_parser().parse_args(args)
    async with create_session_factory(engine)() as db:
        return await cli.execute(db, parsed)


@pytest.fixture
def bust(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    mock = AsyncMock()
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", mock)
    return mock


async def test_hide_requires_an_active_super_admin(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    capsys: pytest.CaptureFixture[str],
    bust: AsyncMock,
) -> None:
    user, tid, _ = manual_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        rid = _seed_review(admin_session, tid, "8001", "Test_01")

    target = ["hide", "--tenant-slug", tenant.slug, "--handle", "test_01", "--expected-count", "1"]
    for email in (user.email, f"{uuid4().hex}@example.invalid"):
        assert await _invoke(admin_engine, *target, "--actor-email", email) == 1
        assert "super_admin_required" in capsys.readouterr().err
    async with admin_session.begin():
        user.is_super_admin = True
        user.is_active = False
    assert await _invoke(admin_engine, *target, "--actor-email", user.email) == 1
    assert "super_admin_required" in capsys.readouterr().err
    bust.assert_not_awaited()
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        row = await admin_session.get(Review, rid)
        assert row and row.deleted_at is None
        assert not await admin_session.scalar(
            select(AuditLog.id).where(
                AuditLog.tenant_id == tid, AuditLog.action == "reviews.hide_by_author"
            )
        )


async def test_list_hide_and_restore_are_scoped_and_audited(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    capsys: pytest.CaptureFixture[str],
    bust: AsyncMock,
) -> None:
    member, tid, _ = manual_tenant
    actor, other_tid, _ = semi_auto_tenant
    async with admin_session.begin():
        actor.is_super_admin = True
        await set_current_tenant(admin_session, tid)
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        rid = _seed_review(admin_session, tid, "8002", "Test_01", text="a" * 80 + "tail")
        _seed_review(admin_session, tid, "8003", "Test_02", text="Other author")
        await admin_session.flush()
        await set_current_tenant(admin_session, other_tid)
        foreign = _seed_review(admin_session, other_tid, "8004", "Test_01", text="Other tenant")
        now = datetime.now(UTC)
        foreign_hidden = _seed_review(
            admin_session,
            other_tid,
            "8005",
            "Test_01",
            text="Hidden in other tenant",
            deleted_at=now,
            source_meta={"x": {"hidden_at": now.isoformat()}},
        )

    target = ["--tenant-slug", tenant.slug, "--handle", "@TEST_01"]
    by_actor = [*target, "--actor-email", actor.email]
    assert await _invoke(admin_engine, "hide", *by_actor, "--expected-count", "2") == 3
    assert "current_count=1" in capsys.readouterr().err
    bust.assert_not_awaited()

    async def check_list(hidden: bool) -> None:
        assert await _invoke(admin_engine, "list", *target) == 0
        listing = capsys.readouterr().out
        assert f"count=1 visible={int(not hidden)} hidden={int(hidden)}" in listing
        state = "hidden" if hidden else "visible"
        assert re.search(rf"{str(rid)[:8]} \d{{4}}-\d{{2}}-\d{{2}} {state} a{{80}}$", listing, re.M)
        assert "Other" not in listing and "Hidden in other tenant" not in listing

    await check_list(False)
    assert await _invoke(admin_engine, "hide", *by_actor, "--expected-count", "1") == 0
    assert "hidden=1" in capsys.readouterr().out
    assert await _invoke(admin_engine, "restore", *target, "--actor-email", member.email) == 1
    assert "super_admin_required" in capsys.readouterr().err
    await check_list(True)
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        untouched = await admin_session.get(Review, foreign)
        assert untouched and untouched.deleted_at is None
    assert await _invoke(admin_engine, "restore", *by_actor) == 0
    assert "restored=1" in capsys.readouterr().out
    await check_list(False)
    assert bust.await_args_list == [call(tid), call(tid)]
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for action in ("reviews.hide_by_author", "reviews.restore_by_author"):
            query = select(AuditLog).where(AuditLog.tenant_id == tid, AuditLog.action == action)
            event = (await admin_session.scalars(query)).one()
            assert event.actor_user_id == actor.id
            assert event.details["handle"] == "test_01"
            assert event.details["review_ids"] == [str(rid)]
        await set_current_tenant(admin_session, other_tid)
        hidden_row = await admin_session.get(Review, foreign_hidden)
        assert hidden_row and hidden_row.deleted_at == now


async def test_status_reads_only_the_requested_tenants_progress(
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, tid, _ = manual_tenant
    _, other_tid, _ = semi_auto_tenant
    run = x_backfill.BackfillRun(
        job_id=uuid4(),
        status="running",
        updated_at=datetime.now(UTC),
        checked=10,
        resolved=4,
        unresolved=3,
        not_found=2,
        unavailable=1,
        failed=3,
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        await x_backfill.record_run(admin_session, tid, None, run)
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        other = run.model_copy(update={"job_id": uuid4(), "status": "failed"})
        await x_backfill.record_run(admin_session, other_tid, None, other)

    assert await _invoke(admin_engine, "status", "--tenant-slug", tenant.slug) == 0
    output = capsys.readouterr().out
    assert str(run.job_id) in output and str(other.job_id) not in output
    for field in ("status", "checked", "resolved", "not_found", "unavailable", "failed"):
        assert f"{field}={getattr(run, field)}" in output.split()
    assert await _invoke(admin_engine, "status", "--tenant-slug", f"test-{uuid4().hex}") == 1
    assert "tenant_not_found" in capsys.readouterr().err
