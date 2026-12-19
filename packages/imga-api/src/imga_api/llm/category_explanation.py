"""One structured completion. The general-purpose providers retry transient failures."""

from __future__ import annotations

import asyncio
from typing import Any, Literal
from urllib.parse import quote

import httpx
from imga_core.llm.openrouter import (
    OPENROUTER_BASE_URL,
    _attribution_headers,
    _check_finish_reason,
    _extract_usage,
    _first_choice_content,
    _structured_response_format,
)
from pydantic import BaseModel, ConfigDict, Field

from imga_api.llm.prompts.category_explanation_v1 import RESPONSE_SCHEMA, SYSTEM_PROMPT

DEADLINE = 40.0
Verdict = Literal["supported", "weak", "better_fit"]


class ModelAnswer(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    verdict: Verdict
    explanation: str = Field(min_length=1, max_length=1500)
    quotes: list[object] = Field(default_factory=list)
    alternative_code: str | None = None
    alternative_reason: str | None = None
    suggested_category: str | None = None


class ProviderError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(status)


def _body(response: httpx.Response) -> dict[str, Any]:
    if not response.is_success:
        raise ProviderError(response.status_code)
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    # Upstream failures can arrive inside an HTTP 200 envelope.
    error = data.get("error")
    if isinstance(error, dict):
        raise ProviderError(int(error.get("code") or 502))
    return data


async def complete(
    *, provider: str, api_key: str, model: str, prompt: str
) -> tuple[ModelAnswer, dict[str, int]]:
    async with asyncio.timeout(DEADLINE), httpx.AsyncClient(timeout=DEADLINE) as client:
        if provider == "openrouter":
            response = await client.post(
                f"{OPENROUTER_BASE_URL}/chat/completions",
                headers=_attribution_headers(api_key),
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": SYSTEM_PROMPT},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "response_format": _structured_response_format(RESPONSE_SCHEMA),
                },
            )
            body = _body(response)
            _check_finish_reason(body)
            content = _first_choice_content(body)
            usage = _extract_usage(body) or {}
        elif provider == "gemini":
            name = quote(model.removeprefix("models/"), safe="")
            response = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{name}:generateContent",
                headers={"x-goog-api-key": api_key},
                json={
                    "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                    "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                        "responseJsonSchema": RESPONSE_SCHEMA,
                    },
                },
            )
            body = _body(response)
            candidate = body["candidates"][0]
            if candidate.get("finishReason", "STOP") != "STOP":
                raise ProviderError(502)
            content = "".join(
                part["text"] for part in candidate["content"]["parts"] if not part.get("thought")
            )
            tokens = body.get("usageMetadata") or {}
            usage = {
                "input": int(tokens.get("promptTokenCount") or 0),
                "output": int(tokens.get("candidatesTokenCount") or 0),
            }
        else:
            raise ProviderError(502)
        return ModelAnswer.model_validate_json(content), usage
