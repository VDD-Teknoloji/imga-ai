"""Kurum onboarding — AI kategori önerisi (2026-08-18, WS1).

İki adımlı akış:

  1. ``suggest_categories`` — tenant'ın sektör/büyüklük/iş tanımı/terim
     sözlüğü + (varsa) son yorumlarından bir örneklemi TEK structured
     LLM çağrısına gönderir; öneri PERSIST EDİLMEZ, yalnız döner.
     Kullanıcı /settings ya da onboarding sihirbazında öneriyi görür,
     istediği alt kümeyi seçer.
  2. ``apply_categories`` — seçilen alt küme tek transaction'da yazılır:
     custom ``Category`` satırları (``TenantConfigService.
     create_custom_category``), ``CategoryTaxonomy`` satırları
     (``tenant_config_service.create_taxonomy_entry`` — /tenants/me/
     taxonomies POST ile aynı yardımcı, kod tekrarı önlenir) ve globalleri
     kapatma (``TenantConfigService.toggle_category``).

Akış SWOT/OKR/brifing servisleriyle aynı iskeleti paylaşır (kimlik
yükleme -> sağlayıcı kurulum -> rotator ile çağrı -> hata sınıflama),
ama İKİ bilinçli sadeleştirmeyle:

  * Yeni bir ``generate_category_suggestion`` sağlayıcı metodu YOK —
    imga-core bu dalga donduruldu (Dalga-1 migration ajanı dışında
    kimse dokunmuyor). Dört ``generate_*`` metodu (swot/okr/root_cause/
    executive_briefing) hepsi ``_generate_structured``'a aynı imzayla
    (api_key, system_prompt, user_prompt, response_schema, model_name,
    temperature, top_p, max_output_tokens) yönlenen ince sarmalayıcı;
    ``generate_root_cause`` ödünç alınır (isim sızmaz — yalnız bu
    modülün içinde görünür, audit/log tarafında ayrı bir
    ``call_type`` kullanılmaz, bkz. aşağıdaki not).
  * ``llm_call_audit`` satırı — B5 (süper-admin denetim raporu)
    kapsamında artık YAZILIYOR: migration 0045 ``ck_llm_call_audit_
    call_type`` kısıtına ``onboarding_suggest`` değerini ekliyor;
    bu servis SWOT/root_cause'daki ``LLMCallAuditor`` sarmalamasını
    birebir izler (``related_entity_type='tenant'`` — öneri henüz
    hiçbir satıra bağlı değil, kurumun kendisine bağlanır).
  * Sistem prompt'u artık ``select_prompt(..., "onboarding_suggest")``
    üzerinden DB override > kod sabiti sırasıyla seçilir (B1c) — kod
    sabiti ``ONBOARDING_SUGGEST_SYSTEM_PROMPT`` (public, ``tenant_
    prompt_templates.py``'nin kataloğu bunu okur). Kullanıcı prompt'u
    kasıtlı olarak DEĞİŞMEDİ: ``_render_user_prompt`` prosedürel bir
    Python fonksiyonu (Jinja şablonu değil — ``unified_classifier``
    ile aynı gerekçe), bu yüzden select_prompt'a yalnızca birincil
    yapı taşları (sektör/büyüklük/iş tanımı/terimler/global kodlar/
    örnek yorumlar) ``variables`` olarak geçirilir; DB override bugün
    yalnız system_prompt'u anlamlı biçimde değiştirebilir (katalogda
    ``user_prompt_editable=False``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from uuid import UUID

from imga_core.categories.taxonomy import (
    CATEGORY_DESCRIPTIONS_TR,
    GLOBAL_CATEGORY_CODES,
)
from imga_core.llm import (
    AllKeysExhaustedError,
    GeminiKeyRotator,
    InvalidKeyError,
    LLMError,
)
from imga_db.models import Category, CategoryTaxonomy, Review, TaxonomyEditAudit, Tenant
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.category_codes import valid_primary_codes
from imga_api.services.category_setup import (
    CategorySetupSelection,
    category_setup_pending,
    list_queued_batches,
    sample_pending_texts,
    setup_taxonomies,
)
from imga_api.services.llm_credentials import (
    NoCredentialsError,
    load_active_llm_keys,
    mark_keys_failed,
)
from imga_api.services.llm_provider_factory import (
    StructuredProvider,
    build_structured_provider,
    resolve_model_name,
)
from imga_api.services.review_scope import customer_reviews
from imga_api.services.strategic_constants import (
    company_size_label,
    industry_label,
)
from imga_api.services.tenant_config_service import (
    FIXED_GLOBAL_CODES,
    CategoryCodeArchivedError,
    CategoryCodeConflictError,
    TenantConfigService,
    create_taxonomy_entry,
    taxonomy_state,
)

_logger = logging.getLogger(__name__)

# snake_case ASCII; bir alfa öncü, sonra alfa/rakam/alt çizgi —
# routes/tenant_taxonomies.py'deki _CODE_RE ile aynı kural.
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_CODE_MAX = 64
_LABEL_MAX = 128

SAMPLE_LIMIT_DEFAULT = 100
_SAMPLE_LIMIT_MAX = 300
_SAMPLE_SNIPPET_MAX_CHARS = 400
_TOP_CATEGORIES_MAX = 8
_SUBCATEGORIES_MAX = 20


class OnboardingServiceError(Exception):
    """Doğrulama / iş kuralı hatası — route 4xx'e çevirir."""


class OnboardingResponseInvalidError(OnboardingServiceError):
    """LLM'in döndürdüğü JSON, normalize sonrası kullanılabilir hiçbir
    öneri içermiyor (hepsi çakışma/şekil nedeniyle elendi)."""


SampleSource = Literal["reviews", "pending_batches", "none"]


@dataclass(frozen=True, slots=True)
class SuggestedCategory:
    code: str
    label_tr: str
    description: str
    approx_share_pct: int | None = None


@dataclass(frozen=True, slots=True)
class GlobalUsage:
    code: str
    approx_share_pct: int


@dataclass(frozen=True, slots=True)
class SuggestedTaxonomy:
    code: str
    label_tr: str
    primary_category_code: str


@dataclass(frozen=True, slots=True)
class CategorySuggestion:
    top_categories: list[SuggestedCategory] = field(default_factory=list)
    subcategories: list[SuggestedTaxonomy] = field(default_factory=list)
    disable_global_codes: list[str] = field(default_factory=list)
    rationale: str = ""
    global_usage: list[GlobalUsage] = field(default_factory=list)
    sample_source: SampleSource = "none"
    sample_count: int = 0


@dataclass(frozen=True, slots=True)
class AppliedCategoriesResult:
    created_categories: list[str] = field(default_factory=list)
    created_taxonomies: list[str] = field(default_factory=list)
    disabled_global_codes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# LLM sözleşmesi
# ---------------------------------------------------------------------------

# Gemini SDK'nın proto-tabanlı Schema tipi minItems/maxItems bilmez
# (8.3.6.6 round-1 çökmesi, bkz. swot_v1.py); enum yalnız
# "type": "string" ile birlikte kabul edilir (round-3 çökmesi). İkisi
# de burada tekrarlanmadı çünkü bu şema enum KULLANMIYOR.
#
# Public (B8) — tenant_prompt_templates.py._build_code_defaults()
# kataloğu bunu okur; swot/okr/briefing'deki *_RESPONSE_SCHEMA
# sabitleriyle aynı görünürlük düzeyi.
ONBOARDING_SUGGEST_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "top_categories",
        "subcategories",
        "disable_global_codes",
        "rationale",
    ],
    "properties": {
        "top_categories": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "label_tr", "description"],
                "properties": {
                    "code": {"type": "string"},
                    "label_tr": {"type": "string"},
                    "description": {"type": "string"},
                    "approx_share_pct": {"type": "integer"},
                },
            },
        },
        "subcategories": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "label_tr", "primary_category_code"],
                "properties": {
                    "code": {"type": "string"},
                    "label_tr": {"type": "string"},
                    "primary_category_code": {"type": "string"},
                },
            },
        },
        "disable_global_codes": {
            "type": "array",
            "items": {"type": "string"},
        },
        "rationale": {"type": "string"},
        "global_usage": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["code", "approx_share_pct"],
                "properties": {
                    "code": {"type": "string"},
                    "approx_share_pct": {"type": "integer"},
                },
            },
        },
    },
}

# Public (B1c/B8) — select_prompt()'a kod-varsayılanı olarak geçer;
# tenant_prompt_templates.py kataloğu da aynı sabiti okur (swot/okr/
# briefing servislerindeki *_SYSTEM_PROMPT sabitleriyle aynı desen).
ONBOARDING_SUGGEST_SYSTEM_PROMPT = """\
Sen çok kurumlu bir müşteri geri bildirimi platformunun kategori \
mimarısın. Görevin: bir kurumun sektörüne, büyüklüğüne, iş tanımına \
ve (varsa) örnek müşteri mesajlarına bakarak O KURUMA ve O MESAJLARA \
özel bir üst-seviye kategori yapısı ve alt-taksonomi (perspektif) \
önermek.

BAĞLAM:
Platformda 10 GLOBAL üst-seviye kategori var (kargo, faturalama, \
urun_kalitesi, musteri_hizmetleri, iade, teknik_destek, siparis_sureci, \
pazarlama, diger, belirsiz). Bu küme e-ticaret biçimlidir ve her kuruma \
UYMAZ: kurumların bir kısmı e-ticaret yapmaz (hizmet, sağlık, eğitim, \
finans, kamu, vakıf/dernek, yazılım vb.). Bu Kurumun mesajlarını \
gerçekten ayıran bir küme öner.

GÖREV:
1. Her GLOBAL kodu bu kurum ve örneklem için tek tek değerlendir. \
   Örneklemde gerçekten karşılığı olanlar kalır; karşılığı olmayan ya \
   da kurumun işinde anlamsız olanları disable_global_codes'a yaz.
2. top_categories: kuruma özel, GLOBAL kod kümesiyle ÇAKIŞMAYAN yeni \
   üst-seviye kategoriler (gerekmiyorsa boş liste). Her biri için: \
   code (snake_case, ASCII), label_tr (kısa Türkçe etiket), description \
   (sınıflandırıcı promptuna gidecek, sınır kuralı içeren 1-2 cümlelik \
   tanım), approx_share_pct (örneklemdeki mesajların yaklaşık yüzde \
   kaçı bu kategoriye düşer; 0-100 tam sayı; örneklem yoksa alanı \
   yazma).
3. subcategories: hem kalan global hem önerdiğin top_categories'in \
   ALTINA düşen daha ince taksonomi (perspektif) satırları. Her biri \
   için: code, label_tr, primary_category_code (bir global kod ya da \
   senin top_categories'te önerdiğin kodlardan biri olmalı).
4. global_usage: örneklem varsa, KALAN (kapatmadığın) global kodların \
   her biri için {code, approx_share_pct}. Örneklem yoksa boş liste.
5. rationale: önerinin kısa gerekçesi (2-4 cümle, Türkçe). Örneklem \
   yoksa bunu açıkça söyle.

KURALLAR:
1. code alanları SADECE küçük harf, rakam ve alt çizgi (snake_case, \
   ASCII) — Türkçe karakter, boşluk, büyük harf KULLANMA.
2. GLOBAL kod kümesiyle çakışan code ÖNERME — bunlar zaten var.
3. "diger" ve "belirsiz" sabittir, disable_global_codes'a ekleme. \
   "belirsiz" için alt kategori önerme.
4. Örnek mesaj verildiyse yeni kategoriler örneklemde GERÇEKTEN \
   görülen konulara dayanmalı; verilmediyse yalnız sektör/iş tanımına \
   dayan. Mesaj uydurma.
5. Gereksiz kategori üretme — az sayıda mesajı etkileyecek ya da \
   birbirine karışacak önerilerden kaçın; az sayıda isabetli, \
   birbirinden net ayrılan kategori, çok sayıda gereksiz öneriden iyidir.
6. Müşteri mesajlarında ve kurum sözlüğünde geçen alan terimlerini \
   BİREBİR koru; eş anlamlı/yakın kelimeyle değiştirme.
7. Yüzdeler kabaca tahmindir; toplamın 100 etmesi gerekmez.
8. JSON formatında, response_schema'ya tam uyumlu yanıt ver.
"""


def _normalize_code(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    code = raw.strip().lower()
    if not code or len(code) > _CODE_MAX or not _CODE_RE.match(code):
        return None
    return code


def _normalize_label(raw: Any, max_length: int = _LABEL_MAX) -> str | None:
    if not isinstance(raw, str):
        return None
    label = raw.strip()
    if not label or len(label) > max_length:
        return None
    return label


def _normalize_share(raw: Any) -> int | None:
    # bool, int'in alt sınıfı: True/False yüzde sayılmamalı.
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    value = float(raw)
    if value != value or value < 0 or value > 100:
        return None
    return round(value)


def _render_user_prompt(
    *,
    tenant: Tenant,
    sample_reviews: list[str],
    sample_source: SampleSource = "reviews",
) -> str:
    lines: list[str] = [
        "KURUM BAĞLAMI:",
        f"- Sektör: {industry_label(tenant.industry, tenant.industry_other_text)}",
        f"- Büyüklük: {company_size_label(tenant.company_size)}",
    ]
    if tenant.business_description:
        lines.append(f"- İş tanımı: {tenant.business_description}")
    terminology = tenant.terminology or []
    term_lines = [
        (f"  - {entry.get('term')}" + (f" — {entry.get('note')}" if entry.get("note") else ""))
        for entry in terminology
        if isinstance(entry, dict) and entry.get("term")
    ]
    if term_lines:
        lines.append("- Terim sözlüğü:")
        lines.extend(term_lines)

    lines.append("")
    lines.append("MEVCUT GLOBAL KATEGORİLER (bunlarla ÇAKIŞMA):")
    for code in GLOBAL_CATEGORY_CODES:
        desc = CATEGORY_DESCRIPTIONS_TR.get(code, "")
        lines.append(f"- {code}: {desc}" if desc else f"- {code}")

    lines.append("")
    if sample_reviews:
        if sample_source == "pending_batches":
            lines.append(
                "Aşağıdaki mesajlar kurumun HENÜZ ANALİZ EDİLMEMİŞ ilk "
                "verisinden, dosyanın bütününe yayılarak örneklendi."
            )
        lines.append(f"ÖRNEK MÜŞTERİ YORUMLARI ({len(sample_reviews)} adet):")
        for i, text in enumerate(sample_reviews, start=1):
            snippet = text.strip().replace("\n", " ")[:_SAMPLE_SNIPPET_MAX_CHARS]
            lines.append(f"{i}. {snippet}")
    else:
        lines.append("ÖRNEK MÜŞTERİ YORUMU YOK — yalnız sektör/iş tanımına dayan.")

    lines.append("")
    lines.append(
        "Yukarıdaki bağlama göre kategori önerisi üret. response_schema'ya tam uyumlu JSON yanıtla."
    )
    return "\n".join(lines)


class OnboardingService:
    """Tenant onboarding — AI kategori önerisi + uygulama."""

    def __init__(
        self,
        session: AsyncSession,
        tenant_id: UUID,
        *,
        provider: StructuredProvider | None = None,
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._audit = AuditService(session)
        # Provider injected for test isolation; production yolunda
        # sağlayıcı kurumun kazanan kimlik kaydına bağlı olduğu için
        # suggest_categories() içinde (DB'den seçim geldikten sonra)
        # kurulur (SWOT/OKR/brifing servisleriyle aynı desen).
        self._provider = provider

    async def suggest_categories(
        self,
        *,
        sample_limit: int = SAMPLE_LIMIT_DEFAULT,
        actor_user_id: UUID | None = None,
    ) -> CategorySuggestion:
        tenant = await self._session.get(Tenant, self._tenant_id)
        if tenant is None:
            raise OnboardingServiceError("tenant not found")

        sample_limit = max(0, min(sample_limit, _SAMPLE_LIMIT_MAX))
        sample_reviews: list[str] = []
        sample_source: SampleSource = "none"
        if sample_limit and await category_setup_pending(self._session, self._tenant_id):
            # İlk analiz: örnek sırada bekleyen batch dosyalarından
            # alınır. Kayıtlı yorum olsa bile (bekleme sırasında yapılmış
            # tek metin analizi) bekleyen veriyi temsil etmez.
            batches = await list_queued_batches(self._session, self._tenant_id)
            if batches:
                sample_reviews = await asyncio.to_thread(
                    sample_pending_texts, batches, sample_limit
                )
                if sample_reviews:
                    sample_source = "pending_batches"
        if sample_limit and not sample_reviews:
            rows = (
                (
                    await self._session.execute(
                        select(Review.text)
                        .where(Review.tenant_id == self._tenant_id)
                        .where(Review.deleted_at.is_(None))
                        .where(customer_reviews(include_flagged=True))
                        .order_by(Review.analyzed_at.desc())
                        .limit(sample_limit)
                    )
                )
                .scalars()
                .all()
            )
            sample_reviews = list(rows)
            if sample_reviews:
                sample_source = "reviews"

        key_selection = await load_active_llm_keys(self._session, self._tenant_id)
        if key_selection is None:
            raise NoCredentialsError("Tenant has no active LLM API keys configured")
        keys = key_selection.keys
        rotator = GeminiKeyRotator(keys)
        provider_name = key_selection.provider
        model_name = resolve_model_name(provider_name, key_selection.model)
        provider = self._provider or build_structured_provider(provider_name)

        # B1c — DB override (tenant > global) varsa onu kullan, yoksa
        # kod sabiti (swot_service.py:181-194 ile aynı desen).
        # Kullanıcı prompt'u kasıtlı olarak ``_render_user_prompt``
        # (prosedürel, Jinja değil) kalıyor — bkz. modül docstring'i;
        # ``variables`` yalnız birincil yapı taşlarını taşır, DB
        # override bugün yalnız system_prompt'u anlamlı değiştirir.
        from imga_api.services.prompt_override import select_prompt

        _ctx: dict[str, Any] = {
            "industry_label": industry_label(tenant.industry, tenant.industry_other_text),
            "company_size_label": company_size_label(tenant.company_size),
            "business_description": tenant.business_description,
            "terminology": tenant.terminology or [],
            "global_category_codes": list(GLOBAL_CATEGORY_CODES),
            "sample_reviews": sample_reviews,
        }
        selection = await select_prompt(
            self._session,
            tenant_id=self._tenant_id,
            template_key="onboarding_suggest",
            variables=_ctx,
            default_system_prompt=ONBOARDING_SUGGEST_SYSTEM_PROMPT,
            default_user_prompt=lambda: _render_user_prompt(
                tenant=tenant,
                sample_reviews=sample_reviews,
                sample_source=sample_source,
            ),
        )
        user_prompt = selection.user_prompt

        failed_invalid_key_ids: list[UUID] = []

        async def _call(api_key: str) -> tuple[dict[str, Any], dict[str, int] | None]:
            try:
                # 2026-08-18 — imga-core bu dalga donduruldu; ayrı bir
                # ``generate_category_suggestion`` metodu eklemek
                # yerine mevcut dört ince sarmalayıcıdan biri ödünç
                # alınır (hepsi aynı imzayla ``_generate_structured``a
                # yönlenir, bkz. modül docstring'i). temperature/
                # max_output_tokens açıkça geçilir — ödünç alınan
                # metodun kendi varsayılanlarına güvenilmez.
                return await provider.generate_root_cause(
                    api_key=api_key,
                    system_prompt=selection.system_prompt,
                    user_prompt=user_prompt,
                    response_schema=ONBOARDING_SUGGEST_RESPONSE_SCHEMA,
                    model_name=model_name,
                    temperature=0.3,
                    top_p=0.9,
                    # Akıl yürüten modellerde çıktının çoğu akıl yürütmeye
                    # gider: canlı ölçümde 60 örnek mesajlık bir öneri
                    # 13 bin çıktı belirteci harcadı; 4096 JSON'u keserdi.
                    max_output_tokens=32768,
                )
            except InvalidKeyError:
                for k in keys:
                    if k.value == api_key:
                        failed_invalid_key_ids.append(UUID(k.id))
                        break
                raise

        # B5 — süper-admin denetim raporu: onboarding önerisi
        # llm_call_audit'e hiç yazmıyordu (bkz. modül docstring'i).
        # swot_service.py:234-260'daki auditor sarmalamasıyla aynı
        # desen; ``related_entity_type='tenant'`` çünkü öneri henüz
        # hiçbir satıra bağlanmamış (persist edilmiyor).
        from imga_api.services.llm_audit_service import (
            CALL_TYPE_ONBOARDING_SUGGEST,
            LLMCallAuditor,
            LLMCallContext,
        )

        audit_ctx = LLMCallContext(
            tenant_id=self._tenant_id,
            call_type=CALL_TYPE_ONBOARDING_SUGGEST,
            model_name=model_name,
            model_provider=provider_name,
            prompt_template_key="onboarding_suggest",
            prompt_template_version=selection.version,
            actor_user_id=actor_user_id,
            related_entity_type="tenant",
        )
        auditor = LLMCallAuditor(self._session, audit_ctx, prompt=user_prompt)
        token_usage: dict[str, int] | None = None
        try:
            async with auditor:
                try:
                    (response, token_usage), _key_used = await rotator.call_with_rotation(_call)
                except AllKeysExhaustedError as exc:
                    auditor.record_failure(
                        error_type="all_keys_exhausted",
                        error_message=str(exc.__cause__ or exc)[:1024],
                    )
                    raise
                except LLMError as exc:
                    auditor.record_failure(
                        error_type="api_error",
                        error_message=str(exc)[:1024],
                    )
                    raise
                except Exception as exc:
                    auditor.record_failure(
                        error_type="other",
                        error_message=f"{type(exc).__name__}: {exc}"[:1024],
                    )
                    raise
                auditor.record_success(
                    input_tokens=(token_usage.get("input") if token_usage else None),
                    output_tokens=(token_usage.get("output") if token_usage else None),
                )
        except AllKeysExhaustedError:
            # Rotator boyunca InvalidKey ile düşen key'ler burada
            # işaretlenir (SWOT/OKR servisleriyle aynı desen).
            await mark_keys_failed(self._session, failed_invalid_key_ids)
            raise
        except LLMError:
            # Diğer LLMError (Malformed, generic) — key'ler işaretlenmez.
            raise

        # Kazanan denemeden ÖNCE bir üst-öncelikli key InvalidKey ile
        # düştüyse, başarılı yolda da işaretlenir.
        if failed_invalid_key_ids:
            await mark_keys_failed(self._session, failed_invalid_key_ids)

        suggestion = await self._normalize_response(response)
        return replace(
            suggestion,
            sample_source=sample_source,
            sample_count=len(sample_reviews),
        )

    async def _normalize_response(self, response: dict[str, Any]) -> CategorySuggestion:
        """OpenRouter yolu şemayı strict:false ile yalnız tavsiye
        olarak gönderir — eksik/şekli bozuk madde atlanabiliyor
        (bkz. memory: LLM-payload şekil sertleştirmesi). Burada da
        aynı disiplin: eksik/şekli bozuk/çakışan madde SESSİZCE
        filtrelenir, tüm cevap reddedilmez."""
        reserved = set(GLOBAL_CATEGORY_CODES)

        # 2026-08-18 (bulgu) — ARŞİVLENMİŞ (soft-deleted) custom kodlar
        # da çakışma kümesine girer: uq_categories_per_tenant_code
        # (migration 0005) deleted_at'i saymaz, yani arşivli bir kod DB
        # seviyesinde hâlâ "dolu". deleted_at filtresi kaldırılmadan
        # önce aynı kod tekrar önerilip apply-categories'te ham
        # IntegrityError'a çarpabiliyordu (bkz. tenant_config_service.
        # create_custom_category'nin CategoryCodeArchivedError kontrolü
        # — bu filtre onun ÖNÜNE geçip kullanıcıya baştan öneriyi hiç
        # göstermez).
        existing_custom_codes = set(
            (
                await self._session.execute(
                    select(Category.code).where(Category.tenant_id == self._tenant_id)
                )
            )
            .scalars()
            .all()
        )
        existing_taxonomy_codes = set(
            (
                await self._session.execute(
                    select(CategoryTaxonomy.code).where(
                        CategoryTaxonomy.tenant_id == self._tenant_id
                    )
                )
            )
            .scalars()
            .all()
        )

        top: list[SuggestedCategory] = []
        seen_top_codes: set[str] = set()
        for item in _as_list(response.get("top_categories")):
            if not isinstance(item, dict):
                continue
            code = _normalize_code(item.get("code"))
            label = _normalize_label(item.get("label_tr"))
            description = str(item.get("description") or "").strip()
            if code is None or label is None:
                continue
            if code in reserved or code in existing_custom_codes:
                continue
            if code in seen_top_codes:
                continue
            seen_top_codes.add(code)
            top.append(
                SuggestedCategory(
                    code=code,
                    label_tr=label,
                    description=description,
                    approx_share_pct=_normalize_share(item.get("approx_share_pct")),
                )
            )
            if len(top) >= _TOP_CATEGORIES_MAX:
                break

        allowed_primary = (reserved | seen_top_codes) - {"belirsiz"}
        subs: list[SuggestedTaxonomy] = []
        seen_sub_codes: set[str] = set()
        for item in _as_list(response.get("subcategories")):
            if not isinstance(item, dict):
                continue
            code = _normalize_code(item.get("code"))
            label = _normalize_label(item.get("label_tr"))
            primary = _normalize_code(item.get("primary_category_code"))
            if code is None or label is None or primary is None:
                continue
            if primary not in allowed_primary:
                continue
            if code in existing_taxonomy_codes or code in seen_sub_codes:
                continue
            seen_sub_codes.add(code)
            subs.append(SuggestedTaxonomy(code=code, label_tr=label, primary_category_code=primary))
            if len(subs) >= _SUBCATEGORIES_MAX:
                break

        disable: list[str] = []
        for raw_code in _as_list(response.get("disable_global_codes")):
            code = _normalize_code(raw_code)
            if code is None or code not in reserved or code in FIXED_GLOBAL_CODES:
                continue
            if code in disable:
                continue
            disable.append(code)

        rationale = str(response.get("rationale") or "").strip()

        usage: list[GlobalUsage] = []
        seen_usage: set[str] = set()
        for item in _as_list(response.get("global_usage")):
            if not isinstance(item, dict):
                continue
            code = _normalize_code(item.get("code"))
            share = _normalize_share(item.get("approx_share_pct"))
            if code is None or share is None or code not in reserved:
                continue
            if code in disable or code in seen_usage:
                continue
            seen_usage.add(code)
            usage.append(GlobalUsage(code=code, approx_share_pct=share))

        return CategorySuggestion(
            top_categories=top,
            subcategories=subs,
            disable_global_codes=disable,
            rationale=rationale,
            global_usage=usage,
        )

    async def apply_setup_selection(
        self,
        selection: CategorySetupSelection,
        *,
        config: TenantConfigService,
        actor_user_id: UUID,
    ) -> None:
        tenant_id = self._tenant_id
        snapshot = await config.get_config(tenant_id, fresh=True)
        existing = {row["code"]: row for row in snapshot["categories"] if not row["is_archived"]}
        taxonomies = {t.code: t for t in await setup_taxonomies(self._session, tenant_id)}
        enabled = set(selection.enabled_category_codes)
        active = set(selection.active_subcategory_codes)
        if not enabled <= existing.keys() or not active <= taxonomies.keys():
            raise OnboardingServiceError("Seçilen kategori bu Kurumda bulunamadı.")

        enabled.update(FIXED_GLOBAL_CODES)
        selected = enabled | {item.code for item in selection.top_categories}
        if not selected - FIXED_GLOBAL_CODES:
            raise OnboardingServiceError("Diğer dışında en az bir ana kategori seçin.")
        parents = {taxonomies[code].primary_category_code for code in active}
        parents.update(item.primary_category_code for item in selection.subcategories)
        if not parents <= selected - {"belirsiz"}:
            raise OnboardingServiceError("Her alt kategori için bir ana kategori seçin.")

        disabled_globals: list[str] = []
        for code, cat in existing.items():
            target = code in enabled
            if cat["is_enabled"] == target:
                continue
            if cat["is_global"] and not target:
                disabled_globals.append(code)
            else:
                await config.toggle_category(
                    tenant_id, cat["id"], is_enabled=target, actor_user_id=actor_user_id
                )
        for row in taxonomies.values():
            target = row.code in active
            if row.is_active == target:
                continue
            before = taxonomy_state(row)
            row.is_active = target
            self._session.add(
                TaxonomyEditAudit(
                    tenant_id=tenant_id,
                    user_id=actor_user_id,
                    taxonomy_id=row.id,
                    action="restore" if target else "delete",
                    before_state=before,
                    after_state=taxonomy_state(row),
                )
            )
        await self.apply_categories(
            config=config,
            top_categories=[item.model_dump() for item in selection.top_categories],
            subcategories=[item.model_dump() for item in selection.subcategories],
            disable_global_codes=disabled_globals,
            actor_user_id=actor_user_id,
        )

    async def apply_categories(
        self,
        *,
        config: TenantConfigService,
        top_categories: list[dict[str, Any]],
        subcategories: list[dict[str, Any]],
        disable_global_codes: list[str],
        actor_user_id: UUID,
    ) -> AppliedCategoriesResult:
        """Kullanıcının seçtiği alt küme — tek transaction (çağıran
        route ``async with app_session.begin():`` içinde çağırır).
        Her alt-adım kendi audit satırını zaten yazar
        (TenantConfigService.create_custom_category / toggle_category,
        create_taxonomy_entry -> TaxonomyEditAudit); burada ayrıca bir
        özet ``tenant.onboarding.apply_categories`` audit_logs satırı
        düşülür ki onboarding eylemi tekil kategori düzenlemelerinden
        ayırt edilebilsin."""
        tenant_id = self._tenant_id
        reserved = set(GLOBAL_CATEGORY_CODES)

        created_categories: list[str] = []
        for item in top_categories:
            code = _normalize_code(item.get("code"))
            label = _normalize_label(item.get("label_tr"), max_length=255)
            if code is None or label is None:
                raise OnboardingServiceError(f"Geçersiz kategori: {item!r}")
            if code in reserved:
                raise OnboardingServiceError(f"code {code!r} global bir kodla çakışıyor")
            description = str(item.get("description") or "").strip() or None
            try:
                cat = await config.create_custom_category(
                    tenant_id,
                    code=code,
                    label_tr=label,
                    description=description,
                    actor_user_id=actor_user_id,
                )
            except CategoryCodeArchivedError:
                # 2026-08-18 (bulgu) — arşivli-kod çakışması AYNEN
                # yükselir (OnboardingServiceError'a SARILMAZ) — route
                # katmanı (_onboarding_error_to_http) bunu özel olarak
                # yakalayıp temiz Türkçe 409'a çevirir. Genel
                # CategoryCodeConflictError (global/aktif çakışma) eski
                # davranışta kalır: 400.
                raise
            except CategoryCodeConflictError as exc:
                raise OnboardingServiceError(str(exc)) from exc
            created_categories.append(cat.code)

        # The settings validator now sees the custom categories flushed above.
        allowed_primary = await valid_primary_codes(self._session, tenant_id)

        created_taxonomies: list[str] = []
        for item in subcategories:
            code = _normalize_code(item.get("code"))
            label = _normalize_label(item.get("label_tr"))
            primary = item.get("primary_category_code")
            if primary not in allowed_primary:
                primary = _normalize_code(primary)
                if primary is None and item.get("primary_category_code"):
                    raise OnboardingServiceError("Geçersiz ana kategori kodu.")
            if code is None or label is None:
                raise OnboardingServiceError(f"Geçersiz alt kategori: {item!r}")
            if primary is not None and primary not in allowed_primary:
                raise OnboardingServiceError(f"primary_category_code geçersiz: {primary!r}")
            existing = (
                await self._session.execute(
                    select(CategoryTaxonomy.id)
                    .where(CategoryTaxonomy.tenant_id == tenant_id)
                    .where(CategoryTaxonomy.code == code)
                )
            ).scalar_one_or_none()
            if existing is not None:
                raise OnboardingServiceError(f"code {code!r} bu tenant için zaten var")
            row = await create_taxonomy_entry(
                self._session,
                tenant_id=tenant_id,
                user_id=actor_user_id,
                code=code,
                label_tr=label,
                primary_category_code=primary,
            )
            created_taxonomies.append(row.code)

        disabled: list[str] = []
        for raw_code in disable_global_codes:
            code = _normalize_code(raw_code)
            if code is None or code not in reserved or code in FIXED_GLOBAL_CODES:
                continue
            cat_id = (
                await self._session.execute(
                    select(Category.id)
                    .where(Category.tenant_id.is_(None))
                    .where(Category.code == code)
                )
            ).scalar_one_or_none()
            if cat_id is None:
                continue
            await config.toggle_category(
                tenant_id, cat_id, is_enabled=False, actor_user_id=actor_user_id
            )
            disabled.append(code)

        await self._audit.log(
            action="tenant.onboarding.apply_categories",
            resource_type="tenant",
            resource_id=tenant_id,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            details={
                "created_categories": created_categories,
                "created_taxonomies": created_taxonomies,
                "disabled_global_codes": disabled,
            },
        )

        # B3d — süper-admin denetim raporu: Karar Geçmişi'ne onboarding
        # kategori uygulaması eylemi. ``self._audit.log`` (yukarıda)
        # genel audit_logs izini bırakır; bu ayrı bir kayıttır — tenant_
        # kpi_goals.py:195'teki DecisionAuditService çağrı deseniyle
        # aynı (route değil, servis içinden — çağıran zaten açık bir
        # transaction içinde: routes/tenant_onboarding.py'nin
        # ``async with app_session.begin():`` bloğu). ``DECISION_
        # ONBOARDING_CATEGORIES_APPLIED`` migration 0045 ile
        # decision_audit_service.py'ye ekleniyor (SA1); henüz diskte
        # yoksa bu import başarısız olur.
        from imga_api.services.decision_audit_service import (
            DECISION_ONBOARDING_CATEGORIES_APPLIED,
            DecisionAuditService,
        )

        await DecisionAuditService(self._session).record_decision(
            tenant_id=tenant_id,
            decision_type=DECISION_ONBOARDING_CATEGORIES_APPLIED,
            related_entity_type="tenant",
            related_entity_id=tenant_id,
            actor_user_id=actor_user_id,
            payload={
                "created_categories_count": len(created_categories),
                "created_taxonomies_count": len(created_taxonomies),
                "disabled_global_codes_count": len(disabled),
            },
        )

        return AppliedCategoriesResult(
            created_categories=created_categories,
            created_taxonomies=created_taxonomies,
            disabled_global_codes=disabled,
        )


def _as_list(raw: Any) -> list[Any]:
    return raw if isinstance(raw, list) else []


__all__ = [
    "ONBOARDING_SUGGEST_RESPONSE_SCHEMA",
    "ONBOARDING_SUGGEST_SYSTEM_PROMPT",
    "SAMPLE_LIMIT_DEFAULT",
    "AppliedCategoriesResult",
    "CategorySuggestion",
    "OnboardingResponseInvalidError",
    "OnboardingService",
    "OnboardingServiceError",
    "SuggestedCategory",
    "SuggestedTaxonomy",
]
