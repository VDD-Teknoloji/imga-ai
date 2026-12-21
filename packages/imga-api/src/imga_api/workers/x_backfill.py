"""Resolve legacy X authors. Never hold a database connection during oEmbed calls."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

from imga_db import set_current_tenant
from imga_db.models import AuditLog, Review
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from imga_api.services.audit_service import AuditService
from imga_api.services.x_api import repaired_tweet_text
from imga_api.services.x_oembed import Author, EmbedError, XEmbed
from imga_api.services.x_reviews import (
    XPostState,
    lock_x_reviews,
    post_id,
    save_x_metadata,
    x_metadata,
)

_ACTION = "x_authors.backfill"
Status = Literal["queued", "running", "completed", "failed"]


class BackfillContext(Protocol):
    app_session_factory: async_sessionmaker[AsyncSession]


class BackfillRun(BaseModel):
    job_id: UUID
    status: Status
    checked: int = 0
    resolved: int = 0
    unresolved: int = 0
    not_found: int = 0
    unavailable: int = 0
    failed: int = 0
    updated_at: datetime


async def latest_run(
    db: AsyncSession, tenant_id: UUID, *, job_id: UUID | None = None
) -> BackfillRun | None:
    stmt = select(AuditLog).where(AuditLog.tenant_id == tenant_id, AuditLog.action == _ACTION)
    if job_id is not None:
        # Waiting for a specific run must never follow a subsequent dispatch.
        stmt = stmt.where(AuditLog.resource_id == job_id)
    event = await db.scalar(stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(1))
    if event is None or event.resource_id is None:
        return None
    run = BackfillRun(job_id=event.resource_id, updated_at=event.created_at, **event.details)
    # The latest audit event is the most recent batch heartbeat.
    if run.status in ("running", "queued") and datetime.now(UTC) - run.updated_at >= timedelta(
        hours=8
    ):
        run.status = "failed"
    return run


async def record_run(
    db: AsyncSession, tenant_id: UUID, actor_id: UUID | None, run: BackfillRun
) -> None:
    event = await AuditService(db).log(
        tenant_id=tenant_id,
        actor_user_id=actor_id,
        action=_ACTION,
        resource_type="x_backfill",
        resource_id=run.job_id,
        details=run.model_dump(exclude={"job_id", "updated_at"}),
    )
    run.updated_at = event.created_at


@asynccontextmanager
async def _session(context: BackfillContext, tenant_id: UUID) -> AsyncIterator[AsyncSession]:
    async with context.app_session_factory() as db, db.begin():
        await set_current_tenant(db, tenant_id)
        yield db


async def _resolve(
    context: BackfillContext,
    tenant_id: UUID,
    actor_user_id: UUID | None,
    run: BackfillRun,
    retry_unresolved: bool,
    client: XEmbed,
) -> None:
    cursor: UUID | None = None
    while True:
        async with _session(context, tenant_id) as db:
            stmt = select(Review.id, Review.source_url).where(
                Review.tenant_id == tenant_id,
                Review.deleted_at.is_(None),
                Review.author_handle.is_(None),
                Review.source_meta["x"]["identity_erased"].astext.is_distinct_from("true"),
                Review.source_url.is_not(None),
                or_(Review.source.is_(None), func.lower(Review.source).in_(("twitter", "x"))),
            )
            if not retry_unresolved:
                stmt = stmt.where(
                    Review.source_meta["x"]["unresolved"].astext.is_distinct_from("true")
                )
            if cursor is not None:
                stmt = stmt.where(Review.id > cursor)
            rows = (await db.execute(stmt.order_by(Review.id).limit(100))).all()
        if not rows:
            return
        cursor = rows[-1].id
        results: dict[UUID, tuple[str, Author | XPostState, str]] = {}
        for row in rows:
            identifier = post_id(row.source_url)
            if not identifier:
                continue
            run.checked += 1
            try:
                outcome = await client.resolve(identifier)
            except EmbedError:
                run.failed += 1
                continue
            results[row.id] = (identifier, outcome, datetime.now(UTC).isoformat())
        async with _session(context, tenant_id) as db:
            await lock_x_reviews(db, tenant_id)
            current = await latest_run(db, tenant_id)
            if current is None or current.job_id != run.job_id:
                return
            if not results:
                await record_run(db, tenant_id, actor_user_id, run)
                continue
            reviews = await db.scalars(
                select(Review)
                .where(
                    Review.tenant_id == tenant_id,
                    Review.id.in_(results),
                    Review.deleted_at.is_(None),
                    Review.author_handle.is_(None),
                    Review.source_meta["x"]["identity_erased"].astext.is_distinct_from("true"),
                )
                .with_for_update()
            )
            for review in reviews:
                identifier, outcome, checked_at = results[review.id]
                if post_id(review.source_url) != identifier:
                    continue
                x = x_metadata(review)
                x["checked_at"] = checked_at
                if isinstance(outcome, str):
                    x.update(unresolved=True, unresolved_reason=outcome)
                    run.unresolved += 1
                    if outcome == "not_found":
                        run.not_found += 1
                    else:
                        run.unavailable += 1
                else:
                    review.author_handle = outcome.handle
                    review.customer_external_id = f"x-@{outcome.handle.lower()}"
                    x.pop("unresolved", None)
                    x.pop("unresolved_reason", None)
                    x["author_name"] = outcome.name
                    # oEmbed now keeps bound handles in the original text. A legacy
                    # review may still need its detached handles for repair-text.
                    if repaired_tweet_text(review.text, x.get("leading_mentions")) is None:
                        x["leading_mentions"] = outcome.leading_mentions
                    run.resolved += 1
                save_x_metadata(review, x)
            await record_run(db, tenant_id, actor_user_id, run)


async def process_x_backfill(
    job_id: UUID,
    tenant_id: UUID,
    actor_user_id: UUID | None,
    retry_unresolved: bool,
    context: BackfillContext,
) -> None:
    async with _session(context, tenant_id) as db:
        await lock_x_reviews(db, tenant_id)
        run = await latest_run(db, tenant_id)
        if not run or run.job_id != job_id or run.status != "queued":
            return
        run.status = "running"
        await record_run(db, tenant_id, actor_user_id, run)
    try:
        async with XEmbed() as client:
            await _resolve(context, tenant_id, actor_user_id, run, retry_unresolved, client)
        run.status = "completed"
    except (Exception, asyncio.CancelledError):
        run.status = "failed"
        raise
    finally:
        async with _session(context, tenant_id) as db:
            await lock_x_reviews(db, tenant_id)
            current = await latest_run(db, tenant_id)
            if current and current.job_id == run.job_id:
                await record_run(db, tenant_id, actor_user_id, run)


async def process_x_backfill_task(
    ctx: dict[str, Any],
    job_id: str,
    tenant_id: str,
    actor_user_id: str | None,
    retry_unresolved: bool,
) -> None:
    await process_x_backfill(
        UUID(job_id),
        UUID(tenant_id),
        UUID(actor_user_id) if actor_user_id else None,
        retry_unresolved,
        ctx["worker_context"],
    )
