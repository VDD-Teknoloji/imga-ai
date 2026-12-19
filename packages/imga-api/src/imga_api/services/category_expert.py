"""Kurum içindeki yorum için doğrulanmış kategori açıklaması."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import TypedDict
from uuid import UUID

import httpx
from imga_core.llm import LLMError
from imga_db.models import Category, Review, ReviewCorrection, TenantCategory
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.llm.category_explanation import ModelAnswer, ProviderError, Verdict, complete
from imga_api.rate_limit import RateLimitExceeded, check_rate_limit
from imga_api.services.llm_audit_service import (
    CALL_TYPE_CATEGORY_EXPLANATION,
    ERROR_API,
    ERROR_INVALID_KEY,
    ERROR_PARSE,
    ERROR_RATE_LIMIT,
    ERROR_TIMEOUT,
    LLMCallAuditor,
    LLMCallContext,
)
from imga_api.services.llm_credentials import load_active_llm_keys, mark_keys_failed
from imga_api.services.llm_provider_factory import resolve_model_name
from imga_api.services.pii_mask import mask_pii


class ExpertError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class Alternative(BaseModel):
    code: str
    label: str
    reason: str


class Classification(TypedDict):
    primary_category: str
    company_perspective_code: str | None
    corrected: bool
    overrides: list[str]
    text_digest: str


class CategoryExplanation(BaseModel):
    verdict: Verdict
    explanation: str
    quotes: list[str]
    alternative: Alternative | None = None
    suggested_category: str | None = None
    suggested_label: str | None = None
    model: str
    created_at: datetime
    cached: bool = False

    def filter_categories(self, categories: dict[str, str]) -> None:
        if self.alternative and self.alternative.code in categories:
            self.alternative.label = categories[self.alternative.code]
        else:
            self.alternative = None
        if (
            self.verdict == "better_fit"
            and self.suggested_category
            and self.suggested_category in categories
        ):
            self.suggested_label = categories[self.suggested_category]
        else:
            self.suggested_category = self.suggested_label = None


async def _active_categories(session: AsyncSession, tenant_id: UUID) -> dict[str, str]:
    rows = await session.execute(
        select(Category.code, Category.label_tr)
        .join(TenantCategory, TenantCategory.category_id == Category.id)
        .where(
            TenantCategory.tenant_id == tenant_id,
            TenantCategory.is_enabled.is_(True),
            or_(Category.tenant_id.is_(None), Category.tenant_id == tenant_id),
            Category.deleted_at.is_(None),
            Category.is_active.is_(True),
        )
        .order_by(Category.code)
    )
    return {code: mask_pii(label) for code, label in rows}


async def _classification(session: AsyncSession, review: Review) -> Classification:
    if review.deleted_at is not None:
        raise ExpertError("deleted")
    if review.quality_flag is not None:
        raise ExpertError("excluded")
    if not review.primary_category or not review.primary_category.strip():
        raise ExpertError("uncategorized")

    layers = [
        str(item["layer"])
        for item in review.overrides_applied or []
        if isinstance(item, dict) and item.get("layer") and item["layer"] != "reanalysis"
    ]
    # A user_correction trace is also written for edits to sentiment alone.
    corrections = (
        await session.execute(
            select(
                ReviewCorrection.old_category,
                ReviewCorrection.new_category,
                ReviewCorrection.new_perspective,
            ).where(
                ReviewCorrection.tenant_id == review.tenant_id,
                ReviewCorrection.review_id == review.id,
            )
        )
    ).all()
    corrected = any(
        new == review.primary_category
        and (old != new or (sub is not None and sub == review.company_perspective_code))
        for old, new, sub in corrections
    ) or (not corrections and "user_correction" in layers)
    return {
        "primary_category": review.primary_category,
        "company_perspective_code": review.company_perspective_code,
        "corrected": corrected,
        "overrides": [layer for layer in layers if layer != "user_correction"],
        "text_digest": hashlib.sha256(review.text.encode()).hexdigest(),
    }


def _preface(classification: Classification) -> str:
    if classification["corrected"]:
        return "Bu kategoriyi bir kullanıcı düzeltti. "
    layers = classification["overrides"]
    if layers:
        if any(layer.startswith("user_correction_") for layer in layers):
            return "Kategori, önceki bir kullanıcı düzeltmesine dayanarak otomatik olarak atandı. "
        if any("category" in layer for layer in layers):
            return "Kategori bir kuralla değiştirildi. "
        # Critical, SLA and tier hits can affect only the sentiment score.
        return "Bu yorumun analizinde bir kural uygulandı. "
    return ""


def _sentences(value: str, maximum: int) -> str:
    # Models add quotation marks or an extra sentence. Trim instead of failing the
    # whole answer; only validated phrases may appear as quotes.
    text = mask_pii(" ".join(re.sub('[“”"«»]', "", value).split()))
    sentences = [part for part in re.split(r"(?<=[.!?…])\s+", text) if part]
    if not sentences:
        raise ValueError("Empty explanation prose")
    return " ".join(sentences[:maximum])


def _answer(
    raw: ModelAnswer, review: Review, model: str, preface: str, categories: dict[str, str]
) -> CategoryExplanation:
    quotes: list[str] = []
    masked = mask_pii(review.text)
    for phrase in raw.quotes:
        if not isinstance(phrase, str) or not phrase.strip() or phrase not in review.text:
            continue
        safe = mask_pii(phrase)
        # A fragment of a phone number or name may evade masking out of context.
        if safe in masked and safe not in quotes:
            quotes.append(safe)
        if len(quotes) == 4:
            break
    alternative = None
    code = raw.alternative_code
    if code and code != review.primary_category and code in categories and raw.alternative_reason:
        alternative = Alternative(
            code=code, label=categories[code], reason=_sentences(raw.alternative_reason, 1)
        )
    result = CategoryExplanation(
        verdict=raw.verdict,
        explanation=preface + _sentences(raw.explanation, 3 if preface else 4),
        quotes=quotes,
        alternative=alternative,
        suggested_category=(
            raw.suggested_category if raw.suggested_category != review.primary_category else None
        ),
        model=model,
        created_at=datetime.now(UTC),
    )
    result.filter_categories(categories)
    return result


async def _generate(
    session: AsyncSession,
    review: Review,
    user_id: UUID,
    categories: dict[str, str],
    preface: str,
    request_id: str | None,
) -> CategoryExplanation:
    selection = await load_active_llm_keys(session, review.tenant_id)
    if not selection or not selection.keys:
        raise ExpertError("not_configured")
    try:
        check_rate_limit(
            "category_explanation_user", str(user_id), max_calls=20, window_seconds=600
        )
    except RateLimitExceeded as exc:
        raise ExpertError("rate_limited") from exc

    key = selection.keys[0]
    model = resolve_model_name(selection.provider, selection.model)
    prompt = json.dumps(
        {
            "yorum": mask_pii(review.text),
            "kayıtlı_kategori": review.primary_category,
            "alt_kategori": review.company_perspective_code,
            "etkin_kategoriler": categories,
        },
        ensure_ascii=False,
    )
    context = LLMCallContext(
        tenant_id=review.tenant_id,
        call_type=CALL_TYPE_CATEGORY_EXPLANATION,
        model_provider=selection.provider,
        model_name=model,
        model_temperature=0.2,
        actor_user_id=user_id,
        related_entity_type="review",
        related_entity_id=review.id,
        prompt_template_key="category_explanation",
        prompt_template_version="v1",
        request_id=request_id,
    )
    async with LLMCallAuditor(session, context, prompt=prompt) as auditor:
        error_type = ERROR_API
        code = "provider_error"
        try:
            raw, usage = await complete(
                provider=selection.provider, api_key=key.value, model=model, prompt=prompt
            )
            result = _answer(raw, review, model, preface, categories)
        except (TimeoutError, httpx.TimeoutException):
            error_type, code = ERROR_TIMEOUT, "timeout"
        except ProviderError as exc:
            if exc.status in (408, 504):
                error_type, code = ERROR_TIMEOUT, "timeout"
            elif exc.status == 402:
                code = "credit_exhausted"
            elif exc.status == 429:
                error_type, code = ERROR_RATE_LIMIT, "rate_limited"
            elif exc.status in (401, 403):
                error_type = ERROR_INVALID_KEY
                await mark_keys_failed(session, [UUID(key.id)])
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
            error_type = ERROR_PARSE
        except (httpx.HTTPError, LLMError):
            error_type = ERROR_API
        else:
            auditor.record_success(
                input_tokens=usage.get("input"), output_tokens=usage.get("output")
            )
            return result
        auditor.record_failure(error_type=error_type, error_message=code)
        raise ExpertError(code)


async def explain_category(
    session: AsyncSession,
    tenant_id: UUID,
    user_id: UUID,
    review_id: UUID,
    *,
    force: bool = False,
    request_id: str | None = None,
) -> CategoryExplanation:
    query = select(Review).where(Review.id == review_id, Review.tenant_id == tenant_id)
    review = await session.scalar(query)
    if review is None:
        raise ExpertError("not_found")
    classification = await _classification(session, review)
    categories = await _active_categories(session, tenant_id)
    cache = review.category_explanation
    if not force and cache and cache.get("classification") == classification:
        result = CategoryExplanation.model_validate(cache["answer"])
        result.cached = True
        result.filter_categories(categories)
        return result

    result = await _generate(
        session, review, user_id, categories, _preface(classification), request_id
    )
    # Don't hold a row lock during inference. A concurrent correction must win.
    current = await session.scalar(
        query.with_for_update().execution_options(populate_existing=True)
    )
    if current is None or await _classification(session, current) != classification:
        raise ExpertError("stale")
    result.filter_categories(await _active_categories(session, tenant_id))
    current.category_explanation = {
        "classification": classification,
        "answer": result.model_dump(mode="json", exclude_none=True),
    }
    return result
