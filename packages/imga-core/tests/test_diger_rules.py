"""The generated rules must follow the active taxonomy even under prompt overrides."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from imga_core.llm.gemini import GeminiProvider
from imga_core.llm.key_rotation import GeminiKey
from imga_core.llm.openrouter import OpenRouterProvider
from imga_core.llm.prompts import (
    DIGER_CONCRETE_RULE,
    build_classification_prompt,
    build_tenant_context,
    classic_diger_options,
    classification_response_schema,
)
from imga_core.llm.unified_classifier import GeminiUnifiedEngine, PerspectiveOptions, _build_prompt

_REQUIRED = '- c="diger" ise p mutlaka "diger" alt listesinden seçilir.'
_OTHER = "baska_marka_konu_disi"
_CODES = ("marka_itibari", "fiyat_karsilastirma", "sektor_geneli", _OTHER, "genel_yorum")


@pytest.mark.parametrize("override", [None, "Kurum istemi"])
def test_active_diger_subcategories_get_guidance(override: str | None) -> None:
    options = {"diger": [(code, code) for code in _CODES]}
    prompt = _build_prompt(["Metin"], ["kargo"], (), override, options)
    block = prompt[prompt.index(_REQUIRED) :].split("\n\n", 1)[0]
    assert block.splitlines() == [
        _REQUIRED,
        "  Olay ya da süreç anlatmadan yalnız Kurumun geneline yönelik tutum "
        '(boykot çağrısı, "bir daha asla") → marka_itibari',
        "  Kurumun fiyatını ya da hizmetini başka şirketlerle karşılaştırma → fiyat_karsilastirma",
        "  Sektöre, düzenleyici kuruma veya birçok şirkete birden eleştiri → sektor_geneli",
        "  Asıl konu başka bir şirket ya da Kurumla ilgisiz içerik (reklam, duyuru, etkinlik, "
        "haber, bir şirket hesabının yanıtı) → baska_marka_konu_disi",
        "  Kurum hakkında olup somut sorun ya da övgü içermeyen yorum (kısa yanıt, "
        "müşteriler arası konuşma) → genel_yorum",
    ]
    assert DIGER_CONCRETE_RULE + "\n" + _REQUIRED in prompt

    options = {"diger": [("marka_itibari", "Güven")], "kargo": [("genel_yorum", "Yorum")]}
    rules = _build_prompt(["Metin"], ["kargo"], (), override, options).split(_REQUIRED)[1]
    assert "→ marka_itibari" in rules
    assert all(code not in rules for code in _CODES[1:])


@pytest.mark.parametrize("options", [None, {}, {"diger": []}, {"kargo": [("kod", "Ad")]}])
def test_no_diger_rule_without_options(options: PerspectiveOptions | None) -> None:
    prompt = _build_prompt(["Metin"], ["kargo"], (), perspective_options=options)
    assert _REQUIRED not in prompt
    assert DIGER_CONCRETE_RULE not in prompt
    assert "→ genel_yorum" not in prompt


def test_context_is_a_single_quoted_value_cut_at_a_word_boundary() -> None:
    assert (
        build_tenant_context(
            '  "Örnek"\r\n\tMağaza\x7f', '  Ev\x00\x01 "ürünleri"\u2028ve\u200btekstil  '
        )
        == "Örnek Mağaza — Ev ürünleri ve tekstil"
    )
    word = "ü" * 296
    assert build_tenant_context("A", word + " devam") == f"A — {word}"
    assert build_tenant_context("A", word[:-2] + " devam") == f"A — {word[:-2]}"
    assert build_tenant_context("A", "ü" * 301) == "A"
    assert build_tenant_context("A" * 301, "Ev ürünleri") is None


@pytest.mark.parametrize("description", [None, "", ' \n\t"\x02 '])
def test_no_context_without_a_description(description: str | None) -> None:
    context = build_tenant_context("Örnek", description)
    assert context is None
    prompt = _build_prompt(
        ["Metin"],
        ["diger"],
        (),
        perspective_options={"diger": [(_OTHER, "Diğer")]},
        tenant_context=context,
    )
    assert "- Kurum:" not in prompt and "Örnek" not in prompt


@pytest.mark.parametrize(
    "options",
    [None, {"diger": []}, {"diger": [("genel_yorum", "Yorum")], "kargo": [(_OTHER, "Ad")]}],
)
def test_context_requires_active_off_topic_option_under_diger(
    options: PerspectiveOptions | None,
) -> None:
    prompt = _build_prompt(
        ["Metin"],
        ["kargo"],
        (),
        perspective_options=options,
        tenant_context=build_tenant_context("Örnek", "Ev ürünleri"),
    )
    assert "- Kurum:" not in prompt and "Örnek" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", ["tr", "mena"])
async def test_engine_renders_context_in_generated_rules(
    monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    engine = GeminiUnifiedEngine(
        [GeminiKey("1", "fake", "test", 1)],
        model_name="fake",
        analysis_profile=profile,
        system_prompt="Özel istem",
        tenant_context=build_tenant_context("Örnek", "Ev ürünleri"),
    )
    generate = Mock(return_value='[{"i":0,"s":"NÖTR","sc":0,"c":"diger","cc":0.9,"l":"tr"}]')
    monkeypatch.setattr(engine, "_generate_raw_gemini", generate)
    await engine.classify_unified_batch_async(
        ["Metin"], available_categories=["diger"], perspective_options={"diger": [(_OTHER, "Ad")]}
    )
    prompt = generate.call_args.args[1]
    rule = (
        '- Kurum: "Örnek — Ev ürünleri". Mesajın asıl konusu bu Kurum değil de başka bir şirketse '
        '(Kurum yalnız etiketlenmiş olsa bile) c="diger", p="baska_marka_konu_disi".'
    )
    assert prompt.splitlines().count(rule) == 1
    assert prompt.index(_REQUIRED) < prompt.index(rule) < prompt.index("Yorumlar:")
    assert prompt.splitlines()[-1] == _build_prompt(["Metin"], ["diger"], ()).splitlines()[-1]


@pytest.mark.asyncio
async def test_trial_options_and_parsing_stay_local_to_the_request() -> None:
    code = "baska_marka_konu_disi"
    raw = json.dumps({"primary": "diger", "confidence": 0.9, "p": code})
    gemini = GeminiProvider.__new__(GeminiProvider)
    gemini._model_name = "fake"
    router = OpenRouterProvider.__new__(OpenRouterProvider)
    router._model_name = "fake"

    def classify(expected: str | None) -> None:
        prompt = build_classification_prompt("Metin", ["diger"])
        assert "- Kurum:" not in prompt
        if expected:
            header = '- primary="diger" ise p mutlaka "diger" alt listesinden seçilir.'
            block = prompt[prompt.index(header) :].split("\n\n", 1)[0]
            assert block.splitlines() == [
                header,
                '  Kurumun geneli hakkında görüş (boykot, güven, "bir daha asla") → marka_itibari',
                "  Fiyat veya rakip karşılaştırması → fiyat_karsilastirma",
                "  Sektöre, düzenleyici kuruma veya birçok şirkete birden eleştiri → sektor_geneli",
                "  Asıl konu başka bir şirket veya yazan başka bir şirketin hesabı → baska_marka_konu_disi",
                "  Diğer durumlar → genel_yorum",
            ]
        properties = classification_response_schema()["properties"]
        assert isinstance(properties, dict)
        assert (code in prompt) == ("p" in properties) == bool(expected)
        first = gemini._parse_response(SimpleNamespace(text=raw), ["diger"])
        second = router._parse_classification(raw, ["diger"], None)
        assert first.perspective_code == second.perspective_code == expected
        assert "perspective_code" not in first.model_dump()

    async def trial() -> None:
        with classic_diger_options(frozenset(_CODES)):
            await asyncio.to_thread(classify, code)
        classify(None)

    await asyncio.gather(trial(), asyncio.to_thread(classify, None))
