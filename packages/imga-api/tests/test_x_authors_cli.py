"""X author CLI against PostgreSQL. Each invocation gets a fresh admin session."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, call
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_core.pipeline import AnalysisPipeline
from imga_db import create_session_factory, set_current_tenant
from imga_db.models import AnalyzeBatchJob, AuditLog, Review, Tenant, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from imga_api.cli import x_authors as cli
from imga_api.workers import reanalyzer, x_backfill
from tests.batch_helpers import login_token
from tests.test_admin_batches import _upload
from tests.test_admin_x_reviews import _seed_review
from tests.test_reanalysis import _fake_unified, _no_embeddings, run_reanalysis_worker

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


async def _reanalyze(
    client: TestClient,
    tenant: tuple[User, UUID, str],
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    member, tid, password = tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    seen: list[str] = []
    fake = _fake_unified(sentiment_label="POZITIF", sentiment_score=0.8)

    async def capture(pipeline: AnalysisPipeline, texts: list[str], **kwargs: Any) -> Any:
        seen.extend(texts)
        return await fake(pipeline, texts, **kwargs)

    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", capture)
    token = login_token(client, member.email, password, tid)
    response = client.post(
        "/tenants/me/reviews/reanalyze-all", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 201, response.text
    await run_reanalysis_worker(client, UUID(response.json()["job_id"]))
    return seen


async def test_dedupe_preview_apply_and_reanalysis(
    batch_client: TestClient,
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bust: AsyncMock,
) -> None:
    member, tid, _ = semi_auto_tenant
    actor, other_tid, _ = manual_tenant
    body = "Teslimat için günlerdir arayıp duruyorum. " * 3
    flags = (None, "informational", "meaningless", "employee", "duplicate", None, None)
    async with admin_session.begin():
        actor.is_super_admin = True
        await set_current_tenant(admin_session, tid)
        tenant = await admin_session.get(Tenant, tid)
        assert tenant
        ids = [
            _seed_review(
                admin_session,
                tid,
                str(9000 + i),
                "Writer",
                text=f"{body.replace('Teslimat', 'Teslimattt')} son {chr(97 + i)} #tag{i}",
            )
            for i in range(len(flags))
        ]
        await admin_session.flush()
        for i, (rid, flag) in enumerate(zip(ids, flags, strict=True)):
            row = await admin_session.get(Review, rid)
            assert row
            row.quality_flag = flag
            row.review_date = datetime(2026, 5, 10 + i, tzinfo=UTC)
            if i == 5:
                row.deleted_at = row.review_date
            if i == 6:
                row.source = "email"
        kept = _seed_review(admin_session, tid, "9100", "WRITER", text=body)
        await admin_session.flush()
        first = await admin_session.get(Review, kept)
        assert first
        first.review_date = datetime(2026, 5, 1, tzinfo=UTC)
        await admin_session.flush()
        await set_current_tenant(admin_session, other_tid)
        foreign = _seed_review(admin_session, other_tid, "9101", "Writer", text=body)

    async def current_flags() -> list[str | None]:
        async with admin_session.begin():
            await set_current_tenant(admin_session, tid)
            rows = await admin_session.execute(
                select(Review.id, Review.quality_flag).where(Review.id.in_(ids))
            )
            by_id = dict(rows.all())
            return [by_id[rid] for rid in ids]

    target = ["dedupe", "--tenant-slug", tenant.slug, "--actor-email"]
    assert await _invoke(admin_engine, *target, member.email, "--apply") == 1
    assert "super_admin_required" in capsys.readouterr().err
    assert await _invoke(admin_engine, *target, actor.email) == 0
    preview = capsys.readouterr().out
    assert f"kept={kept} size=6" in preview
    assert "clusters=1 would_flag=3" in preview and body not in preview
    assert await current_flags() == list(flags)
    bust.assert_not_awaited()

    assert await _invoke(admin_engine, *target, actor.email, "--apply") == 0
    output = capsys.readouterr().out
    assert "clusters=1 flagged=3" in output and body not in output
    assert await current_flags() == ["duplicate"] * 3 + list(flags[3:])
    bust.assert_awaited_once_with(tid)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        event = (
            await admin_session.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tid, AuditLog.action == "reviews.dedupe_x"
                )
            )
        ).one()
        assert event.actor_user_id == actor.id
        assert event.details["review_ids"] == list(map(str, ids[:3]))
        assert (await admin_session.get(Review, kept)).quality_flag is None
        await set_current_tenant(admin_session, other_tid)
        assert (await admin_session.get(Review, foreign)).quality_flag is None

    assert await _invoke(admin_engine, *target, actor.email, "--apply") == 0
    assert "clusters=1 flagged=0" in capsys.readouterr().out
    bust.assert_awaited_once_with(tid)

    await _reanalyze(batch_client, semi_auto_tenant, mock_gemini_credential, monkeypatch)
    assert (await current_flags())[:3] == ["duplicate"] * 3
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        assert (
            await admin_session.scalar(select(Review.sentiment_label).where(Review.id == ids[0]))
            == "POZITIF"
        )


async def test_repair_text_preview_apply_idempotence_and_reanalysis(
    batch_client: TestClient,
    admin_engine: AsyncEngine,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bust: AsyncMock,
) -> None:
    member, tid, _ = semi_auto_tenant
    actor, other, _ = manual_tenant
    db = admin_session
    body = "ile ortak gönderdiğiniz paket nerede?"
    repaired = f"@a @b {body}"
    meta: dict[str, object] = {
        "like_count": 7,
        "x": {"author_id": "56", "leading_mentions": ["@a", "@b"]},
    }
    async with db.begin():
        actor.is_super_admin = True
        await set_current_tenant(db, other)
        foreign = _seed_review(db, other, "101", text=body, source_meta=meta)
        await db.flush()
        batch = await _upload(db, tid, count=1)
        job = await db.get(AnalyzeBatchJob, batch)
        assert job
        job.quality_summary = {"cached": True}
        tenant = await db.get(Tenant, tid)
        assert tenant
        rid = _seed_review(db, tid, "102", text=body, source_meta=meta)
        normal = _seed_review(db, tid, "103", text="Siparişim gelmedi", source_meta=meta)
        hidden = _seed_review(
            db, tid, "104", text=body, source_meta=meta, deleted_at=datetime.now(UTC)
        )
        missing = _seed_review(
            db, tid, "105", text=body, source_meta={"x": {"leading_mentions": []}}
        )
        non_x = _seed_review(db, tid, "106", text=body, source_meta=meta)
        legacy = _seed_review(db, tid, "107", text="'dan aldım", source_meta=meta)
        await db.flush()
        row = await db.get(Review, rid)
        other_source = await db.get(Review, non_x)
        old = await db.get(Review, legacy)
        assert row and other_source and old
        row.batch_job_id = batch
        row.quality_flag = "meaningless"
        row.content_type = "thanks"
        row.category_explanation = {"cached": True}
        other_source.source = "email"
        old.source = None
        old.quality_flag = "duplicate"

    args = ["repair-text", "--tenant-slug", tenant.slug, "--actor-email"]
    assert await _invoke(admin_engine, *args, member.email, "--apply") == 1
    assert "super_admin_required" in capsys.readouterr().err
    assert await _invoke(admin_engine, *args, actor.email) == 0
    assert capsys.readouterr().out.strip() == "would_repair=2"
    bust.assert_not_awaited()
    async with db.begin():
        await set_current_tenant(db, tid)
        await db.refresh(row)
        assert row.text == body and row.text_hash == review_text_hash(body)
        assert row.source_meta == meta and row.quality_flag == "meaningless"

    assert await _invoke(admin_engine, *args, actor.email, "--apply") == 0
    assert capsys.readouterr().out.strip() == "repaired=2"
    async with db.begin():
        await set_current_tenant(db, tid)
        for item in (row, old, job):
            await db.refresh(item)
        assert row.text == repaired and row.text_hash == review_text_hash(repaired)
        assert row.source_meta == {
            "like_count": 7,
            "x": {"author_id": "56", "leading_mentions": []},
        }
        assert row.content_type == "question" and row.quality_flag is None
        assert row.category_explanation is None and job.quality_summary is None
        assert old.text == "@a @b 'dan aldım" and old.quality_flag == "duplicate"
        for identifier in (normal, hidden, missing, non_x):
            unchanged = await db.get(Review, identifier, populate_existing=True)
            assert unchanged and unchanged.text == (
                "Siparişim gelmedi" if identifier == normal else body
            )
        event = (
            await db.scalars(
                select(AuditLog).where(
                    AuditLog.tenant_id == tid, AuditLog.action == "reviews.repair_x_text"
                )
            )
        ).one()
        assert event.actor_user_id == actor.id and event.details["repaired"] == 2
        assert set(event.details["review_ids"]) == {str(rid), str(legacy)}
        await set_current_tenant(db, other)
        untouched = await db.get(Review, foreign, populate_existing=True)
        assert untouched and untouched.text == body and untouched.source_meta == meta

    assert await _invoke(admin_engine, *args, actor.email, "--apply") == 0
    assert capsys.readouterr().out.strip() == "repaired=0"
    bust.assert_awaited_once_with(tid)
    seen = await _reanalyze(batch_client, semi_auto_tenant, mock_gemini_credential, monkeypatch)
    assert seen.count(repaired) == 1 and "@a @b 'dan aldım" in seen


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
