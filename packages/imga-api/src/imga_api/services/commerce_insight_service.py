from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from imga_core.llm import (
    GeminiKeyRotator,
    InvalidKeyError,
    LLMTokenLimitError,
    MalformedResponseError,
)
from imga_db.models import CommerceInsight, Review, Tenant
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.llm.prompts.commerce_insight_v1 import (
    COMMERCE_EFFECTS,
    COMMERCE_INSIGHT_RESPONSE_SCHEMA,
    COMMERCE_INSIGHT_SYSTEM_PROMPT,
    COMMERCE_PRIORITIES,
    render_commerce_insight_user_prompt,
)
from imga_api.services.company_intelligence import context_directive
from imga_api.services.llm_audit_service import (
    CALL_TYPE_STRATEGIC_REPORT,
    ERROR_PARSE,
    LLMCallAuditor,
    LLMCallContext,
)
from imga_api.services.llm_credentials import (
    NoCredentialsError,
    load_active_llm_keys,
    mark_keys_failed,
)
from imga_api.services.llm_provider_factory import build_structured_provider, resolve_model_name
from imga_api.services.pii_mask import NAME_PLACEHOLDER, mask_pii
from imga_api.services.review_scope import customer_reviews
from imga_api.services.strategic_constants import (
    company_size_label,
    industry_label,
    language_directive,
    terminology_directive,
)

PROMPT_VERSION = "v1"
# Customers introduce themselves in messages; the shared mask has no rule for that.
_INTRODUCED_NAME = re.compile(
    r"\b((?i:adım(?: soyadım)?|ismim|my name is)[\s:]+)"
    r"[A-ZÇĞİÖŞÜ][^\W\d_]*(?:\s+[A-ZÇĞİÖŞÜ][^\W\d_]*){0,2}"
)


class InsightInvalidError(Exception):
    pass


def _masked_line(text: str) -> str:
    masked = _INTRODUCED_NAME.sub(rf"\g<1>{NAME_PLACEHOLDER}", mask_pii(text))
    return " ".join(masked.split())


def _commerce_prompts(
    tenant: Tenant | None, lens: str, sample: Sequence[Review]
) -> tuple[str, str]:
    system = COMMERCE_INSIGHT_SYSTEM_PROMPT
    profile: list[str] = []
    if tenant:
        system += (
            language_directive(tenant.language)
            + terminology_directive(tenant.terminology)
            + context_directive(tenant.settings)
        )
        if tenant.industry:
            profile.append("Sektör: " + industry_label(tenant.industry, tenant.industry_other_text))
        if tenant.company_size:
            profile.append("Büyüklük: " + company_size_label(tenant.company_size))
        if tenant.business_description:
            profile.append("İş tanımı: " + tenant.business_description)
    lines = []
    for index, review in enumerate(sample, start=1):
        channel = _masked_line(review.channel or "") or "—"
        category = _masked_line(review.primary_category) or "—"
        product = _masked_line(review.product_line or "") or "—"
        lines.append(
            f"[{index}] {review.review_date.date().isoformat()} | {channel} | {category} | "
            f"{product} | {review.star_rating or '—'} | {_masked_line(review.text)[:400]}"
        )
    return mask_pii(system), render_commerce_insight_user_prompt(
        lens, [_masked_line(field) for field in profile], lines
    )


def _bounded_text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    # jsonb rejects NUL and lone surrogates; a model answer can carry both as JSON escapes.
    storable = value.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    return _masked_line(storable)[:limit]


def _ref_number(ref: object) -> int | None:
    # Non-strict providers also send "3" or "[3]" where the schema asks for an integer.
    if type(ref) is int:
        return ref
    if isinstance(ref, str):
        digits = ref.strip().strip("[]").strip()
        if len(digits) <= 4 and digits.isdecimal():
            return int(digits)
    return None


def _validate_finding(item: object, sample: Sequence[Review]) -> dict[str, Any] | None:
    if not isinstance(item, dict) or not isinstance(refs := item.get("evidence"), list):
        return None
    title = _bounded_text(item.get("title"), 90)
    description = _bounded_text(item.get("description"), 500)
    action = _bounded_text(item.get("suggested_action"), 400)
    effect, priority = item.get("effect"), item.get("priority")
    if not (title and description and action):
        return None
    if effect not in COMMERCE_EFFECTS or priority not in COMMERCE_PRIORITIES:
        return None
    numbers = (_ref_number(ref) for ref in refs)
    valid_refs = list(dict.fromkeys(n for n in numbers if n and 1 <= n <= len(sample)))
    if not valid_refs:
        return None
    rows = [sample[n - 1] for n in valid_refs[:4]]
    allowed = {}
    for row in rows:
        product = _masked_line(row.product_line or "")
        if product:
            allowed[product.casefold()] = product
    names = item.get("products")
    products = [
        allowed[key]
        for name in (names if isinstance(names, list) else [])
        if isinstance(name, str) and (key := _masked_line(name).casefold()) in allowed
    ]
    return {
        "title": title,
        "description": description,
        "products": list(dict.fromkeys(products))[:5],
        "suggested_action": action,
        "effect": effect,
        "priority": priority,
        "evidence": [str(row.id) for row in rows],
    }


def _validate_payload(response: dict[str, Any], sample: Sequence[Review]) -> dict[str, Any]:
    summary = _bounded_text(response.get("summary"), 600)
    candidates = response.get("findings")
    if not summary or not isinstance(candidates, list):
        raise InsightInvalidError
    findings = []
    for candidate in candidates:
        finding = _validate_finding(candidate, sample)
        if finding is not None:
            findings.append(finding)
            if len(findings) == 6:
                break
    if not findings:
        raise InsightInvalidError
    return {"summary": summary, "findings": findings}


async def generate_payload(
    session: AsyncSession,
    tenant_id: UUID,
    user_id: UUID | None,
    lens: str,
    sample: Sequence[Review],
) -> tuple[dict[str, Any], str, str]:
    selection = await load_active_llm_keys(session, tenant_id)
    if selection is None:
        raise NoCredentialsError
    model_name = resolve_model_name(selection.provider, selection.model)
    provider = build_structured_provider(selection.provider)
    system, user = _commerce_prompts(await session.get(Tenant, tenant_id), lens, sample)
    keys = selection.keys
    rotator = GeminiKeyRotator(keys)
    failed_ids: list[UUID] = []

    async def attempt(limit: int) -> dict[str, Any]:
        async def call(api_key: str) -> tuple[dict[str, Any], dict[str, int] | None]:
            try:
                return await provider.generate_root_cause(
                    api_key=api_key,
                    system_prompt=system,
                    user_prompt=user,
                    response_schema=COMMERCE_INSIGHT_RESPONSE_SCHEMA,
                    model_name=model_name,
                    max_output_tokens=limit,
                )
            except InvalidKeyError:
                failed_ids.extend(UUID(key.id) for key in keys if key.value == api_key)
                raise

        ctx = LLMCallContext(
            tenant_id=tenant_id,
            actor_user_id=user_id,
            call_type=CALL_TYPE_STRATEGIC_REPORT,
            model_provider=selection.provider,
            model_name=model_name,
            model_max_tokens=limit,
            prompt_template_key="commerce_insight",
            prompt_template_version=PROMPT_VERSION,
            related_entity_type="commerce_insight",
        )
        async with LLMCallAuditor(session, ctx, prompt=user) as auditor:
            try:
                (raw, usage), _ = await rotator.call_with_rotation(call)
                payload = _validate_payload(raw, sample)
            except (MalformedResponseError, InsightInvalidError) as exc:
                auditor.record_failure(
                    error_type=ERROR_PARSE, error_message="Geçersiz içgörü yanıtı"
                )
                raise InsightInvalidError from exc
            auditor.record_success(
                input_tokens=usage.get("input") if usage else None,
                output_tokens=usage.get("output") if usage else None,
            )
            return payload

    try:
        try:
            payload = await attempt(16384)
        except LLMTokenLimitError:
            payload = await attempt(32768)
    finally:
        if failed_ids:
            await mark_keys_failed(session, failed_ids)
    return payload, selection.provider, model_name


_RETURNS = """(
    kind = 'claims' OR primary_category = 'iade' OR
    (negative AND primary_category IN ('urun_kalitesi', 'kargo', 'siparis_sureci'))
)"""
_SALES = f"""(
    kind = 'questions' OR journey_stage IN ('kesif', 'degerlendirme', 'satin_alma') OR
    content_type = 'question'
) AND NOT {_RETURNS}"""


def _candidates_sql(lens: str) -> str:
    predicate = {"returns": _RETURNS, "sales": _SALES}[lens]
    return f"""
        WITH scoped AS (
            SELECT r.id, r.review_date, r.primary_category, r.journey_stage, r.content_type,
                   r.sentiment_label = 'NEGATIF' AS negative,
                   nullif(trim(r.channel), '') AS channel,
                   nullif(trim(r.product_line), '') AS product,
                   CASE WHEN bool_or(s.record_kind = 'claims') THEN 'claims'
                        WHEN bool_or(s.record_kind = 'questions') THEN 'questions'
                        ELSE coalesce(min(s.record_kind), 'other') END AS kind
              FROM reviews r
              LEFT JOIN data_source_records s ON s.tenant_id = r.tenant_id
                 AND s.connection_id = r.connection_id AND s.external_id = r.external_id
             WHERE r.tenant_id = :tenant_id AND r.deleted_at IS NULL AND r.quality_flag IS NULL
               AND r.review_date >= :window_start AND r.review_date <= :period_end
             GROUP BY r.id
        ), candidates AS (
            SELECT * FROM scoped WHERE {predicate}
        )
    """


async def load_stats(
    session: AsyncSession, tenant_id: UUID, lens: str, start: datetime, end: datetime
) -> dict[str, Any]:
    stmt = text(
        _candidates_sql(lens)
        + """
        , current_period AS (
            SELECT * FROM candidates WHERE review_date >= :period_start
        ), kind_counts AS (
            SELECT kind, count(*) AS count FROM current_period GROUP BY kind
        ), category_counts AS (
            SELECT primary_category AS code, count(*) AS count,
                   count(*) FILTER (WHERE negative) AS negative
              FROM current_period GROUP BY primary_category
        ), channel_counts AS (
            SELECT channel, count(*) AS count
              FROM current_period WHERE channel IS NOT NULL
             GROUP BY channel ORDER BY count DESC, channel LIMIT 8
        ), product_counts AS (
            SELECT mode() WITHIN GROUP (ORDER BY product) AS product, count(*) AS count,
                   count(*) FILTER (WHERE negative) AS negative
              FROM current_period WHERE product IS NOT NULL
             GROUP BY lower(product) ORDER BY count DESC, lower(product) LIMIT 10
        )
        SELECT count(*) AS total, count(*) FILTER (WHERE negative) AS negative,
               (SELECT count(*) FROM candidates WHERE review_date < :period_start) AS previous_total,
               count(product) AS with_product,
               (SELECT coalesce(jsonb_agg(k ORDER BY k.count DESC, k.kind), '[]')
                  FROM kind_counts k) AS by_kind,
               (SELECT coalesce(jsonb_agg(c ORDER BY c.count DESC, c.code), '[]')
                  FROM category_counts c) AS by_category,
               (SELECT coalesce(jsonb_agg(c ORDER BY c.count DESC, c.channel), '[]')
                  FROM channel_counts c) AS by_channel,
               (SELECT coalesce(jsonb_agg(p ORDER BY p.count DESC, lower(p.product)), '[]')
                  FROM product_counts p) AS by_product
          FROM current_period
        """
    )
    result = await session.execute(
        stmt,
        {
            "tenant_id": tenant_id,
            "window_start": start - (end - start),
            "period_start": start,
            "period_end": end,
        },
    )
    return dict(result.mappings().one())


async def load_evidence_sample(
    session: AsyncSession, tenant_id: UUID, lens: str, start: datetime, end: datetime
) -> list[Review]:
    stmt = select(Review).from_statement(
        text(
            _candidates_sql(lens)
            + """
            SELECT r.id, r.review_date, r.channel, r.primary_category,
                   r.product_line, r.star_rating, r.text FROM candidates c
              JOIN reviews r ON r.tenant_id = :tenant_id AND r.id = c.id
             ORDER BY c.negative DESC, c.review_date DESC, c.id LIMIT 160
            """
        )
    )
    rows = await session.scalars(
        stmt, {"tenant_id": tenant_id, "window_start": start, "period_end": end}
    )
    return list(rows)


class InsufficientDataError(Exception):
    pass


async def _render_report(
    session: AsyncSession, tenant_id: UUID, row: CommerceInsight
) -> dict[str, Any]:
    findings = row.payload["findings"]
    review_ids = {UUID(ref) for finding in findings for ref in finding["evidence"]}
    reviews = await session.execute(
        select(Review.id, Review.text, Review.channel, Review.review_date).where(
            Review.tenant_id == tenant_id,
            Review.id.in_(review_ids),
            Review.deleted_at.is_(None),
            customer_reviews(),
        )
    )
    quotes = {
        str(review_id): {
            "review_id": review_id,
            "quote": _masked_line(body)[:240],
            "channel": _masked_line(channel) if channel else None,
            "date": review_date.astimezone(UTC).date(),
        }
        for review_id, body, channel, review_date in reviews
    }
    return {
        "id": row.id,
        "generated_at": row.created_at,
        "period": {"start": row.period_start, "end": row.period_end},
        "review_count": row.review_count,
        "sample_count": row.sample_count,
        "model_label": row.model_name,
        "summary": row.payload["summary"],
        "findings": [
            {**finding, "evidence": [quotes[ref] for ref in finding["evidence"] if ref in quotes]}
            for finding in findings
        ],
    }


async def _live_snapshot(
    session: AsyncSession, tenant_id: UUID, lens: str, days: int
) -> dict[str, Any]:
    end = datetime.now(UTC)
    start = end - timedelta(days=days)
    return {
        "lens": lens,
        "days": days,
        "period": {"start": start, "end": end},
        "stats": await load_stats(session, tenant_id, lens, start, end),
        "report": None,
    }


async def get_latest(
    session: AsyncSession, tenant_id: UUID, lens: str, days: int
) -> dict[str, Any]:
    result = await _live_snapshot(session, tenant_id, lens, days)
    row = await session.scalar(
        select(CommerceInsight)
        .where(
            CommerceInsight.tenant_id == tenant_id,
            CommerceInsight.lens == lens,
            CommerceInsight.days == days,
        )
        .order_by(CommerceInsight.created_at.desc(), CommerceInsight.id.desc())
        .limit(1)
    )
    if row is not None:
        result["report"] = await _render_report(session, tenant_id, row)
    return result


async def generate(
    session: AsyncSession, tenant_id: UUID, user_id: UUID, lens: str, days: int
) -> dict[str, Any]:
    result = await _live_snapshot(session, tenant_id, lens, days)
    stats = result["stats"]
    if stats["total"] < 10:
        raise InsufficientDataError
    start, end = result["period"]["start"], result["period"]["end"]
    sample = await load_evidence_sample(session, tenant_id, lens, start, end)
    if len(sample) < 10:
        raise InsufficientDataError
    payload, provider, model = await generate_payload(session, tenant_id, user_id, lens, sample)
    row = CommerceInsight(
        tenant_id=tenant_id,
        lens=lens,
        days=days,
        period_start=start,
        period_end=end,
        review_count=stats["total"],
        sample_count=len(sample),
        stats=stats,
        payload=payload,
        model_provider=provider,
        model_name=model,
        prompt_version=PROMPT_VERSION,
        created_by=user_id,
        created_at=datetime.now(UTC),
    )
    session.add(row)
    await session.flush()
    result["report"] = await _render_report(session, tenant_id, row)
    return result
