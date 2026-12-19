"""End-to-end pipeline tests with the category classifier wired in."""

from __future__ import annotations

import asyncio

import pytest

from imga_core import (
    AnalysisPipeline,
    AnalyzerPrediction,
    HybridClassifier,
    KeywordCategoryClassifier,
    SentimentAnalyzer,
)
from imga_core.classifiers.hybrid import CIRCUIT_BREAKER_FAIL_THRESHOLD
from imga_core.llm.base import LLMProvider, LLMProviderError
from imga_core.models import LLMClassificationResult


class _StubAnalyzer(SentimentAnalyzer):
    """Returns NÖTR/0.0 — sentiment side stays neutral so category logic is the focus."""

    def analyze_batch(self, texts: list[str]) -> list[AnalyzerPrediction]:
        return [AnalyzerPrediction(label="NÖTR", score=0.0) for _ in texts]


# --- No classifier configured -------------------------------------------


def test_no_classifier_means_categorization_is_none() -> None:
    p = AnalysisPipeline(analyzer=_StubAnalyzer())
    r = p.analyze("Kargom gelmedi")
    assert r.categorization is None


# --- Keyword-only classifier --------------------------------------------


def test_keyword_classifier_attaches_categorization() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    r = p.analyze("Kargom gelmedi, kuryem ulaşmadı")
    assert r.categorization is not None
    assert r.categorization.primary == "kargo"
    assert r.categorization.method == "keyword"
    assert "kargo" in r.categorization.primary_matched_keywords


def test_keyword_classifier_belirsiz_for_unrelated_text() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    r = p.analyze("Merhaba bugün hava güzel")
    assert r.categorization is not None
    assert r.categorization.primary == "belirsiz"
    assert r.categorization.requires_manual_review is True


def test_categorization_runs_alongside_sentiment_overrides() -> None:
    """Critical sentiment override + iade categorization must coexist."""
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    r = p.analyze("Polis çağırdım, hırsızlık yaptınız, iade istiyorum, iade kargosu")
    # Sentiment side: critical override fires
    assert r.sentiment_label == "NEGATIF"
    assert any(o.layer == "critical" for o in r.overrides_applied)
    # Category side: iade wins (more matches than 'belirsiz')
    assert r.categorization is not None
    assert r.categorization.primary == "iade"


# --- Hybrid classifier with fake LLM ------------------------------------


class _FakeLLM(LLMProvider):
    def classify(self, text: str, available_categories: list[str]) -> LLMClassificationResult:
        return LLMClassificationResult(
            primary="teknik_destek",
            confidence=0.9,
            reasoning="Site bug",
            provider="gemini",
            model="m",
        )

    def health_check(self) -> bool:
        return True


def test_hybrid_classifier_routes_to_llm_on_low_confidence() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=HybridClassifier(
            keyword_classifier=KeywordCategoryClassifier(),
            llm_provider=_FakeLLM(),
            confidence_threshold=0.7,
        ),
    )
    # Single 'kargo' hit -> conf 0.2 -> LLM kicks in -> teknik_destek
    r = p.analyze("kargo bir gariplik var")
    assert r.categorization is not None
    assert r.categorization.method == "ensemble"
    assert r.categorization.primary == "teknik_destek"


# --- Batch ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_tenant_selections_share_the_open_breaker() -> None:
    class FailingProvider(_FakeLLM):
        calls = 0

        async def classify_async(
            self, text: str, available_categories: list[str]
        ) -> LLMClassificationResult:
            self.calls += 1
            raise LLMProviderError("outage")

    provider = FailingProvider()
    classifier = HybridClassifier(KeywordCategoryClassifier(), provider, llm_concurrency=1)
    pipeline = AnalysisPipeline(analyzer=_StubAnalyzer(), classifier=classifier)
    await pipeline.analyze_batch_async(
        ["Merhaba"] * CIRCUIT_BREAKER_FAIL_THRESHOLD, available_categories=["kargo", "diger"]
    )
    assert provider.calls == CIRCUIT_BREAKER_FAIL_THRESHOLD
    (result,) = await pipeline.analyze_batch_async(
        ["Merhaba"], available_categories=["iade", "diger"]
    )
    assert provider.calls == CIRCUIT_BREAKER_FAIL_THRESHOLD
    assert result.categorization is not None and result.categorization.requires_manual_review


@pytest.mark.asyncio
async def test_concurrent_selections_share_configured_limit_and_keep_own_categories() -> None:
    class CountingProvider(_FakeLLM):
        active = 0
        peak = 0

        async def classify_async(
            self, text: str, available_categories: list[str]
        ) -> LLMClassificationResult:
            self.active += 1
            self.peak = max(self.peak, self.active)
            await asyncio.sleep(0)
            self.active -= 1
            return self.classify(text, available_categories).model_copy(
                update={"primary": available_categories[0]}
            )

    provider = CountingProvider()
    classifier = HybridClassifier(
        KeywordCategoryClassifier(), provider, available_categories=["original"], llm_concurrency=2
    )
    pipeline = AnalysisPipeline(analyzer=_StubAnalyzer(), classifier=classifier)
    batches = await asyncio.gather(
        pipeline.analyze_batch_async(["Merhaba"] * 3, available_categories=["custom_a", "diger"]),
        pipeline.analyze_batch_async(["Merhaba"] * 3, available_categories=["custom_b", "diger"]),
    )
    assert provider.peak == 2
    for rows, code in zip(batches, ("custom_a", "custom_b"), strict=True):
        assert [row.categorization.primary for row in rows if row.categorization] == [code] * 3
        assert all(row.genuine_question is None and row.employee_voice is False for row in rows)
    (unscoped,) = await pipeline.analyze_batch_async(["Merhaba"])
    assert unscoped.categorization is not None and unscoped.categorization.primary == "original"


@pytest.mark.asyncio
@pytest.mark.parametrize("hybrid", [True, False])
async def test_keyword_selection_does_not_mutate_the_pipeline(hybrid: bool) -> None:
    keyword = KeywordCategoryClassifier(normalization_divisor=1.0)
    pipeline = AnalysisPipeline(
        analyzer=_StubAnalyzer(), classifier=HybridClassifier(keyword) if hybrid else keyword
    )
    (scoped,) = await pipeline.analyze_batch_async(
        ["Kargo gelmedi, iade istiyorum"], available_categories=["iade", "diger"]
    )
    assert scoped.categorization is not None
    assert scoped.categorization.primary == "iade"
    assert scoped.categorization.primary_confidence == 1.0
    assert not scoped.categorization.secondaries
    (unscoped,) = await pipeline.analyze_batch_async(["Kargo gelmedi"])
    assert unscoped.categorization is not None and unscoped.categorization.primary == "kargo"


def test_batch_classifies_each_text() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    texts = [
        "kargo gelmedi",
        "iade istiyorum, iade kargosu",
        "merhaba",
    ]
    results = p.analyze_batch(texts)
    assert len(results) == 3
    assert results[0].categorization is not None
    assert results[0].categorization.primary == "kargo"
    assert results[1].categorization is not None
    assert results[1].categorization.primary == "iade"
    assert results[2].categorization is not None
    assert results[2].categorization.primary == "belirsiz"


def test_empty_batch_returns_empty() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    assert p.analyze_batch([]) == []


# --- Result schema -------------------------------------------------------


def test_result_serializes_categorization_to_json() -> None:
    p = AnalysisPipeline(
        analyzer=_StubAnalyzer(),
        classifier=KeywordCategoryClassifier(),
    )
    r = p.analyze("kargo gelmedi")
    payload = r.model_dump_json()
    assert '"categorization"' in payload
    assert '"primary":"kargo"' in payload
    assert '"method":"keyword"' in payload
