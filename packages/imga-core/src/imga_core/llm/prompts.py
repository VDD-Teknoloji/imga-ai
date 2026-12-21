"""LLM prompts for category classification.

Single-source-of-truth Turkish prompt used by every provider. Categories
are interpolated at call time (since tenants may extend or disable them).
"""

from __future__ import annotations

from collections.abc import Iterator, Set
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Final

from imga_core.categories.taxonomy import ensure_fallback_category

CLASSIFICATION_RULES: Final[str] = """Öncelikli kurallar:
- "belirsiz" yalnızca konusu anlaşılamayacak kadar kısa veya anlaşılmaz mesajlar içindir. Konu hiçbir etkin kategoriye uymuyorsa, asıl konu başka markaysa veya mesaj genel bir yorumsa "diger" seç.
- Diğer durumlarda en iyi eşleşen kodu seç; ilgisiz kategoriye zorlama. "musteri_hizmetleri" destek ya da hizmet birimiyle iletişim içindir (yanıt bekleme, geri arama talebi, temsilci davranışı); başka konular için kullanma.
- w=true yalnızca yazan kişi Kurumun kendi çalışanıysa (mevcut veya eski; kurye, çağrı merkezi, mağaza dahil) ve kendi çalışma koşullarını (ücret, mesai, yönetim, muamele) anlatıyorsa. Müşterinin, tedarikçinin, taşıyıcının veya başka firma temsilcisinin iş yazışması ve personelden yakınan müşteri için w=false.
- q=true yalnızca bilgi isteyen ve yanıt bekleyen gerçek sorularda ("Kargom nerede?", "İade nasıl yapılır?"). Sitem, alay ve retorik sorular dahil diğerlerinde q=false ("Böyle rezalet olur mu?", "Bir ürün dört kez bozuk gönderilir mi!"). q, s ve sc kararını etkilemez: gecikme ya da sorun bildiren soru yine NEGATIF'tir."""

_DIGER_GUIDANCE: Final = {
    "marka_itibari": 'Kurumun geneli hakkında görüş (boykot, güven, "bir daha asla")',
    "fiyat_karsilastirma": "Fiyat veya rakip karşılaştırması",
    "sektor_geneli": "Sektöre, düzenleyici kuruma veya birçok şirkete birden eleştiri",
    "baska_marka_konu_disi": "Asıl konu başka bir şirket veya yazan başka bir şirketin hesabı",
    "genel_yorum": "Diğer durumlar",
}


def diger_rules(active_codes: Set[str], *, category_field: str = "c") -> list[str]:
    if not active_codes:
        return []
    return [
        f'- {category_field}="diger" ise p mutlaka "diger" alt listesinden seçilir.',
        *(f"  {hint} → {code}" for code, hint in _DIGER_GUIDANCE.items() if code in active_codes),
    ]


# The public trial uses the shared, single-review classifier. Keep its options
# local to the request, including the provider's asyncio.to_thread calls.
_classic_diger: ContextVar[frozenset[str]] = ContextVar("classic_diger", default=frozenset())


@contextmanager
def classic_diger_options(codes: frozenset[str]) -> Iterator[None]:
    token = _classic_diger.set(codes)
    try:
        yield
    finally:
        _classic_diger.reset(token)


CLASSIFICATION_SYSTEM_PROMPT: Final[
    str
] = """Sen Türkçe müşteri şikayetlerini iş birimlerine sınıflandıran bir asistansın.

Aşağıdaki kategorilerden EN UYGUN olanını seç:
{categories}

Şikayet metni:
{text}

Yanıt kuralları:
1. Sadece yukarıdaki kategori kodlarından birini kullan
2. Confidence 0.0-1.0 arasında, ne kadar emin olduğunu yansıtsın
3. Reasoning 1-2 cümle, neden bu kategoriyi seçtiğini açıkla

{rules}

JSON formatında cevap ver:
{{"primary": "kategori_kodu", "confidence": 0.0-1.0, "reasoning": "açıklama", "w": true|false, "q": true|false}}
"""


# Structured-output schema enforced via Gemini's response_schema. Provider-
# agnostic JSON Schema dialect; other providers can ignore or translate.
CLASSIFICATION_RESPONSE_SCHEMA: Final[dict[str, object]] = {
    "type": "object",
    "properties": {
        "primary": {"type": "string"},
        "confidence": {"type": "number"},
        "reasoning": {"type": "string"},
        "w": {"type": "boolean"},
        "q": {"type": "boolean"},
    },
    "required": ["primary", "confidence", "reasoning"],
}


def parse_diger_perspective(primary: str, value: object) -> str | None:
    if primary == "diger" and isinstance(value, str) and value in _classic_diger.get():
        return value
    return None


def classification_response_schema() -> dict[str, object]:
    codes = _classic_diger.get()
    if not codes:
        return CLASSIFICATION_RESPONSE_SCHEMA
    properties = CLASSIFICATION_RESPONSE_SCHEMA["properties"]
    assert isinstance(properties, dict)
    return {
        **CLASSIFICATION_RESPONSE_SCHEMA,
        "properties": {**properties, "p": {"type": "string", "enum": sorted(codes)}},
    }


def build_classification_prompt(text: str, available_categories: list[str]) -> str:
    """Render the classification prompt with the given category list."""
    categories_block = "\n".join(f"- {c}" for c in ensure_fallback_category(available_categories))
    rules = [CLASSIFICATION_RULES]
    if codes := _classic_diger.get():
        rules.append("diger alt listesi: " + ", ".join(sorted(codes)))
        rules.extend(diger_rules(codes, category_field="primary"))
    return CLASSIFICATION_SYSTEM_PROMPT.format(
        rules="\n".join(rules),
        categories=categories_block,
        text=text,
    )
