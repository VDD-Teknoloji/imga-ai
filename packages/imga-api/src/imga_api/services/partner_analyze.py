"""Partner structured analysis and free-analyze streaming."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from imga_core.llm.base import LLMProviderError
from imga_core.llm.errors import InvalidKeyError, LLMError, MalformedResponseError, RateLimitError
from imga_core.llm.openrouter import (
    DEFAULT_OPENROUTER_MODEL,
    OPENROUTER_BASE_URL,
    OpenRouterProvider,
    _attribution_headers,
    _read_body,
)

from imga_api.services.llm_credentials import LlmKeySelection
from imga_api.services.partner_provider import PartnerGeminiProvider as GeminiProvider
from imga_api.services.partner_provider import partner_route
from imga_api.services.provider_health import record_platform_production
from imga_api.v1.envelope import TokenUsage
from imga_api.v1.errors import PartnerApiError
from imga_api.v1.prompts import PROMPTS, UseCasePrompt

_DEADLINE_SECONDS = 28.0
_DEFAULT_MODEL = "gemini-3-flash-preview"
_STREAM_SYSTEM_PROMPT = (
    "Sen İmga'nın yönetici veri asistanısın. Kullanıcının sorusunu verilen bağlamla "
    "Türkçe, akıcı markdown ile yanıtla. Amaç: yöneticinin hızlı+doğru aksiyon alması. "
    "YALNIZ verinin desteklediğini söyle; veri yetersizse bunu belirt, uydurma. Olmayan "
    "sorunu sorun gibi gösterme, abartma. YALNIZCA cevabı yaz; JSON/başlık şablonu/meta ekleme."
)


@contextmanager
def _partner_errors() -> Iterator[None]:
    try:
        yield
    except TimeoutError as exc:
        raise PartnerApiError(504, "timeout", "llm timeout") from exc
    except RateLimitError as exc:
        raise PartnerApiError(429, "rate_limit", "llm rate limit", retry_after_seconds=30) from exc
    except (LLMError, LLMProviderError) as exc:
        raise PartnerApiError(502, "provider_error", f"llm error: {type(exc).__name__}") from exc


class _PartnerOpenRouter(OpenRouterProvider):
    reasoning: bool | None = None

    async def _call_with_soft_retry(
        self, *, api_key: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if self.reasoning is not None:
            payload = {**payload, "reasoning": {"enabled": self.reasoning}}
        # The partner fallback gets one HTTP attempt within the original request deadline.
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                response = await client.post(
                    f"{OPENROUTER_BASE_URL}/chat/completions",
                    headers=_attribution_headers(api_key),
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc
        except httpx.RequestError as exc:
            raise LLMProviderError("platform request failed") from exc
        try:
            return _read_body(response)
        except LLMProviderError as exc:
            # OpenRouter may return its billing error in an otherwise successful HTTP response.
            error = response.json().get("error") if response.is_success else None
            if response.status_code == 402 or (
                isinstance(error, dict) and error.get("code") == 402
            ):
                raise InvalidKeyError("platform credit exhausted") from exc
            raise


async def _generate(
    provider: GeminiProvider | OpenRouterProvider,
    key: str,
    prompt: UseCasePrompt,
    user_prompt: str,
) -> tuple[dict[str, Any], dict[str, int] | None]:
    return await provider._generate_structured(
        api_key=key,
        model_name=provider.model_name,
        system_prompt=prompt.system_prompt,
        user_prompt=user_prompt,
        response_schema=prompt.response_schema,
        temperature=prompt.temperature,
        top_p=0.9,
        max_output_tokens=prompt.max_output_tokens,
    )


def _usage(raw: dict[str, int] | None) -> TokenUsage:
    return TokenUsage(prompt=(raw or {}).get("input", 0), completion=(raw or {}).get("output", 0))


def _platform_usage(
    raw: dict[str, int] | None, prompt: UseCasePrompt, user_prompt: str, payload: dict[str, Any]
) -> TokenUsage:
    usage = _usage(raw)
    total = (raw or {}).get("total", 0)
    if min(usage.prompt, usage.completion, total) < 0:
        raise MalformedResponseError("invalid token usage")
    if (usage.prompt == 0 or usage.completion == 0) and total > usage.total:
        if usage.prompt:
            return TokenUsage(usage.prompt, total - usage.prompt)
        return TokenUsage(total - usage.completion, usage.completion)
    if usage.total:
        return usage
    answer = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return TokenUsage(
        prompt=max(1, (len(prompt.system_prompt) + len(user_prompt) + 3) // 4),
        completion=max(1, (len(answer) + 3) // 4),
    )


async def _platform_result(
    selection: LlmKeySelection | None,
    prompt: UseCasePrompt,
    user_prompt: str,
    deadline: float,
    reasoning: bool | None = None,
) -> tuple[dict[str, Any], TokenUsage, str]:
    if selection is None:
        raise PartnerApiError(502, "provider_error", "llm backend not configured")
    key = selection.keys[0].value
    provider = _PartnerOpenRouter(
        api_key=key, model_name=selection.model or DEFAULT_OPENROUTER_MODEL
    )
    provider.reasoning = reasoning
    try:
        async with asyncio.timeout_at(deadline):
            payload, raw = await _generate(provider, key, prompt, user_prompt)
        usage = _platform_usage(raw, prompt, user_prompt, payload)
    except (InvalidKeyError, RateLimitError):
        record_platform_production(False)
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        record_platform_production(None)
        raise MalformedResponseError("invalid platform response") from exc
    except (LLMError, LLMProviderError, TimeoutError):
        record_platform_production(None)
        raise
    properties = prompt.response_schema.get("properties")
    if isinstance(properties, dict):
        payload = {name: value for name, value in payload.items() if name in properties}
    return payload, usage, "prov_b"


async def run_use_case(
    *, use_case: str, user_prompt: str
) -> tuple[dict[str, Any], TokenUsage, str]:
    prompt = PROMPTS[use_case]
    deadline = asyncio.get_running_loop().time() + _DEADLINE_SECONDS
    with _partner_errors(), partner_route() as route:
        if route.gemini_key:
            model = os.environ.get("IMGA_GEMINI_MODEL", _DEFAULT_MODEL)
            gemini = GeminiProvider(
                api_key=route.gemini_key, model_name=model, timeout_seconds=10.0
            )
            # The Gemini budget excludes SDK client setup and is shared with any fallback.
            deadline = asyncio.get_running_loop().time() + _DEADLINE_SECONDS
            try:
                async with asyncio.timeout_at(deadline):
                    data, raw = await _generate(gemini, route.gemini_key, prompt, user_prompt)
                route.gemini_succeeded()
                return data, _usage(raw), model
            except (LLMError, LLMProviderError, TimeoutError) as exc:
                if not route.can_switch_after_failure(exc):
                    raise
        result = await _platform_result(
            route.platform, prompt, user_prompt, deadline, route.reasoning
        )
        record_platform_production(True)
        return result


async def stream_free_analyze(user_prompt: str) -> AsyncIterator[tuple[str, TokenUsage | None]]:
    with _partner_errors(), partner_route() as route:
        if route.gemini_key:
            model = os.environ.get("IMGA_GEMINI_MODEL", _DEFAULT_MODEL)
            gemini = GeminiProvider(
                api_key=route.gemini_key, model_name=model, timeout_seconds=10.0
            )
            emitted = False
            first_chunk = True
            try:
                async for delta, raw in gemini.stream_text(
                    api_key=route.gemini_key,
                    system_prompt=_STREAM_SYSTEM_PROMPT,
                    user_prompt=user_prompt,
                    model_name=model,
                    temperature=0.5,
                ):
                    if first_chunk:
                        route.gemini_succeeded()
                        first_chunk = False
                    emitted = emitted or bool(delta)
                    yield delta, _usage(raw) if raw is not None else None
                return
            except (LLMError, LLMProviderError, TimeoutError) as exc:
                if not route.can_switch_after_failure(exc) or emitted:
                    raise
        deadline = asyncio.get_running_loop().time() + 120
        payload, usage, _ = await _platform_result(
            route.platform, PROMPTS["free-analyze"], user_prompt, deadline, route.reasoning
        )
        answer = payload.get("answer_markdown")
        if not isinstance(answer, str) or not answer.strip():
            record_platform_production(None)
            raise MalformedResponseError("missing answer_markdown")
        record_platform_production(True)
        yield answer, usage
