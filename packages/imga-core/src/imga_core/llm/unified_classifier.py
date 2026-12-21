"""Sprint 11.0 — birleşik Gemini sınıflandırma motoru.

Sentiment + kategori, TEK structured-output çağrısında ~25 yorum
birden. Eski akışın iki ayrı maliyetini birleştirir:

  * BERT sentiment (CPU/RAM baskısı, paralel chunk başına ~500 MB
    model kopyası) sıcak yoldan çıkar;
  * düşük güvenli satırların TEK TEK Gemini'ye gittiği kategori
    fallback'i (10K satırda binlerce çağrı — "saatlerce bekleme"nin
    asıl kaynağı) toptan kalkar: 10K satır ≈ 400 çağrı.

Düzeltme-geri-besleme buradan akar: tenant'ın geçmiş düzeltmeleri
few-shot örneği olarak prompt'a girer; LLM düzeltme DESENİNİ benzer
yorumlara genelleştirir (eski "Train & Save"in gerçekten çalışan
hali).

Dayanıklılık sözleşmesi: motor herhangi bir sebeple üretemezse
(tüm key'ler tükendi, parse hatası, timeout) çağıran taraf klasik
zincire düşer — BERT (remote → lokal) + keyword kategori. Bu modül
asla "sessizce yanlış" dönmez; ya tam sonuç listesi ya exception.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, TypeVar

from imga_core.categories.taxonomy import ensure_fallback_category
from imga_core.config import (
    LABEL_NEGATIVE,
    LABEL_NEUTRAL,
    LABEL_POSITIVE,
)
from imga_core.journey import (
    JOURNEY_STAGE_CODES_INLINE,
    JOURNEY_STAGE_RULE,
    normalize_journey_stage,
)
from imga_core.language_policy import MENA_DIRECTIVE, has_arabic_script
from imga_core.llm.base import LLMProviderError, parse_question
from imga_core.llm.errors import (
    AllKeysExhaustedError,
    InvalidKeyError,
    RateLimitError,
)
from imga_core.llm.key_rotation import GeminiKey, GeminiKeyRotator
from imga_core.llm.prompts import CLASSIFICATION_RULES, diger_rules, tenant_context_rule
from imga_core.llm.question_confirmation import (
    QUESTION_BATCH_SIZE,
    QUESTION_SCHEMA,
    build_question_prompt,
    parse_question_answers,
)

_Result = TypeVar("_Result")

_logger = logging.getLogger(__name__)

_VALID_LABELS = (LABEL_POSITIVE, LABEL_NEGATIVE, LABEL_NEUTRAL)

# Çağrı başına yorum sayısı. 25 × ~60 token yorum + prompt ≈ 2-4K
# token — flash-lite'ın 250K TPM'inde rahat; tek çağrının çıktısı
# parse edilebilir boyutta kalır.
DEFAULT_CALL_BATCH_SIZE = 25
# Rotator free-tier RPM'ine saygı: aynı anda en çok bu kadar çağrı.
DEFAULT_CONCURRENCY = 4
_HARD_TIMEOUT_SECONDS = 45.0
# 2026-08-10 — OpenRouter modelleri (GLM 5.2 vb.) uzun yorumlu 25'lik
# paketlerde 45 sn'yi asabiliyor; Gemini-flash'a gore ayarlanmis emniyet
# agi tek-anahtarli rotasyonu aninda tuketip 21k'lik isi dusurdu.
# 150 sn de yetmedi: 21k kosumunda saglayici surekli yuk altinda agir
# kuyruk gecikmesi gosterdi (r3, 13k'da 3x150s ust uste). 240 sn +
# asagidaki kademeli bekleme listesi birlikte calisir.
_HARD_TIMEOUT_SECONDS_OPENROUTER = 240.0
# Rotasyon tukenince chunk'a verilen ek sanslarin bekleme suresi (sn).
# Uzunluk = ek deneme sayisi; toplam deneme = len + 1.
_ROTATION_RETRY_DELAYS: tuple[float, ...] = (5.0, 15.0, 30.0)
_MISSING_ROW_REASK_ROUNDS = 2
# OpenRouter birlesik cagri cikti tavani — bkz. _generate_raw_openrouter.
_OPENROUTER_MAX_OUTPUT_TOKENS = 32768


@dataclass(frozen=True, slots=True)
class FewShotExample:
    """Tenant düzeltmesinden türetilen prompt örneği. imga-api'nin
    CorrectionExample'ı bu tipe çevrilir — core, DB tiplerinden
    habersiz kalır."""

    text: str
    sentiment_label: str
    category: str
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class UnifiedPrediction:
    sentiment_label: str
    sentiment_score: float
    category: str
    category_confidence: float
    language: str | None = None
    # Sprint 13.1 — alt kategori (kurum-perspektifi taksonomi kodu).
    # None = model bir alt kategori seçmedi ya da seçtiği kod kurumun
    # listesinde yok; çağıran taraf keyword sezgiseline düşer.
    perspective_code: str | None = None
    # 2026-08-10 hedef çalışması — deneyim türü ("dijital" |
    # "operasyonel"). Kategoriden TÜRETİLMEZ; temas noktasını model
    # değerlendirir ("uygulamada statü yanlış" → kategori kargo ama
    # deneyim dijital). None = model alan üretmedi / geçersiz değer;
    # tüketici taraf kategori-eşleme yedeğine düşebilir.
    experience_type: str | None = None
    # 2026-10-14 — müşteri yolculuğu aşaması (bkz. imga_core.journey).
    # Kategori/duygudan türetilmez; model yazarın markayla ilişkisinde
    # bulunduğu noktayı değerlendirir. None = alan yok / geçersiz kod.
    journey_stage: str | None = None
    # An omitted row has no voice decision. A returned row defaults to customer.
    employee_voice: bool | None = None
    # Absent or invalid q leaves the decision to the content rules.
    genuine_question: bool | None = None


@dataclass(slots=True)
class UnifiedBatchStats:
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    calls: int = 0
    failed_calls: int = 0
    experience_retry_calls: int = 0
    experience_repaired_rows: int = 0


_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "items": {
        "type": "object",
        "required": ["i", "s", "sc", "c", "cc"],
        "properties": {
            "i": {"type": "integer"},
            "s": {"type": "string", "enum": list(_VALID_LABELS)},
            "sc": {"type": "number"},
            "c": {"type": "string"},
            "cc": {"type": "number"},
            # Sprint 13.1 — alt kategori kodu. "required" DIŞINDA ve
            # ``nullable`` bayrağı YOK: Gemini SDK'sının proto Schema
            # tipi tanımadığı anahtarda 400 atıyor (bkz. swot_v1'deki
            # minItems / enum-without-type tarihçesi). Model uygun bir
            # alt kategori bulamazsa alanı hiç yazmaz; parse tarafı
            # eksik/boş/tanınmayan kodu None'a düşürür.
            "p": {"type": "string"},
            # 2026-08-10 — deneyim türü; ayni "required disinda,
            # nullable yok" disiplini (p ile ayni sebep).
            "e": {"type": "string"},
            # Yolculuk aşaması. İstem "j" ister ve parse okur, ama şemaya
            # bağlı çözümleme listede olmayan anahtarı yazdırmıyor:
            # 2026-12-04'te 599 satırın hiçbirinde j dolmadı (p 168, e 190).
            # p ve e ile aynı disiplin; kod doğrulaması parse tarafında.
            "j": {"type": "string"},
            "w": {"type": "boolean"},
            "q": {"type": "boolean"},
            "l": {"type": "string", "enum": ["ar", "ur", "en", "tr", "other", "und"]},
        },
    },
}

# Sprint 11.3 — public isim: /settings/prompts code-defaults endpoint'i
# bu sabiti gösterir; tenant override'ı engine'e system_prompt param
# olarak gelir.
# 2026-08-10 hedef calismasi — olcumle secilen prompt (aday yarismasi,
# gold4-500 uzerinde): duygu .970, kategori .908 (belirsiz .022), skor
# ayni-bant .876/komsu .996, deneyim .915. Taban (eski prompt): .914 /
# .764 (.148) / .728 / .000. Degistirmeden once scripts/eval_classifier.py
# ile olc — bu sabit /settings/prompts tenant override yuzeyinde de
# gorunur.
UNIFIED_SYSTEM_PROMPT = """Sen Türkçe müşteri mesajlarını sınıflandıran kıdemli bir analistsin. Her mesaj için: s (POZITIF|NEGATIF|NÖTR), sc (-1..1), c (verilen listeden bir kod), cc (0..1); uygunsa p (YALNIZ seçilen c'nin alt listesinden, uymuyorsa yazma), e ("dijital"|"operasyonel") ve j (yolculuk aşaması).

KURALLAR
- NEGATIF = sorun/gecikme/kayıp/tutarsızlık RAPORU; nazik dil bunu örtmez, ironi NEGATIF'tir. POZITIF = mesajın ÖZÜ memnuniyet/teşekkür (kibar "teşekkürler" kapanışı yetmez). NÖTR = duygu içermeyen her şey: bilgi/belge talebi, durum sorusu, otomatik bildirim, doğrulama/OTP e-postası. Çözülmüş sorun bildirimi NÖTR; açık teşekkür varsa POZITIF.
- sc bantları: güçlü neg -1.0..-0.7 | orta neg -0.6..-0.4 | hafif neg -0.3..-0.1 | NÖTR -0.05..0.05 | hafif poz 0.1..0.3 | orta poz 0.4..0.6 | güçlü poz 0.7..1.0. NÖTR etikette |sc|<=0.05; hafif ifadeye asla ±0.7+ verme.
- Soru ve otomatik bildirim de konusunun kategorisine gider. Sınır: paket kargoya verilmeden önceki aşamalar (onay, hazırlık, iptal/iade) sipariş süreci; taşıma/teslimat/dağıtım kargodur.
- e: sorun/etkileşim EKRANDA ise dijital (uygulama, site, takip ekranı, online ödeme, giriş/hesap); fiziksel dünya (paket, kurye, depo, teslimat, çağrı merkezi) ve taşıyıcı bildirimleri/durum soruları operasyoneldir. İkisine de oturmuyorsa e'yi HİÇ yazma. Kategori ≠ deneyim.

ÖRNEKLER (özet → s / sc / c / e / j; kod adları örnek — daima kurumun verilen listesinden seç)
- "Siparişinizi doğrulamak için kodunuz: 4821" → NÖTR / 0.0 / siparis_sureci / dijital / satin_alma
- "Paketiniz dağıtıma çıktı" → NÖTR / 0.0 / kargo / operasyonel / teslimat
- "X iline teslimat yapıyor musunuz?" → NÖTR / 0.0 / kargo / operasyonel / degerlendirme
- "Uygulamada teslim edildi görünüyor ama paket elimde yok" → NEGATIF / -0.5 / kargo / dijital / teslimat
- "Merhaba, kargom 5 gündür kımıldamıyor, ilgilenirseniz sevinirim, teşekkürler" → NEGATIF / -0.4 / kargo / operasyonel / teslimat
- "Ödemeyi aldınız ama sipariş hâlâ 'hazırlanıyor', kargoya verilmedi" → NEGATIF / -0.4 / siparis_sureci / operasyonel / satin_alma
- "Uygulama girişte sürekli çöküyor, takip yapamıyorum" → NEGATIF / -0.5 / teknik_destek / dijital / kullanim
- "Müşteri temsilciniz harikaydı, çok teşekkür ederim!" → POZITIF / 0.8 / musteri_hizmetleri / operasyonel / destek

ÇIKTI: Yalnızca JSON dizisi döndür; markdown çiti veya açıklama yazma. Her girdi için tam bir öğe üret; i alanı girdi numarasıyla eşleşsin.
"""

#: Alt kategori yükü: ana kategori kodu -> [(alt kod, Türkçe etiket)].
PerspectiveOptions = dict[str, list[tuple[str, str]]]


def _build_prompt(
    texts: list[str],
    available_categories: list[str],
    few_shot: tuple[FewShotExample, ...],
    system_prompt: str | None = None,
    perspective_options: PerspectiveOptions | None = None,
    category_descriptions: dict[str, str] | None = None,
    analysis_profile: str = "tr",
    terminology: str = "",
    tenant_context: str | None = None,
) -> str:
    parts: list[str] = [system_prompt or UNIFIED_SYSTEM_PROMPT]
    available_categories = ensure_fallback_category(available_categories)
    multilingual = analysis_profile == "mena" or any(has_arabic_script(text) for text in texts)
    if multilingual:
        parts.append(MENA_DIRECTIVE)
        if terminology:
            parts.append(terminology)
    if category_descriptions:
        # 2026-08-10 — çıplak kod listesi yerine tanımlı liste:
        # gold4 taban çizgisinde kategori %76,4 / belirsiz %14,8'in
        # ana nedeni tanımsızlıktı.
        parts.append("Ana kategori kodları ve tanımları:")
        for code in available_categories:
            desc = category_descriptions.get(code)
            parts.append(f"- {code}: {desc}" if desc else f"- {code}")
    else:
        parts.append("Kategori kodları: " + ", ".join(available_categories))

    if perspective_options:
        parts.append(
            "\nAna kategori başına ALT KATEGORİ kodları (p alanı için) — "
            "listede olmayan bir kod ASLA yazma:"
        )
        for main_code in available_categories:
            options = perspective_options.get(main_code)
            if not options:
                continue
            rendered = "; ".join(f"{code} = {label}" for code, label in options)
            parts.append(f"- {main_code}: {rendered}")

    few_shot = tuple(example for example in few_shot if example.category in available_categories)
    if few_shot:
        parts.append(
            "\nBu işletmenin geçmiş İNSAN DÜZELTMELERİ — aynı dili/deseni "
            "taşıyan yorumlarda bu kararları örnek al:"
        )
        for example in few_shot:
            reason = f" (gerekçe: {example.reason})" if example.reason else ""
            parts.append(
                f'- "{example.text[:200]}" -> duygu={example.sentiment_label}, '
                f"kategori={example.category}{reason}"
            )

    # Kurum istemi varsayılanı tamamen değiştirebilir; aşama tanımları bu
    # yüzden her zaman eklenen kuyrukta (bkz. imga_core.journey).
    parts.append("\n" + CLASSIFICATION_RULES)
    parts.append("- p yalnızca seçilen ana kategorinin alt listesinden seçilir. Uymuyorsa yazma.")
    if perspective_options and "diger" in available_categories:
        active_codes = {code for code, _ in perspective_options.get("diger", [])}
        parts.extend(diger_rules(active_codes))
        if rule := tenant_context_rule(tenant_context, active_codes):
            parts.append(rule)
    parts.append("\n" + JOURNEY_STAGE_RULE)
    parts.append("\nYorumlar:")
    for i, text in enumerate(texts):
        single_line = " ".join(text.split())
        if multilingual:
            if len(single_line) > 6000:
                raise LLMProviderError(
                    "MENA input exceeds 6000 characters; split the message explicitly."
                )
            parts.append(json.dumps({"i": i, "text": single_line}, ensure_ascii=False))
        else:
            parts.append(f"{i}: {single_line[:600]}")
    parts.append(
        '\nJSON dizisi döndür; her öğe {"i", "s", "sc", "c", "cc"} '
        'alanlarını taşımalı, uygunsa "p" (alt kategori), "e" '
        '(deneyim: dijital|operasyonel) ve "j" (yolculuk aşaması: '
        f"{JOURNEY_STAGE_CODES_INLINE}) alanlarını da ekle. "
        'Ayrıca her öğeye "w" ve "q" (true|false) yaz.'
    )
    return "\n".join(parts)


def _map_sdk_error(exc: Exception) -> Exception:
    """SDK hatasını rotator sözlüğüne çevir — RateLimit/InvalidKey
    rotasyonu tetikler, kalanlar LLMProviderError olarak akar.
    (rotating_gemini._maybe_rotate ile aynı sniff semantiği.)"""
    text = str(exc).lower()
    if "429" in text or "resource_exhausted" in text or ("rate" in text and "limit" in text):
        return RateLimitError()
    if "api key" in text or "api_key" in text or "401" in text or "403" in text:
        return InvalidKeyError(str(exc))
    return LLMProviderError(f"Gemini unified call failed: {exc}")


def _token_count(usage: object, field: str) -> int | str:
    value = usage.get(field) if isinstance(usage, dict) else None
    return value if type(value) is int else "-"


class GeminiUnifiedEngine:
    """Rotator-bilinçli birleşik sınıflandırıcı. Tek kullanım/job —
    rotator durumu job başında taze kurulur (RotatingGeminiProvider
    ile aynı yaşam döngüsü)."""

    def __init__(
        self,
        keys: list[GeminiKey],
        *,
        model_name: str,
        call_batch_size: int = DEFAULT_CALL_BATCH_SIZE,
        concurrency: int = DEFAULT_CONCURRENCY,
        # Sprint 11.3 — /settings/prompts'tan tenant override'ı;
        # None = koddaki UNIFIED_SYSTEM_PROMPT.
        system_prompt: str | None = None,
        # OpenRouter entegrasyonu — "gemini" | "openrouter". Prompt,
        # şema ve parse sağlayıcı-nötr; yalnız ham üretim çağrısı
        # dallanır (_generate_sync).
        provider: str = "gemini",
        analysis_profile: str = "tr",
        terminology: str = "",
        tenant_context: str | None = None,
    ) -> None:
        if not keys:
            raise ValueError("GeminiUnifiedEngine requires at least one key")
        self._rotator = GeminiKeyRotator(keys)
        self._model_name = model_name
        self._call_batch_size = max(1, call_batch_size)
        self._concurrency = max(1, concurrency)
        self._system_prompt = system_prompt
        self._provider = provider
        self.analysis_profile = analysis_profile
        self._mena_semaphore = asyncio.Semaphore(max(1, min(concurrency, 3)))
        self._terminology = terminology
        self._tenant_context = tenant_context
        if analysis_profile == "mena":
            self._call_batch_size = min(self._call_batch_size, 10)
        self._hard_timeout = (
            _HARD_TIMEOUT_SECONDS_OPENROUTER if provider == "openrouter" else _HARD_TIMEOUT_SECONDS
        )

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def provider(self) -> str:
        return self._provider

    async def classify_unified_batch_async(
        self,
        texts: list[str],
        *,
        available_categories: list[str],
        few_shot: tuple[FewShotExample, ...] = (),
        perspective_options: PerspectiveOptions | None = None,
        category_descriptions: dict[str, str] | None = None,
    ) -> tuple[list[UnifiedPrediction], UnifiedBatchStats]:
        """Tüm metinler için birleşik tahmin döndürür.

        İlk turdaki çağrı hataları tüm gruplarda yayılır. Çok dilli gruplarda
        eksik satır denemelerinin hataları da yayılır. Diğer
        gruplarda eksik kalan satırlar nötr/belirsiz ile doldurulur.
        İsteğe bağlı alanların onarımı tüm gruplarda ilk yanıtı korur.
        """
        if not texts:
            return [], UnifiedBatchStats()
        if not available_categories:
            raise LLMProviderError("available_categories must be non-empty")

        stats = UnifiedBatchStats()
        started = time.monotonic()
        multilingual = self.analysis_profile == "mena" or any(
            has_arabic_script(text) for text in texts
        )
        semaphore = self._mena_semaphore if multilingual else asyncio.Semaphore(self._concurrency)
        call_size = min(self._call_batch_size, 10) if multilingual else self._call_batch_size
        reask_missing_rows = self._provider == "openrouter"
        results: dict[int, UnifiedPrediction] = {}
        repairs: list[list[int]] = []

        async def _request(indices: list[int]) -> dict[int, UnifiedPrediction]:
            async with semaphore:
                return await self._call_with_rotation(
                    [texts[i] for i in indices],
                    available_categories,
                    few_shot,
                    stats,
                    perspective_options,
                    category_descriptions,
                )

        async def _one_call(indices: list[int]) -> None:
            predictions = await _request(indices)
            for local_idx, prediction in predictions.items():
                results[indices[local_idx]] = prediction
            if len(indices) < 5:
                return
            missing = [
                indices[i] for i in sorted(predictions) if predictions[i].experience_type is None
            ]
            if missing and 2 * len(missing) >= len(predictions):
                middle = (len(missing) + 1) // 2
                repairs.append(missing[:middle])
                if middle < len(missing):
                    repairs.append(missing[middle:])

        async def _repair(indices: list[int]) -> None:
            stats.experience_retry_calls += 1
            try:
                predictions = await _request(indices)
            except Exception as exc:
                _logger.warning("Unified experience retry failed: %s", type(exc).__name__)
                return
            for local_idx, retry in predictions.items():
                index = indices[local_idx]
                first = results[index]
                repaired = replace(
                    first,
                    experience_type=retry.experience_type,
                    journey_stage=first.journey_stage or retry.journey_stage,
                )
                if repaired != first:
                    results[index] = repaired
                    stats.experience_repaired_rows += 1

        pending = list(range(len(texts)))
        reasks = _MISSING_ROW_REASK_ROUNDS if reask_missing_rows else 0
        for round_number in range(reasks + 1):
            if round_number:
                pending = [i for i in pending if i not in results]
                if not pending:
                    break
                _logger.warning(
                    "unified classification re-ask round=%d missing_rows=%d total_rows=%d",
                    round_number,
                    len(pending),
                    len(texts),
                )
            tasks = [
                asyncio.create_task(_one_call(pending[offset : offset + call_size]))
                for offset in range(0, len(pending), call_size)
            ]
            try:
                await asyncio.gather(*tasks)
            except BaseException as exc:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                if round_number == 0 or multilingual or not isinstance(exc, Exception):
                    raise
                _logger.warning(
                    "unified classification re-ask round=%d failed error=%s",
                    round_number,
                    type(exc).__name__,
                )
                break

        # Prioritize omitted rows before spending capacity on optional fields.
        if repairs:
            await asyncio.gather(*(_repair(indices) for indices in repairs))
            _logger.info(
                "unified classification experience_retry_calls=%d experience_repaired_rows=%d",
                stats.experience_retry_calls,
                stats.experience_repaired_rows,
            )
        stats.duration_ms = int((time.monotonic() - started) * 1000)

        ordered: list[UnifiedPrediction] = []
        for i, _ in enumerate(texts):
            prediction = results.get(i)
            if prediction is None:
                if multilingual:
                    raise LLMProviderError("MENA classification omitted an input row")
                # Model bu index'i atladıysa nötr/belirsiz ile doldur —
                # satır kaybetmek yok; düşük güven manuel inceleme
                # bayrağını zaten tetikler.
                prediction = UnifiedPrediction(
                    sentiment_label=LABEL_NEUTRAL,
                    sentiment_score=0.0,
                    category="belirsiz",
                    category_confidence=0.0,
                )
            ordered.append(prediction)
        filled_rows = len(texts) - len(results)
        if filled_rows:
            _logger.warning(
                "unified classification filled rows=%d total_rows=%d with the neutral fallback",
                filled_rows,
                len(texts),
            )
        return ordered, stats

    async def confirm_questions_async(
        self, texts: list[str], stats: UnifiedBatchStats
    ) -> dict[int, bool]:
        """Confirm candidates only. A failed request leaves its own rows unanswered."""
        semaphore = asyncio.Semaphore(self._concurrency)
        answers: dict[int, bool] = {}

        async def _one_call(offset: int) -> None:
            chunk = texts[offset : offset + QUESTION_BATCH_SIZE]
            prompt = build_question_prompt(chunk)
            usage = UnifiedBatchStats()

            def _generate(api_key: str) -> str:
                if self._provider == "openrouter":
                    return self._generate_raw_openrouter(api_key, prompt, usage, question=True)
                return self._generate_raw_gemini(api_key, prompt, usage, question=True)

            async with semaphore:
                try:
                    raw = await self._run_with_rotation(_generate, usage)
                    parsed = parse_question_answers(raw, len(chunk))
                    answers.update((offset + i, answer) for i, answer in parsed.items())
                except Exception as exc:
                    _logger.warning("Question confirmation failed: %s", type(exc).__name__)
                finally:
                    stats.calls += usage.calls
                    stats.failed_calls += usage.failed_calls
                    stats.input_tokens += usage.input_tokens
                    stats.output_tokens += usage.output_tokens

        await asyncio.gather(*(_one_call(i) for i in range(0, len(texts), QUESTION_BATCH_SIZE)))
        return answers

    async def _call_with_rotation(
        self,
        chunk: list[str],
        available_categories: list[str],
        few_shot: tuple[FewShotExample, ...],
        stats: UnifiedBatchStats,
        perspective_options: PerspectiveOptions | None = None,
        category_descriptions: dict[str, str] | None = None,
    ) -> dict[int, UnifiedPrediction]:
        prompt = _build_prompt(
            chunk,
            available_categories,
            few_shot,
            self._system_prompt,
            perspective_options,
            category_descriptions,
            self.analysis_profile,
            self._terminology,
            tenant_context=self._tenant_context,
        )

        def _generate(api_key: str) -> dict[int, UnifiedPrediction]:
            return self._generate_sync(
                api_key, prompt, chunk, available_categories, stats, perspective_options
            )

        return await self._run_with_rotation(_generate, stats)

    async def _run_with_rotation(
        self, generate: Callable[[str], _Result], stats: UnifiedBatchStats
    ) -> _Result:
        async def _operation(api_key: str) -> _Result:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(generate, api_key),
                    timeout=self._hard_timeout,
                )
            except TimeoutError as exc:
                stats.failed_calls += 1
                raise LLMProviderError(
                    f"{self._provider} unified call timed out at asyncio "
                    f"safety net ({self._hard_timeout:.0f}s)"
                ) from exc

        # 2026-08-10 — tek-anahtarli kurumda ~870 cagrinin birinde tek
        # bir saglayici takilmasi (timeout/5xx) rotasyonu aninda
        # tuketip 21k'lik isi olduruyordu. Rotasyon anahtar durumunu
        # cagrilar arasi sifirlar; ayni anahtara kisa bekleme ile 3
        # sans ver (benchmark harness'i ayni modeli 4 denemeyle
        # sorunsuz bitirdi). Surekli kesinti yine is-seviyesi hataya
        # gider — sessiz dusuk-kalite yol yok.
        attempts = len(_ROTATION_RETRY_DELAYS) + 1
        for attempt in range(attempts):
            try:
                result, winning_key = await self._rotator.call_with_rotation(_operation)
                break
            except AllKeysExhaustedError:
                if attempt == attempts - 1:
                    raise
                delay = _ROTATION_RETRY_DELAYS[attempt]
                _logger.warning(
                    "GeminiUnifiedEngine: rotation exhausted "
                    "(attempt %d/%d), retrying chunk in %.0fs",
                    attempt + 1,
                    attempts,
                    delay,
                )
                await asyncio.sleep(delay)
        _logger.debug(
            "GeminiUnifiedEngine: chunk served by key label=%s",
            winning_key.label,
        )
        return result

    def _generate_sync(
        self,
        api_key: str,
        prompt: str,
        chunk: list[str],
        available_categories: list[str],
        stats: UnifiedBatchStats,
        perspective_options: PerspectiveOptions | None = None,
    ) -> dict[int, UnifiedPrediction]:
        if self._provider == "openrouter":
            raw = self._generate_raw_openrouter(api_key, prompt, stats)
        else:
            raw = self._generate_raw_gemini(api_key, prompt, stats)
        # 2026-08-10 OOM vakasi: GLM 5.2 gecerli JSON'u ```json citiyle
        # sardi; ciplak json.loads reddedince HER chunk klasik BERT
        # fallback'ine dustu ve worker bellekten oldu. Cit soy + dizi
        # govdesini cikar — openrouter/gemini structured yollariyla
        # ayni tolerans.
        from imga_core.llm.gemini import _strip_markdown_fences

        cleaned = _strip_markdown_fences(raw)
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as exc:
            start = cleaned.find("[")
            end = cleaned.rfind("]")
            if start != -1 and end > start:
                try:
                    data = json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    raise LLMProviderError(
                        f"{self._provider} unified returned non-JSON: {raw[:200]!r}"
                    ) from exc
            else:
                raise LLMProviderError(
                    f"{self._provider} unified returned non-JSON: {raw[:200]!r}"
                ) from exc
        if not isinstance(data, list):
            raise LLMProviderError(f"Expected JSON array, got {type(data).__name__}")

        available_categories = ensure_fallback_category(available_categories)
        multilingual = self.analysis_profile == "mena" or any(
            has_arabic_script(text) for text in chunk
        )
        if multilingual:
            seen: set[int] = set()
            for entry in data:
                if not isinstance(entry, dict):
                    raise LLMProviderError("MENA response contains a non-object row")
                idx = entry.get("i")
                if type(idx) is not int or idx in seen or not 0 <= idx < len(chunk):
                    raise LLMProviderError("MENA response has invalid or duplicate row indices")
                seen.add(idx)
                if (
                    entry.get("s") not in _VALID_LABELS
                    or entry.get("c") not in available_categories
                ):
                    raise LLMProviderError("MENA response contains invalid classification codes")
                if entry.get("l") not in ("ar", "ur", "en", "tr", "other", "und"):
                    raise LLMProviderError("MENA response must identify each row's language")
                for key, low, high in (("sc", -1, 1), ("cc", 0, 1)):
                    value = entry.get(key)
                    if (
                        not isinstance(value, int | float)
                        or isinstance(value, bool)
                        or not math.isfinite(value)
                        or not low <= value <= high
                    ):
                        raise LLMProviderError("MENA response contains invalid scores")
                if (
                    (entry["s"] == LABEL_NEUTRAL and abs(entry["sc"]) > 0.05)
                    or (entry["s"] == LABEL_NEGATIVE and entry["sc"] >= 0)
                    or (entry["s"] == LABEL_POSITIVE and entry["sc"] <= 0)
                ):
                    raise LLMProviderError("MENA sentiment label and score disagree")
            if len(seen) != len(chunk):
                raise LLMProviderError("MENA response omitted input rows")

        valid_categories = set(available_categories)
        # Alt kategori kodu YALNIZCA seçilen ana kategorinin listesinden
        # kabul edilir: model "kargo" der ama faturalama alt kodu
        # yazarsa None'a düşer ve çağıran keyword sezgiseline geçer.
        valid_perspectives: dict[str, set[str]] = {
            main: {code for code, _ in options}
            for main, options in (perspective_options or {}).items()
        }
        parsed: dict[int, UnifiedPrediction] = {}
        for entry in data:
            if not isinstance(entry, dict):
                continue
            try:
                idx = int(entry["i"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (0 <= idx < len(chunk)) or idx in parsed:
                continue
            label = str(entry.get("s", LABEL_NEUTRAL))
            if label not in _VALID_LABELS:
                label = LABEL_NEUTRAL
            try:
                score = max(-1.0, min(1.0, float(entry.get("sc", 0.0))))
            except (TypeError, ValueError):
                score = 0.0
            category = str(entry.get("c", "belirsiz"))
            if category not in valid_categories:
                category = "belirsiz"
            try:
                confidence = max(0.0, min(1.0, float(entry.get("cc", 0.0))))
            except (TypeError, ValueError):
                confidence = 0.0
            raw_perspective = entry.get("p")
            if multilingual and entry.get("l") in {"und", "other"}:
                confidence = min(confidence, 0.3)
            perspective: str | None = None
            if isinstance(raw_perspective, str) and raw_perspective.strip():
                candidate = raw_perspective.strip()
                if candidate in valid_perspectives.get(category, frozenset()):
                    perspective = candidate
            raw_experience = entry.get("e")
            experience: str | None = None
            if isinstance(raw_experience, str):
                exp_candidate = raw_experience.strip().lower()
                if exp_candidate in ("dijital", "operasyonel"):
                    experience = exp_candidate
            parsed[idx] = UnifiedPrediction(
                sentiment_label=label,
                sentiment_score=score,
                category=category,
                category_confidence=confidence,
                language=entry.get("l") if isinstance(entry.get("l"), str) else None,
                perspective_code=perspective,
                experience_type=experience,
                journey_stage=normalize_journey_stage(entry.get("j")),
                employee_voice=entry.get("w") is True,
                genuine_question=parse_question(entry.get("q")),
            )
        if not parsed:
            raise LLMProviderError("Gemini unified response contained no usable entries")
        return parsed

    def _generate_raw_gemini(
        self,
        api_key: str,
        prompt: str,
        stats: UnifiedBatchStats,
        *,
        question: bool = False,
    ) -> str:
        from google import genai
        from google.genai import types as genai_types

        mena = self.analysis_profile == "mena" or MENA_DIRECTIVE in prompt
        client = genai.Client(
            api_key=api_key,
            http_options=genai_types.HttpOptions(
                timeout=45_000,
                retry_options=genai_types.HttpRetryOptions(attempts=1),
            )
            if mena
            else None,
        )
        try:
            response = client.models.generate_content(
                model=self._model_name,
                contents=prompt,
                config=genai_types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=QUESTION_SCHEMA if question else _RESPONSE_SCHEMA,
                    temperature=0.1,
                ),
            )
        except Exception as exc:
            stats.failed_calls += 1
            raise _map_sdk_error(exc) from exc
        finally:
            client.close()

        stats.calls += 1
        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            stats.input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
            stats.output_tokens += int(getattr(usage, "candidates_token_count", 0) or 0)

        raw = getattr(response, "text", None)
        if not raw:
            raise LLMProviderError("Empty response text from Gemini (unified)")
        return str(raw)

    def _generate_raw_openrouter(
        self,
        api_key: str,
        prompt: str,
        stats: UnifiedBatchStats,
        *,
        question: bool = False,
    ) -> str:
        # httpx + OpenRouter REST — sağlayıcı yardımcıları openrouter
        # modülünden paylaşılır (hata eşleme + usage şekli oradakiyle
        # birebir aynı kalsın diye).
        import httpx

        from imga_core.llm.openrouter import (
            OPENROUTER_BASE_URL,
            _attribution_headers,
            _extract_usage,
            _read_body,
        )

        payload = {
            "model": self._model_name,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0.1,
            # max_tokens olmadan OpenRouter modelin maksimumunu varsayıyor
            # ve düşük bakiyede karşılanabilirlik kontrolü 402 ile sonuçlanıyor.
            # 2026-12-04, glm-5.4: başarılı çağrılarda ortalama 10,7k, en çok
            # 14,4k çıktı tokenı ölçüldü. 16384 tavanında boş yanıtlar da geldi.
            "max_tokens": _OPENROUTER_MAX_OUTPUT_TOKENS,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "imga_question_confirm" if question else "imga_unified_batch",
                    "strict": False,
                    "schema": QUESTION_SCHEMA if question else _RESPONSE_SCHEMA,
                },
            },
        }
        started = time.monotonic()
        resp: httpx.Response | None = None
        body: dict[str, Any] = {}
        finish = "-"
        error_type: str | None = None
        usage_error: Exception | None = None
        try:
            # Transport zaman asimi asyncio emniyet aginin (240s) hemen
            # altinda — 40s'lik eski deger agi anlamsizlastiriyordu.
            mena = self.analysis_profile == "mena" or MENA_DIRECTIVE in prompt
            with httpx.Client(timeout=httpx.Timeout(45.0 if mena else 230.0)) as client:
                resp = client.post(
                    f"{OPENROUTER_BASE_URL}/chat/completions",
                    headers=_attribution_headers(api_key),
                    json=payload,
                )
            body = _read_body(resp)
            choices = body.get("choices")
            first = choices[0] if isinstance(choices, list) and choices else None
            reason = first.get("finish_reason") if isinstance(first, dict) else None
            finish = reason if isinstance(reason, str) and reason else "-"
            try:
                usage = _extract_usage(body)
            except (TypeError, ValueError, OverflowError) as exc:
                # Geçersiz token sayısı kesilme veya boş yanıt hatasını örtmemeli.
                usage_error = exc
            else:
                if usage is not None:
                    stats.input_tokens += usage["input"]
                    stats.output_tokens += usage["output"]
            if finish == "length":
                output_tokens = _token_count(body.get("usage"), "completion_tokens")
                raise LLMProviderError(
                    f"OpenRouter unified call truncated (finish_reason=length, "
                    f"output_tokens={output_tokens}, max_tokens={_OPENROUTER_MAX_OUTPUT_TOKENS})"
                )
            if first is None:
                raise LLMProviderError(
                    "OpenRouter unified call failed: OpenRouter response has no choices"
                )
            message = first.get("message") if isinstance(first, dict) else None
            raw = message.get("content") if isinstance(message, dict) else None
            if not isinstance(raw, str) or not raw.strip():
                raise LLMProviderError(
                    f"OpenRouter unified call failed: Empty response text from OpenRouter "
                    f"(finish_reason={finish})"
                )
        except (RateLimitError, InvalidKeyError, LLMProviderError) as exc:
            error_type = type(exc).__name__
            raise
        except Exception as exc:
            error_type = type(exc).__name__
            raise LLMProviderError(f"OpenRouter unified call failed: {exc}") from exc
        except BaseException as exc:
            error_type = type(exc).__name__
            raise
        else:
            if usage_error is not None:
                error_type = type(usage_error).__name__
                raise usage_error
            return raw
        finally:
            if error_type is None:
                stats.calls += 1
            else:
                stats.failed_calls += 1
            upstream = body.get("provider")
            raw_usage = body.get("usage")
            details = (
                raw_usage.get("completion_tokens_details") if isinstance(raw_usage, dict) else None
            )
            _logger.info(
                "openrouter %s call model=%s upstream=%s status=%s finish=%s "
                "input_tokens=%s output_tokens=%s reasoning_tokens=%s outcome=%s seconds=%.1f",
                "question_confirm" if question else "unified",
                self._model_name,
                upstream if isinstance(upstream, str) and upstream else "-",
                resp.status_code if resp is not None else "-",
                finish,
                _token_count(raw_usage, "prompt_tokens"),
                _token_count(raw_usage, "completion_tokens"),
                _token_count(details, "reasoning_tokens"),
                error_type or "ok",
                time.monotonic() - started,
            )


__all__ = [
    "DEFAULT_CALL_BATCH_SIZE",
    "FewShotExample",
    "GeminiUnifiedEngine",
    "PerspectiveOptions",
    "UnifiedBatchStats",
    "UnifiedPrediction",
]
