"""End-to-end analysis pipeline: orchestrates overrides + BERT + post-processing."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, cast

from imga_core.analyzers.base import AnalyzerPrediction, SentimentAnalyzer
from imga_core.classifiers.base import CategoryClassifier
from imga_core.classifiers.hybrid import HybridClassifier
from imga_core.classifiers.keyword import KeywordCategoryClassifier
from imga_core.config import (
    LABEL_NEGATIVE,
    LABEL_NEUTRAL,
    LABEL_POSITIVE,
    SENTIMENT_NEGATIVE_THRESHOLD,
    SENTIMENT_POSITIVE_THRESHOLD,
)
from imga_core.language_policy import has_arabic_script
from imga_core.llm.unified_classifier import UnifiedBatchStats
from imga_core.models import AnalysisResult, CategoryClassification, OverrideHit, SentimentLabel
from imga_core.overrides import (
    KnowledgeBase,
    SLAParams,
    apply_critical_override,
    apply_sla_override,
    apply_tier1_override,
    apply_tier2_fallback,
)
from imga_core.perspectives import (
    classify_company_perspective,
    classify_customer_perspective,
)
from imga_core.questions import QuestionDecision, is_question_candidate
from imga_core.rules import RuleEngine
from imga_core.summary import generate_heuristic_summary

if TYPE_CHECKING:
    from imga_core.llm.unified_classifier import (
        FewShotExample,
        GeminiUnifiedEngine,
        PerspectiveOptions,
        UnifiedPrediction,
    )

_logger = logging.getLogger(__name__)


async def _confirm_questions(
    engine: GeminiUnifiedEngine,
    texts: list[str],
    predictions: list[UnifiedPrediction],
    *,
    multilingual: bool,
    deadline: float | None,
    stats_sink: dict[str, int] | None,
) -> list[QuestionDecision]:
    enabled = os.getenv("IMGA_QUESTION_CONFIRM", "true").strip().lower() not in {
        "0",
        "false",
        "off",
    }
    indices = [
        i
        for i, prediction in enumerate(predictions)
        if not multilingual and is_question_candidate(texts[i], prediction.genuine_question)
    ]
    answers: dict[int, bool] = {}
    stats = UnifiedBatchStats()
    if enabled and indices:
        started = time.monotonic()
        try:
            async with asyncio.timeout_at(deadline):
                local = await engine.confirm_questions_async([texts[i] for i in indices], stats)
            answers = {indices[i]: answer for i, answer in local.items()}
        except Exception as exc:
            # The manual request may run out of time after its main pass succeeded.
            stats.failed_calls += 1
            _logger.warning("Keeping main question decisions: %s", type(exc).__name__)
        stats.duration_ms = int((time.monotonic() - started) * 1000)
    if stats_sink is not None:
        stats_sink.update(
            question_candidates=len(indices) if enabled else 0,
            question_answered=len(answers),
            question_calls=stats.calls,
            question_failed_calls=stats.failed_calls,
            question_input_tokens=stats.input_tokens,
            question_output_tokens=stats.output_tokens,
            question_duration_ms=stats.duration_ms,
        )

    candidates = set(indices)
    return [
        QuestionDecision(p.genuine_question, i in candidates, answers.get(i))
        for i, p in enumerate(predictions)
    ]


class AnalysisPipeline:
    """Wire the override layers around a sentiment analyzer.

    Layer order per text:
        1. Knowledge base (exact-match user corrections)
        2. Critical-keyword override
        3. Tier-1 sentiment override
        4. BERT inference (batched across all non-overridden texts)
        5. SLA detection
        6. Tier-2 operational fallback
    Then per-text post-processing: summary, perspectives, risk class.
    """

    def __init__(
        self,
        analyzer: SentimentAnalyzer,
        knowledge_base_path: Path | str | None = None,
        rules_path: Path | str | None = None,
        sla_params: SLAParams | None = None,
        classifier: CategoryClassifier | None = None,
    ) -> None:
        self.analyzer = analyzer
        self.kb = KnowledgeBase(knowledge_base_path) if knowledge_base_path else None
        self.rules = RuleEngine(rules_path) if rules_path else None
        self.sla_params = sla_params or SLAParams()
        self.classifier = classifier

    def analyze(self, text: str) -> AnalysisResult:
        return self.analyze_batch([text])[0]

    async def analyze_batch_unified_async(
        self,
        texts: list[str],
        *,
        engine: GeminiUnifiedEngine,
        available_categories: list[str],
        few_shot: tuple[FewShotExample, ...] = (),
        stats_sink: dict[str, int] | None = None,
        perspective_options: PerspectiveOptions | None = None,
        perspective_sink: list[str | None] | None = None,
        category_descriptions: dict[str, str] | None = None,
        experience_sink: list[str | None] | None = None,
        journey_sink: list[str | None] | None = None,
        question_sink: list[QuestionDecision] | None = None,
        deadline: float | None = None,
    ) -> list[AnalysisResult]:
        """Sprint 11.0 — birleşik LLM yolu: sentiment + kategori tek
        Gemini batch çağrı setinden gelir; BERT ve keyword/LLM-fallback
        classifier hiç çalışmaz.

        Override sözleşmesi klasik yolla birebir: pre-BERT katmanları
        (KB/critical/tier1) LLM'den ÖNCE kararı kilitler; post
        katmanları (SLA/tier2) LLM sentiment'i üstünde aynı kurallarla
        oynar — LLM, BERT'in koltuğuna oturur, mimari değişmez.

        Hata sözleşmesi: motor üretemezse exception BURADAN yükselir;
        çağıran (worker/route) klasik ``analyze_batch_async``'e düşer.
        Few-shot örnekleri tenant düzeltmelerinden gelir — "modelin
        öğrenmesi" bu enjeksiyondur.

        Sprint 13.1 — ``perspective_options`` ana kategori başına alt
        kategori kodlarını prompt'a taşır; ``perspective_sink``
        (``stats_sink`` ile aynı out-param deseni) modelin seçtiği
        alt kategori kodunu satır sırasına göre çağırana geri verir.
        ``AnalysisResult`` genişletilmedi: alt kategori bir DB
        kolonudur, çekirdek analiz sonucunun parçası değil.

        2026-08-10 — ``category_descriptions`` kod tanımlarını motora
        geçirir (prompt rubric'i); ``experience_sink`` de aynı
        out-param deseniyle modelin temas noktası kararını
        ("dijital" | "operasyonel" | None) satır sırasına göre geri
        verir. İkisi de alt kategoriyle aynı gerekçeyle
        ``AnalysisResult``'a girmez.

        2026-10-14 — ``journey_sink`` aynı desenle modelin yolculuk
        aşaması kararını (``imga_core.journey.JOURNEY_STAGES`` | None)
        satır sırasına göre geri verir.

        ``question_sink`` ölçüm için iki turun ayrı kararlarını döndürür.
        Tekil istekte iki tur aynı süre sınırını paylaşır. Yalnız
        ilk turun zaman aşımı klasik yola düşürür.
        """
        n = len(texts)
        if n == 0:
            return []
        normalized = [t if isinstance(t, str) else "" for t in texts]

        mena = getattr(engine, "analysis_profile", "tr") == "mena"
        multilingual_rows = [mena or has_arabic_script(text) for text in normalized]
        pre_overrides: list[OverrideHit | None] = [None] * n
        for i, text in enumerate(normalized):
            if not multilingual_rows[i]:
                pre_overrides[i] = self._pre_bert_lookup(text)

        async with asyncio.timeout_at(deadline):
            predictions, stats = await engine.classify_unified_batch_async(
                normalized,
                available_categories=available_categories,
                few_shot=few_shot,
                perspective_options=perspective_options,
                category_descriptions=category_descriptions,
            )
        questions = await _confirm_questions(
            engine,
            normalized,
            predictions,
            multilingual=any(multilingual_rows),
            deadline=deadline,
            stats_sink=stats_sink,
        )
        if question_sink is not None:
            question_sink[:] = questions
        if perspective_sink is not None:
            perspective_sink.clear()
            perspective_sink.extend(p.perspective_code for p in predictions)
        if experience_sink is not None:
            experience_sink.clear()
            experience_sink.extend(p.experience_type for p in predictions)
        if journey_sink is not None:
            journey_sink.clear()
            journey_sink.extend(p.journey_stage for p in predictions)
        if stats_sink is not None:
            stats_sink["llm_total_input_tokens"] = stats.input_tokens
            stats_sink["llm_total_output_tokens"] = stats.output_tokens
            stats_sink["llm_duration_ms"] = stats.duration_ms
            stats_sink["llm_calls"] = stats.calls
            stats_sink["experience_retry_calls"] = stats.experience_retry_calls
            stats_sink["experience_repaired_rows"] = stats.experience_repaired_rows

        results: list[AnalysisResult] = []
        for i, text in enumerate(normalized):
            unified = predictions[i]
            multilingual = multilingual_rows[i]
            categorization = CategoryClassification(
                primary=unified.category,
                primary_confidence=unified.category_confidence,
                method="llm",
                requires_manual_review=unified.category_confidence < (0.6 if multilingual else 0.3),
            )
            if multilingual:
                results.append(
                    AnalysisResult(
                        text=text,
                        analysis_profile="mena",
                        analysis_language=unified.language,
                        employee_voice=_employee_complaint(
                            unified.employee_voice, unified.sentiment_label
                        ),
                        genuine_question=unified.genuine_question,
                        sentiment_label=cast(SentimentLabel, unified.sentiment_label),
                        sentiment_score=unified.sentiment_score,
                        categorization=categorization,
                    )
                )
                continue
            results.append(
                self._build_result(
                    text,
                    pre_overrides[i],
                    AnalyzerPrediction(
                        label=unified.sentiment_label,
                        score=unified.sentiment_score,
                    ),
                    categorization,
                    employee_voice=unified.employee_voice,
                    genuine_question=questions[i].genuine_question,
                )
            )
        return results

    async def analyze_batch_async(
        self,
        texts: list[str],
        *,
        classifier: CategoryClassifier | None = None,
        available_categories: list[str] | None = None,
        classifier_stats_sink: dict[str, int] | None = None,
    ) -> list[AnalysisResult]:
        """Sprint 9.0.5-A B2 — async variant that runs BERT inference
        and category classification in parallel.

        The two are independent (they both read ``normalized`` and
        produce disjoint outputs), so dispatching each to a thread
        via ``asyncio.to_thread`` and gathering halves the wall-clock
        for the slow steps. The pre-BERT and post-BERT passes stay
        in the calling task — they're cheap dict ops.

        Sync ``analyze_batch`` stays for legacy callers (Streamlit
        dashboard, simple scripts). The batch worker uses this async
        variant after Sprint 9.0.5-A so the event loop is also
        available to peer chunks while BERT runs in its thread.

        Sprint 9.0.5-A R5 — optional ``classifier`` override. When
        non-None, takes precedence over ``self.classifier`` for the
        duration of this call. Used by the batch worker to inject a
        per-tenant ``HybridClassifier`` whose ``RotatingGeminiProvider``
        carries the active rows from ``tenant_llm_credentials`` so
        rotation kicks in transparently as more keys land. ``None``
        keeps the legacy (lifespan-built) classifier on the pipeline.
        """
        n = len(texts)
        if n == 0:
            return []

        normalized = [t if isinstance(t, str) else "" for t in texts]
        active_classifier = classifier if classifier is not None else self.classifier
        if available_categories is not None and isinstance(
            active_classifier, KeywordCategoryClassifier
        ):
            active_classifier = active_classifier.for_categories(available_categories)

        pre_overrides: list[OverrideHit | None] = [None] * n
        bert_indices: list[int] = []
        for i, text in enumerate(normalized):
            hit = self._pre_bert_lookup(text)
            if hit is not None:
                pre_overrides[i] = hit
            else:
                bert_indices.append(i)

        async def _run_bert() -> dict[int, AnalyzerPrediction]:
            if not bert_indices:
                return {}
            batch_inputs = [normalized[i] for i in bert_indices]
            preds = await asyncio.to_thread(self.analyzer.analyze_batch, batch_inputs)
            return dict(zip(bert_indices, preds, strict=True))

        async def _run_classifier() -> list[CategoryClassification | None]:
            if active_classifier is None:
                return [None] * n
            # Sprint 9.0.5-A R4 — prefer classify_batch_async when the
            # classifier exposes it. HybridClassifier's async path
            # parallelises the LLM fallback (8-way bounded) which was
            # the dominant wall-clock cost on Gemini-bound batches
            # (98-row test went 161s -> ~25s). Keyword-only and
            # other classifiers fall through to the sync path via
            # to_thread (unchanged from R1's analyze_batch_async).
            async_batch = getattr(active_classifier, "classify_batch_async", None)
            if async_batch is not None and asyncio.iscoroutinefunction(async_batch):
                # Sprint 9.5.5 A — classify_batch_async now returns
                # BatchClassificationResult (a dataclass envelope
                # around the classifications list + LLM token/duration
                # aggregates). Other classifiers' classify_batch + the
                # sync fallback still return a bare list. The pipeline
                # keeps its own return contract (``list[AnalysisResult]``)
                # backward-compat, but forwards the LLM aggregates via
                # the optional ``classifier_stats_sink`` out-param so
                # the batch worker's audit row can record real token
                # usage + duration instead of 0/NULL. None on the sink
                # means the caller didn't ask for the stats (e.g. the
                # /analyze single-review route).
                if available_categories is not None and isinstance(
                    active_classifier, HybridClassifier
                ):
                    result = await active_classifier.classify_batch_async(
                        normalized, available_categories=available_categories
                    )
                else:
                    result = await async_batch(normalized)
                if classifier_stats_sink is not None:
                    classifier_stats_sink["llm_total_input_tokens"] = result.llm_total_input_tokens
                    classifier_stats_sink["llm_total_output_tokens"] = (
                        result.llm_total_output_tokens
                    )
                    classifier_stats_sink["llm_duration_ms"] = result.llm_duration_ms
                return list(result.classifications)
            sync_result = await asyncio.to_thread(active_classifier.classify_batch, normalized)
            return list(sync_result)

        bert_predictions, categorizations = await asyncio.gather(_run_bert(), _run_classifier())

        results: list[AnalysisResult] = []
        for i, text in enumerate(normalized):
            results.append(
                self._build_result(
                    text,
                    pre_overrides[i],
                    bert_predictions.get(i),
                    categorizations[i],
                )
            )
        return results

    def analyze_batch(self, texts: list[str]) -> list[AnalysisResult]:
        n = len(texts)
        if n == 0:
            return []

        normalized = [t if isinstance(t, str) else "" for t in texts]

        pre_overrides: list[OverrideHit | None] = [None] * n
        bert_indices: list[int] = []

        # --- pre-BERT pass: KB -> critical -> tier1 ---
        for i, text in enumerate(normalized):
            hit = self._pre_bert_lookup(text)
            if hit is not None:
                pre_overrides[i] = hit
            else:
                bert_indices.append(i)

        # --- BERT batch ---
        bert_predictions: dict[int, AnalyzerPrediction] = {}
        if bert_indices:
            batch_inputs = [normalized[i] for i in bert_indices]
            preds = self.analyzer.analyze_batch(batch_inputs)
            for idx, pred in zip(bert_indices, preds, strict=True):
                bert_predictions[idx] = pred

        # --- category classification (batched, parallel to sentiment) ---
        categorizations: list[CategoryClassification | None]
        if self.classifier is not None:
            categorizations = list(self.classifier.classify_batch(normalized))
        else:
            categorizations = [None] * n

        # --- assemble final results with post-BERT layers ---
        results: list[AnalysisResult] = []
        for i, text in enumerate(normalized):
            results.append(
                self._build_result(
                    text,
                    pre_overrides[i],
                    bert_predictions.get(i),
                    categorizations[i],
                )
            )
        return results

    # -- internals ----------------------------------------------------------

    def _pre_bert_lookup(self, text: str) -> OverrideHit | None:
        if self.kb is not None:
            hit = self.kb.lookup(text)
            if hit is not None:
                return hit
        if (hit := apply_critical_override(text)) is not None:
            return hit
        if (hit := apply_tier1_override(text)) is not None:
            return hit
        return None

    def _build_result(
        self,
        text: str,
        pre_hit: OverrideHit | None,
        bert_pred: AnalyzerPrediction | None,
        categorization: CategoryClassification | None,
        *,
        employee_voice: bool | None = None,
        genuine_question: bool | None = None,
    ) -> AnalysisResult:
        overrides: list[OverrideHit] = []
        score: float
        label: str
        sla_detail: str | None = None

        if pre_hit is not None:
            overrides.append(pre_hit)
            score = pre_hit.score
            label = _label_from_score(score)
        elif bert_pred is not None:
            score = bert_pred.score
            label = bert_pred.label
        else:
            score = 0.0
            label = LABEL_NEUTRAL

        # Post-BERT layers fire only when the result came from BERT (not a
        # hard pre-override). This matches legacy behavior at app.py:404-446.
        if pre_hit is None and bert_pred is not None:
            sla_hit = apply_sla_override(text, self.sla_params)
            if sla_hit is not None:
                overrides.append(sla_hit)
                score = sla_hit.score
                label = _label_from_score(score)
                sla_detail = sla_hit.detail

            if sla_hit is None:
                t2_hit = apply_tier2_fallback(text, score)
                if t2_hit is not None:
                    overrides.append(t2_hit)
                    score = t2_hit.score
                    label = _label_from_score(score)

        customer = (
            self.rules.classify_customer(text) if self.rules else None
        ) or classify_customer_perspective(text)
        company = (
            self.rules.classify_company(text) if self.rules else None
        ) or classify_company_perspective(text)

        if categorization and categorization.llm_result:
            employee_voice = categorization.llm_result.employee_voice
            genuine_question = categorization.llm_result.genuine_question
        return AnalysisResult(
            text=text,
            employee_voice=_employee_complaint(employee_voice, label),
            genuine_question=genuine_question,
            sentiment_label=label,  # type: ignore[arg-type]
            sentiment_score=score,
            overrides_applied=overrides,
            summary=generate_heuristic_summary(text) or None,
            customer_perspective=customer,
            company_perspective=company,
            risk_class=label,  # type: ignore[arg-type]
            sla_detected=sla_detail,
            categorization=categorization,
        )


def _employee_complaint(voice: bool | None, label: str) -> bool | None:
    """Only a negative message counts as employee feedback. Measured on the gold
    set: neutral business correspondence written in a staff-like voice was
    flagged, which would silently take customer messages out of the analysis."""
    return voice if not voice else label == LABEL_NEGATIVE


def _label_from_score(score: float) -> str:
    if score < SENTIMENT_NEGATIVE_THRESHOLD:
        return LABEL_NEGATIVE
    if score > SENTIMENT_POSITIVE_THRESHOLD:
        return LABEL_POSITIVE
    return LABEL_NEUTRAL
