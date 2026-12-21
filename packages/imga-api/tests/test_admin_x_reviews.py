"""Super-admin X review operations through the actual scheduler fallback."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, call
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_db import set_current_tenant
from imga_db.models import (
    AuditLog,
    Category,
    CustomerAccount,
    ExecutiveSnapshot,
    Review,
    ReviewDecision,
    Ticket,
    User,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.main import app
from imga_api.services.x_oembed import EmbedError, XEmbed
from imga_api.services.x_reviews import XPostState, existing_post_ids
from imga_api.workers import batch_analyzer, reanalyzer, x_backfill
from tests.e2e_helpers import auth_header, get_me, login

_TEXT = "Gönderim henüz teslim edilmedi."


@pytest_asyncio.fixture
async def admin_headers(
    batch_client: TestClient,
    admin_session: AsyncSession,
    manual_tenant: tuple[User, UUID, str],
) -> dict[str, str]:
    user, _, password = manual_tenant
    async with admin_session.begin():
        actor = await admin_session.get(User, user.id)
        assert actor is not None
        actor.is_super_admin = True
    tokens = login(batch_client, user.email, password)
    assert get_me(batch_client, tokens)["user"]["is_super_admin"] is True
    return auth_header(tokens)


def _seed_review(
    session: AsyncSession,
    tenant_id: UUID,
    post: str,
    handle: str | None = None,
    *,
    text: str = _TEXT,
    deleted_at: datetime | None = None,
    ticket_id: UUID | None = None,
    journey_stage: str | None = None,
    source_meta: dict[str, object] | None = None,
    source_url: str | None = None,
) -> UUID:
    now = datetime.now(UTC)
    identifier = uuid4()
    session.add(
        Review(
            id=identifier,
            tenant_id=tenant_id,
            text=text,
            text_hash=review_text_hash(text),
            deleted_at=deleted_at,
            ticket_id=ticket_id,
            source="twitter",
            source_url=source_url or f"https://x.com/i/web/status/{post}",
            source_meta=source_meta or {"like_count": 12},
            author_handle=handle,
            journey_stage=journey_stage,
            customer_external_id=f"x-@{handle.lower()}" if handle else None,
            sentiment_label="NEGATIF",
            sentiment_score=-0.5,
            primary_category="kargo",
            primary_confidence=0.8,
            automation_mode="manual",
            decision=ReviewDecision.CREATE if ticket_id else ReviewDecision.SKIPPED_MODE,
            review_date=now,
            analyzed_at=now,
        )
    )
    return identifier


async def _run_backfill(
    client: TestClient, headers: dict[str, str], tenant_id: UUID, *, retry: bool = False
) -> tuple[int, int, int, int]:
    path = f"/admin/tenants/{tenant_id}/x-authors/backfill"
    response = client.post(path, headers=headers, params={"retry_unresolved": retry})
    assert response.status_code == 202
    queued = client.get(path, headers=headers).json()
    assert queued["status"] == "queued"
    entry = app.state.batch_scheduler.added[-1]
    assert entry["args"][0] is x_backfill.process_x_backfill
    job_id, target, actor, retry_unresolved, _ = entry["kwargs"]["args"]
    assert (target, retry_unresolved) == (tenant_id, retry)
    assert str(job_id) == queued["job_id"]
    context = await batch_analyzer.build_worker_context(
        pipeline=app.state.pipeline,
        tenant_config_cache=app.state.tenant_config_cache,
        settings=app.state.settings.batch,
    )
    try:
        await x_backfill.process_x_backfill(job_id, target, actor, retry_unresolved, context)
    finally:
        await context.dispose()
    result = client.get(path, headers=headers).json()
    assert result["job_id"] == str(job_id)
    assert result["status"] == "completed"
    assert result["updated_at"]
    assert result["unresolved"] == result["not_found"] + result["unavailable"]
    return result["checked"], result["resolved"], result["unresolved"], result["failed"]


async def test_backfill_preserves_detached_handles_until_text_repair(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    body = "üzerinden aldığım ürün gelmedi"
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        legacy = _seed_review(
            admin_session,
            tid,
            "301",
            text=body,
            source_meta={"x": {"leading_mentions": ["@marka"]}},
        )
        current = _seed_review(admin_session, tid, "302", text=f"@marka {body}")

    def embed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "author_url": "https://x.com/Writer",
                "html": f"<blockquote><p>@marka {body}</p></blockquote>",
            },
        )

    monkeypatch.setattr(x_backfill, "XEmbed", lambda: XEmbed(transport=httpx.MockTransport(embed)))
    assert await _run_backfill(batch_client, admin_headers, tid) == (2, 2, 0, 0)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for identifier, expected in ((legacy, ["@marka"]), (current, [])):
            row = await admin_session.get(Review, identifier, populate_existing=True)
            assert row and row.source_meta and row.author_handle == "Writer"
            metadata = row.source_meta["x"]
            assert isinstance(metadata, dict) and metadata["leading_mentions"] == expected


async def test_backfill_preserves_reviews_retries_and_records_last_run(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, password = semi_auto_tenant
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    _, other_tid, _ = manual_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        resolved_id = _seed_review(admin_session, tid, "101")
        gone_id = _seed_review(admin_session, tid, "102")
        failed_id = _seed_review(admin_session, tid, "103")
        _seed_review(admin_session, tid, "104", "Existing")
        unavailable_id = _seed_review(admin_session, tid, "105")
        denied_id = _seed_review(admin_session, tid, "106")
        _seed_review(admin_session, tid, "missing")
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        other_id = _seed_review(admin_session, other_tid, "201")

    calls: list[str] = []

    def embed(request: httpx.Request) -> httpx.Response:
        post = request.url.params["url"].rsplit("/", 1)[1]
        calls.append(post)
        if calls.count(post) == 1:
            if post == "105":
                return httpx.Response(403, json={"error": "Post unavailable"})
            if post == "106":
                return httpx.Response(403, json={"error": "Forbidden"})
            code = {"101": 503, "102": 404, "103": 400}.get(post)
            if code is not None:
                return httpx.Response(code)
        return httpx.Response(
            200,
            json={
                "author_url": "https://x.com/Ali_One",
                "author_name": "Ali",
                "html": (
                    '<blockquote class="twitter-tweet"><p lang="tr">'
                    '<a href="https://x.com/Destek">&#64;Destek</a> @Marka '
                    "Bambaşka metin.</p></blockquote>"
                ),
            },
        )

    monkeypatch.setattr(x_backfill, "XEmbed", lambda: XEmbed(transport=httpx.MockTransport(embed)))
    assert await _run_backfill(batch_client, admin_headers, tid) == (5, 1, 2, 2)
    assert sorted(calls) == ["101", "101", "102", "103", "105", "106"]
    status = batch_client.get(
        f"/admin/tenants/{tid}/x-authors/backfill", headers=admin_headers
    ).json()
    assert status["not_found"] == status["unavailable"] == 1
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        resolved = await admin_session.get(Review, resolved_id, populate_existing=True)
        assert resolved and resolved.author_handle == "Ali_One"
        assert resolved.customer_external_id == "x-@ali_one"
        assert (resolved.text, resolved.text_hash) == (_TEXT, review_text_hash(_TEXT))
        assert resolved.source_meta and resolved.source_meta["like_count"] == 12
        x = resolved.source_meta["x"]
        assert isinstance(x, dict) and x["author_name"] == "Ali"
        assert x["leading_mentions"] == ["@Destek", "@Marka"]
        for identifier, reason in ((gone_id, "not_found"), (unavailable_id, "unavailable")):
            row = await admin_session.get(Review, identifier, populate_existing=True)
            assert row and row.author_handle is None and row.source_meta
            marker = row.source_meta["x"]
            assert isinstance(marker, dict) and marker["unresolved"] is True
            assert marker["unresolved_reason"] == reason
            assert datetime.fromisoformat(marker["checked_at"]).tzinfo == UTC
            assert (row.text, row.text_hash) == (_TEXT, review_text_hash(_TEXT))
        failed = await admin_session.get(Review, failed_id, populate_existing=True)
        assert failed and failed.author_handle is None
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        other = await admin_session.get(Review, other_id, populate_existing=True)
        assert other and other.author_handle is None
    assert (
        batch_client.get(
            f"/admin/tenants/{other_tid}/x-authors/backfill", headers=admin_headers
        ).json()
        is None
    )

    reviews = "/tenants/me/reviews"
    page = batch_client.get(reviews, headers=headers).json()["items"]
    listed = {item["id"]: item for item in page}
    assert str(other_id) not in listed
    assert batch_client.get(f"{reviews}/{other_id}", headers=headers).status_code == 404
    for identifier, reason in (
        (gone_id, "not_found"),
        (unavailable_id, "unavailable"),
        (denied_id, None),
        (resolved_id, None),
    ):
        item = listed[str(identifier)]
        assert item["x_post_state"] == reason
        assert "source_meta" not in item
        detail = batch_client.get(f"{reviews}/{identifier}", headers=headers).json()
        assert detail["x_post_state"] == reason
        assert detail["source_meta"] == {"like_count": 12}

    assert await _run_backfill(batch_client, admin_headers, tid) == (2, 2, 0, 0)
    assert sorted(calls[6:]) == ["103", "106"]
    assert await _run_backfill(batch_client, admin_headers, tid, retry=True) == (2, 2, 0, 0)
    assert sorted(calls[8:]) == ["102", "105"]
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for identifier in (gone_id, unavailable_id):
            retried = await admin_session.get(Review, identifier, populate_existing=True)
            assert retried and retried.author_handle == "Ali_One" and retried.source_meta
            x = retried.source_meta["x"]
            assert isinstance(x, dict) and not x.get("unresolved")
            assert "unresolved_reason" not in x


def test_tenant_admin_cannot_manage_x_reviews(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tid, password = semi_auto_tenant
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    path = f"/admin/tenants/{tid}/x-authors/backfill"
    assert batch_client.get(path, headers=headers).status_code == 403
    assert batch_client.post(path, headers=headers).status_code == 403
    reviews = f"/admin/tenants/{tid}/reviews"
    assert batch_client.get(f"{reviews}/by-author?handle=Ali", headers=headers).status_code == 403
    for action, body in (
        ("hide-by-author", {"handle": "Ali", "expected_count": 1}),
        ("restore-by-author", {"handle": "Ali"}),
    ):
        response = batch_client.post(f"{reviews}/{action}", headers=headers, json=body)
        assert response.status_code == 403


async def test_hide_restore_preserves_tickets_and_other_deletions(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    actor, other_tid, _ = manual_tenant
    redis_bust = AsyncMock()
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", redis_bust)
    now = datetime.now(UTC)
    long_text = _TEXT * 10
    ticket_id = uuid4()

    def snapshot(tenant_id: UUID) -> None:
        admin_session.add(
            ExecutiveSnapshot(tenant_id=tenant_id, snapshot_date=date(2024, 1, 1), period="daily")
        )

    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        category = await admin_session.scalar(select(Category.id).where(Category.code == "kargo"))
        assert category
        ticket = Ticket(
            id=ticket_id,
            tenant_id=tid,
            category_id=category,
            title="Ticket",
            opened_at=now,
            last_state_change_at=now,
        )
        admin_session.add(ticket)
        await admin_session.flush()
        first = _seed_review(
            admin_session, tid, "11", "Ali_One", ticket_id=ticket_id, text=long_text
        )
        ticket.review_id = first
        second = _seed_review(admin_session, tid, "12", "ALI_ONE")
        unrelated = _seed_review(admin_session, tid, "13", "AliAOne")
        deleted = _seed_review(admin_session, tid, "14", "Ali_One", deleted_at=now)
        snapshot(tid)
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        foreign = _seed_review(admin_session, other_tid, "15", "Ali_One")
        snapshot(other_tid)

    base = f"/admin/tenants/{tid}/reviews"

    def preview() -> dict[str, object]:
        response = batch_client.get(
            f"{base}/by-author", headers=admin_headers, params={"handle": "ali_one"}
        )
        assert response.status_code == 200
        return dict(response.json())

    data = preview()
    assert data["count"] == 2 and isinstance(data["items"], list)
    items = {row["id"]: row for row in data["items"]}
    assert set(items) == {str(first), str(second)}
    assert items[str(first)]["text"] == long_text[:200]
    assert items[str(first)]["date"] and items[str(first)]["has_ticket"] is True
    assert items[str(first)]["source_url"] == "https://x.com/i/web/status/11"
    assert items[str(second)]["has_ticket"] is False
    hide = f"{base}/hide-by-author"
    conflict = batch_client.post(
        hide, headers=admin_headers, json={"handle": "aLI_oNE", "expected_count": 1}
    )
    assert conflict.status_code == 409 and conflict.json()["detail"]["current_count"] == 2
    assert preview()["count"] == 2
    redis_bust.assert_not_awaited()
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        assert await admin_session.scalar(
            select(ExecutiveSnapshot.id).where(ExecutiveSnapshot.tenant_id == tid)
        )

    result = batch_client.post(
        hide, headers=admin_headers, json={"handle": "aLI_oNE", "expected_count": 2}
    )
    assert result.status_code == 200
    assert result.json()["count"] == 2 and result.json()["linked_tickets"] == 1
    assert preview() == {"count": 0, "items": [], "customer_account_exists": False}
    redis_bust.assert_awaited_once_with(tid)

    async def verify_rows(hidden: bool) -> None:
        async with admin_session.begin():
            await set_current_tenant(admin_session, tid)
            for identifier in (first, second):
                review = await admin_session.get(Review, identifier, populate_existing=True)
                assert review and (review.deleted_at is not None) == hidden
                assert review.source_meta and review.source_meta["like_count"] == 12
                if identifier == first:
                    assert review.ticket_id == ticket_id
            untouched = await admin_session.get(Review, unrelated, populate_existing=True)
            assert untouched and untouched.deleted_at is None
            original = await admin_session.get(Review, deleted, populate_existing=True)
            assert original and original.deleted_at == now
            linked = await admin_session.get(Ticket, ticket_id, populate_existing=True)
            assert linked and linked.state == "open" and linked.deleted_at is None
            assert linked.review_id == first
            assert (
                await admin_session.scalar(
                    select(ExecutiveSnapshot.id).where(ExecutiveSnapshot.tenant_id == tid)
                )
                is None
            )
        async with admin_session.begin():
            await set_current_tenant(admin_session, other_tid)
            other = await admin_session.get(Review, foreign, populate_existing=True)
            assert other and other.deleted_at is None
            assert await admin_session.scalar(
                select(ExecutiveSnapshot.id).where(ExecutiveSnapshot.tenant_id == other_tid)
            )

    await verify_rows(True)
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        snapshot(tid)
    restored = batch_client.post(
        f"{base}/restore-by-author", headers=admin_headers, json={"handle": "Ali_One"}
    )
    assert restored.status_code == 200
    assert restored.json()["count"] == 2 and restored.json()["linked_tickets"] == 1
    assert preview()["count"] == 2
    await verify_rows(False)
    assert redis_bust.await_args_list == [call(tid), call(tid)]
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for action in ("reviews.hide_by_author", "reviews.restore_by_author"):
            audit = (
                await admin_session.scalars(
                    select(AuditLog).where(AuditLog.tenant_id == tid, AuditLog.action == action)
                )
            ).one()
            assert audit.actor_user_id == actor.id
            assert audit.details["handle"] == "ali_one"
            assert set(audit.details["review_ids"]) == {str(first), str(second)}
            assert audit.details["linked_tickets"] == 1


async def test_customer_erasure_clears_x_identity_and_blocks_backfill(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, password = semi_auto_tenant
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    _, other_tid, _ = manual_tenant
    meta: dict[str, object] = {
        "like_count": 8,
        "x": {"author_id": "7", "author_name": "Test", "leading_mentions": ["@Target"]},
    }
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        public = _seed_review(
            admin_session,
            tid,
            "1",
            "Test_One",
            source_meta=meta,
            source_url="https://x.com/Test_One/status/1",
            journey_stage="ayrilma",
        )
        hidden = _seed_review(
            admin_session,
            tid,
            "2",
            "Test_One",
            source_meta=meta,
            deleted_at=datetime.now(UTC),
        )
        untouched = _seed_review(admin_session, tid, "3", "Other", source_meta=meta)
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        foreign = _seed_review(admin_session, other_tid, "4", "Test_One", source_meta=meta)

    customers = "/tenants/me/intelligence/customers"
    created = batch_client.post(
        f"{customers}/candidates", headers=headers, json={"external_ids": ["x-@test_one"]}
    )
    assert created.json()["created"] == ["x-@test_one"]
    assert batch_client.delete(f"{customers}/x-@test_one", headers=headers).status_code == 204

    reviews = "/tenants/me/reviews"
    items = batch_client.get(reviews, headers=headers).json()["items"]
    listed = next(item for item in items if item["id"] == str(public))
    detail = batch_client.get(f"{reviews}/{public}", headers=headers).json()
    for item in (listed, detail):
        assert item["author_handle"] is None and item["customer_external_id"] is None
        assert item["leading_mentions"] == ["@Target"]
        assert item["source_url"] == "https://x.com/i/web/status/1"

    resolve = AsyncMock()
    monkeypatch.setattr(XEmbed, "resolve", resolve)
    assert await _run_backfill(batch_client, admin_headers, tid, retry=True) == (0, 0, 0, 0)
    resolve.assert_not_awaited()
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        assert await admin_session.get(CustomerAccount, (tid, "x-@test_one")) is None
        assert await existing_post_ids(admin_session, tid, {"1", "2"}) == {"1", "2"}
        for identifier in (public, hidden):
            row = await admin_session.get(Review, identifier, populate_existing=True)
            assert row and row.author_handle is None and row.customer_external_id is None
            assert (row.deleted_at is not None) == (identifier == hidden)
            assert row.source_meta == {
                "like_count": 8,
                "x": {"identity_erased": True, "leading_mentions": ["@Target"]},
            }
        other = await admin_session.get(Review, untouched, populate_existing=True)
        assert other and other.author_handle == "Other" and other.source_meta == meta
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        external = await admin_session.get(Review, foreign, populate_existing=True)
        assert external and external.customer_external_id == "x-@test_one"
        assert external.author_handle == "Test_One" and external.source_meta == meta


async def test_preview_caps_items_and_hides_total_without_deleting_account(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", AsyncMock())
    user, tid, password = semi_auto_tenant
    _, other_tid, _ = manual_tenant
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for n in range(201):
            _seed_review(admin_session, tid, str(n + 1), "Sample_1")

    customers = "/tenants/me/intelligence/customers/candidates"
    created = batch_client.post(customers, headers=headers, json={"external_ids": ["x-@sample_1"]})
    assert created.json()["created"] == ["x-@sample_1"]
    base = f"/admin/tenants/{tid}/reviews"
    suffix = "/by-author?handle=Sample_1"
    preview = batch_client.get(base + suffix, headers=admin_headers).json()
    assert preview["count"] == 201 and len(preview["items"]) == 200
    assert preview["customer_account_exists"] is True
    other = batch_client.get(f"/admin/tenants/{other_tid}/reviews{suffix}", headers=admin_headers)
    assert other.json()["customer_account_exists"] is False

    body = {"handle": "@SAMPLE_1", "expected_count": 200}
    hide = f"{base}/hide-by-author"
    assert batch_client.post(hide, headers=admin_headers, json=body).status_code == 409
    body["expected_count"] = 201
    hidden = batch_client.post(hide, headers=admin_headers, json=body).json()
    assert hidden["count"] == 201 and hidden["customer_account_exists"] is True
    assert batch_client.get(base + suffix, headers=admin_headers).json() == {
        "count": 0,
        "items": [],
        "customer_account_exists": True,
    }
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        assert await admin_session.get(CustomerAccount, (tid, "x-@sample_1")) is not None


async def test_visibility_changes_churn_candidates_unlinked_and_archive_counts(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", AsyncMock())
    user, tid, password = semi_auto_tenant
    headers = auth_header(login(batch_client, user.email, password, active_tenant_id=tid))
    customer = "x-@sample_2"
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        _seed_review(admin_session, tid, "1", "Sample_2", journey_stage="ayrilma")
        _seed_review(admin_session, tid, "2", "Sample_2")
        unlinked_id = _seed_review(admin_session, tid, "3", "Sample_2", journey_stage="ayrilma")
        _seed_review(admin_session, tid, "4", journey_stage="ayrilma")
        older_id = _seed_review(admin_session, tid, "5")
        await admin_session.flush()
        # One unlinked post by this author, and a linked historical review
        # outside the churn window without an X handle.
        unlinked = await admin_session.get(Review, unlinked_id)
        older = await admin_session.get(Review, older_id)
        assert unlinked and older
        unlinked.customer_external_id = None
        older.customer_external_id = customer
        older.review_date -= timedelta(days=45)

    def check_counts(visible: bool) -> None:
        candidates = "/tenants/me/intelligence/customers/candidates"
        for suggested in (True, False):
            data = batch_client.get(
                candidates, headers=headers, params={"suggested_only": suggested}
            ).json()
            assert [row["external_id"] for row in data["items"]] == ([customer] if visible else [])
            if visible:
                assert data["items"][0]["review_count"] == 2
                assert data["items"][0]["churn_intent_count"] == 1
            assert data["unlinked_churn_count"] == (2 if visible else 1)

        reviews = "/tenants/me/reviews"
        params = {"customer_external_id": customer}
        listed = batch_client.get(reviews, headers=headers, params=params).json()
        count = 3 if visible else 1
        assert listed["total"] == count
        assert all(item["same_customer_count"] == count for item in listed["items"])
        detail = batch_client.get(f"{reviews}/{older_id}", headers=headers).json()
        assert detail["same_customer_count"] == count

    check_counts(True)
    base = f"/admin/tenants/{tid}/reviews"
    hidden = batch_client.post(
        f"{base}/hide-by-author",
        headers=admin_headers,
        json={"handle": "sample_2", "expected_count": 3},
    )
    assert hidden.json()["count"] == 3
    check_counts(False)
    restored = batch_client.post(
        f"{base}/restore-by-author", headers=admin_headers, json={"handle": "sample_2"}
    )
    assert restored.json()["count"] == 3
    check_counts(True)


async def test_backfill_progress_is_published_even_when_a_whole_batch_fails(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for n in range(101):
            _seed_review(admin_session, tid, str(n + 1))

    calls = 0

    async def resolve(self: XEmbed, post_id: str) -> XPostState:
        nonlocal calls
        calls += 1
        if calls <= 100:
            raise EmbedError()
        path = f"/admin/tenants/{tid}/x-authors/backfill"
        run = batch_client.get(path, headers=admin_headers).json()
        assert run["status"] == "running"
        assert run["checked"] == run["failed"] == 100
        assert run["resolved"] == run["unresolved"] == 0
        assert run["not_found"] == run["unavailable"] == 0
        return "unavailable"

    monkeypatch.setattr(XEmbed, "resolve", resolve)
    assert await _run_backfill(batch_client, admin_headers, tid) == (101, 0, 1, 100)


@pytest.mark.parametrize("stale", [False, True])
async def test_backfill_staleness_and_restart_depend_on_latest_heartbeat(
    batch_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    stale: bool,
) -> None:
    _, tid, _ = semi_auto_tenant
    job_id = uuid4()
    now = datetime.now(UTC)
    heartbeat = now - (timedelta(hours=8) if stale else timedelta(minutes=3))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        for when, count in ((now - timedelta(hours=9), 0), (heartbeat, 100)):
            admin_session.add(
                AuditLog(
                    action="x_authors.backfill",
                    tenant_id=tid,
                    resource_type="x_backfill",
                    resource_id=job_id,
                    created_at=when,
                    details={"status": "running", "checked": count, "resolved": count},
                )
            )

    path = f"/admin/tenants/{tid}/x-authors/backfill"
    run = batch_client.get(path, headers=admin_headers).json()
    assert run["status"] == ("failed" if stale else "running")
    assert run["checked"] == run["resolved"] == 100
    assert datetime.fromisoformat(run["updated_at"]) == heartbeat
    jobs = app.state.batch_scheduler.added
    before = len(jobs)
    started = batch_client.post(path, headers=admin_headers).json()
    assert (started["job_id"] != str(job_id)) == stale
    assert started["status"] == ("queued" if stale else "running")
    assert len(jobs) == before + int(stale)


async def test_existing_post_ids_filters_urls_without_changing_matches(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
) -> None:
    _, tid, _ = semi_auto_tenant
    _, other_tid, _ = manual_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        _seed_review(admin_session, other_tid, "7")
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        _seed_review(admin_session, tid, "1", deleted_at=datetime.now(UTC))
        _seed_review(
            admin_session, tid, "2", source_url="https://mobile.twitter.com/u/STATUS/2?s=1"
        )
        _seed_review(admin_session, tid, "3", source_url="https://x.com/user/status/3/photo/1")
        _seed_review(admin_session, tid, "4", source_url="https://example.org/u/status/4")
        _seed_review(admin_session, tid, "5", source_url="https://x.com/user/5")
        empty_id = _seed_review(admin_session, tid, "6")
        await admin_session.flush()
        empty = await admin_session.get(Review, empty_id)
        assert empty
        empty.source_url = None
        await admin_session.flush()
        found = await existing_post_ids(admin_session, tid, set("1234567"))
        assert found == {"1", "2", "3"}
