from __future__ import annotations

from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier
from uuid import uuid4

import pytest
from imga_core.llm.errors import InvalidKeyError, RateLimitError

# isort: split
from imga_api.services import partner_analyze
from imga_api.services import partner_provider as provider
from imga_api.v1.errors import PartnerApiError


class _SdkError(Exception):
    def __init__(self, code: int) -> None:
        self.code = code


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(provider, "monotonic", lambda: now[0])
    monkeypatch.setattr(provider, "_circuit", provider._GeminiCircuit())
    monkeypatch.setenv("GEMINI_API_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "auto")
    return now


def _open_circuit() -> None:
    with provider.partner_route() as route:
        assert route.gemini_key
        assert route.can_switch_after_failure(_SdkError(402))
    assert provider.gemini_circuit_open()


def test_empty_provider_uses_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMGA_PARTNER_LLM_PROVIDER", "")
    assert provider.partner_provider_mode() == "auto"


@pytest.mark.parametrize("readmitted", [False, True])
@pytest.mark.parametrize("late_status", [None, 429, 500])
def test_expired_attempt_cannot_change_circuit_or_health(
    clock: list[float], readmitted: bool, late_status: int | None
) -> None:
    assert provider.finish_gemini_probe(provider.begin_gemini_probe(), False)
    scheduled = provider.gemini_health_observation()
    _open_circuit()
    clock[0] = 600
    with ExitStack() as stack:
        old = stack.enter_context(provider.partner_route())
        assert old.gemini_key
        clock[0] = 719.999
        with provider.partner_route() as competitor:
            assert not competitor.gemini_key
        clock[0] = 720
        replacement = stack.enter_context(provider.partner_route()) if readmitted else None
        if replacement:
            assert replacement.gemini_key
        if late_status is None:
            old.gemini_succeeded()
        else:
            old.can_switch_after_failure(_SdkError(late_status))
        assert provider.gemini_circuit_open()
        assert provider.gemini_health_observation() == scheduled
        if replacement:
            with provider.partner_route() as competitor:
                assert not competitor.gemini_key
            replacement.gemini_succeeded()
        else:
            with provider.partner_route() as newly_admitted:
                assert newly_admitted.gemini_key
                newly_admitted.gemini_succeeded()
    assert not provider.gemini_circuit_open()


def test_expired_lease_admits_one_concurrent_replacement(clock: list[float]) -> None:
    _open_circuit()
    clock[0] = 600
    participants = 8
    barrier = Barrier(participants, timeout=5)

    def attempt(_: int) -> bool:
        with provider.partner_route() as route:
            barrier.wait()
            return bool(route.gemini_key)

    with provider.partner_route() as expired:
        assert expired.gemini_key
        clock[0] = 720
        with ThreadPoolExecutor(max_workers=participants) as pool:
            assert sum(pool.map(attempt, range(participants))) == 1
        expired.gemini_succeeded()
        assert provider.gemini_circuit_open()


def test_expired_lease_cannot_supersede_a_pending_health_probe(clock: list[float]) -> None:
    _open_circuit()
    clock[0] = 600
    with provider.partner_route() as expired:
        mark = provider.begin_gemini_probe()
        clock[0] = 720
        expired.gemini_succeeded()
        assert provider.finish_gemini_probe(mark, True)
        assert not provider.gemini_circuit_open()


def test_probe_recovery_preserves_the_original_lease_deadline(clock: list[float]) -> None:
    _open_circuit()
    clock[0] = 600
    with provider.partner_route() as original:
        assert original.gemini_key
        clock[0] = 610
        assert provider.finish_gemini_probe(provider.begin_gemini_probe(), True)
        with provider.partner_route() as current:
            assert current.gemini_key
            clock[0] = 720
            original.can_switch_after_failure(_SdkError(429))
            assert not provider.gemini_circuit_open()
            assert provider.gemini_health_records()[0] is None
            current.can_switch_after_failure(_SdkError(429))
            assert provider.gemini_circuit_open()


@pytest.mark.parametrize("intervening_failure", [False, True])
async def test_first_gemini_stream_chunk_recovers_before_stream_finishes(
    clock: list[float], monkeypatch: pytest.MonkeyPatch, intervening_failure: bool
) -> None:
    class Gemini:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def stream_text(self, **kwargs: object) -> AsyncIterator[tuple[str, None]]:
            yield "ilk", None
            raise RateLimitError() from _SdkError(429)

    monkeypatch.setattr(partner_analyze, "GeminiProvider", Gemini)
    _open_circuit()
    clock[0] = 600
    stream = partner_analyze.stream_free_analyze("soru")
    assert await anext(stream) == ("ilk", None)
    assert not provider.gemini_circuit_open()
    observation = provider.gemini_health_observation()
    assert observation is not None and observation[0]
    with provider.partner_route() as competitor:
        assert competitor.gemini_key
        if intervening_failure:
            competitor.can_switch_after_failure(_SdkError(401))
    with pytest.raises(PartnerApiError) as error:
        await anext(stream)
    assert (error.value.status_code, error.value.code) == (429, "rate_limit")
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY")
    with (
        pytest.raises(InvalidKeyError if intervening_failure else RateLimitError),
        provider.partner_route(),
    ):
        pytest.fail("a credential failure should keep the circuit open")
