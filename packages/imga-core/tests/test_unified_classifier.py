"""Sprint 11.0 — GeminiUnifiedEngine + pipeline unified yolu testleri.

Ağ yok: motorun ``_generate_sync``'i monkeypatch'lenir. Kapsam:
  * alt-batch bölme + sıra korunumu + eksik index'in nötr/belirsiz
    ile doldurulması
  * few-shot örneklerinin prompt'a girmesi
  * SDK hata eşlemesi (429 → RateLimitError → rotasyon)
  * pipeline.analyze_batch_unified_async: pre-override (critical)
    LLM kararını ezer; kategori unified'dan akar
"""

from __future__ import annotations

import json
import logging
from typing import Never
from unittest.mock import Mock

import httpx
import pytest

from imga_core.analyzers.base import SentimentAnalyzer
from imga_core.language_policy import MENA_DIRECTIVE
from imga_core.llm.base import LLMProviderError
from imga_core.llm.errors import AllKeysExhaustedError, InvalidKeyError, RateLimitError
from imga_core.llm.gemini import GeminiProvider
from imga_core.llm.key_rotation import GeminiKey
from imga_core.llm.openrouter import OpenRouterProvider
from imga_core.llm.unified_classifier import (
    FewShotExample,
    GeminiUnifiedEngine,
    PerspectiveOptions,
    UnifiedBatchStats,
    UnifiedPrediction,
    _build_prompt,
    _map_sdk_error,
)
from imga_core.pipeline import AnalysisPipeline


def _keys() -> list[GeminiKey]:
    return [GeminiKey(id="k1", value="secret-1", label="test-key", priority=1)]


def test_response_instruction_asks_for_experience_before_voice_and_question() -> None:
    # Measured on the gold set: asking for "w" and "q" ahead of the optional
    # fields made the model drop "e" on more than half of the rows.
    prompt = _build_prompt(["Kargom gelmedi"], ["kargo"], ())
    instruction = prompt[prompt.rindex("JSON dizisi döndür") :]
    optional = instruction.index('uygunsa "p" (alt kategori), "e" (deneyim: dijital|operasyonel)')
    assert optional < instruction.index('"w" ve "q"')
    assert 'taşımalı, uygunsa "p"' in instruction


def test_build_prompt_includes_few_shot_and_categories() -> None:
    prompt = _build_prompt(
        ["Kargo gecikti", "Harika ürün"],
        ["kargo", "urun_kalitesi", "belirsiz"],
        (
            FewShotExample(
                text="Paket 10 gündür yolda",
                sentiment_label="NEGATIF",
                category="kargo",
                reason="SLA aşımı",
            ),
        ),
    )
    assert "kargo, urun_kalitesi, diger, belirsiz" in prompt
    assert "Paket 10 gündür yolda" in prompt
    assert "İNSAN DÜZELTMELERİ" in prompt
    assert "0: Kargo gecikti" in prompt
    assert "1: Harika ürün" in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gemini", "openrouter"])
async def test_engine_preserves_order_and_fills_missing(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="test-model", provider=provider, call_batch_size=2
    )

    def fake_generate(
        api_key: str,
        prompt: str,
        chunk: list[str],
        categories: list[str],
        stats: UnifiedBatchStats,
        *_options: object,
    ) -> dict[int, UnifiedPrediction]:
        stats.calls += 1
        out = {}
        for i, text in enumerate(chunk):
            if "atla" in text and len(chunk) > 1:
                continue  # model bu index'i atladı
            negative = "kötü" in text
            out[i] = UnifiedPrediction(
                sentiment_label="NEGATIF" if negative else "POZITIF",
                sentiment_score=-0.8 if negative else 0.8,
                category="kargo",
                category_confidence=0.9,
            )
        return out

    monkeypatch.setattr(engine, "_generate_sync", fake_generate)

    texts = ["kötü bir deneyim", "harika", "atla beni", "kötü paket"]
    predictions, stats = await engine.classify_unified_batch_async(
        texts, available_categories=["kargo", "belirsiz"]
    )
    assert len(predictions) == 4
    assert predictions[0].sentiment_label == "NEGATIF"
    assert predictions[1].sentiment_label == "POZITIF"
    if provider == "openrouter":
        assert predictions[2] == UnifiedPrediction("POZITIF", 0.8, "kargo", 0.9)
        assert stats.calls == 3
    else:
        assert predictions[2] == UnifiedPrediction("NÖTR", 0.0, "belirsiz", 0.0)
        assert stats.calls == 2
    assert predictions[3].sentiment_label == "NEGATIF"


def _rows_json(*rows: tuple[int, str], language: str | None = None) -> str:
    return json.dumps(
        [
            {"i": i, "s": "POZITIF", "sc": 0.8, "c": category, "cc": 0.9, "l": language}
            for i, category in rows
        ]
    )


def _row_response(*rows: tuple[int, str], language: str | None = None) -> dict[str, object]:
    return _openrouter_body(_rows_json(*rows, language=language), "stop")


def _sent_prompts(post: Mock) -> list[str]:
    return [call.kwargs["json"]["messages"][0]["content"] for call in post.call_args_list]


def _classifier_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "imga_core.llm.unified_classifier" and record.levelno == logging.WARNING
    ]


@pytest.mark.asyncio
async def test_openrouter_latin_reasks_only_missing_rows_in_order(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=3, concurrency=1
    )
    texts = ["sample-a", "sample-b", "sample-c", "sample-d"]
    categories = ["a", "b", "c", "d"]
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((1, "b")),
        _row_response((0, "d")),
        _row_response((1, "c"), (0, "a")),
    )

    predictions, _ = await engine.classify_unified_batch_async(
        texts, available_categories=categories
    )

    assert _sent_prompts(post) == [
        _build_prompt(chunk, categories, ())
        for chunk in (texts[:3], texts[3:], [texts[0], texts[2]])
    ]
    assert predictions == [
        UnifiedPrediction("POZITIF", 0.8, category, 0.9, employee_voice=False)
        for category in categories
    ]
    assert _classifier_warnings(caplog) == [
        "unified classification re-ask round=1 missing_rows=2 total_rows=4"
    ]


@pytest.mark.asyncio
async def test_openrouter_latin_fills_rows_after_two_reasks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(_keys(), model_name="m", provider="openrouter")
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((0, "a")),
        _row_response((0, "b")),
        _row_response((0, "c")),
        _openrouter_body('[{"i":0,"e":"dijital"}]', "stop"),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    predictions, _ = await engine.classify_unified_batch_async(
        ["sample-a", "sample-b", "sample-c", "sample-d", "sample-e"],
        available_categories=["a", "b", "c"],
    )

    assert post.call_count == 4
    assert _sent_prompts(post)[-1] == _build_prompt(["sample-a"], ["a", "b", "c"], ())
    assert predictions[0].experience_type == "dijital"
    assert [row.category for row in predictions[:3]] == ["a", "b", "c"]
    assert predictions[3:] == [UnifiedPrediction("NÖTR", 0.0, "belirsiz", 0.0)] * 2
    assert _classifier_warnings(caplog) == [
        "unified classification re-ask round=1 missing_rows=4 total_rows=5",
        "unified classification re-ask round=2 missing_rows=3 total_rows=5",
        "unified classification filled rows=2 total_rows=5 with the neutral fallback",
    ]


@pytest.mark.asyncio
async def test_openrouter_latin_failed_reask_keeps_received_rows(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=3, concurrency=1
    )
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((0, "a")),
        _row_response((0, "d")),
        _row_response((0, "b"), (1, "c"), (2, "e")),
        _row_response(),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    predictions, _ = await engine.classify_unified_batch_async(
        ["sample-a", "sample-b", "sample-c", "sample-d", "sample-e", "sample-f"],
        available_categories=["a", "b", "c", "d", "e"],
    )

    assert post.call_count == 4
    assert [row.category for row in predictions[:-1]] == ["a", "b", "c", "d", "e"]
    assert predictions[-1] == UnifiedPrediction("NÖTR", 0.0, "belirsiz", 0.0)
    assert _classifier_warnings(caplog) == [
        "unified classification re-ask round=1 missing_rows=4 total_rows=6",
        "unified classification re-ask round=1 failed error=AllKeysExhaustedError",
        "unified classification filled rows=1 total_rows=6 with the neutral fallback",
    ]


@pytest.mark.asyncio
async def test_openrouter_latin_initial_failure_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = GeminiUnifiedEngine(_keys(), model_name="m", provider="openrouter")
    post = _mock_openrouter_posts(monkeypatch, _row_response())
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    with pytest.raises(AllKeysExhaustedError) as exc:
        await engine.classify_unified_batch_async(["sample-a"], available_categories=["a"])

    assert isinstance(exc.value.__cause__, LLMProviderError)
    assert str(exc.value.__cause__) == "Gemini unified response contained no usable entries"
    assert post.call_count == 1


@pytest.mark.asyncio
async def test_gemini_latin_fills_missing_row_without_reask(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="gemini", call_batch_size=2, concurrency=1
    )
    texts = ["sample-a", "sample-b", "sample-c"]
    categories = ["a", "c"]
    raw = Mock(side_effect=[_rows_json((0, "a")), _rows_json((0, "c"))])
    monkeypatch.setattr(engine, "_generate_raw_gemini", raw)
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    predictions, _ = await engine.classify_unified_batch_async(
        texts, available_categories=categories
    )

    assert [call.args[1] for call in raw.call_args_list] == [
        _build_prompt(chunk, categories, ()) for chunk in (texts[:2], texts[2:])
    ]
    assert predictions == [
        UnifiedPrediction("POZITIF", 0.8, "a", 0.9, employee_voice=False),
        UnifiedPrediction("NÖTR", 0.0, "belirsiz", 0.0),
        UnifiedPrediction("POZITIF", 0.8, "c", 0.9, employee_voice=False),
    ]
    assert _classifier_warnings(caplog) == [
        "unified classification filled rows=1 total_rows=3 with the neutral fallback"
    ]


@pytest.mark.asyncio
async def test_mixed_batch_latin_subcall_and_reask_use_tr_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=2, concurrency=1
    )
    texts = ["x" * 6001, "sample-b", "نص ج"]
    categories = ["a", "b", "c"]
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((1, "b")),
        _row_response((0, "c"), language="ar"),
        _row_response((0, "a")),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    predictions, stats = await engine.classify_unified_batch_async(
        texts, available_categories=categories
    )

    assert [row.category for row in predictions] == categories
    prompts = _sent_prompts(post)
    assert [MENA_DIRECTIVE in prompt for prompt in prompts] == [False, True, False]
    assert prompts == [
        _build_prompt(chunk, categories, ()) for chunk in (texts[:2], texts[2:], texts[:1])
    ]
    clipped_row = f"\n0: {texts[0][:600]}\n"
    assert clipped_row in prompts[0] and clipped_row in prompts[2]
    assert stats.calls == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reask_answers", "reasks"),
    [
        ([[(1, "d"), (0, "a")]], [[0, 3]]),
        ([[(0, "a")], [(0, "d")]], [[0, 3], [3]]),
    ],
)
async def test_multilingual_reasks_only_missing_rows_in_order(
    monkeypatch: pytest.MonkeyPatch,
    reask_answers: list[list[tuple[int, str]]],
    reasks: list[list[int]],
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=2, concurrency=1
    )
    texts = ["sample-a", "sample-b", "sample-c", "sample-d", "نص"]
    categories = ["a", "b", "c", "d", "e"]
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((1, "b")),
        _row_response((0, "c")),
        _row_response((0, "e"), language="ar"),
        *(_row_response(*rows) for rows in reask_answers),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    predictions, stats = await engine.classify_unified_batch_async(
        texts, available_categories=categories
    )

    assert [prediction.category for prediction in predictions] == categories
    expected = [texts[:2], texts[2:4], texts[4:]]
    expected.extend([texts[i] for i in indices] for indices in reasks)
    assert _sent_prompts(post) == [_build_prompt(chunk, categories, ()) for chunk in expected]
    assert stats.calls == len(expected)


@pytest.mark.asyncio
async def test_multilingual_omission_after_two_reasks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=4, concurrency=1
    )
    texts = ["sample-a", "sample-b", "sample-c", "sample-d", "نص"]
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((0, "a")),
        _row_response((0, "a"), language="ar"),
        _row_response((0, "a")),
        _row_response((0, "a")),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    with pytest.raises(LLMProviderError, match=r"^MENA classification omitted an input row$"):
        await engine.classify_unified_batch_async(texts, available_categories=["a"])

    assert _sent_prompts(post) == [
        _build_prompt(chunk, ["a"], ()) for chunk in (texts[:4], texts[4:], texts[1:4], texts[2:4])
    ]
    assert _classifier_warnings(caplog) == [
        "unified classification re-ask round=1 missing_rows=3 total_rows=5",
        "unified classification re-ask round=2 missing_rows=2 total_rows=5",
    ]


@pytest.mark.asyncio
async def test_empty_latin_reask_propagates_no_usable_entries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(), model_name="m", provider="openrouter", call_batch_size=2, concurrency=1
    )
    texts = ["sample-a", "sample-b", "نص"]
    post = _mock_openrouter_posts(
        monkeypatch,
        _row_response((1, "a")),
        _row_response((0, "a"), language="ar"),
        _row_response(),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())

    with pytest.raises(AllKeysExhaustedError) as exc:
        await engine.classify_unified_batch_async(texts, available_categories=["a"])

    assert isinstance(exc.value.__cause__, LLMProviderError)
    assert str(exc.value.__cause__) == "Gemini unified response contained no usable entries"
    assert post.call_count == 3


@pytest.mark.asyncio
async def test_arabic_script_omission_retries_the_whole_chunk_through_rotation(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(_keys(), model_name="m", provider="openrouter")
    texts = ["نص", "sample-b"]
    incomplete = _row_response((0, "a"), language="ar")
    post = _mock_openrouter_posts(monkeypatch, incomplete, incomplete)
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", (0.0,))

    with pytest.raises(AllKeysExhaustedError) as exc:
        await engine.classify_unified_batch_async(texts, available_categories=["a"])

    assert isinstance(exc.value.__cause__, LLMProviderError)
    assert str(exc.value.__cause__) == "MENA response omitted input rows"
    assert _sent_prompts(post) == [_build_prompt(texts, ["a"], ())] * 2
    assert any("rotation exhausted" in message for message in caplog.messages)
    assert not any("re-ask" in message for message in caplog.messages)


@pytest.mark.asyncio
async def test_gemini_mixed_batch_does_not_reask_missing_latin_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(),
        model_name="m",
        analysis_profile="tr",
        provider="gemini",
        call_batch_size=2,
        concurrency=1,
    )
    texts = ["sample-a", "sample-b", "نص"]
    raw = Mock(
        side_effect=[
            _rows_json((0, "a")),
            _rows_json((0, "a"), language="ar"),
            _rows_json((0, "a")),
        ]
    )
    monkeypatch.setattr(engine, "_generate_raw_gemini", raw)
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())
    with pytest.raises(LLMProviderError, match=r"^MENA classification omitted an input row$"):
        await engine.classify_unified_batch_async(texts, available_categories=["a"])
    assert [call.args[1] for call in raw.call_args_list] == [
        _build_prompt(chunk, ["a"], ()) for chunk in (texts[:2], texts[2:])
    ]


def test_map_sdk_error_vocabulary() -> None:
    assert isinstance(
        _map_sdk_error(Exception("429 RESOURCE_EXHAUSTED: quota")),
        RateLimitError,
    )
    assert isinstance(
        _map_sdk_error(Exception("API key not valid (401)")),
        InvalidKeyError,
    )
    assert isinstance(
        _map_sdk_error(Exception("503 internal hiccup")),
        LLMProviderError,
    )


class _StubUnifiedEngine:
    """Pipeline testi için sabit cevaplı motor."""

    model_name = "stub"

    async def classify_unified_batch_async(
        self,
        texts: list[str],
        *,
        available_categories: list[str],
        few_shot: tuple[FewShotExample, ...] = (),
        perspective_options: PerspectiveOptions | None = None,
        category_descriptions: dict[str, str] | None = None,
    ) -> tuple[list[UnifiedPrediction], UnifiedBatchStats]:
        predictions = [
            UnifiedPrediction(
                sentiment_label="POZITIF",
                sentiment_score=0.9,
                category="urun_kalitesi",
                category_confidence=0.85,
                perspective_code="product_quality_material",
                employee_voice=True,
                genuine_question=False,
            )
            for _ in texts
        ]
        return predictions, UnifiedBatchStats(calls=1)


class _NeverCalledAnalyzer(SentimentAnalyzer):
    def analyze_batch(self, texts: list[str]) -> Never:  # pragma: no cover — çağrılmamalı
        raise AssertionError("unified yolda BERT çağrılmamalı")


@pytest.mark.asyncio
async def test_pipeline_unified_path_pre_override_wins() -> None:
    pipeline = AnalysisPipeline(analyzer=_NeverCalledAnalyzer())
    stats: dict[str, int] = {}
    results = await pipeline.analyze_batch_unified_async(
        # 'hırsızlık' critical-keyword override'ını tetikler — LLM'in
        # POZITIF kararını ezmeli.
        ["Bu resmen hırsızlık, paramı geri istiyorum", "Çok memnun kaldım"],
        engine=_StubUnifiedEngine(),  # type: ignore[arg-type]
        available_categories=["urun_kalitesi", "belirsiz"],
        stats_sink=stats,
    )
    assert len(results) == 2
    assert results[0].sentiment_label == "NEGATIF"
    assert any(hit.layer == "critical" for hit in results[0].overrides_applied)
    # Kategori her iki satırda da unified'dan akar.
    assert results[0].categorization is not None
    assert results[0].categorization.primary == "urun_kalitesi"
    assert results[0].employee_voice is True
    assert results[0].genuine_question is False
    assert "employee_voice" not in results[0].model_dump()
    assert results[1].sentiment_label == "POZITIF"
    assert stats["llm_calls"] == 1


# --- Sprint 13.1 — alt kategori (p) alanı --------------------------------


_OPTIONS = {
    "kargo": [
        ("shipment_not_arrived", "Kargom ulaşmadı"),
        ("address_change", "Teslimat adresini değiştirebilir miyim?"),
    ],
    "faturalama": [("invoice_request", "Fatura Talebi")],
}


def test_build_prompt_lists_subcategories_per_main_category() -> None:
    prompt = _build_prompt(
        ["Kargom gelmedi"],
        ["kargo", "faturalama", "belirsiz"],
        (),
        None,
        _OPTIONS,
    )
    assert "ALT KATEGORİ" in prompt
    assert "- kargo: shipment_not_arrived = Kargom ulaşmadı" in prompt
    assert "invoice_request = Fatura Talebi" in prompt
    # Alt kategorisi olmayan ana kategori satır AÇMAZ.
    assert "- belirsiz:" not in prompt


def _parse_with_raw(
    raw: str, options: PerspectiveOptions | None = None
) -> dict[int, UnifiedPrediction]:
    """``_generate_sync``'i ham JSON üstünde koştur (ağ yok)."""
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model")
    engine._generate_raw_gemini = lambda api_key, prompt, stats: raw  # type: ignore[method-assign]
    return engine._generate_sync(
        "key",
        "prompt",
        ["metin"],
        ["kargo", "faturalama", "belirsiz"],
        UnifiedBatchStats(),
        options,
    )


@pytest.mark.parametrize("override", [None, "Kurumun özel talimatı."])
def test_category_voice_and_question_rules_survive_overrides(override: str | None) -> None:
    prompt = _build_prompt(
        ["Kargom nerede?"],
        ["kargo"],
        (FewShotExample("devre dışı", "NÖTR", "iade"),),
        system_prompt=override,
    )
    assert "Kategori kodları: kargo, diger, belirsiz" in prompt
    assert "devre dışı" not in prompt
    assert "en yakın kod" not in prompt
    assert "hiçbir etkin kategoriye uymuyorsa" in prompt
    assert "asıl konu başka markaysa" in prompt
    assert "konusu anlaşılamayacak kadar kısa" in prompt
    assert '"musteri_hizmetleri" destek ya da hizmet birimiyle iletişim içindir' in prompt
    assert "geri arama talebi" in prompt
    assert "p yalnızca seçilen ana kategorinin alt listesinden" in prompt
    assert "w=true" in prompt and "Kurumun kendi çalışanıysa" in prompt
    assert "başka firma temsilcisinin iş yazışması" in prompt
    assert "personelden yakınan müşteri" in prompt
    assert "q=true" in prompt and "bilgi isteyen ve yanıt bekleyen" in prompt
    assert "Sitem, alay ve retorik" in prompt
    assert "q, s ve sc kararını etkilemez" in prompt
    if override:
        assert prompt.startswith(override)


@pytest.mark.parametrize(
    ("fields", "employee", "question"),
    [
        ({}, False, None),
        ({"q": True}, False, True),
        ({"w": True}, True, None),
        ({"w": False, "q": True}, False, True),
        ({"w": True, "q": False}, True, False),
        ({"w": True, "q": True}, True, True),
        ({"w": "true", "q": "yes"}, False, None),
        ({"w": 1, "q": 1}, False, None),
        ({"w": 0, "q": 0}, False, None),
        ({"w": None, "q": []}, False, None),
    ],
)
def test_voice_and_question_are_strict_optional_booleans(
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, object],
    employee: bool,
    question: bool | None,
) -> None:
    raw = json.dumps([{"i": 0, "s": "NÖTR", "sc": 0, "c": "diger", "cc": 0.9, **fields}])
    prediction = _parse_with_raw(raw)[0]
    assert prediction.category == "diger"
    assert prediction.employee_voice is employee
    assert prediction.genuine_question is question

    monkeypatch.setattr("imga_core.llm.gemini._genai_module", Mock())
    classic = json.dumps({"primary": "diger", "confidence": 0.9, **fields})
    for result in (
        GeminiProvider("test")._parse_response(Mock(text=classic), ["diger"]),
        OpenRouterProvider("test")._parse_classification(classic, ["diger"], None),
    ):
        assert result.employee_voice is employee
        assert result.genuine_question is question


def test_parse_threads_valid_perspective_code() -> None:
    parsed = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, '
        '"p": "shipment_not_arrived"}]',
        _OPTIONS,
    )
    assert parsed[0].perspective_code == "shipment_not_arrived"


def test_parse_missing_or_null_perspective_is_none() -> None:
    without = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9}]',
        _OPTIONS,
    )
    assert without[0].perspective_code is None

    explicit_null = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "p": null}]',
        _OPTIONS,
    )
    assert explicit_null[0].perspective_code is None


def test_parse_rejects_code_outside_selected_main_category() -> None:
    # invoice_request faturalama'ya ait; ana kategori kargo geldiği için
    # kabul edilmez — çağıran keyword sezgiseline düşer.
    cross = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "p": "invoice_request"}]',
        _OPTIONS,
    )
    assert cross[0].perspective_code is None

    unknown = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "p": "uydurma_kod"}]',
        _OPTIONS,
    )
    assert unknown[0].perspective_code is None

    # Hiç seçenek verilmemişse (kurum taksonomisi eşlenmemiş) her kod düşer.
    no_options = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, '
        '"p": "shipment_not_arrived"}]',
        None,
    )
    assert no_options[0].perspective_code is None


@pytest.mark.asyncio
async def test_pipeline_fills_perspective_sink() -> None:
    pipeline = AnalysisPipeline(analyzer=_NeverCalledAnalyzer())
    sink: list[str | None] = []
    await pipeline.analyze_batch_unified_async(
        ["Kumaş çok ince", "Dikişler açıldı"],
        engine=_StubUnifiedEngine(),  # type: ignore[arg-type]
        available_categories=["urun_kalitesi", "belirsiz"],
        perspective_sink=sink,
    )
    assert sink == ["product_quality_material", "product_quality_material"]


# --- 2026-08-10: GLM citli-JSON vakasi (prod OOM zinciri) -----------------


def test_parse_accepts_markdown_fenced_json() -> None:
    """GLM 5.2 gecerli JSON'u ```json citiyle sariyordu; parse reddi
    her chunk'i BERT fallback'ine dusurup worker'i OOM'a goturdu.
    Citli govde artik kabul edilir."""
    parsed = _parse_with_raw(
        '```json\n[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", '
        '"cc": 0.9, "p": "shipment_not_arrived"}]\n```',
        _OPTIONS,
    )
    assert parsed[0].sentiment_label == "NEGATIF"
    assert parsed[0].perspective_code == "shipment_not_arrived"


def test_parse_accepts_json_with_leading_prose() -> None:
    parsed = _parse_with_raw(
        'Iste sonuclar:\n[{"i": 0, "s": "POZITIF", "sc": 0.8, "c": "kargo", "cc": 0.9}]',
        _OPTIONS,
    )
    assert parsed[0].sentiment_label == "POZITIF"


def test_parse_still_rejects_garbage() -> None:
    import pytest

    from imga_core.llm.base import LLMProviderError

    with pytest.raises(LLMProviderError):
        _parse_with_raw("tamamen serbest metin, json yok", _OPTIONS)


def test_hard_timeout_is_provider_aware() -> None:
    """45 sn Gemini-flash'a gore ayarliydi; GLM 5.2 uzun paketlerde
    asiyor ve tek-anahtarli rotasyon aninda tukeniyordu (21k vakasi)."""
    gemini = GeminiUnifiedEngine(_keys(), model_name="m")
    openrouter = GeminiUnifiedEngine(_keys(), model_name="m", provider="openrouter")
    assert gemini._hard_timeout == 45.0
    assert openrouter._hard_timeout == 240.0


@pytest.mark.asyncio
async def test_rotation_exhaustion_is_retried_before_giving_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """21k vakasi 2. perde: ~870 cagrida tek bir saglayici takilmasi
    tek-anahtarli rotasyonu tuketip isi olduruyordu. Chunk 3 denemeye
    kadar ayni anahtarla tekrar denenir; kalici kesinti yine yukari
    firlar."""
    engine = GeminiUnifiedEngine(_keys(), model_name="m", provider="openrouter", call_batch_size=4)
    calls = {"n": 0}

    def flaky(*_args: object) -> dict[int, UnifiedPrediction]:
        calls["n"] += 1
        if calls["n"] < 3:
            raise LLMProviderError("transient upstream stall")
        return {
            0: UnifiedPrediction(
                sentiment_label="POZITIF",
                sentiment_score=0.8,
                category="kargo",
                category_confidence=0.9,
            )
        }

    monkeypatch.setattr(engine, "_generate_sync", flaky)

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("imga_core.llm.unified_classifier.asyncio.sleep", no_sleep)

    predictions, _stats = await engine.classify_unified_batch_async(
        ["harika urun"], available_categories=["kargo", "belirsiz"]
    )
    assert calls["n"] == 3
    assert predictions[0].sentiment_label == "POZITIF"


@pytest.mark.asyncio
async def test_rotation_exhaustion_raises_after_final_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = GeminiUnifiedEngine(_keys(), model_name="m", call_batch_size=4)

    def always_down(*_args: object) -> Never:
        raise LLMProviderError("hard down")

    monkeypatch.setattr(engine, "_generate_sync", always_down)

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr("imga_core.llm.unified_classifier.asyncio.sleep", no_sleep)

    with pytest.raises(AllKeysExhaustedError):
        await engine.classify_unified_batch_async(["metin"], available_categories=["kargo"])


def _openrouter_body(content: str, finish: str) -> dict[str, object]:
    return {
        "provider": "test-upstream",
        "choices": [{"message": {"content": content}, "finish_reason": finish}],
        "usage": {
            "prompt_tokens": 47,
            "completion_tokens": 83,
            "completion_tokens_details": {"reasoning_tokens": 62},
        },
    }


def _mock_openrouter_posts(monkeypatch: pytest.MonkeyPatch, *bodies: dict[str, object]) -> Mock:
    post = Mock(side_effect=[httpx.Response(200, json=body) for body in bodies])
    monkeypatch.setattr(httpx.Client, "post", post)
    return post


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("size", "parsed", "missing", "halves"),
    [
        (4, 4, 4, []),
        (5, 5, 2, []),
        (5, 5, 3, [2, 1]),
        (6, 6, 3, [2, 1]),
        (7, 4, 2, [1, 1]),
        (10, 10, 10, [5, 5]),
    ],
)
async def test_experience_repair_threshold_and_no_recursive_retries(
    monkeypatch: pytest.MonkeyPatch, size: int, parsed: int, missing: int, halves: list[int]
) -> None:
    engine = GeminiUnifiedEngine(_keys(), model_name="m", concurrency=1)
    rows = [{"i": i, "e": None if i < missing else "dijital"} for i in range(parsed)]
    raw = Mock(side_effect=[json.dumps(rows), *[_rows_json((0, "kargo")) for _ in halves]])
    monkeypatch.setattr(engine, "_generate_raw_gemini", raw)
    texts = [f"row-{i}" for i in range(size)]
    _, stats = await engine.classify_unified_batch_async(texts, available_categories=["kargo"])
    assert raw.call_count == 1 + len(halves)
    assert stats.experience_retry_calls == len(halves)
    assert stats.experience_repaired_rows == 0
    start = 0
    for call, length in zip(raw.call_args_list[1:], halves, strict=True):
        assert call.args[1] == _build_prompt(texts[start : start + length], ["kargo"], ())
        start += length


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["tr", "mena"])
async def test_experience_repair_merges_only_missing_fields_by_original_index(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    engine = GeminiUnifiedEngine(
        _keys(),
        model_name="m",
        provider="openrouter",
        analysis_profile=profile,
        concurrency=1,
        system_prompt="Özel istem",
    )
    texts = [f"row-{i}" for i in range(6)]
    original = {
        "s": "NEGATIF",
        "sc": -0.8,
        "c": "kargo",
        "cc": 0.9,
        "l": "tr",
        "p": "address_change",
        "w": True,
        "q": False,
    }
    first = [
        {
            **original,
            "i": i,
            "e": "invalid" if i % 2 else "operasyonel",
            "j": "teslimat" if i == 1 else None,
        }
        for i in reversed(range(6))
    ]
    retry = {
        "s": "POZITIF",
        "sc": 1,
        "c": "faturalama",
        "cc": 1,
        "l": "ar",
        "p": "invoice_request",
        "w": False,
        "q": True,
        "j": "destek",
    }
    post = _mock_openrouter_posts(
        monkeypatch,
        _openrouter_body(json.dumps(first), "stop"),
        _openrouter_body(
            json.dumps([{**retry, "i": 1}, {**retry, "i": 0, "e": "dijital"}]), "stop"
        ),
        _openrouter_body(json.dumps([{**retry, "i": 0, "e": "invalid", "j": "invalid"}]), "stop"),
    )
    categories = ["kargo", "faturalama"]
    descriptions = {"kargo": "Taşıma"}
    examples = (FewShotExample("Paket", "NÖTR", "kargo"),)
    predictions, stats = await engine.classify_unified_batch_async(
        texts,
        available_categories=categories,
        few_shot=examples,
        perspective_options=_OPTIONS,
        category_descriptions=descriptions,
    )
    assert _sent_prompts(post) == [
        _build_prompt(chunk, categories, examples, "Özel istem", _OPTIONS, descriptions, profile)
        for chunk in (texts, [texts[1], texts[3]], [texts[5]])
    ]
    assert predictions == [
        UnifiedPrediction(
            "NEGATIF",
            -0.8,
            "kargo",
            0.9,
            language="tr",
            perspective_code="address_change",
            employee_voice=True,
            genuine_question=False,
            experience_type=experience,
            journey_stage=stage,
        )
        for experience, stage in [
            ("operasyonel", None),
            ("dijital", "teslimat"),
            ("operasyonel", None),
            (None, "destek"),
            ("operasyonel", None),
            (None, None),
        ]
    ]
    assert stats.experience_retry_calls == stats.experience_repaired_rows == 2
    assert (stats.calls, stats.input_tokens, stats.output_tokens) == (3, 3 * 47, 3 * 83)


@pytest.mark.asyncio
async def test_failed_experience_retry_keeps_first_half_and_rotates_normally(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    engine = GeminiUnifiedEngine(
        [*_keys(), GeminiKey("k2", "secret-2", "backup", 2)],
        model_name="m",
        provider="openrouter",
        analysis_profile="mena",
        concurrency=1,
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", ())
    caplog.set_level(logging.INFO, logger="imga_core.llm.unified_classifier")
    main = _row_response(*[(i, "kargo") for i in range(5)], language="ar")
    repair = [
        {
            "i": i,
            "s": "NÖTR",
            "sc": 0,
            "c": "diger",
            "cc": 0.5,
            "l": "ar",
            "e": "dijital",
            "j": "kullanim",
        }
        for i in range(2)
    ]
    post = Mock(
        side_effect=[
            httpx.Response(200, json=main),
            httpx.Response(429),
            httpx.Response(503),
            httpx.Response(200, json=_openrouter_body(json.dumps(repair), "stop")),
        ]
    )
    monkeypatch.setattr(httpx.Client, "post", post)
    stats: dict[str, int] = {}
    experiences: list[str | None] = []
    stages: list[str | None] = []
    analyses = await AnalysisPipeline(analyzer=_NeverCalledAnalyzer()).analyze_batch_unified_async(
        ["نص"] * 5,
        engine=engine,
        available_categories=["kargo"],
        stats_sink=stats,
        experience_sink=experiences,
        journey_sink=stages,
    )
    assert [call.kwargs["headers"]["Authorization"] for call in post.call_args_list] == [
        "Bearer secret-1",
        "Bearer secret-1",
        "Bearer secret-2",
        "Bearer secret-1",
    ]
    assert all(row.sentiment_label == "POZITIF" for row in analyses)
    assert experiences == [None] * 3 + ["dijital"] * 2
    assert stages == [None] * 3 + ["kullanim"] * 2
    assert stats["experience_retry_calls"] == stats["experience_repaired_rows"] == 2
    assert stats["llm_calls"] == 2
    assert (stats["llm_total_input_tokens"], stats["llm_total_output_tokens"]) == (94, 166)
    assert any("experience_retry_calls=2 experience_repaired_rows=2" in m for m in caplog.messages)


@pytest.fixture
def attempt_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> pytest.LogCaptureFixture:
    clock = Mock()
    clock.monotonic.side_effect = [10.0, 11.26]
    monkeypatch.setattr("imga_core.llm.unified_classifier.time", clock)
    caplog.set_level(logging.DEBUG, logger="imga_core.llm.unified_classifier")
    return caplog


def _assert_attempt_log(caplog: pytest.LogCaptureFixture, fields: str) -> None:
    records = [
        record for record in caplog.records if record.name == "imga_core.llm.unified_classifier"
    ]
    for record in records:
        for marker in ("prompt-marker", "answer-marker", "key-marker"):
            assert marker not in record.getMessage()
    assert [record.getMessage() for record in records if record.levelno == logging.INFO] == [
        f"openrouter unified call model=test-model {fields} seconds=1.3"
    ]


@pytest.mark.parametrize("content", ["", "partial-answer-marker"], ids=["empty", "partial"])
def test_openrouter_truncated_response(
    monkeypatch: pytest.MonkeyPatch, attempt_log: pytest.LogCaptureFixture, content: str
) -> None:
    post = _mock_openrouter_posts(monkeypatch, _openrouter_body(content, "length"))
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    with pytest.raises(LLMProviderError, match="truncated") as err:
        engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)

    for detail in ("finish_reason=length", "output_tokens=83", "max_tokens=32768"):
        assert detail in str(err.value)
    assert stats == UnifiedBatchStats(calls=0, failed_calls=1, input_tokens=47, output_tokens=83)
    payload = post.call_args.kwargs["json"]
    assert payload["max_tokens"] == 32768
    assert "reasoning" not in payload
    _assert_attempt_log(
        attempt_log,
        "upstream=test-upstream status=200 finish=length input_tokens=47 "
        "output_tokens=83 reasoning_tokens=62 outcome=LLMProviderError",
    )


def test_openrouter_success_logs_only_metadata(
    monkeypatch: pytest.MonkeyPatch, attempt_log: pytest.LogCaptureFixture
) -> None:
    _mock_openrouter_posts(monkeypatch, _openrouter_body("answer-marker", "stop"))
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    raw = engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert raw == "answer-marker"
    assert stats == UnifiedBatchStats(calls=1, failed_calls=0, input_tokens=47, output_tokens=83)
    _assert_attempt_log(
        attempt_log,
        "upstream=test-upstream status=200 finish=stop input_tokens=47 "
        "output_tokens=83 reasoning_tokens=62 outcome=ok",
    )


def test_openrouter_stats_accept_numeric_strings_but_log_missing_counts(
    monkeypatch: pytest.MonkeyPatch, attempt_log: pytest.LogCaptureFixture
) -> None:
    body = _openrouter_body("answer-marker", "stop")
    body["usage"] = {"prompt_tokens": "47", "completion_tokens": "83"}
    _mock_openrouter_posts(monkeypatch, body)
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert (stats.input_tokens, stats.output_tokens) == (47, 83)
    _assert_attempt_log(
        attempt_log,
        "upstream=test-upstream status=200 finish=stop input_tokens=- "
        "output_tokens=- reasoning_tokens=- outcome=ok",
    )


def test_openrouter_empty_response_logs_finish_and_handles_invalid_usage(
    monkeypatch: pytest.MonkeyPatch, attempt_log: pytest.LogCaptureFixture
) -> None:
    body = _openrouter_body(" ", "content_filter")
    body.update(provider=17, usage={"completion_tokens": "83", "completion_tokens_details": []})
    _mock_openrouter_posts(monkeypatch, body)
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    with pytest.raises(
        LLMProviderError, match=r"Empty response text from OpenRouter.*content_filter"
    ):
        engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert stats == UnifiedBatchStats(calls=0, failed_calls=1, output_tokens=83)
    _assert_attempt_log(
        attempt_log,
        "upstream=- status=200 finish=content_filter input_tokens=- "
        "output_tokens=- reasoning_tokens=- outcome=LLMProviderError",
    )


@pytest.mark.parametrize("no_choices", [False, True], ids=["empty-content", "no-choices"])
def test_openrouter_unusable_answer_still_counts_usage(
    monkeypatch: pytest.MonkeyPatch, no_choices: bool
) -> None:
    body = _openrouter_body("", "stop")
    if no_choices:
        body["choices"] = []
    _mock_openrouter_posts(monkeypatch, body)
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    with pytest.raises(
        LLMProviderError, match="no choices" if no_choices else "Empty response text"
    ):
        engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert stats == UnifiedBatchStats(calls=0, failed_calls=1, input_tokens=47, output_tokens=83)


@pytest.mark.parametrize(
    ("content", "finish", "error_type", "message"),
    [
        ("valid", "stop", ValueError, "invalid literal for int() with base 10: 'answer-marker'"),
        (
            "partial",
            "length",
            LLMProviderError,
            "OpenRouter unified call truncated (finish_reason=length, output_tokens=83, max_tokens=32768)",
        ),
        (
            "",
            "stop",
            LLMProviderError,
            "OpenRouter unified call failed: Empty response text from OpenRouter (finish_reason=stop)",
        ),
    ],
    ids=["valid-content", "truncated", "empty-content"],
)
def test_openrouter_invalid_token_count_preserves_response_error(
    monkeypatch: pytest.MonkeyPatch,
    attempt_log: pytest.LogCaptureFixture,
    content: str,
    finish: str,
    error_type: type[Exception],
    message: str,
) -> None:
    body = _openrouter_body(content, finish)
    body["usage"] = {"prompt_tokens": "answer-marker", "completion_tokens": 83}
    _mock_openrouter_posts(monkeypatch, body)
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    with pytest.raises(error_type) as err:
        engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert str(err.value) == message
    assert stats == UnifiedBatchStats(calls=0, failed_calls=1)
    _assert_attempt_log(
        attempt_log,
        f"upstream=test-upstream status=200 finish={finish} input_tokens=- "
        f"output_tokens=83 reasoning_tokens=- outcome={error_type.__name__}",
    )


@pytest.mark.parametrize(
    ("reply", "error_type", "message", "status", "outcome"),
    [
        (httpx.Response(429), RateLimitError, "Rate limit exceeded", "429", "RateLimitError"),
        (
            httpx.ReadTimeout("answer-marker"),
            LLMProviderError,
            "OpenRouter unified call failed: answer-marker",
            "-",
            "ReadTimeout",
        ),
        (
            httpx.Response(200, text="answer-marker"),
            LLMProviderError,
            "OpenRouter unified call failed: OpenRouter returned non-JSON body: 'answer-marker'",
            "200",
            "MalformedResponseError",
        ),
        (
            httpx.Response(503, text="answer-marker"),
            LLMProviderError,
            "OpenRouter API call failed: HTTP 503 answer-marker",
            "503",
            "LLMProviderError",
        ),
        (
            httpx.Response(200, json={"error": {"message": "answer-marker"}}),
            LLMProviderError,
            "OpenRouter API call failed: answer-marker",
            "200",
            "LLMProviderError",
        ),
    ],
    ids=["http-429", "read-timeout", "non-json", "http-503", "error-envelope"],
)
def test_openrouter_failed_attempt_logs_original_error_and_status(
    monkeypatch: pytest.MonkeyPatch,
    attempt_log: pytest.LogCaptureFixture,
    reply: httpx.Response | httpx.ReadTimeout,
    error_type: type[Exception],
    message: str,
    status: str,
    outcome: str,
) -> None:
    monkeypatch.setattr(httpx.Client, "post", Mock(side_effect=[reply]))
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    stats = UnifiedBatchStats()
    with pytest.raises(error_type) as err:
        engine._generate_raw_openrouter("key-marker", "prompt-marker", stats)
    assert str(err.value) == message
    if isinstance(reply, httpx.ReadTimeout):
        assert err.value.__cause__ is reply
    assert stats == UnifiedBatchStats(calls=0, failed_calls=1)
    _assert_attempt_log(
        attempt_log,
        f"upstream=- status={status} finish=- input_tokens=- "
        f"output_tokens=- reasoning_tokens=- outcome={outcome}",
    )


@pytest.mark.asyncio
async def test_openrouter_chunk_retry_recovers_from_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post = _mock_openrouter_posts(
        monkeypatch,
        _openrouter_body('[{"i":0,"s":"NEGATIF","sc":-1,"c":"kargo","cc":1}]', "length"),
        _openrouter_body('[{"i":0,"s":"POZITIF","sc":1,"c":"kargo","cc":1}]', "stop"),
    )
    monkeypatch.setattr("imga_core.llm.unified_classifier._ROTATION_RETRY_DELAYS", (0.0,))
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    predictions, stats = await engine.classify_unified_batch_async(
        ["test"], available_categories=["kargo"]
    )
    assert post.call_count == 2
    assert [row.sentiment_label for row in predictions] == ["POZITIF"]
    assert (stats.calls, stats.failed_calls) == (1, 1)
    assert (stats.input_tokens, stats.output_tokens) == (94, 166)


# --- 2026-10-14 — müşteri yolculuğu aşaması ("j") ---------------------------


def test_response_schema_allows_every_optional_field_the_parser_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from imga_core.llm.unified_classifier import _RESPONSE_SCHEMA

    item = _RESPONSE_SCHEMA["items"]
    assert set(item["properties"]) == {"i", "s", "sc", "c", "cc", "p", "e", "j", "l", "w", "q"}
    assert item["properties"]["w"] == item["properties"]["q"] == {"type": "boolean"}
    assert item["properties"]["j"] == {"type": "string"}
    assert item["required"] == ["i", "s", "sc", "c", "cc"]

    post = _mock_openrouter_posts(monkeypatch, _openrouter_body("[]", "stop"))
    engine = GeminiUnifiedEngine(_keys(), model_name="test-model", provider="openrouter")
    engine._generate_raw_openrouter("key", "prompt", UnifiedBatchStats())
    sent = post.call_args.kwargs["json"]["response_format"]["json_schema"]["schema"]
    assert "j" in sent["items"]["properties"]


def test_build_prompt_requests_journey_stage_codes() -> None:
    from imga_core.journey import JOURNEY_STAGES
    from imga_core.llm.unified_classifier import _build_prompt

    prompt = _build_prompt(["metin"], ["kargo"], ())
    # Sistem istemi kurum bazında değiştirilebilir; kod listesi sabit
    # kuyrukta da bulunmalı ki özel istemde bile alan istensin.
    tail = prompt.rsplit("JSON dizisi", 1)[-1]
    assert '"j"' in tail
    for code in JOURNEY_STAGES:
        assert code in tail
    # Kurum istemi (prompt_templates) varsayılanı BÜTÜNÜYLE değiştirir —
    # aşama tanımları ve kodlar yine de istemde olmalı.
    custom = _build_prompt(["metin"], ["kargo"], (), system_prompt="Sadece JSON üret.")
    assert "Sadece JSON üret." in custom
    assert "j (yolculuk aşaması)" in custom
    assert "ayrilma = iptal" in custom
    assert "Belirlenemiyorsa j'yi HİÇ yazma." in custom
    assert custom.index("j (yolculuk aşaması)") < custom.index("Yorumlar:")


def test_parse_threads_valid_journey_stage() -> None:
    parsed = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "j": "Teslimat"}]'
    )
    assert parsed[0].journey_stage == "teslimat"


def test_parse_unknown_or_missing_journey_stage_is_none() -> None:
    unknown = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "j": "onboarding"}]'
    )
    assert unknown[0].journey_stage is None
    missing = _parse_with_raw('[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9}]')
    assert missing[0].journey_stage is None
    explicit_null = _parse_with_raw(
        '[{"i": 0, "s": "NEGATIF", "sc": -0.7, "c": "kargo", "cc": 0.9, "j": null}]'
    )
    assert explicit_null[0].journey_stage is None


def test_normalize_journey_stage_contract() -> None:
    from imga_core.journey import JOURNEY_STAGES, normalize_journey_stage

    assert normalize_journey_stage(" AYRILMA ") == "ayrilma"
    assert normalize_journey_stage(None) is None
    assert normalize_journey_stage(3) is None
    assert normalize_journey_stage("kesif ") == "kesif"
    assert len(JOURNEY_STAGES) == len(set(JOURNEY_STAGES)) == 8
