"""Process-local liveness probes for the partner API's outbound providers."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from time import monotonic

from imga_core.llm.gemini import GeminiProvider
from imga_core.llm.openrouter import DEFAULT_OPENROUTER_MODEL, OpenRouterProvider

from imga_api.services.partner_provider import (
    begin_gemini_probe,
    finish_gemini_probe,
    gemini_circuit_open,
    gemini_health_observation,
    gemini_health_records,
    partner_provider_mode,
    platform_selection,
)

_platform_result: tuple[bool, str] | None = None
_platform_production: tuple[float, tuple[bool, str]] | None = None
_next_platform_probe = 0.0


def _observation(healthy: bool) -> tuple[bool, str]:
    return healthy, datetime.now(UTC).isoformat()


def record_platform_production(healthy: bool | None) -> None:
    global _platform_production
    _platform_production = (
        (monotonic() + 600, _observation(healthy)) if healthy is not None else None
    )


def get_provider_health() -> tuple[bool | None, str | None]:
    try:
        mode = partner_provider_mode()
    except ValueError:
        return False, None
    gemini_production, gemini_probe = gemini_health_records()
    gemini = gemini_production or gemini_probe
    if mode == "gemini":
        return gemini or (None, None)
    gemini_configured = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    if (
        mode == "auto"
        and not gemini_circuit_open()
        and gemini_configured
        and (gemini_production is not None or gemini is None or gemini[0])
    ):
        return gemini or (None, None)
    if platform_selection() is not None:
        production = _platform_production
        if production is not None and monotonic() < production[0]:
            return production[1]
        if _platform_result is not None:
            return _platform_result
    elif mode == "auto" and gemini_configured and gemini is not None:
        return gemini
    if mode == "auto" and gemini is not None and not gemini[0]:
        return gemini
    return False, None


async def _probe(
    provider_class: type[GeminiProvider] | type[OpenRouterProvider], api_key: str, model: str
) -> bool:
    try:
        provider = provider_class(api_key=api_key, model_name=model, timeout_seconds=10.0)
        return await asyncio.wait_for(asyncio.to_thread(provider.health_check), timeout=12.0)
    except Exception:
        return False


async def probe_provider() -> None:
    global _next_platform_probe, _platform_result
    try:
        mode = partner_provider_mode()
    except ValueError:
        return
    if mode != "platform":
        mark = begin_gemini_probe()
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        model = os.environ.get("IMGA_GEMINI_MODEL", "gemini-3-flash-preview")
        healthy = bool(key) and await _probe(GeminiProvider, key, model)
        finish_gemini_probe(mark, healthy)
        gemini = gemini_health_observation()
        if mode == "gemini" or (key and not gemini_circuit_open() and gemini and gemini[0]):
            return
    selection = platform_selection()
    if selection is None:
        return
    now = monotonic()
    if now >= _next_platform_probe:
        # Reserve the interval before I/O so overlapping jobs cannot probe twice.
        _next_platform_probe = now + 60
        healthy = await _probe(
            OpenRouterProvider, selection.keys[0].value, selection.model or DEFAULT_OPENROUTER_MODEL
        )
        _platform_result = _observation(healthy)


__all__ = ["get_provider_health", "probe_provider", "record_platform_production"]
