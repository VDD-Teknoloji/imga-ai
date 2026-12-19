"""X CSV persistence, identity-based de-duplication and archive projection."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_db import set_current_tenant
from imga_db.models import AnalyzeBatchJob, Review, ReviewDecision, User
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService, BatchProgress
from imga_api.workers import twitter_fetch
from tests.batch_helpers import fetch_job, login_token, run_worker, upload_csv, write_csv

_TEXT = "kargom kargocu gelmedi, teslimat ulaşmadı, takip kodu yanlış, çok kötü hizmet"
_HEADER = [
    "yorum",
    "kaynak",
    "bağlantı",
    "beğeni",
    "author_handle",
    "customer_external_id",
    "author_id",
    "author_name",
    "leading_mentions",
]


@pytest.mark.parametrize("auto_create", [False, True])
async def test_x_rows_keep_text_and_identity_across_batches(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    tmp_path: Path,
    admin_session: AsyncSession,
    auto_create: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)

    def as_row(handle: str, identifier: int) -> list[str]:
        return [
            _TEXT,
            "twitter",
            f"https://x.com/{handle}/status/{identifier}",
            "5",
            handle,
            f"x-@{handle.lower()}",
            str(identifier + 100),
            "Ad, Soyad",
            "@Destek @Marka",
        ]

    def enqueue(name: str, *rows: list[str]) -> UUID:
        path = write_csv(tmp_path / f"{name}.csv", _HEADER, list(rows))
        response = upload_csv(
            batch_client,
            token=token,
            path=path,
            text_column="yorum",
            source_column="kaynak",
            auto_create_tickets=auto_create,
        )
        return UUID(response.json()["job_id"])

    first = enqueue("first", as_row("Ali", 101), as_row("Ayse", 102))
    second = enqueue("second", as_row("Deniz", 103))
    overlapping = enqueue("overlap", as_row("Renamed", 101))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        job = await admin_session.get(AnalyzeBatchJob, overlapping)
        assert job is not None
        job.import_meta = {"accepted": 1, "dropped": {"already_imported": 0}}
    admin_session.expunge(job)
    for job_id in (first, second, overlapping):
        await run_worker(batch_client, job_id)
    last = await fetch_job(admin_session, overlapping)
    assert last.duplicates_skipped == 1
    assert last.import_meta == {"accepted": 0, "dropped": {"already_imported": 1}}
    redis = AsyncMock()
    redis.hgetall.return_value = {
        b"status": b"done",
        b"batch_job_id": str(overlapping).encode(),
        b"import_meta": b'{"accepted": 1, "dropped": {"already_imported": 0}}',
    }
    monkeypatch.setattr(twitter_fetch, "get_redis_client", lambda: redis)
    status = batch_client.get(
        f"/tenants/me/analyze/twitter-import/jobs/{uuid4()}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert status.json()["import_meta"] == last.import_meta
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        service = BatchAnalyzeService(admin_session, AuditService(admin_session))
        replay = await service.apply_progress(
            job_id=overlapping,
            progress=BatchProgress(
                checkpoint_row=last.last_checkpoint_row,
                duplicates_skipped_delta=1,
                x_already_imported_delta=1,
            ),
        )
        assert replay.duplicates_skipped == 1
        assert replay.import_meta == last.import_meta
        rows = (
            await admin_session.scalars(
                select(Review).where(Review.tenant_id == tid).order_by(Review.author_handle)
            )
        ).all()
        assert [row.author_handle for row in rows] == ["Ali", "Ayse", "Deniz"]
        assert [row.customer_external_id for row in rows] == ["x-@ali", "x-@ayse", "x-@deniz"]
        assert all(row.text == _TEXT and row.text_hash == review_text_hash(_TEXT) for row in rows)
        assert all(row.decision != ReviewDecision.SKIPPED_DEDUP for row in rows)
        if auto_create:
            assert len({row.ticket_id for row in rows if row.ticket_id}) == 3
        assert rows[0].source_meta == {
            "like_count": 5,
            "x": {
                "author_id": "201",
                "author_name": "Ad, Soyad",
                "leading_mentions": ["@Destek", "@Marka"],
            },
        }


async def test_archive_customer_counts_and_filters_are_tenant_scoped(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant
    _, other_tid, _ = manual_tenant
    token = login_token(batch_client, user.email, pw, tid)
    headers = {"Authorization": f"Bearer {token}"}
    now = datetime.now(UTC)

    def seed(tenant_id: UUID, customer: str | None, *, hidden: bool = False) -> Review:
        row = Review(
            tenant_id=tenant_id,
            text=_TEXT,
            text_hash=review_text_hash(_TEXT),
            sentiment_label="NEGATIF",
            sentiment_score=-0.5,
            primary_category="kargo",
            primary_confidence=0.8,
            automation_mode="manual",
            decision=ReviewDecision.SKIPPED_MODE,
            review_date=now,
            analyzed_at=now,
            deleted_at=now if hidden else None,
            customer_external_id=customer,
            author_handle="Ali" if customer == "x-@ali" else None,
            source_meta={"x": {"leading_mentions": ["@One", "@Two"]}}
            if customer == "x-@ali"
            else None,
        )
        admin_session.add(row)
        return row

    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        first = seed(tid, "x-@ali")
        seed(tid, "x-@ali")
        seed(tid, "x-@ali", hidden=True)
        seed(tid, "ms-Case")
        seed(tid, "ms-Case")
        seed(tid, "ms-case")
        anonymous = seed(tid, None)
        seed(tid, None)
        await admin_session.flush()
        first_id, anonymous_id = first.id, anonymous.id
    async with admin_session.begin():
        await set_current_tenant(admin_session, other_tid)
        other = seed(other_tid, "x-@ali")
        await admin_session.flush()
        other_id = other.id

    base = "/tenants/me/reviews"
    expected = {
        "author_handle": "Ali",
        "customer_external_id": "x-@ali",
        "leading_mentions": ["@One", "@Two"],
        "same_customer_count": 2,
    }
    for customer in ("x-@ali", "ms-Case"):
        params = {"customer_external_id": customer}
        page = batch_client.get(base, headers=headers, params={**params, "limit": 1}).json()
        assert page["total"] == 2
        item = page["items"][0]
        assert item["customer_external_id"] == customer
        assert item["same_customer_count"] == 2
        if customer == "x-@ali":
            assert {k: item[k] for k in expected} == expected
        summary = batch_client.get(f"{base}/summary", headers=headers, params=params).json()
        assert summary["total"] == 2
    detail = batch_client.get(f"{base}/{first_id}", headers=headers).json()
    assert {k: detail[k] for k in expected} == expected
    anonymous_detail = batch_client.get(f"{base}/{anonymous_id}", headers=headers).json()
    assert anonymous_detail["same_customer_count"] == 1
    assert anonymous_detail["leading_mentions"] == []
    assert batch_client.get(f"{base}/{other_id}", headers=headers).status_code == 404
