"""2026-08-26 — Twitter'dan Çek AI katmanı (services/twitter_brand_service).

Gerçek LLM yok: onboarding testlerindeki desenle GeminiProvider'ın
ödünç alınan ``generate_root_cause`` yöntemi AsyncMock'lanır. Kapsam:
  * birim — sanitize/compose/normalize_handle, plan normalizasyonu,
    hakem cevabı indeks eşlemesi (fail-open)
  * servis — plan çağrısı (denetim satırı twitter_keywords), hakem
    partileme + eşzamanlılık + parti hatası fail-open (twitter_relevance),
    anahtar yokken NoCredentialsError
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from imga_core.llm import GeminiKey, LLMError, LLMProviderError, LLMTokenLimitError
from imga_db.models import LlmCallAudit, User
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services import twitter_brand_service
from imga_api.services.llm_credentials import LlmKeySelection, NoCredentialsError
from imga_api.services.llm_provider_factory import StructuredProvider
from imga_api.services.twitter_brand_service import (
    BrandPlanError,
    RelevanceVerdict,
    compose_term,
    judge_tweet_relevance,
    normalize_handle,
    normalize_plan_response,
    parse_customer_voice_response,
    parse_judge_response,
    plan_brand_search,
    sanitize_term,
)
from imga_api.services.twitter_import import build_search_query, parse_search_terms

_SET_TENANT = "SELECT set_config('app.current_tenant_id', :t, true)"


async def _bind(session: AsyncSession, tenant_id: UUID) -> None:
    await session.execute(text(_SET_TENANT), {"t": str(tenant_id)})


def _mock_provider(
    *,
    payload: dict[str, Any] | None = None,
    side_effect: Any = None,
) -> Any:
    from imga_core.llm.gemini import GeminiProvider

    provider = GeminiProvider.__new__(GeminiProvider)
    if side_effect is not None:
        provider.generate_root_cause = AsyncMock(side_effect=side_effect)  # type: ignore[method-assign]
    else:
        provider.generate_root_cause = AsyncMock(  # type: ignore[method-assign]
            return_value=(payload or {}, {"input": 10, "output": 5})
        )
    return provider


# --- birim ----------------------------------------------------------------


def test_sanitize_term_strips_quotes_commas_and_leading_dash() -> None:
    assert sanitize_term(' "karaca, tencere" ') == "karaca tencere"
    assert sanitize_term("--cem karaca") == "cem karaca"
    assert sanitize_term("k") is None
    assert sanitize_term(None) is None
    assert len(sanitize_term("x" * 200) or "") == 60


def test_compose_term_round_trips_through_parse_search_terms() -> None:
    term = compose_term(["karaca tencere", "@karacaonline"], ["cem karaca", "hidayet karaca"])
    assert term == "karaca tencere, @karacaonline, -cem karaca, -hidayet karaca"
    parsed = parse_search_terms(term)
    assert parsed.positive == ("karaca tencere", "@karacaonline")
    assert parsed.negative == ("cem karaca", "hidayet karaca")


def test_normalize_handle() -> None:
    assert normalize_handle(" @KaracaOnline ") == "KaracaOnline"
    assert normalize_handle("") is None
    assert normalize_handle("iki kelime") is None


def test_normalize_plan_response_caps_dedupes_and_prefers_user_handle() -> None:
    data = {
        "brand_summary": "  Karaca  ev eşyası markası. ",
        "include": ["Karaca", "karaca", "karaca tencere", '"karaca, çaydanlık"']
        + [f"ürün {i}" for i in range(10)],
        "exclude": ["Cem Karaca", "karaca tencere", "-Hidayet Karaca"]
        + [f"ad {i}" for i in range(20)],
        "handle": "@llmtahmini",
        "bare_name_ambiguous": True,
        "notes": "Soyadı olarak yaygın.",
    }
    plan = normalize_plan_response(data, brand="Karaca", handle="karacaonline")
    assert plan.include[:3] == ["Karaca", "karaca tencere", "karaca çaydanlık"]
    assert len(plan.include) == 8
    # include'da olan terim exclude'dan düşer; baştaki '-' temizlenir.
    assert "karaca tencere" not in plan.exclude
    assert plan.exclude[:2] == ["Cem Karaca", "Hidayet Karaca"]
    assert len(plan.exclude) <= 15
    assert plan.handle == "karacaonline"
    assert plan.brand_summary == "Karaca ev eşyası markası."
    assert plan.bare_name_ambiguous is True
    assert plan.notes == "Soyadı olarak yaygın."


def test_normalize_plan_response_renders_handle_term_as_mention() -> None:
    plan = normalize_plan_response(
        {"include": ["karaca tencere", "KaracaOnline"], "exclude": []},
        brand="Karaca",
        handle="karacaonline",
    )
    assert plan.include == ["karaca tencere", "@karacaonline"]


def test_normalize_plan_response_falls_back_to_brand_when_include_empty() -> None:
    plan = normalize_plan_response({"include": [], "exclude": []}, brand="Navlungo", handle=None)
    assert plan.include == ["Navlungo"]
    assert plan.handle is None


def test_build_search_query_does_not_silently_trim_negatives() -> None:
    exclude = [f"gereksiz negatif terim {i}" for i in range(40)]
    q = build_search_query(compose_term(["karaca tencere"], exclude), "karacaonline")
    assert len(q) > 1024
    assert '-"gereksiz negatif terim 39"' in q
    assert q.startswith('"karaca tencere" -"gereksiz negatif terim 0"')
    assert q.endswith("-from:karacaonline lang:tr -is:retweet")


def test_both_judges_reject_incidental_tags_and_other_companies_support_replies() -> None:
    for prompt in (
        twitter_brand_service.JUDGE_SYSTEM_PROMPT,
        twitter_brand_service.CUSTOMER_VOICE_SYSTEM_PROMPT,
    ):
        assert "başka bir şirket" in prompt and "birçok hesapla birlikte etiketlenmesi" in prompt
        assert "X Market" in prompt and "çağrı merkezi" in prompt
        assert "resmi veya destek hesabı" in prompt and "Y Kargo Destek" in prompt
        assert "metindeki marka adından veya imzadan" in prompt
    assert "other_entity" in twitter_brand_service.CUSTOMER_VOICE_SYSTEM_PROMPT
    assert parse_customer_voice_response(
        {"verdicts": [{"i": 1, "label": "other_entity"}]}, start_index=1, size=1
    ) == ["other_entity"]


def test_parse_judge_response_maps_by_index_and_fails_open() -> None:
    data = {
        "verdicts": [
            {"i": 26, "relevant": False},
            {"i": 27, "relevant": True},
            {"i": 99, "relevant": False},  # aralık dışı → yok sayılır
            {"i": "28", "relevant": False},  # bozuk → yok sayılır
            "çöp",
        ]
    }
    assert parse_judge_response(data, start_index=26, size=4) == [False, True, True, True]
    assert parse_judge_response(None, start_index=1, size=2) == [True, True]
    assert parse_judge_response({"verdicts": "x"}, start_index=1, size=1) == [True]


def test_customer_voice_parser_requires_consistent_valid_labels() -> None:
    data = {
        "verdicts": [
            {"i": 1, "label": "customer_voice"},
            {"i": 1, "label": "customer_voice"},
            {"i": 2, "label": "noise"},
            {"i": 2, "label": "customer_voice"},
            {"i": 2, "label": "noise"},
            {"i": 3, "label": ["brand_content"]},
            {"i": 3, "label": "customer_voice"},
            {"i": 4, "relevant": True},
            {"i": "5", "label": "brand_content"},
            {"i": 5.0, "label": "noise"},
            {"i": True, "label": "other_entity"},
            {"i": 0, "label": "customer_voice"},
            {"i": 7, "label": "customer_voice"},
            "çöp",
        ]
    }
    assert parse_customer_voice_response(data, start_index=1, size=6) == [
        "customer_voice",
        None,
        None,
        None,
        None,
        None,
    ]
    for invalid in (None, {}, {"verdicts": "x"}):
        assert parse_customer_voice_response(invalid, start_index=4, size=2) == [None, None]


def test_customer_voice_counts_malformed_entries_and_unmentioned_indices() -> None:
    response = {
        "verdicts": [
            {"i": 26, "label": "noise"},
            {"i": 26, "label": "noise"},
            {"i": 27, "label": "unrecognized"},
            {"i": 28, "label": "noise"},
            {"i": 28, "label": "brand_content"},
            {"i": 28, "label": "other_entity"},
            {"i": 42, "label": "customer_voice"},
            {"i": "29", "label": "customer_voice"},
            {"label": "customer_voice"},
        ]
    }
    labels, counts = twitter_brand_service._parse_customer_voice_response(
        response, start_index=26, size=4
    )
    assert labels == ["noise", None, None, None]
    assert counts == twitter_brand_service._VerdictCounts(
        answered=1, out_of_range=1, bad_index=2, bad_label=1, conflict=1, missing=1
    )


@pytest.mark.asyncio
async def test_customer_voice_warns_only_for_empty_parsed_batches_without_post_text(
    judge_session: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    private = "bu gönderi metni günlükte yer almamalı"
    short_key = "x" * 30
    unusable = {
        "verdicts": [
            {"i": "29", "label": "Customer Voice", private: private},
            private,
            {"i": [private], "label": {"text": private}},
            {"i": 3, "label": private},
            {"i": 15, "label": "noise"},
            {"i": "sixth-index", "label": "sixth-label"},
        ],
        private: private,
        short_key: private,
        "k" * 31: private,
        **{f"key-{idx}": private for idx in range(7)},
    }
    provider = _mock_provider(
        side_effect=[
            ({"verdicts": [{"i": 1, "label": "noise"}]}, None),
            (unusable, {"output": 91}),
        ]
    )
    with caplog.at_level("INFO", logger=twitter_brand_service.__name__):
        await judge_tweet_relevance(
            judge_session,
            UUID(int=2),
            brand="marka",
            brand_summary=None,
            handle=None,
            include=[],
            exclude=[],
            tweets=["ilk", "ikinci", private, "Customer Voice 29"],
            actor_user_id=None,
            provider=provider,
            batch_size=2,
            concurrency=1,
            mode="customer_voice",
            deadline=asyncio.get_running_loop().time() + 15,
        )
    warnings = [
        r.getMessage()
        for r in caplog.records
        if r.name == twitter_brand_service.__name__ and r.levelname == "WARNING"
    ]
    assert len(warnings) == 1
    warning = warnings[0]
    sentence = f"str(len={len(private)},words={len(private.split())})"
    assert "verdicts_type=array verdicts_len=6" in warning
    assert "elements=[object, string, object, object, object]" in warning
    assert f"first_keys=['i', 'label', {sentence}]" in warning
    assert "indices=['29', -, array(len=1), 3, 15]" in warning
    assert f"labels=['Customer Voice', -, object(len=1), {sentence}, 'noise']" in warning
    assert "start_index=3 size=2 output_tokens=91" in warning
    assert f"keys=['verdicts', {sentence}, {short_key!r}, str(len=31,words=1)" in warning
    assert "k" * 30 not in warning
    assert "key-3" in warning and "key-4" not in warning
    assert "sixth" not in warning
    assert private not in caplog.text
    assert (
        "twitter customer_voice round=first attempt=1 batches=2 failed=0 empty=1 posts=4 "
        "answered=1 out_of_range=1 bad_index=4 bad_label=1 conflict=0 missing=2"
    ) in caplog.messages


@pytest.mark.asyncio
async def test_customer_voice_shape_warning_hides_whole_post_echoes(
    judge_session: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    post = "#BoycottAcme"
    provider = _mock_provider(
        payload={
            "verdicts": [
                {"i": "anothertag", "label": post, post.upper(): True},
                {"i": 2, "label": "spam"},
            ]
        }
    )
    await judge_tweet_relevance(
        judge_session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        include=[],
        exclude=[],
        handle=None,
        tweets=[post, "  AnotherTag  ", "spam bildirimi"],
        actor_user_id=None,
        provider=provider,
        mode="customer_voice",
        deadline=asyncio.get_running_loop().time() + 15,
    )
    assert post.casefold() not in caplog.text.casefold()
    assert "first_keys=['i', 'label', str(len=12,words=1)]" in caplog.text
    assert "indices=[str(len=10,words=1), 2]" in caplog.text
    assert "labels=[str(len=12,words=1), 'spam']" in caplog.text


def test_customer_voice_shape_warning_names_json_element_types(
    caplog: pytest.LogCaptureFixture,
) -> None:
    twitter_brand_service._warn_empty_verdicts(
        {"verdicts": [False, None, 2.5, [], {"i": 10**40, "label": "Other-Entity"}]},
        tweets=[],
        start_index=1,
        size=5,
        output_tokens=None,
    )
    warning = caplog.messages[-1]
    assert "elements=[boolean, null, number, array, object]" in warning
    assert f"indices=[-, -, -, -, {str(10**40)[:30]}]" in warning
    assert "labels=[-, -, -, -, 'Other-Entity']" in warning


@pytest.fixture
def judge_session(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    session = AsyncMock(spec=AsyncSession)
    session.get.return_value = None
    selection = LlmKeySelection(
        provider="gemini",
        model=None,
        keys=[GeminiKey(id=str(UUID(int=1)), value="test", label="test", priority=0)],
    )
    monkeypatch.setattr(
        twitter_brand_service, "load_active_llm_keys", AsyncMock(return_value=selection)
    )
    monkeypatch.setattr(twitter_brand_service, "_record_audit", AsyncMock())
    return session


@pytest.mark.asyncio
async def test_customer_voice_retries_only_unjudged_and_drops_unresolved(
    judge_session: AsyncMock, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger=twitter_brand_service.__name__)
    provider = _mock_provider(
        side_effect=[
            (
                {
                    "verdicts": [
                        {"i": 1, "label": "customer_voice"},
                        {"i": 3, "label": "brand_content"},
                    ]
                },
                None,
            ),
            LLMProviderError("parti çöktü"),
            ({"verdicts": [{"i": 7, "label": "customer_voice"}]}, None),
            LLMTokenLimitError("kesildi"),
            (
                {
                    "verdicts": [
                        {"i": 1, "label": "other_entity"},
                        {"i": 3, "label": "customer_voice"},
                    ]
                },
                None,
            ),
            ({"verdicts": [{"i": 4, "label": "noise"}]}, None),
            LLMProviderError("tekrar başarısız"),
            LLMProviderError("teyit alınamadı"),
            (
                {
                    "verdicts": [
                        {"i": 1, "label": "customer_voice"},
                        {"i": 2, "label": "brand_content"},
                    ]
                },
                None,
            ),
        ]
    )
    verdict = await judge_tweet_relevance(
        judge_session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        handle=None,
        include=["marka"],
        exclude=[],
        tweets=[f"metin {i}" for i in range(1, 8)],
        actor_user_id=None,
        provider=provider,
        batch_size=3,
        concurrency=1,
        mode="customer_voice",
    )
    calls = provider.generate_root_cause.await_args_list
    assert [c.kwargs["max_output_tokens"] for c in calls] == [
        4096,
        4096,
        4096,
        4096,
        8192,
        4096,
        4096,
        4096,
        4096,
    ]
    assert all(c.kwargs.get("reasoning_enabled") is False for c in calls[:3])
    assert all(c.kwargs.get("reasoning_enabled") is None for c in calls[3:])
    retry = calls[3].kwargs["user_prompt"]
    assert retry == calls[4].kwargs["user_prompt"]
    assert [line for line in retry.splitlines() if ". metin " in line] == [
        "1. metin 2",
        "2. metin 4",
        "3. metin 5",
    ]
    assert [line for line in calls[5].kwargs["user_prompt"].splitlines() if ". metin " in line] == [
        "4. metin 6",
    ]
    assert [line for line in calls[6].kwargs["user_prompt"].splitlines() if ". metin " in line] == [
        "1. metin 4",
    ]
    assert calls[7].kwargs["user_prompt"] == calls[8].kwargs["user_prompt"]
    assert [line for line in calls[7].kwargs["user_prompt"].splitlines() if ". metin " in line] == [
        "1. metin 1",
        "2. metin 7",
    ]
    assert verdict.labels == [
        "customer_voice",
        "other_entity",
        "brand_content",
        None,
        "customer_voice",
        "noise",
        "brand_content",
    ]
    assert verdict.relevant == [True, False, False, False, True, False, False]
    assert (verdict.batches, verdict.failed_batches, verdict.dropped, verdict.unjudged) == (
        3,
        3,
        4,
        1,
    )
    assert (verdict.overturned, verdict.unconfirmed) == (1, 0)
    (summary,) = (m for m in caplog.messages if m.startswith("twitter customer_voice candidates="))
    assert "failed_batches=3" in summary
    assert "retry_rounds=2 confirm_rounds=2" in summary


@pytest.mark.asyncio
async def test_customer_voice_recovers_rejected_fast_pass_without_confirmation(
    judge_session: AsyncMock,
) -> None:
    provider = _mock_provider(
        side_effect=[
            LLMProviderError("reasoning desteklenmiyor"),
            (
                {"verdicts": [{"i": 1, "label": "customer_voice"}, {"i": 2, "label": "noise"}]},
                None,
            ),
        ]
    )
    verdict = await judge_tweet_relevance(
        judge_session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        handle=None,
        include=["marka"],
        exclude=[],
        tweets=["metin 1", "metin 2"],
        actor_user_id=None,
        provider=provider,
        mode="customer_voice",
    )
    calls = provider.generate_root_cause.await_args_list
    assert len(calls) == 2
    assert calls[0].kwargs["reasoning_enabled"] is False
    assert calls[1].kwargs.get("reasoning_enabled") is None
    assert calls[0].kwargs["user_prompt"] == calls[1].kwargs["user_prompt"]
    assert verdict.labels == ["customer_voice", "noise"]
    assert verdict.relevant == [True, False]
    assert verdict.batches == verdict.failed_batches == 1
    assert (verdict.dropped, verdict.unjudged, verdict.overturned, verdict.unconfirmed) == (
        1,
        0,
        0,
        0,
    )


@pytest.mark.asyncio
async def test_customer_voice_confirmation_preserves_fast_keeps_without_valid_verdicts(
    judge_session: AsyncMock,
) -> None:
    provider = _mock_provider(
        side_effect=[
            ({"verdicts": [{"i": i, "label": "customer_voice"} for i in (1, 2, 3)]}, None),
            ({"verdicts": [{"i": i, "label": "customer_voice"} for i in (4, 5, 6)]}, None),
            LLMProviderError("teyit alınamadı"),
            LLMTokenLimitError("kesildi"),
            (
                {
                    "verdicts": [
                        {"i": 1, "label": "noise"},
                        {"i": 1, "label": "customer_voice"},
                        {"i": 3, "label": "other_entity"},
                    ]
                },
                None,
            ),
            ({"verdicts": []}, None),
            ({"verdicts": []}, None),
        ]
    )
    verdict = await judge_tweet_relevance(
        judge_session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        handle=None,
        include=["marka"],
        exclude=[],
        tweets=[f"metin {i}" for i in range(1, 7)],
        actor_user_id=None,
        provider=provider,
        batch_size=3,
        concurrency=1,
        mode="customer_voice",
    )
    calls = provider.generate_root_cause.await_args_list
    assert [c.kwargs["max_output_tokens"] for c in calls] == [4096] * 4 + [8192, 4096, 4096]
    assert all(c.kwargs.get("reasoning_enabled") is False for c in calls[:2])
    assert all(c.kwargs.get("reasoning_enabled") is None for c in calls[2:])
    confirm = calls[3].kwargs["user_prompt"]
    assert confirm == calls[4].kwargs["user_prompt"]
    assert [line for line in confirm.splitlines() if ". metin " in line] == [
        "1. metin 4",
        "2. metin 5",
        "3. metin 6",
    ]
    assert [
        line
        for call in calls[5:]
        for line in call.kwargs["user_prompt"].splitlines()
        if ". metin " in line
    ] == ["1. metin 1", "2. metin 2", "3. metin 3", "1. metin 4", "2. metin 5"]
    assert verdict.labels == ["customer_voice"] * 5 + ["other_entity"]
    assert verdict.relevant == [True] * 5 + [False]
    assert (verdict.batches, verdict.failed_batches) == (2, 1)
    assert (verdict.dropped, verdict.unjudged, verdict.overturned, verdict.unconfirmed) == (
        1,
        0,
        1,
        5,
    )


async def _judge_two_posts(
    session: AsyncMock,
    provider: StructuredProvider,
    *,
    deadline: float | None = None,
    batch_size: int = 2,
) -> RelevanceVerdict:
    return await judge_tweet_relevance(
        session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        handle=None,
        include=["marka"],
        exclude=[],
        tweets=["metin 1", "metin 2"],
        actor_user_id=None,
        provider=provider,
        mode="customer_voice",
        deadline=deadline,
        batch_size=batch_size,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("both_retries_fail", [False, True])
async def test_customer_voice_two_unjudged_retries(
    judge_session: AsyncMock, caplog: pytest.LogCaptureFixture, both_retries_fail: bool
) -> None:
    caplog.set_level("INFO", logger=twitter_brand_service.__name__)
    empty: tuple[dict[str, object], None] = ({"verdicts": []}, None)
    answers = (
        {"verdicts": [{"i": 1, "label": "customer_voice"}, {"i": 2, "label": "noise"}]},
        None,
    )
    retries: list[object] = (
        [LLMProviderError("parti çöktü")] * 2 if both_retries_fail else [empty, answers]
    )
    provider = _mock_provider(side_effect=[empty, *retries])
    verdict = await _judge_two_posts(judge_session, provider)
    calls = provider.generate_root_cause.await_args_list
    assert [c.kwargs.get("reasoning_enabled") for c in calls] == [False, None, None]
    assert all(c.kwargs["user_prompt"] == calls[0].kwargs["user_prompt"] for c in calls)
    if both_retries_fail:
        assert verdict.labels == [None, None]
        assert (verdict.unjudged, verdict.failed_batches, verdict.dropped) == (2, 2, 0)
    else:
        assert verdict.labels == ["customer_voice", "noise"]
        assert (verdict.unjudged, verdict.failed_batches, verdict.dropped) == (0, 0, 1)
        messages = [m for m in caplog.messages if m.startswith("twitter customer_voice round=")]
        assert messages == [
            f"twitter customer_voice round={phase} attempt={attempt} batches=1 failed=0 "
            f"empty={empty_batches} posts=2 answered={answered} out_of_range=0 bad_index=0 "
            f"bad_label=0 conflict=0 missing={2 - answered}"
            for phase, attempt, empty_batches, answered in [
                ("first", 1, 1, 0),
                ("retry", 1, 1, 0),
                ("retry", 2, 0, 2),
            ]
        ]


@pytest.mark.asyncio
@pytest.mark.parametrize("second_empty", [False, True])
async def test_customer_voice_reasks_empty_confirmation_once(
    judge_session: AsyncMock, second_empty: bool
) -> None:
    first = {"verdicts": [{"i": i, "label": "customer_voice"} for i in (1, 2)]}
    empty: dict[str, object] = {"verdicts": []}
    checked = {
        "verdicts": [{"i": 1, "label": "brand_content"}, {"i": 2, "label": "customer_voice"}]
    }
    provider = _mock_provider(
        side_effect=[(first, None), (empty, None), (empty if second_empty else checked, None)]
    )
    verdict = await _judge_two_posts(judge_session, provider)
    calls = provider.generate_root_cause.await_args_list
    assert [c.kwargs.get("reasoning_enabled") for c in calls] == [False, None, None]
    assert calls[1].kwargs == calls[2].kwargs
    assert verdict.unjudged == 0
    if second_empty:
        assert verdict.labels == ["customer_voice", "customer_voice"]
        assert (verdict.overturned, verdict.unconfirmed, verdict.dropped) == (0, 2, 0)
    else:
        assert verdict.labels == ["brand_content", "customer_voice"]
        assert (verdict.overturned, verdict.unconfirmed, verdict.dropped) == (1, 0, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("start_with_reserve", [False, True])
async def test_customer_voice_rechecks_remaining_time_before_optional_rounds(
    judge_session: AsyncMock, monkeypatch: pytest.MonkeyPatch, start_with_reserve: bool
) -> None:
    loop = asyncio.get_running_loop()
    start = loop.time()
    elapsed = 0.0
    deadline = start + (30 if start_with_reserve else 15)
    monkeypatch.setattr(loop, "time", lambda: start + elapsed)

    def answer(**kwargs: object) -> tuple[dict[str, object], None]:
        nonlocal elapsed
        if kwargs.get("reasoning_enabled") is False:
            return {"verdicts": [{"i": 1, "label": "customer_voice"}]}, None
        elapsed = 1.0
        return {"verdicts": []}, None

    provider = _mock_provider(side_effect=answer)
    verdict = await _judge_two_posts(judge_session, provider, deadline=deadline)
    calls = provider.generate_root_cause.await_args_list
    posts = [
        [line for line in c.kwargs["user_prompt"].splitlines() if ". metin " in line] for c in calls
    ]
    expected = [["1. metin 1", "2. metin 2"]]
    if start_with_reserve:
        expected.append(["1. metin 2"])
    assert posts == [*expected, ["1. metin 1"]]
    assert verdict.labels == ["customer_voice", None]
    assert (verdict.unjudged, verdict.unconfirmed, verdict.overturned) == (1, 1, 0)
    assert verdict.failed_batches == 0


@pytest.mark.asyncio
async def test_customer_voice_confirmation_timeout_preserves_first_pass(
    judge_session: AsyncMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    audit = AsyncMock()
    monkeypatch.setattr(twitter_brand_service, "_record_audit", audit)
    caplog.set_level("INFO", logger=twitter_brand_service.__name__)
    cancellations = 0

    async def answer(
        *, user_prompt: str, reasoning_enabled: bool | None = None, **_kwargs: object
    ) -> tuple[dict[str, object], None]:
        nonlocal cancellations
        if reasoning_enabled is False:
            idx = 1 if "metin 1" in user_prompt else 2
            return {"verdicts": [{"i": idx, "label": "customer_voice"}]}, None
        if "metin 2" in user_prompt:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellations += 1
                raise
        return {"verdicts": [{"i": 1, "label": "noise"}]}, None

    provider = _mock_provider(side_effect=answer)
    margin = twitter_brand_service.JUDGE_DEADLINE_MARGIN_SECONDS
    deadline = asyncio.get_running_loop().time() + margin + 1.0
    verdict = await asyncio.wait_for(
        _judge_two_posts(judge_session, provider, deadline=deadline, batch_size=1), timeout=5
    )
    assert cancellations == 1
    assert verdict.labels == ["customer_voice", "customer_voice"]
    assert (verdict.unconfirmed, verdict.unjudged, verdict.failed_batches) == (2, 0, 2)
    assert provider.generate_root_cause.await_count == 4
    assert audit.await_count == 2
    assert all(
        call.args[2].response["verdicts"][0]["label"] == "customer_voice"
        for call in audit.await_args_list
    )
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "twitter customer_voice round=confirmation attempt=1 timed out batches=2 posts=2"
    ]
    assert (
        "twitter customer_voice round=confirmation attempt=1 batches=2 failed=2 empty=0 posts=2 "
        "answered=0 out_of_range=0 bad_index=0 bad_label=0 conflict=0 missing=2"
    ) in caplog.messages


@pytest.mark.asyncio
async def test_customer_voice_retry_timeout_skips_confirmation_provider_calls(
    judge_session: AsyncMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", logger=twitter_brand_service.__name__)
    margin = twitter_brand_service.JUDGE_DEADLINE_MARGIN_SECONDS
    # Leave just enough reserve to start one retry within the short test deadline.
    monkeypatch.setattr(twitter_brand_service, "JUDGE_ROUND_RESERVE_SECONDS", margin + 0.05)
    cancellations = 0

    async def answer(
        *, reasoning_enabled: bool | None = None, **_kwargs: object
    ) -> tuple[dict[str, object], None]:
        nonlocal cancellations
        if reasoning_enabled is None:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancellations += 1
                raise
        return {"verdicts": [{"i": 1, "label": "customer_voice"}]}, None

    provider = _mock_provider(side_effect=answer)
    deadline = asyncio.get_running_loop().time() + margin + 1.0
    verdict = await asyncio.wait_for(
        _judge_two_posts(judge_session, provider, deadline=deadline), timeout=5
    )
    assert cancellations == 1
    assert verdict.labels == ["customer_voice", None]
    assert (verdict.unjudged, verdict.unconfirmed, verdict.failed_batches) == (1, 1, 2)
    calls = provider.generate_root_cause.await_args_list
    assert len(calls) == 2
    assert "1. metin 2" in calls[1].kwargs["user_prompt"]
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "twitter customer_voice round=retry attempt=1 timed out batches=1 posts=1",
        "twitter customer_voice round=confirmation attempt=1 timed out batches=1 posts=1",
    ]
    for phase in ("retry", "confirmation"):
        assert (
            f"twitter customer_voice round={phase} attempt=1 batches=1 failed=1 empty=0 posts=1 "
            "answered=0 out_of_range=0 bad_index=0 bad_label=0 conflict=0 missing=1"
        ) in caplog.messages


@pytest.mark.asyncio
async def test_customer_voice_first_pass_timeout_returns_all_unjudged(
    judge_session: AsyncMock,
) -> None:
    cancellations = 0

    async def never_answers(**_kwargs: object) -> None:
        nonlocal cancellations
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancellations += 1
            raise

    provider = _mock_provider(side_effect=never_answers)
    margin = twitter_brand_service.JUDGE_DEADLINE_MARGIN_SECONDS
    deadline = asyncio.get_running_loop().time() + margin + 1.0
    verdict = await asyncio.wait_for(
        _judge_two_posts(judge_session, provider, deadline=deadline), timeout=5
    )
    assert cancellations == 1
    assert verdict.labels == [None, None]
    assert (verdict.unjudged, verdict.unconfirmed, verdict.failed_batches) == (2, 0, 1)
    assert provider.generate_root_cause.await_count == 1


@pytest.mark.asyncio
async def test_customer_voice_without_deadline_runs_all_rounds_without_timeout_scope(
    judge_session: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unexpected_timeout(_when: float | None) -> None:
        pytest.fail("timeout_at entered without a deadline")

    monkeypatch.setattr(asyncio, "timeout_at", unexpected_timeout)
    provider = _mock_provider(
        side_effect=[
            ({"verdicts": [{"i": 1, "label": "customer_voice"}]}, None),
            ({"verdicts": [{"i": 1, "label": "noise"}]}, None),
            ({"verdicts": [{"i": 1, "label": "brand_content"}]}, None),
        ]
    )
    verdict = await _judge_two_posts(judge_session, provider, deadline=None)
    assert provider.generate_root_cause.await_count == 3
    assert verdict.labels == ["brand_content", "noise"]
    assert (verdict.overturned, verdict.unconfirmed, verdict.failed_batches) == (1, 0, 0)


@pytest.mark.parametrize(
    "first_response", [{"verdicts": []}, {"verdicts": [{"i": 1, "relevant": True}]}]
)
@pytest.mark.asyncio
async def test_brand_judge_keeps_single_pass_without_reasoning_argument(
    judge_session: AsyncMock, first_response: dict[str, object]
) -> None:
    provider = _mock_provider(
        side_effect=[
            (first_response, None),
            LLMTokenLimitError("kesildi"),
            LLMTokenLimitError("kesildi"),
        ]
    )
    verdict = await judge_tweet_relevance(
        judge_session,
        UUID(int=2),
        brand="marka",
        brand_summary=None,
        handle=None,
        include=["marka"],
        exclude=[],
        tweets=["bir", "iki", "üç"],
        actor_user_id=None,
        provider=provider,
        batch_size=2,
        concurrency=1,
    )
    calls = provider.generate_root_cause.await_args_list
    assert [call.kwargs["max_output_tokens"] for call in calls] == [4096, 4096, 8192]
    for call in calls:
        assert "reasoning_enabled" not in call.kwargs
        assert call.kwargs["system_prompt"] == twitter_brand_service.JUDGE_SYSTEM_PROMPT
        assert call.kwargs["response_schema"] == twitter_brand_service.JUDGE_RESPONSE_SCHEMA
    assert verdict.relevant == [True, True, True]
    assert (verdict.batches, verdict.failed_batches, verdict.dropped) == (2, 1, 0)
    assert (verdict.overturned, verdict.unconfirmed) == (0, 0)


@pytest.mark.asyncio
async def test_customer_voice_prompt_leaves_out_the_tenant_context(
    judge_session: AsyncMock,
) -> None:
    judge_session.get.return_value = SimpleNamespace(
        name="İmga Trial (public demo)",
        industry=None,
        industry_other_text=None,
        business_description=None,
        terminology=None,
    )
    common: dict[str, Any] = {
        "brand": "marka",
        "brand_summary": "Ev eşyası markası.",
        "handle": None,
        "include": ["marka"],
        "exclude": [],
        "tweets": ["marka siparişim gelmedi"],
        "actor_user_id": None,
    }

    demo = _mock_provider(payload={"verdicts": [{"i": 1, "label": "customer_voice"}]})
    await judge_tweet_relevance(
        judge_session, UUID(int=2), provider=demo, mode="customer_voice", **common
    )
    demo_prompts = [c.kwargs["user_prompt"] for c in demo.generate_root_cause.await_args_list]
    assert len(demo_prompts) == 2
    assert all("Kurum adı" not in prompt for prompt in demo_prompts)
    judge_session.get.assert_not_awaited()

    tenant = _mock_provider(payload={"verdicts": [{"i": 1, "relevant": True}]})
    await judge_tweet_relevance(judge_session, UUID(int=2), provider=tenant, **common)
    tenant_prompts = [c.kwargs["user_prompt"] for c in tenant.generate_root_cause.await_args_list]
    assert ["Kurum adı: İmga Trial (public demo)" in prompt for prompt in tenant_prompts] == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("trial_mode", "first", "second", "limits", "succeeds"),
    [
        (
            True,
            LLMTokenLimitError("kesildi"),
            ({"include": ["marka"], "exclude": []}, None),
            [4096, 8192],
            True,
        ),
        (True, LLMTokenLimitError("kesildi"), LLMTokenLimitError("kesildi"), [4096, 8192], False),
        (True, LLMError("finish_reason=length"), None, [4096], False),
        (
            False,
            LLMTokenLimitError("kesildi"),
            ({"include": ["marka"], "exclude": []}, None),
            [4096, 8192],
            True,
        ),
    ],
)
async def test_plan_output_retry(
    judge_session: AsyncMock,
    trial_mode: bool,
    first: Exception,
    second: object,
    limits: list[int],
    succeeds: bool,
) -> None:
    provider = _mock_provider(side_effect=[first, second])
    plan = plan_brand_search(
        judge_session,
        UUID(int=2),
        brand="marka",
        handle=None,
        actor_user_id=None,
        provider=provider,
        trial_mode=trial_mode,
    )
    if succeeds:
        assert (await plan).include == ["marka"]
    else:
        with pytest.raises(BrandPlanError):
            await plan
    assert [
        c.kwargs["max_output_tokens"] for c in provider.generate_root_cause.await_args_list
    ] == limits


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [{"include": 9, "exclude": []}, {"include": ["marka"], "exclude": "şarkı"}, {"include": [42]}],
)
async def test_trial_plan_rejects_malformed_terms_and_audits_failure(
    judge_session: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
    payload: dict[str, object],
) -> None:
    audit = AsyncMock()
    monkeypatch.setattr(twitter_brand_service, "_record_audit", audit)
    with pytest.raises(BrandPlanError) as error:
        await plan_brand_search(
            judge_session,
            UUID(int=2),
            brand="marka",
            handle=None,
            actor_user_id=None,
            provider=_mock_provider(payload=payload),
            trial_mode=True,
        )
    assert error.value.error_type == "parse_error"
    audit.assert_awaited_once()
    assert audit.await_args_list[0].args[2].error_type == "parse_error"


# --- servis ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_brand_search_writes_audit_row(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", "sk-or-platform")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "z-ai/glm-5.2")
    provider = _mock_provider(
        payload={
            "brand_summary": "Karaca züccaciye ve ev tekstili markası.",
            "include": ["karaca tencere", "@karacaonline"],
            "exclude": ["cem karaca"],
            "handle": "karacaonline",
            "bare_name_ambiguous": True,
        }
    )
    async with admin_session.begin():
        await _bind(admin_session, tid)
        plan = await plan_brand_search(
            admin_session,
            tid,
            brand="Karaca",
            handle=None,
            actor_user_id=None,
            provider=provider,
        )
    assert plan.include == ["karaca tencere", "@karacaonline"]
    assert plan.exclude == ["cem karaca"]
    assert plan.handle == "karacaonline"
    kwargs = provider.generate_root_cause.await_args.kwargs
    assert kwargs["model_name"] == "z-ai/glm-5.2"
    assert kwargs["max_output_tokens"] == 4096
    assert 'Marka / arama adı: "Karaca"' in kwargs["user_prompt"]

    async with admin_session.begin():
        await _bind(admin_session, tid)
        rows = (
            (
                await admin_session.execute(
                    select(LlmCallAudit).where(
                        LlmCallAudit.tenant_id == tid,
                        LlmCallAudit.call_type == "twitter_keywords",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].success is True
    assert rows[0].model_provider == "openrouter"


@pytest.mark.asyncio
async def test_plan_brand_search_raises_without_keys(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    monkeypatch.delenv("IMGA_PLATFORM_LLM_KEY", raising=False)
    # pytest.raises transaction'ın İÇİNDE (test_onboarding deseni): istisna
    # begin()'den dışarı sızarsa rollback + expire → teardown MissingGreenlet.
    async with admin_session.begin():
        await _bind(admin_session, tid)
        with pytest.raises(NoCredentialsError):
            await plan_brand_search(
                admin_session,
                tid,
                brand="Karaca",
                handle=None,
                actor_user_id=None,
                provider=_mock_provider(payload={"include": ["karaca"], "exclude": []}),
            )


@pytest.mark.asyncio
async def test_plan_brand_search_llm_failure_is_brand_plan_error_and_audited(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", "sk-or-platform")
    provider = _mock_provider(side_effect=LLMProviderError("boom"))
    # Başarısızlık denetim satırı istisnadan ÖNCE yazılır; transaction
    # commit etsin diye pytest.raises içeride (route da aynı şekilde
    # BrandPlanError'ı transaction içinde yakalar).
    async with admin_session.begin():
        await _bind(admin_session, tid)
        with pytest.raises(BrandPlanError):
            await plan_brand_search(
                admin_session,
                tid,
                brand="Karaca",
                handle=None,
                actor_user_id=None,
                provider=provider,
            )
    async with admin_session.begin():
        await _bind(admin_session, tid)
        rows = (
            (
                await admin_session.execute(
                    select(LlmCallAudit).where(
                        LlmCallAudit.tenant_id == tid,
                        LlmCallAudit.call_type == "twitter_keywords",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1 and rows[0].success is False


@pytest.mark.asyncio
async def test_judge_batches_concurrently_and_fails_open_per_batch(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, tid, _ = semi_auto_tenant
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", "sk-or-platform")
    tweets = [f"gönderi {i}" for i in range(1, 8)]  # 3 parti (3+3+1)
    seen_prompts: list[str] = []

    async def fake_generate(**kwargs: Any) -> tuple[dict[str, Any], dict[str, int] | None]:
        prompt = kwargs["user_prompt"]
        seen_prompts.append(prompt)
        await asyncio.sleep(0)
        if "4. gönderi 4" in prompt:
            raise LLMProviderError("parti 2 çöktü")
        if "1. gönderi 1" in prompt:
            return {"verdicts": [{"i": 1, "relevant": False}, {"i": 3, "relevant": False}]}, None
        return {"verdicts": [{"i": 7, "relevant": False}]}, {"input": 3, "output": 1}

    provider = _mock_provider()
    provider.generate_root_cause = AsyncMock(side_effect=fake_generate)

    async with admin_session.begin():
        await _bind(admin_session, tid)
        verdict = await judge_tweet_relevance(
            admin_session,
            tid,
            brand="karaca",
            brand_summary="Ev eşyası markası.",
            include=["karaca"],
            exclude=["cem karaca"],
            handle="karacaonline",
            tweets=tweets,
            actor_user_id=None,
            provider=provider,
            batch_size=3,
            concurrency=2,
        )
    # parti 1: 1 ve 3 elendi; parti 2 hata → hepsi tutuldu; parti 3: 7 elendi
    assert verdict.relevant == [False, True, False, True, True, True, False]
    assert verdict.batches == 3
    assert verdict.failed_batches == 1
    assert verdict.dropped == 3
    assert all(
        c.kwargs["max_output_tokens"] == 4096 for c in provider.generate_root_cause.await_args_list
    )
    assert any("Marka özeti: Ev eşyası markası." in p for p in seen_prompts)
    assert any("Resmi X hesabı: @karacaonline" in p for p in seen_prompts)

    async with admin_session.begin():
        await _bind(admin_session, tid)
        rows = (
            (
                await admin_session.execute(
                    select(LlmCallAudit).where(
                        LlmCallAudit.tenant_id == tid,
                        LlmCallAudit.call_type == "twitter_relevance",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 3
    assert sorted(r.success for r in rows) == [False, True, True]


@pytest.mark.asyncio
async def test_judge_empty_input_is_noop(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    _, tid, _ = semi_auto_tenant
    async with admin_session.begin():
        await _bind(admin_session, tid)
        verdict = await judge_tweet_relevance(
            admin_session,
            tid,
            brand="x",
            brand_summary=None,
            include=[],
            exclude=[],
            handle=None,
            tweets=[],
            actor_user_id=None,
            provider=_mock_provider(),
        )
    assert verdict.relevant == [] and verdict.batches == 0
