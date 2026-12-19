"""Shared request handling for the two Kurum draft routes."""

from __future__ import annotations

import json
from uuid import UUID

import httpx
from fastapi import HTTPException, Request, status
from imga_core.llm.base import LLMProviderError
from imga_core.llm.errors import LLMError, RateLimitError
from imga_core.llm.openrouter import DEFAULT_OPENROUTER_MODEL
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, bind_tenant
from imga_api.rate_limit import check_rate_limit
from imga_api.services.llm_audit_service import (
    CALL_TYPE_ONBOARDING_SUGGEST,
    ERROR_API,
    ERROR_RATE_LIMIT,
    ERROR_TIMEOUT,
    LLMCallAuditor,
    LLMCallContext,
)
from imga_api.services.llm_credentials import platform_fallback_selection
from imga_api.services.profile_draft import CreditExhaustedError, ProfileDraft, search_profile

DRAFTS_PER_WINDOW = 10
DRAFT_WINDOW_SECONDS = 600.0


class ProfileDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    website: str | None = Field(default=None, max_length=2048)


async def draft_profile(
    request: Request,
    current: CurrentUser,
    session: AsyncSession,
    *,
    tenant_id: UUID | None,
    name: str,
    industry: str | None,
    website: str | None,
) -> ProfileDraft:
    selection = platform_fallback_selection()
    if not selection or selection.provider != "openrouter" or not selection.keys:
        raise HTTPException(
            status_code=status.HTTP_412_PRECONDITION_FAILED,
            detail={
                "code": "no_llm_credentials",
                "message": "Platform için OpenRouter anahtarı tanımlanmamış.",
            },
        )
    # Every draft spends platform credit (web search + completion).
    check_rate_limit(
        "profile_draft_user",
        str(current.user_id),
        max_calls=DRAFTS_PER_WINDOW,
        window_seconds=DRAFT_WINDOW_SECONDS,
    )
    model = selection.model or DEFAULT_OPENROUTER_MODEL
    prompt = json.dumps(
        {"Kurum": name, "Sektör": industry, "Web sitesi": website or None}, ensure_ascii=False
    )
    ctx = LLMCallContext(
        tenant_id=tenant_id,
        call_type=CALL_TYPE_ONBOARDING_SUGGEST,
        model_provider=selection.provider,
        model_name=model,
        prompt_template_key="profile_draft",
        related_entity_type="tenant",
        related_entity_id=tenant_id,
        actor_user_id=current.user_id,
        request_id=getattr(request.state, "request_id", None),
    )
    failure: tuple[int, str, str] | None = None
    async with LLMCallAuditor(session, ctx, prompt=prompt) as auditor:
        try:
            draft, usage = await search_profile(
                api_key=selection.keys[0].value, model=model, prompt=prompt
            )
        except (TimeoutError, httpx.TimeoutException):
            failure = (504, "timeout", "Taslak oluşturma isteği zaman aşımına uğradı.")
        except CreditExhaustedError:
            failure = (402, "credit_exhausted", "OpenRouter kredisi tükendi.")
        except RateLimitError:
            failure = (429, "rate_limit", "İstek sınırına ulaşıldı. Lütfen biraz sonra deneyin.")
        except (httpx.HTTPError, LLMProviderError, LLMError):
            failure = (502, "provider_error", "Taslak için sağlayıcıdan yanıt alınamadı.")
        else:
            auditor.record_success(
                input_tokens=usage.get("input"), output_tokens=usage.get("output")
            )

        if failure:
            _, code, message = failure
            error_type = {"timeout": ERROR_TIMEOUT, "rate_limit": ERROR_RATE_LIMIT}.get(
                code, ERROR_API
            )
            auditor.record_failure(error_type=error_type, error_message=message)
        # Bind just for the audit INSERT, without holding a tenant connection during search.
        if tenant_id is not None:
            await session.begin()
            await bind_tenant(session, current)

    if failure:
        # The session dependency rolls back on HTTPException. Only audit metadata is pending.
        await session.commit()
        status_code, code, message = failure
        raise HTTPException(status_code=status_code, detail={"code": code, "message": message})
    return draft
