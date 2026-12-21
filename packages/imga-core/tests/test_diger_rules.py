"""The generated rules must follow the active taxonomy even under prompt overrides."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from imga_core.llm.gemini import GeminiProvider
from imga_core.llm.openrouter import OpenRouterProvider
from imga_core.llm.prompts import (
    build_classification_prompt,
    classic_diger_options,
    classification_response_schema,
)
from imga_core.llm.unified_classifier import PerspectiveOptions, _build_prompt

_REQUIRED = 'c="diger" ise p mutlaka "diger" alt listesinden seçilir.'


@pytest.mark.parametrize("override", [None, "Kurum istemi"])
def test_active_diger_subcategories_get_guidance(override: str | None) -> None:
    codes = [
        "marka_itibari",
        "fiyat_karsilastirma",
        "sektor_geneli",
        "baska_marka_konu_disi",
        "genel_yorum",
    ]
    options = {"diger": [(code, code) for code in codes]}
    prompt = _build_prompt(["Metin"], ["kargo"], (), override, options)
    assert _REQUIRED in prompt
    for code in codes:
        assert prompt.count(f"→ {code}") == 1
    assert "boykot" in prompt and "düzenleyici" in prompt

    options = {"diger": [("marka_itibari", "Güven")], "kargo": [("genel_yorum", "Yorum")]}
    rules = _build_prompt(["Metin"], ["kargo"], (), override, options).split(_REQUIRED)[1]
    assert "→ marka_itibari" in rules
    assert all(code not in rules for code in codes[1:])


@pytest.mark.parametrize("options", [None, {}, {"diger": []}, {"kargo": [("kod", "Ad")]}])
def test_no_diger_rule_without_options(options: PerspectiveOptions | None) -> None:
    prompt = _build_prompt(["Metin"], ["kargo"], (), perspective_options=options)
    assert _REQUIRED not in prompt
    assert "→ genel_yorum" not in prompt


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
        properties = classification_response_schema()["properties"]
        assert isinstance(properties, dict)
        assert (code in prompt) == ("p" in properties) == bool(expected)
        first = gemini._parse_response(SimpleNamespace(text=raw), ["diger"])
        second = router._parse_classification(raw, ["diger"], None)
        assert first.perspective_code == second.perspective_code == expected
        assert "perspective_code" not in first.model_dump()

    async def trial() -> None:
        with classic_diger_options(frozenset({code})):
            await asyncio.to_thread(classify, code)
        classify(None)

    await asyncio.gather(trial(), asyncio.to_thread(classify, None))
