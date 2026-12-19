from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from imga_db.models import CustomerAccount, CustomerObservation, Review, ReviewFact
from sqlalchemy import Subquery, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from imga_api.services.audit_service import AuditService
from imga_api.services.churn_scoring import score_customer
from imga_api.services.intelligence_schemas import CustomerProfile, ReviewSignals
from imga_api.services.review_list_service import ReviewListFilters, ReviewListService

MAX_CUSTOMERS = 5000


class ProfileCapacityError(Exception):
    pass


class StaleProfileError(Exception):
    pass


def _linked_review_conditions(tenant_id: UUID) -> list[ColumnElement[bool]]:
    return [
        Review.tenant_id == tenant_id,
        Review.deleted_at.is_(None),
        Review.quality_flag.is_(None),
        Review.customer_external_id.is_not(None),
        or_(
            Review.analysis_profile.is_(None),
            Review.analysis_profile != "mena",
            (Review.primary_confidence >= 0.6)
            & Review.analysis_language.in_(["ar", "ur", "tr", "en"]),
        ),
    ]


def _candidate_conditions(
    tenant_id: UUID, date_from: datetime, date_to: datetime
) -> list[ColumnElement[bool]]:
    existing = select(CustomerAccount.external_id).where(
        CustomerAccount.tenant_id == tenant_id,
        CustomerAccount.external_id == Review.customer_external_id,
    )
    return [
        *_linked_review_conditions(tenant_id),
        Review.review_date.between(date_from, date_to),
        Review.customer_external_id.regexp_match(r"^[^[:space:]/\\]+$"),
        ~existing.exists(),
    ]


def _candidate_groups(
    tenant_id: UUID, date_from: datetime, date_to: datetime, suggested_only: bool
) -> Subquery:
    conditions = _candidate_conditions(tenant_id, date_from, date_to)
    key = Review.customer_external_id
    negative = func.count().filter(Review.sentiment_label == "NEGATIF")
    intent = func.count().filter(Review.journey_stage == "ayrilma")
    latest = func.max(Review.review_date)
    stmt = (
        select(
            key.label("external_id"),
            func.count().label("review_count"),
            negative.label("negative_count"),
            intent.label("churn_intent_count"),
            latest.label("last_review_date"),
        )
        .where(*conditions)
        .group_by(key)
    )
    if suggested_only:
        # Match the explicit intent and repeat_complaints rules in churn_scoring.
        stmt = stmt.having((intent >= 1) | ((negative >= 3) & (negative * 2 >= func.count())))
    return stmt.subquery()


async def list_candidates(
    session: AsyncSession,
    tenant_id: UUID,
    date_from: datetime,
    date_to: datetime,
    page: int,
    page_size: int,
    suggested_only: bool,
) -> dict[str, Any]:
    groups = _candidate_groups(tenant_id, date_from, date_to, suggested_only)
    stmt = (
        select(groups)
        .order_by(
            groups.c.churn_intent_count.desc(),
            groups.c.negative_count.desc(),
            groups.c.last_review_date.desc(),
            groups.c.external_id.asc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = (await session.execute(stmt)).mappings().all()
    count = select(func.count()).select_from(groups)
    total = (await session.execute(count)).scalar_one()
    unlinked = await ReviewListService(session).count_reviews(
        tenant_id=tenant_id,
        filters=ReviewListFilters(
            date_from=date_from,
            date_to=date_to,
            include_flagged=False,
            journey_stages=("ayrilma",),
            without_customer_id=True,
        ),
    )
    return {
        "items": [dict(row) for row in items],
        "total": total,
        "page": page,
        "page_size": page_size,
        "unlinked_churn_count": unlinked,
    }


async def review_signals(session: AsyncSession, tenant_id: UUID) -> dict[str, ReviewSignals]:
    now = datetime.now(UTC)
    base = [*_linked_review_conditions(tenant_id), Review.review_date < now]
    window = Review.review_date >= now - timedelta(days=30)
    rows = (
        await session.execute(
            select(
                Review.customer_external_id,
                func.count(),
                func.count().filter(Review.sentiment_label == "NEGATIF"),
                func.count().filter(ReviewFact.sla_resolution_status == "violated"),
                func.count().filter(Review.nps_score <= 6),
                func.count().filter(Review.journey_stage == "ayrilma"),
            )
            .select_from(Review)
            .outerjoin(
                ReviewFact,
                (ReviewFact.review_id == Review.id) & (ReviewFact.tenant_id == Review.tenant_id),
            )
            .where(*base, window)
            .group_by(Review.customer_external_id)
        )
    ).all()
    # 2026-10-14 — son 30 günün aşama dağılımı (huni) müşteri başına.
    stage_rows = (
        await session.execute(
            select(Review.customer_external_id, Review.journey_stage, func.count())
            .where(*base, window, Review.journey_stage.is_not(None))
            .group_by(Review.customer_external_id, Review.journey_stage)
        )
    ).all()
    stages: dict[str, dict[str, int]] = {}
    for key, stage, count in stage_rows:
        stages.setdefault(str(key), {})[str(stage)] = int(count)
    # Son bilinen aşama pencere dışına da bakar: 30 gün sessiz kalan
    # müşterinin en son hangi noktada görüldüğü hâlâ anlamlı.
    latest_rows = (
        await session.execute(
            select(Review.customer_external_id, Review.journey_stage)
            .distinct(Review.customer_external_id)
            .where(*base, Review.journey_stage.is_not(None))
            .order_by(Review.customer_external_id, Review.review_date.desc())
        )
    ).all()
    latest = {str(key): str(stage) for key, stage in latest_rows}
    signals = {
        str(key): ReviewSignals(
            total=total,
            negative=negative,
            sla_violations=sla,
            low_nps=nps,
            churn_intent=intent,
            latest_stage=latest.get(str(key)),
            stages=stages.get(str(key), {}),
        )
        for key, total, negative, sla, nps, intent in rows
    }
    for key, stage in latest.items():
        signals.setdefault(key, ReviewSignals(latest_stage=stage))
    return signals


async def create_candidates(
    session: AsyncSession,
    tenant_id: UUID,
    actor_id: UUID,
    date_from: datetime,
    date_to: datetime,
    external_ids: Sequence[str] | None,
    suggested_only: bool,
) -> dict[str, list[str]]:
    """Recheck eligibility under the same tenant lock as manual and CSV writes."""
    groups = _candidate_groups(tenant_id, date_from, date_to, suggested_only)
    key = groups.c.external_id
    stmt = select(key)
    if external_ids is not None:
        stmt = stmt.where(key.in_(external_ids))
    found = await session.scalars(stmt.order_by(key).limit(MAX_CUSTOMERS + 1))
    eligible = {item for item in found if item is not None}
    requested = sorted(eligible) if external_ids is None else list(dict.fromkeys(external_ids))
    created = [item for item in requested if item in eligible]
    if created:
        today = datetime.now(UTC).date()
        profiles = [
            CustomerProfile(external_id=item, name=item, source="reviews", observed_on=today)
            for item in created
        ]
        await import_profiles(session, tenant_id, actor_id, profiles)
    return {"created": created, "skipped": [item for item in requested if item not in eligible]}


async def import_profiles(
    session: AsyncSession,
    tenant_id: UUID,
    actor_id: UUID | None,
    profiles: Sequence[CustomerProfile],
    *,
    daily_snapshot: bool = False,
) -> int:
    """Upsert profiles under the tenant row lock held by the caller."""
    existing = {
        row.external_id: row
        for row in (
            await session.execute(
                select(CustomerAccount).where(CustomerAccount.tenant_id == tenant_id)
            )
        )
        .scalars()
        .all()
    }
    if (
        not daily_snapshot
        and len(existing.keys() | {p.external_id for p in profiles}) > MAX_CUSTOMERS
    ):
        raise ProfileCapacityError
    signals = await review_signals(session, tenant_id)
    accounts: list[dict[str, Any]] = []
    observations: list[dict[str, Any]] = []
    now = datetime.now(UTC)
    available = MAX_CUSTOMERS - len(existing)
    for profile in profiles:
        previous = existing.get(profile.external_id)
        if previous is not None:
            prior = CustomerProfile.model_validate(previous.profile)
            if daily_snapshot and profile.observed_on <= prior.observed_on:
                continue
            if profile.observed_on < prior.observed_on:
                raise StaleProfileError(profile.external_id)
            if daily_snapshot:
                profile = CustomerProfile.model_validate(
                    {**previous.profile, **profile.model_dump(exclude_unset=True)}
                )
        elif daily_snapshot:
            if available <= 0:
                continue
            available -= 1
        revision = previous.revision + 1 if previous else 1
        data = {
            "tenant_id": tenant_id,
            "external_id": profile.external_id,
            "revision": revision,
            "profile": profile.model_dump(mode="json"),
        }
        accounts.append({**data, "updated_at": now})
        risk = score_customer(
            profile, signals.get(profile.external_id, ReviewSignals()), as_of=now.date()
        )
        observations.append({**data, "risk": risk.model_dump(mode="json"), "actor_id": actor_id})
    # Keep DB round trips bounded; the tenant lock protects the read/version/upsert sequence.
    for offset in range(0, len(accounts), 500):
        stmt = pg_insert(CustomerAccount).values(accounts[offset : offset + 500])
        await session.execute(
            stmt.on_conflict_do_update(
                index_elements=["tenant_id", "external_id"],
                set_={
                    "profile": stmt.excluded.profile,
                    "revision": stmt.excluded.revision,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
        )
        await session.execute(
            pg_insert(CustomerObservation).values(observations[offset : offset + 500])
        )
    if not accounts:
        return 0
    await AuditService(session).log(
        action="intelligence.customers.imported",
        resource_type="customer_account",
        tenant_id=tenant_id,
        actor_user_id=actor_id,
        details={"count": len(accounts)},
    )
    return len(accounts)
