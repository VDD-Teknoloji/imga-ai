"""Super-admin operations on a single Kurum's X reviews."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from imga_core.categorizers import apply_company_heuristic
from imga_core.text_utils import review_text_hash
from imga_db.models import AnalyzeBatchJob, CustomerAccount, Review, Tenant
from pydantic import BaseModel, Field
from sqlalchemy import func, null, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from imga_api.services.audit_service import AuditService
from imga_api.services.data_quality import detect_content_type, quality_flag_for_text
from imga_api.services.review_scope import is_employee
from imga_api.services.x_api import repaired_tweet_text
from imga_api.services.x_reviews import (
    can_flag_duplicate,
    lock_x_reviews,
    repeat_clusters,
    save_x_metadata,
    visible_x_reviews,
    x_metadata,
)
from imga_api.workers import batch_analyzer, reanalyzer
from imga_api.workers.x_backfill import BackfillRun, latest_run, record_run

if TYPE_CHECKING:
    from collections.abc import Callable

    from arq.connections import ArqRedis

log = logging.getLogger(__name__)


class CountMismatchError(Exception):
    def __init__(self, current_count: int) -> None:
        self.current_count = current_count


class BackfillUnavailableError(Exception):
    pass


async def resolve_tenant(db: AsyncSession, key: UUID | str) -> UUID | None:
    match = Tenant.id == key if isinstance(key, UUID) else Tenant.slug == key
    tenant_id: UUID | None = await db.scalar(
        select(Tenant.id).where(match, Tenant.deleted_at.is_(None))
    )
    return tenant_id


async def start_backfill(
    db: AsyncSession,
    tenant_id: UUID,
    actor: UUID | None,
    retry_unresolved: bool,
    pool: ArqRedis | None,
    schedule_local: Callable[[UUID], None],
) -> BackfillRun:
    await lock_x_reviews(db, tenant_id)
    previous = await latest_run(db, tenant_id)
    if previous and previous.status in ("queued", "running"):
        return previous
    run = BackfillRun(job_id=uuid4(), status="queued", updated_at=datetime.now(UTC))
    await record_run(db, tenant_id, actor, run)
    # The worker claims the queued run in a separate transaction.
    await db.commit()
    if pool is not None:
        try:
            await pool.enqueue_job(
                "process_x_backfill_task",
                str(run.job_id),
                str(tenant_id),
                str(actor) if actor else None,
                retry_unresolved,
                _job_id=f"x-backfill:{run.job_id}",
                _queue_name="imga-batch",
            )
            return run
        except Exception:
            log.warning("X backfill queue unavailable for job %s", run.job_id)
    try:
        schedule_local(run.job_id)
    except Exception as exc:
        run.status = "failed"
        await record_run(db, tenant_id, actor, run)
        await db.commit()
        raise BackfillUnavailableError from exc
    return run


def _hidden_by_author(deleted_at: datetime | None, marker: object) -> bool:
    return deleted_at is not None and marker == deleted_at.astimezone(UTC).isoformat()


class AuthorReview(BaseModel):
    id: UUID
    date: datetime
    text: str
    source_url: str | None
    has_ticket: bool
    hidden: bool = Field(exclude=True)


class Preview(BaseModel):
    count: int
    items: list[AuthorReview]
    customer_account_exists: bool


class AuthorChange(BaseModel):
    count: int
    linked_tickets: int
    customer_account_exists: bool


async def _account_exists(db: AsyncSession, tenant_id: UUID, handle: str) -> bool:
    external_id = await db.scalar(
        select(CustomerAccount.external_id).where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.external_id == f"x-@{handle}",
        )
    )
    return external_id is not None


async def list_author(
    db: AsyncSession, tenant_id: UUID, handle: str, *, include_hidden: bool = False
) -> Preview:
    handle = handle.removeprefix("@").lower()
    hidden_at = Review.source_meta["x"]["hidden_at"].astext
    visible = Review.deleted_at.is_(None)
    stmt = (
        select(
            func.count().over().label("total"),
            Review.id,
            Review.review_date,
            func.left(Review.text, 80 if include_hidden else 200).label("excerpt"),
            Review.source_url,
            Review.ticket_id,
            Review.deleted_at,
            hidden_at.label("marker"),
        )
        .where(
            Review.tenant_id == tenant_id,
            func.lower(Review.author_handle) == handle,
            or_(visible, hidden_at.is_not(None)) if include_hidden else visible,
        )
        .order_by(Review.review_date.desc(), Review.id.desc())
    )
    result = await db.execute(stmt if include_hidden else stmt.limit(200))
    rows = result.all()
    items = [
        AuthorReview(
            id=row.id,
            date=row.review_date,
            text=row.excerpt,
            source_url=row.source_url,
            has_ticket=row.ticket_id is not None,
            hidden=row.deleted_at is not None,
        )
        for row in rows
        if row.deleted_at is None or _hidden_by_author(row.deleted_at, row.marker)
    ]
    return Preview(
        count=len(items) if include_hidden else (rows[0].total if rows else 0),
        items=items,
        customer_account_exists=await _account_exists(db, tenant_id, handle),
    )


async def change_visibility(
    db: AsyncSession, tenant_id: UUID, actor: UUID, handle: str, *, expected_count: int | None
) -> AuthorChange:
    handle = handle.removeprefix("@").lower()
    restore = expected_count is None
    # Share the writer lock with imports and backfills so no new matches
    # can appear between the count check and the update.
    await lock_x_reviews(db, tenant_id)
    stmt = (
        select(Review)
        .options(load_only(Review.id, Review.ticket_id, Review.source_meta, Review.deleted_at))
        .where(Review.tenant_id == tenant_id, func.lower(Review.author_handle) == handle)
    )
    if restore:
        stmt = stmt.where(
            Review.deleted_at.is_not(None),
            Review.source_meta["x"]["hidden_at"].astext.is_not(None),
            # An author can be hidden before the parent upload is removed.
            ~select(AnalyzeBatchJob.id)
            .where(
                AnalyzeBatchJob.tenant_id == tenant_id,
                AnalyzeBatchJob.id == Review.batch_job_id,
                AnalyzeBatchJob.deleted_at.is_not(None),
            )
            .exists(),
        )
    else:
        stmt = stmt.where(Review.deleted_at.is_(None))
    reviews = (await db.scalars(stmt.order_by(Review.id).with_for_update())).all()
    if expected_count is not None and len(reviews) != expected_count:
        raise CountMismatchError(len(reviews))

    now = datetime.now(UTC)
    ids: list[str] = []
    tickets: set[UUID] = set()
    for review in reviews:
        x = x_metadata(review)
        if restore:
            # A later, unrelated deletion must not be undone by an old marker.
            if not _hidden_by_author(review.deleted_at, x.get("hidden_at")):
                continue
            review.deleted_at = None
            x.pop("hidden_at")
        else:
            review.deleted_at = now
            x["hidden_at"] = now.isoformat()
        save_x_metadata(review, x)
        ids.append(str(review.id))
        if review.ticket_id:
            tickets.add(review.ticket_id)
    await AuditService(db).log(
        action="reviews.restore_by_author" if restore else "reviews.hide_by_author",
        resource_type="tenant",
        resource_id=tenant_id,
        tenant_id=tenant_id,
        actor_user_id=actor,
        details={"handle": handle, "review_ids": ids, "linked_tickets": len(tickets)},
    )
    account_exists = await _account_exists(db, tenant_id, handle)
    await commit_review_changes(db, tenant_id, changed=bool(ids))
    return AuthorChange(
        count=len(ids), linked_tickets=len(tickets), customer_account_exists=account_exists
    )


async def commit_review_changes(db: AsyncSession, tenant_id: UUID, *, changed: bool = True) -> None:
    if changed:
        await reanalyzer._bust_snapshot_cache(db, tenant_id)
    await db.commit()
    if changed:
        await reanalyzer._bust_redis_caches(tenant_id)


class RepeatCluster(BaseModel):
    kept: UUID
    size: int
    eligible: int


async def dedupe(
    db: AsyncSession, tenant_id: UUID, actor: UUID, *, apply: bool = False
) -> list[RepeatCluster]:
    if apply:
        await lock_x_reviews(db, tenant_id)
    groups = await repeat_clusters(db, tenant_id, lock=apply)
    clusters: list[RepeatCluster] = []
    changed_ids: list[str] = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        eligible = [row for row in rows[1:] if can_flag_duplicate(row)]
        clusters.append(RepeatCluster(kept=rows[0].id, size=len(rows), eligible=len(eligible)))
        if apply:
            for row in eligible:
                row.quality_flag = "duplicate"
                changed_ids.append(str(row.id))
    if apply:
        await AuditService(db).log(
            action="reviews.dedupe_x",
            resource_type="tenant",
            resource_id=tenant_id,
            tenant_id=tenant_id,
            actor_user_id=actor,
            details={
                "clusters": len(clusters),
                "flagged": len(changed_ids),
                "review_ids": changed_ids,
            },
        )
        await commit_review_changes(db, tenant_id, changed=bool(changed_ids))
    return clusters


async def repair_text(
    db: AsyncSession, tenant_id: UUID, actor: UUID, *, apply: bool = False
) -> int:
    if apply:
        await lock_x_reviews(db, tenant_id)
    stmt = (
        visible_x_reviews(tenant_id)
        .where(Review.source_meta["x"]["leading_mentions"].astext != "[]")
        .order_by(Review.id)
    )
    if apply:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)

    ids: list[str] = []
    batches: set[UUID] = set()
    taxonomy = None
    for review in await db.scalars(stmt):
        x = x_metadata(review)
        restored = repaired_tweet_text(review.text, x.get("leading_mentions"))
        if restored is None:
            continue
        ids.append(str(review.id))
        if not apply:
            continue
        review.text = restored
        review.text_hash = review_text_hash(restored)
        x["leading_mentions"] = []
        save_x_metadata(review, x)
        review.category_explanation = None
        review.content_type = detect_content_type(
            restored, analysis_profile=review.analysis_profile or "tr"
        )
        corrected = any(
            isinstance(entry, dict) and entry.get("layer") in reanalyzer._CORRECTION_LAYERS
            for entry in review.overrides_applied or []
        )
        review.quality_flag = quality_flag_for_text(
            restored,
            employee_voice=is_employee(review),
            analysis_profile=review.analysis_profile,
            existing=review.quality_flag if review.quality_flag != "empty" else None,
            corrected=corrected,
        )
        # As at import, the keyword fallback must not displace a model or human decision.
        if (
            not corrected
            and not review.company_perspective_code
            and review.analysis_profile != "mena"
        ):
            if taxonomy is None:
                taxonomy = await batch_analyzer._load_taxonomy_payload(db, tenant_id)
            hit = apply_company_heuristic(
                restored, taxonomy.heuristic_entries, primary_category=review.primary_category
            )
            if hit:
                review.company_perspective_code = hit.code
        if review.batch_job_id:
            batches.add(review.batch_job_id)

    if apply:
        if batches:
            await db.execute(
                update(AnalyzeBatchJob)
                .where(
                    AnalyzeBatchJob.tenant_id == tenant_id,
                    AnalyzeBatchJob.id.in_(batches),
                    AnalyzeBatchJob.quality_summary.is_not(None),
                )
                .values(quality_summary=null())
            )
        await AuditService(db).log(
            action="reviews.repair_x_text",
            resource_type="tenant",
            resource_id=tenant_id,
            tenant_id=tenant_id,
            actor_user_id=actor,
            details={"repaired": len(ids), "review_ids": ids},
        )
        await commit_review_changes(db, tenant_id, changed=bool(ids))
    return len(ids)
