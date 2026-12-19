"""Provider selection shared by partner requests and the health probe.

Server settings: IMGA_PARTNER_LLM_PROVIDER picks the route (auto = Gemini first with the
platform OpenRouter key as backup, gemini, platform = OpenRouter only).
IMGA_PARTNER_LLM_MODEL names an OpenRouter model for partner calls only; unset keeps the
platform model. IMGA_PARTNER_LLM_REASONING is on or off for those calls; unset keeps the
model's own default.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from threading import Lock
from time import monotonic
from typing import Literal, NamedTuple, cast

from imga_core.llm.base import LLMProviderError
from imga_core.llm.errors import InvalidKeyError, RateLimitError
from imga_core.llm.gemini import GeminiProvider

from imga_api.services.llm_credentials import LlmKeySelection, platform_fallback_selection
from imga_api.v1.errors import PartnerApiError

ProviderMode = Literal["auto", "gemini", "platform"]
_COOLDOWN = 600.0
_LEASE = 120.0
_CREDENTIAL_STATUSES = (401, 402, 403, 429)


class _ObservationTime(NamedTuple):
    at: float
    sequence: int


def _observation(healthy: bool) -> tuple[bool, str]:
    return healthy, datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class _GeminiAttempt:
    generation: int
    expires_at: float | None = None


class _GeminiCircuit:
    def __init__(self) -> None:
        self.lock = Lock()
        self.generation = 0
        self.revision = 0
        self.status: int | None = None
        self.until = 0.0
        self.lease_until: float | None = None
        self.actual: tuple[_ObservationTime, tuple[bool, str]] | None = None
        self.scheduled: tuple[bool, str] | None = None
        self.pending_probe: _ObservationTime | None = None

    def _stamp(self) -> _ObservationTime:
        # Equal monotonic readings can occur at the platform clock's resolution.
        self.revision += 1
        return _ObservationTime(monotonic(), self.revision)

    def _advance(self) -> None:
        # Lease turnover preserves the revision of any pending independent health probe.
        self.generation += 1
        self.lease_until = None

    def _expire(self) -> None:
        if self.lease_until is not None and monotonic() >= self.lease_until:
            self._advance()

    def admit(self, automatic: bool) -> tuple[_GeminiAttempt | None, int | None]:
        with self.lock:
            self._expire()
            if automatic and self.status is not None:
                if self.lease_until is not None or monotonic() < self.until:
                    return None, self.status
                self._advance()
                self.lease_until = monotonic() + _LEASE
                return _GeminiAttempt(self.generation, self.lease_until), None
            return _GeminiAttempt(self.generation), None

    def record_actual(
        self, attempt: _GeminiAttempt, healthy: bool | None, trip_status: int | None = None
    ) -> _GeminiAttempt | None:
        with self.lock:
            self._expire()
            if attempt.generation != self.generation or (
                attempt.expires_at is not None and monotonic() >= attempt.expires_at
            ):
                return None
            self.actual = None if healthy is None else (self._stamp(), _observation(healthy))
            if healthy is False:
                self._advance()
                if trip_status is not None:
                    self.status = trip_status
                    self.until = monotonic() + _COOLDOWN
            elif healthy and self.status is not None:
                self._advance()
                self.status = None
            return _GeminiAttempt(self.generation)

    def release(self, attempt: _GeminiAttempt) -> None:
        with self.lock:
            if attempt.generation == self.generation and self.lease_until is not None:
                self._advance()

    def begin_probe(self) -> _ObservationTime:
        with self.lock:
            self._expire()
            self.pending_probe = self._stamp()
            return self.pending_probe

    def finish_probe(self, started: _ObservationTime, healthy: bool) -> bool:
        with self.lock:
            self._expire()
            if self.pending_probe != started:
                return False
            self.pending_probe = None
            self.scheduled = _observation(healthy)
            if healthy and (self.actual is None or self.actual[0] < started):
                # An admitted production keeps its own deadline if a probe closes the circuit.
                self.lease_until = None
                self.status = None
            return True


_circuit = _GeminiCircuit()


def partner_provider_mode() -> ProviderMode:
    mode = os.environ.get("IMGA_PARTNER_LLM_PROVIDER", "").strip().lower() or "auto"
    if mode in {"auto", "gemini", "platform"}:
        return cast(ProviderMode, mode)
    raise ValueError("invalid partner provider configuration")


def partner_reasoning() -> bool | None:
    value = os.environ.get("IMGA_PARTNER_LLM_REASONING", "").strip().lower()
    if not value:
        return None
    if value in {"on", "off"}:
        return value == "on"
    raise ValueError("invalid partner reasoning configuration")


def gemini_circuit_open() -> bool:
    with _circuit.lock:
        return _circuit.status is not None


def begin_gemini_probe() -> _ObservationTime:
    return _circuit.begin_probe()


def finish_gemini_probe(mark: _ObservationTime, healthy: bool) -> bool:
    return _circuit.finish_probe(mark, healthy)


def gemini_health_records() -> tuple[tuple[bool, str] | None, tuple[bool, str] | None]:
    with _circuit.lock:
        if _circuit.actual is not None and monotonic() - _circuit.actual[0].at < _COOLDOWN:
            return _circuit.actual[1], _circuit.scheduled
        return None, _circuit.scheduled


def gemini_health_observation() -> tuple[bool, str] | None:
    production, scheduled = gemini_health_records()
    return production or scheduled


def platform_selection() -> LlmKeySelection | None:
    selection = platform_fallback_selection()
    if selection is None or selection.provider != "openrouter":
        return None
    model = os.environ.get("IMGA_PARTNER_LLM_MODEL", "").strip()
    return replace(selection, model=model) if model else selection


class PartnerGeminiProvider(GeminiProvider):
    @staticmethod
    def _raise_mapped_sdk_error(exc: Exception) -> None:
        status = _http_status(exc)
        if status is not None and status in _CREDENTIAL_STATUSES:
            raise _credential_error(status) from exc
        raise LLMProviderError("Gemini request failed") from None


def _http_status(exc: BaseException) -> int | None:
    seen: set[int] = set()
    cause: BaseException | None = exc
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        for value in (
            getattr(cause, "code", None),
            getattr(cause, "status_code", None),
            getattr(getattr(cause, "response", None), "status_code", None),
        ):
            if isinstance(value, int) and 100 <= value <= 599:
                return value
        cause = cause.__cause__ or (None if cause.__suppress_context__ else cause.__context__)
    return None


def _credential_error(status: int) -> InvalidKeyError | RateLimitError:
    if status == 429:
        return RateLimitError()
    return InvalidKeyError("provider credentials rejected")


@dataclass(slots=True, repr=False)
class PartnerRoute:
    gemini_key: str
    platform: LlmKeySelection | None
    attempt: _GeminiAttempt | None
    automatic: bool
    reasoning: bool | None = None

    def gemini_succeeded(self) -> None:
        if self.attempt is not None:
            # A recovered stream may still receive a later quota error after its first delta.
            self.attempt = _circuit.record_actual(self.attempt, True)

    def can_switch_after_failure(self, exc: Exception) -> bool:
        status = _http_status(exc)
        eligible = status in _CREDENTIAL_STATUSES
        if self.attempt is not None:
            _circuit.record_actual(
                self.attempt,
                False if eligible else None,
                status if self.automatic and eligible else None,
            )
        return eligible and self.automatic and self.platform is not None


@contextmanager
def partner_route() -> Iterator[PartnerRoute]:
    try:
        mode = partner_provider_mode()
        reasoning = partner_reasoning()
    except ValueError as exc:
        raise PartnerApiError(502, "provider_error", "invalid provider configuration") from exc
    key = "" if mode == "platform" else os.environ.get("GEMINI_API_KEY", "").strip()
    platform = None if mode == "gemini" else platform_selection()
    attempt = None
    if key:
        attempt, blocked_status = _circuit.admit(automatic=mode == "auto")
        if blocked_status is not None:
            if platform is None:
                raise _credential_error(blocked_status)
            key = ""
    try:
        yield PartnerRoute(key, platform, attempt, automatic=mode == "auto", reasoning=reasoning)
    finally:
        if mode == "auto" and attempt is not None:
            _circuit.release(attempt)
