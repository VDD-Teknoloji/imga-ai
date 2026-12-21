"""X gönderilerinin eski ve yeni bağlantılarını aynı kimlikle eşleştir."""

from __future__ import annotations

import re
from typing import Literal
from uuid import UUID

from imga_db.models import Review
from sqlalchemy import Select, and_, func, literal, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from imga_api.services.twitter_import import RepeatKey, repeat_key

XPostState = Literal["not_found", "unavailable"]

_POST_URL = r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/(?:i/web|[A-Za-z0-9_]+)/status/([0-9]+)(?:[/?#]|$)"


def post_id(url: str | None) -> str | None:
    match = re.match(_POST_URL, url or "", re.IGNORECASE)
    return match[1] if match else None


async def existing_post_ids(session: AsyncSession, tenant_id: UUID, ids: set[str]) -> set[str]:
    if not ids:
        return set()
    # Gizlenen gönderiler sonraki içe aktarmayla yeniden görünür olmamalı.
    identifier = func.substring(func.lower(Review.source_url), _POST_URL)
    return set(
        await session.scalars(
            select(identifier).where(
                Review.tenant_id == tenant_id,
                Review.source_url.is_not(None),
                Review.source_url.ilike("%/status/%"),
                identifier.in_(ids),
            )
        )
    )


def visible_x_reviews(tenant_id: UUID) -> Select[tuple[Review]]:
    return select(Review).where(
        Review.tenant_id == tenant_id,
        Review.deleted_at.is_(None),
        or_(
            func.lower(Review.source).in_(("twitter", "x")),
            and_(
                Review.source.is_(None),
                or_(Review.source_meta["x"].is_not(None), Review.source_url.op("~*")(_POST_URL)),
            ),
        ),
    )


async def repeat_clusters(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    keys: set[RepeatKey] | None = None,
    lock: bool = False,
) -> dict[RepeatKey, list[Review]]:
    """Visible X posts, earliest first. Imports need only authors from this page/chunk."""
    if keys is not None and not keys:
        return {}
    author_id = Review.source_meta["x"]["author_id"].astext
    stmt = (
        visible_x_reviews(tenant_id)
        .options(
            load_only(
                Review.id,
                Review.review_date,
                Review.text,
                Review.author_handle,
                Review.source_meta,
                Review.quality_flag,
                Review.employee_voice,
            )
        )
        .order_by(Review.id)
    )
    if keys is not None:
        handles = {author[1:] for author, _ in keys if author.startswith("@")}
        ids = {author for author, _ in keys if not author.startswith("@")}
        stmt = stmt.where(or_(func.lower(Review.author_handle).in_(handles), author_id.in_(ids)))
    else:
        stmt = stmt.where(or_(Review.author_handle.is_not(None), author_id.is_not(None)))
    if lock:
        # Lock in the same order as reanalysis. Dates can tie, so ID also breaks ties.
        stmt = stmt.with_for_update()
    groups: dict[RepeatKey, list[Review]] = {}
    for review in await session.scalars(stmt):
        key = repeat_key(review.text, review.author_handle, x_metadata(review).get("author_id"))
        if key and (keys is None or key in keys):
            groups.setdefault(key, []).append(review)
    for rows in groups.values():
        rows.sort(key=lambda row: row.review_date)
    return groups


def can_flag_duplicate(review: Review) -> bool:
    return not review.employee_voice and review.quality_flag in (
        None,
        "informational",
        "meaningless",
    )


def erased_x_identity() -> dict[str, object]:
    # Kaynak bağlantısında da kullanıcı adı bulunabilir. Tekrar içe aktarma
    # kontrolü için gönderi kimliği korunur.
    identifier = func.substring(func.lower(Review.source_url), _POST_URL)
    return {
        "author_handle": None,
        "source_url": func.coalesce(
            literal("https://x.com/i/web/status/") + identifier, Review.source_url
        ),
        "source_meta": text(
            """
            jsonb_set(
                CASE WHEN jsonb_typeof(source_meta) = 'object' THEN source_meta ELSE '{}'::jsonb END,
                '{x}',
                (CASE WHEN jsonb_typeof(source_meta->'x') = 'object'
                      THEN source_meta->'x' ELSE '{}'::jsonb END - ARRAY['author_id', 'author_name'])
                || jsonb_build_object('identity_erased', true)
            )
            """
        ),
    }


async def lock_x_reviews(session: AsyncSession, tenant_id: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"x-reviews:{tenant_id}"},
    )


def x_metadata(review: Review) -> dict[str, object]:
    value = (review.source_meta or {}).get("x")
    return dict(value) if isinstance(value, dict) else {}


def x_post_state(review: Review) -> XPostState | None:
    x = x_metadata(review)
    if x.get("unresolved") is not True:
        return None
    reason = x.get("unresolved_reason")
    if reason == "not_found":
        return "not_found"
    if reason == "unavailable":
        return "unavailable"
    return None


def save_x_metadata(review: Review, values: dict[str, object]) -> None:
    review.source_meta = {**(review.source_meta or {}), "x": values}
