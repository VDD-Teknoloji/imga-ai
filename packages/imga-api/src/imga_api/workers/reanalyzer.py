"""Yeniden analiz işçisi — mevcut ``reviews`` satırlarını birleşik
LLM yolundan yeniden geçirir.

2026-08-10. Sınıflandırma kalitesi (kategori tanımları + temas noktası
kararı) elden geçirildi; arşivdeki eski satırların yeni modeli
görmesi için ayrı bir "yeniden analiz" işi var. Mimari karar: YENİ
tablo/kolon açılmaz — ``analyze_batch_jobs`` makinesi olduğu gibi
kullanılır. İşin türü ``file_path``'teki ``reanalysis:<kapsam>``
işaretinden anlaşılır; ilerleme/checkpoint/iptal/yeniden-dene
kolonları birebir aynı anlamı taşır, dolayısıyla mevcut geçmiş ve
ilerleme arayüzü bu işi de normal bir iş gibi gösterir.

Üç sözleşme farkı yükleme işçisinden:

  * **BERT yedeği YOK.** Bayrak ne olursa olsun yeniden analiz
    yalnız birleşik yoldan koşar; motor kurulamaz ya da bir parça
    kalıcı çökerse iş net gerekçeyle FAILED olur (2026-08-10
    kararı: sessiz kalite düşüşü kabul edilmez).
  * **İnsan düzeltmesi dokunulmaz.** ``overrides_applied`` içinde
    ``user_correction`` / ``user_correction_kb`` /
    ``user_correction_semantic`` izi olan satırlar aday listesine
    hiç girmez.
  * **Satırlar yerinde güncellenir.** Yeni ``reviews`` satırı
    açılmaz; ``review_date`` / NPS / ticket bağlantısı / ``decision``
    korunur — yeniden analiz kararı değil, SINIFLANDIRMAYI tazeler.

2026-08-18 adversarial inceleme FX1 — ``quality_flag`` de artık burada
backfill edilir: ``'empty'`` satırlar zaten aday sorgusuna hiç girmez
(``_not_empty_quality`` — boş metni LLM'e göndermek israf), ``'duplicate'``
korunur (yalnız yükleme işçisinin dedup kararı bu bayrağı yazabilir),
diğer tüm satırlarda ``data_quality.classify_data_quality`` yeniden
koşar (``None`` dahil — eski yanlış bayrağı temizler). Düzeltme KB
eşleşmesi olan satırlarda (``_apply_corrections``'ın döndürdüğü
``correction_overrides``) hem ``quality_flag`` hem ``experience_type``/
``company_perspective_code`` insan kararından yazılır — LLM'in kendi
tahmini yalnız eşleşme YOKSA kazanır (``batch_analyzer._process_chunk``
ile birebir parite).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from imga_core.categorizers.company_heuristic import resolve_perspective
from imga_core.journey import normalize_journey_stage
from imga_db import set_current_tenant
from imga_db.models import BatchJobStatus, Review
from sqlalchemy import (
    ColumnElement,
    Select,
    delete,
    func,
    not_,
    or_,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService, BatchProgress
from imga_api.services.data_quality import review_content_type, review_quality_flag
from imga_api.services.review_scope import CUSTOMER_VOICE_OVERRIDE, customer_reviews
from imga_api.workers.batch_analyzer import (
    UnifiedJobContext,
    WorkerContext,
    _apply_corrections,
    _build_unified_context,
    _commit_progress,
    _few_shot_for_chunk,
    _is_cancelled,
    _publish_terminal,
    _read_tenant_id,
    _record_catastrophic_failure,
    normalize_experience_type,
)

if TYPE_CHECKING:
    from imga_core import AnalysisResult

log = logging.getLogger("imga-api.workers.reanalysis")

# Yeniden analiz işini normal yüklemeden ayıran işaret. ``file_path``
# NOT NULL olduğu için sahte bir yol yerine anlamlı bir işaretçi
# konur: ``reanalysis:all`` (tüm kurum), ``reanalysis:<kaynak job
# uuid>`` (tek yükleme) ya da ``reanalysis:review:<review uuid>``
# (tek yorum — 2026-09-01).
REANALYSIS_PATH_PREFIX = "reanalysis:"
REANALYSIS_SCOPE_ALL = "all"
# review-scoped işaretin batch-uuid formundan AYRIŞTIĞI önek. Sıra
# önemli: parse_reanalysis_scope bunu UUID() denemeden ÖNCE kontrol
# eder — aksi halde "review:<uuid>" bütünüyle UUID()'e verilip
# ValueError ile tüm-kuruma düşerdi (bkz. CRITICAL SAFETY notu).
REANALYSIS_REVIEW_SCOPE_PREFIX = "review:"

# Parça boyutu yükleme işçisinden bağımsız sabit: burada dosya
# akışı yok, aday listesi baştan biliniyor ve tek maliyet LLM
# çağrısı — 200 satır bir batch çağrı setine denk düşer.
REANALYSIS_CHUNK_SIZE = 200

# İnsan kararı taşıyan üç katman. Biri bile varsa satır yeniden
# analiz edilmez (aksi halde LLM insanın düzeltmesini ezerdi).
_CORRECTION_LAYERS = (
    "user_correction",
    "user_correction_kb",
    "user_correction_semantic",
)


# ---------------------------------------------------------------------------
# İş satırı işaretleri
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReanalysisScope:
    """``file_path`` işaretinin çözülmüş hali.

    En fazla biri set olur: ``batch_job_id`` (tek yüklemenin
    satırları) ya da ``review_id`` (tek yorum). İkisi de ``None`` =
    tüm kurum. Ayrı bir dataclass olmasının nedeni CRITICAL SAFETY:
    eski ``reanalysis_scope`` fonksiyonu tek bir ``UUID | None``
    döndürüyordu ve ``None`` hem "tüm kurum" hem "çözülemedi"
    anlamına geliyordu — review kapsamı bu ikisinden ayrışmalı, yoksa
    tek-yorumluk bir iş kazayla tüm kurumu tarardı."""

    batch_job_id: UUID | None = None
    review_id: UUID | None = None


def reanalysis_file_path(
    *,
    source_batch_job_id: UUID | None = None,
    review_id: UUID | None = None,
) -> str:
    """Kapsamı ``file_path`` işaretine kodlar.

    ``review_id`` verilmişse ``source_batch_job_id`` yok sayılır —
    ``create_reanalysis_job`` ikisini asla aynı anda geçmez, burası
    yalnız savunma amaçlı review'ı önceliklendirir."""
    if review_id is not None:
        return f"{REANALYSIS_PATH_PREFIX}{REANALYSIS_REVIEW_SCOPE_PREFIX}{review_id}"
    scope = str(source_batch_job_id) if source_batch_job_id else REANALYSIS_SCOPE_ALL
    return f"{REANALYSIS_PATH_PREFIX}{scope}"


def is_reanalysis_job(file_path: str | None) -> bool:
    return bool(file_path) and str(file_path).startswith(REANALYSIS_PATH_PREFIX)


def parse_reanalysis_scope(file_path: str) -> ReanalysisScope:
    """``file_path`` işaretinden kapsamı çözer.

    ``review:`` öneki DİĞER her şeyden önce kontrol edilir — bir
    review işaretini ham UUID() denemesine sokmak (eski
    ``reanalysis_scope``'un yaptığı gibi) ``review:<uuid>``'yi
    ValueError'a düşürüp sessizce tüm-kurum kapsamına genişletirdi.
    Bozuk bir review işareti bu yüzden ValueError YÜKSELTİR (worker'ın
    genel except'i işi FAILED yapar) — tüm-kuruma ASLA düşmez. Batch/
    "all" kolundaki eski None-fallback (bozuk/eski değer = tüm kurum)
    kasıtlı olarak korunur; bu davranış review kapsamına taşınmaz."""
    raw = str(file_path)[len(REANALYSIS_PATH_PREFIX) :]
    if raw.startswith(REANALYSIS_REVIEW_SCOPE_PREFIX):
        review_raw = raw[len(REANALYSIS_REVIEW_SCOPE_PREFIX) :]
        return ReanalysisScope(review_id=UUID(review_raw))
    if raw == REANALYSIS_SCOPE_ALL:
        return ReanalysisScope()
    try:
        return ReanalysisScope(batch_job_id=UUID(raw))
    except ValueError:
        return ReanalysisScope()


# ---------------------------------------------------------------------------
# Aday sorgusu — route (sayım) ve işçi (liste) AYNI yüklemi kullanır
# ---------------------------------------------------------------------------


def _not_human_corrected() -> ColumnElement[bool]:
    """İnsan düzeltmesi taşımayan satırlar.

    ``overrides_applied`` NULL olan satırlar (0014 öncesi analizler)
    kritik: ``NOT (col @> ...)`` bu satırlarda NULL üretir ve
    WHERE onları sessizce eler — oysa yeniden analize en çok
    ihtiyacı olanlar tam da onlar. NULL dalı bu yüzden açıkça
    yazılır."""
    contains = [
        Review.overrides_applied.op("@>")(text(f'\'[{{"layer": "{layer}"}}]\'::jsonb'))
        for layer in _CORRECTION_LAYERS
    ]
    return or_(
        Review.overrides_applied.is_(None),
        not_(or_(*contains)),
    )


def _not_empty_quality() -> ColumnElement[bool]:
    """2026-08-18 adversarial inceleme FX1 (a) — ``quality_flag=
    'empty'`` satırlar aday DEĞİLDİR. Bu satırlar zaten sabit NÖTR/0.0/
    'belirsiz'/0.0 değerleriyle yazıldı (bkz. batch_analyzer.
    _write_empty_reviews) ve metinleri gerçekten boş — LLM'e göndermek
    saf israf, sınıflandırılacak bir içerik yok. NULL dalı
    ``_not_human_corrected`` ile aynı gerekçeyle açıkça yazılır (NOT
    (col = 'empty') NULL satırları sessizce elerdi)."""
    return or_(
        Review.quality_flag.is_(None),
        Review.quality_flag != "empty",
    )


def candidate_stmt(
    *,
    tenant_id: UUID,
    source_batch_job_id: UUID | None,
    review_id: UUID | None = None,
) -> Select[tuple[UUID]]:
    """Yeniden analiz adaylarının id'leri, id sırasına göre.

    Sıralama sabit olmalı: ilerleme checkpoint'i satır KİMLİĞİ değil
    bu listedeki İNDEKS sayısıdır (yükleme işçisinde row_number ne
    ise burada o), retry aynı sırayı yeniden üretip baştaki N adayı
    atlar.

    ``review_id`` verilmişse tek bir satıra daraltır ve
    ``source_batch_job_id`` YOK SAYILIR — iki filtre birlikte
    anlamsız (bir review en fazla bir batch'e ait olabilir zaten,
    ama çağıran taraf yanlışlıkla ikisini birden geçerse review
    kapsamı kazanır)."""
    stmt = (
        select(Review.id)
        .where(Review.tenant_id == tenant_id)
        .where(Review.deleted_at.is_(None))
        .where(_not_human_corrected())
        .where(_not_empty_quality())
        .where(customer_reviews(include_flagged=True))
        .order_by(Review.id)
    )
    if review_id is not None:
        stmt = stmt.where(Review.id == review_id)
    elif source_batch_job_id is not None:
        stmt = stmt.where(Review.batch_job_id == source_batch_job_id)
    return stmt


async def count_candidates(
    session: AsyncSession,
    *,
    tenant_id: UUID,
    source_batch_job_id: UUID | None,
    review_id: UUID | None = None,
) -> int:
    """İş satırının ``total_rows``'u. Route bunu kullanır; işçi aynı
    yüklemle listeyi çeker — ikisi ayrışırsa ilerleme çubuğu asla
    %100'e varmaz."""
    stmt = candidate_stmt(
        tenant_id=tenant_id,
        source_batch_job_id=source_batch_job_id,
        review_id=review_id,
    ).order_by(None)
    count_stmt = select(func.count()).select_from(stmt.subquery())
    return int((await session.execute(count_stmt)).scalar_one() or 0)


class NoReanalysisCandidatesError(Exception):
    """Kapsamda yeniden analiz edilecek satır yok (hepsi insan
    düzeltmeli ya da kapsam boş). Anında COMPLETED'a düşecek sahte
    bir iş açmak yerine route 400 döner."""


async def create_reanalysis_job(
    session: AsyncSession,
    audit: AuditService,
    *,
    tenant_id: UUID,
    triggered_by_user_id: UUID,
    source_batch_job_id: UUID | None,
    review_id: UUID | None = None,
    ip_address: str | None = None,
) -> Any:
    """Yeniden analiz işini ``analyze_batch_jobs``'a yazar.

    Yeni kolon yok: iş türü ``file_path`` işaretinden, kapsamı da
    aynı işaretten okunur. ``total_rows`` aday sayısıdır — ilerleme
    yüzdesi bu yüzden işçi tarafındaki aynı yüklemle tutarlı.
    ``review_id`` verilmişse tek-yorum kapsamı: ``total`` 0 ya da 1
    olur (satır adayysa 1) ve ``source_batch_job_id`` yok sayılır."""
    total = await count_candidates(
        session,
        tenant_id=tenant_id,
        source_batch_job_id=source_batch_job_id,
        review_id=review_id,
    )
    if total <= 0:
        raise NoReanalysisCandidatesError(
            "Bu kapsamda yeniden analiz edilecek yorum yok. (İnsan "
            "düzeltmesi yapılmış yorumlar bilinçli olarak dışarıda "
            "bırakılır.)"
        )
    if review_id is not None:
        label = f"review:{review_id}"
    else:
        label = str(source_batch_job_id) if source_batch_job_id else REANALYSIS_SCOPE_ALL
    return await BatchAnalyzeService(session, audit).create_job(
        tenant_id=tenant_id,
        triggered_by_user_id=triggered_by_user_id,
        file_name=f"yeniden-analiz: {label}"[:256],
        file_size_bytes=0,
        file_path=reanalysis_file_path(
            source_batch_job_id=source_batch_job_id, review_id=review_id
        ),
        text_column="yorum",
        source_column=None,
        auto_create_tickets=False,
        total_rows=total,
        ip_address=ip_address,
    )


# ---------------------------------------------------------------------------
# Ana giriş — arq / scheduler buradan çağırır
# ---------------------------------------------------------------------------


async def process_reanalysis_job(job_id: UUID, context: WorkerContext) -> None:
    """``process_batch_job``'ın yeniden analiz ikizi. Aynı eşzamanlılık
    biletleri alınır: kurumun yüklemesi ile yeniden analizi aynı anda
    LLM bütçesine ve aynı satırlara yüklenmesin."""
    tenant_id = await _read_tenant_id(job_id, context.admin_session_factory)
    if tenant_id is None:
        log.warning("reanalysis worker: job %s missing or already gone", job_id)
        return

    async with context.global_semaphore, context.lock_for(tenant_id):
        log.info("reanalysis worker: starting job %s (tenant %s)", job_id, tenant_id)
        try:
            await _run_reanalysis(job_id, tenant_id, context)
        except Exception as exc:
            log.exception("reanalysis worker: job %s crashed: %s", job_id, exc)
            await _record_catastrophic_failure(job_id, tenant_id, context, reason=str(exc))
            # Çökme anına kadar commit edilen chunk'lar satırları
            # güncellemiş olabilir — önbellekler bayat kalmasın.
            await _bust_stale_caches(tenant_id, context)


def _resume_offset(*, checkpoint: int, total_rows: int, candidates: int) -> int:
    # Employees and human corrections discovered in a committed chunk
    # drop out of the next candidate query. Do not skip their replacements.
    removed = max(0, total_rows - candidates)
    return max(0, checkpoint - removed)


async def _run_reanalysis(job_id: UUID, tenant_id: UUID, context: WorkerContext) -> None:
    job_started_at = time.monotonic()

    async with context.admin_session_factory() as admin_session, admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        audit = AuditService(admin_session)
        job = await BatchAnalyzeService(admin_session, audit).mark_processing(job_id)
        if job.status != BatchJobStatus.PROCESSING:
            log.info(
                "reanalysis worker: job %s already terminal (%s); skipping",
                job_id,
                job.status,
            )
            return
        scope = parse_reanalysis_scope(job.file_path)
        resume_from_index = int(job.last_checkpoint_row or 0)
        total_rows = job.total_rows

    # Birleşik motor + düzeltme deposu + kategori tanımları. Yeniden
    # analizde klasik yol YOK: motor kurulamıyorsa iş burada, aksiyon
    # alınabilir bir mesajla biter.
    unified_ctx = await _build_unified_context(tenant_id, context)
    if unified_ctx is None:
        await _record_catastrophic_failure(
            job_id,
            tenant_id,
            context,
            reason=(
                "Yeniden analiz yapay zekâ sınıflandırmasını gerektirir; "
                "kurumda aktif LLM anahtarı yok ya da birleşik yol kapalı. "
                "Yeniden analiz BERT yedeğine DÜŞMEZ — anahtarı tanımlayıp "
                "işi Yeniden Dene ile başlatın."
            ),
        )
        return

    async with context.admin_session_factory() as admin_session, admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        candidate_ids = list(
            (
                await admin_session.execute(
                    candidate_stmt(
                        tenant_id=tenant_id,
                        source_batch_job_id=scope.batch_job_id,
                        review_id=scope.review_id,
                    )
                )
            )
            .scalars()
            .all()
        )

    start = _resume_offset(
        checkpoint=resume_from_index, total_rows=total_rows, candidates=len(candidate_ids)
    )
    pending_ids = candidate_ids[start:]
    processed_index = resume_from_index

    for offset in range(0, len(pending_ids), REANALYSIS_CHUNK_SIZE):
        chunk_ids = pending_ids[offset : offset + REANALYSIS_CHUNK_SIZE]
        if await _is_cancelled(job_id, tenant_id, context):
            log.info("reanalysis worker: job %s cancelled", job_id)
            # İptal noktasına kadar işlenen chunk'lar satırları çoktan
            # güncelledi — temizlik başarı dalıyla aynı, yoksa binlerce
            # güncel satıra karşın snapshot/brifing bayat kalır.
            await _bust_stale_caches(tenant_id, context)
            await _publish_terminal(job_id, tenant_id, context)
            return
        processed_index += len(chunk_ids)
        try:
            succeeded, failed = await _process_reanalysis_chunk(
                job_id=job_id,
                tenant_id=tenant_id,
                chunk_ids=chunk_ids,
                context=context,
                unified_ctx=unified_ctx,
            )
        except Exception as exc:
            # LLM kalıcı olarak çöktü. Chunk-başı "satırları failed
            # say, devam et" geçidi YOK: yüzlerce parça tek tek
            # başarısızlık kaydına dönmesin diye iş burada durur ve
            # checkpoint'e kadarki güncellemeler kalıcı olur.
            log.exception("reanalysis worker: chunk failed permanently: %s", exc)
            await _record_catastrophic_failure(
                job_id,
                tenant_id,
                context,
                reason=(
                    "Yeniden analiz bu parçada kalıcı olarak başarısız "
                    f"oldu (BERT yedeğine düşülmez): {exc}"
                ),
            )
            # Checkpoint'e kadarki güncellemeler kalıcı — önbellekler de
            # onlara göre tazelenmeli.
            await _bust_stale_caches(tenant_id, context)
            return
        await _commit_progress(
            job_id=job_id,
            tenant_id=tenant_id,
            context=context,
            progress=BatchProgress(
                processed_delta=len(chunk_ids),
                succeeded_delta=succeeded,
                failed_delta=failed,
                checkpoint_row=processed_index,
            ),
        )

    async with context.admin_session_factory() as admin_session, admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        audit = AuditService(admin_session)
        await BatchAnalyzeService(admin_session, audit).mark_completed(job_id)
    await _bust_stale_caches(tenant_id, context)
    await _publish_terminal(job_id, tenant_id, context)
    log.info(
        "reanalysis completed",
        extra={
            "batch_job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "candidates": len(candidate_ids),
            "processed": processed_index,
            "duration_sec": round(time.monotonic() - job_started_at, 2),
        },
    )


async def _process_reanalysis_chunk(
    *,
    job_id: UUID,
    tenant_id: UUID,
    chunk_ids: list[UUID],
    context: WorkerContext,
    unified_ctx: UnifiedJobContext,
) -> tuple[int, int]:
    """Bir parçayı sınıflandır ve satırları YERİNDE güncelle.

    LLM çağrısı bilinçli olarak transaction DIŞINDA: metinler kısa bir
    okuma işleminde alınır, çağrı boyunca satır kilidi tutulmaz, yazma
    ayrı bir işlemde yapılır (yükleme işçisiyle aynı sözleşme).
    """
    async with context.app_session_factory() as session, session.begin():
        await set_current_tenant(session, tenant_id)
        rows = (
            await session.execute(
                select(Review.id, Review.text).where(Review.id.in_(chunk_ids)).order_by(Review.id)
            )
        ).all()
    if not rows:
        return 0, 0

    ids = [r.id for r in rows]
    texts = [r.text for r in rows]

    few_shot, semantic_hits = await _few_shot_for_chunk(unified_ctx, texts, context, tenant_id)
    perspectives: list[str | None] = []
    experiences: list[str | None] = []
    journeys: list[str | None] = []
    stats_sink: dict[str, int] = {}
    analyses: list[AnalysisResult] = await context.pipeline.analyze_batch_unified_async(
        texts,
        engine=unified_ctx.engine,
        available_categories=unified_ctx.available_categories,
        few_shot=few_shot,
        stats_sink=stats_sink,
        perspective_options=unified_ctx.perspective_options,
        perspective_sink=perspectives,
        category_descriptions=unified_ctx.category_descriptions,
        experience_sink=experiences,
        journey_sink=journeys,
    )
    # 2026-08-18 adversarial inceleme FX1 (b) — ``_apply_corrections``
    # (analyses, correction_overrides) tuple'ı döner (bkz.
    # batch_analyzer.py). Önceki kod bu ikinci elemanı atıyordu ve
    # experience_type/perspective_code'u YALNIZ LLM sink'lerinden
    # (perspectives/experiences) okuyordu — insan kararı bir düzeltme
    # KB eşleşmesi (birebir ya da anlamsal) üzerinden gelse bile LLM'in
    # kendi tahmini onun üzerine YAZILIYORDU. Artık aşağıdaki döngü
    # correction_overrides'ı tüketir; batch_analyzer._process_chunk
    # (satır ~1154-1197) davranışıyla birebir parite.
    if any(analysis.analysis_profile == "mena" for analysis in analyses):
        semantic_hits = {}
    analyses, correction_overrides = _apply_corrections(analyses, texts, unified_ctx, semantic_hits)

    model_name = str(unified_ctx.engine.model_name)
    succeeded = 0
    async with context.app_session_factory() as session, session.begin():
        await set_current_tenant(session, tenant_id)
        # Read the latest human decisions under the same lock as mark-customer.
        objects = await session.scalars(
            select(Review)
            .where(Review.tenant_id == tenant_id, Review.id.in_(ids), Review.deleted_at.is_(None))
            .order_by(Review.id)
            .with_for_update()
        )
        by_id = {obj.id: obj for obj in objects}
        for index, review_id in enumerate(ids):
            review = by_id.get(review_id)
            if review is None:
                # RLS ya da eşzamanlı silme; sessizce atla (aşağıdaki
                # failed sayımına düşer).
                continue
            analysis = analyses[index]
            if any(
                isinstance(entry, dict) and entry.get("layer") == CUSTOMER_VOICE_OVERRIDE
                for entry in review.overrides_applied or []
            ):
                analysis = analysis.model_copy(update={"employee_voice": False})
            review.sentiment_label = analysis.sentiment_label
            review.analysis_profile = analysis.analysis_profile
            review.analysis_language = analysis.analysis_language
            review.sentiment_score = float(analysis.sentiment_score)
            if analysis.categorization is not None:
                review.primary_category = analysis.categorization.primary
                review.primary_confidence = float(analysis.categorization.primary_confidence)
            correction_override = (
                correction_overrides[index] if index < len(correction_overrides) else None
            )
            llm_perspective = perspectives[index] if index < len(perspectives) else None
            correction_perspective = (
                correction_override.perspective_code if correction_override is not None else None
            )
            selected = resolve_perspective(
                dict(unified_ctx.perspective_options.get(review.primary_category, [])),
                correction_perspective,
                llm_perspective,
                review.company_perspective_code if analysis.analysis_profile != "mena" else None,
            )
            review.company_perspective_code = selected[0] if selected else None
            review.experience_type = normalize_experience_type(
                correction_override.experience_type
                if correction_override is not None
                and correction_override.experience_type is not None
                else (experiences[index] if index < len(experiences) else None)
            )
            review.journey_stage = normalize_journey_stage(
                journeys[index] if index < len(journeys) else None
            )
            # 2026-08-18 adversarial inceleme FX1 (a) — quality_flag
            # backfill. 'duplicate' bayrağı yalnız yükleme işçisinin
            # dedup kararı yazabilir; yeniden analiz onu asla ezmez.
            # Düzeltme yalnızca metin sezgiselini atlar. Çalışan ve konu
            # dışı denetimleri yine yapılır. Diğer satırlarda sezgisel koşar
            # (None dahil — ilk tasarımın yanlış pozitiflerini taşıyan
            # eski bayrağı temizler).
            if analysis.employee_voice is not None:
                review.employee_voice = analysis.employee_voice
            review.quality_flag = review_quality_flag(
                analysis,
                corrected=correction_override is not None,
                existing=review.quality_flag,
                perspective_code=review.company_perspective_code,
            )
            # Migration 0049 — content_type quality_flag'in İKİ guard'ına
            # (yukarıdaki 'duplicate' korunumu VE düzeltme eşleşen
            # satırlarda None'a sabitleme) TABİ DEĞİLDİR: tanımlayıcı bir
            # biçim işareti, kalite yargısı değil. 'duplicate' bayraklı
            # bir satır da, insan tarafından düzeltilmiş bir satır da
            # hâlâ soru biçiminde yazılmış olabilir — her iki durumda da
            # koşulsuz yeniden hesaplanır.
            review.content_type = review_content_type(analysis)
            # JSONB listesi MutableList değil — yerinde append ORM'e
            # görünmez, satır kirli sayılmaz ve UPDATE hiç çıkmaz.
            # Yeni liste ATANIR.
            review.overrides_applied = _rewritten_overrides(
                review.overrides_applied, analysis, model_name
            )
            succeeded += 1

    log.info(
        "reanalysis chunk processed",
        extra={
            "batch_job_id": str(job_id),
            "tenant_id": str(tenant_id),
            "rows": len(ids),
            "rows_succeeded": succeeded,
            **stats_sink,
        },
    )
    return succeeded, len(chunk_ids) - succeeded


def _rewritten_overrides(
    existing: list[dict[str, object]] | None,
    analysis: AnalysisResult,
    model_name: str,
) -> list[dict[str, object]]:
    """İz TAMAMEN yeniden yazılır: skoru yeni analiz belirledi, eski
    kural-katmanı izleri ve eski reanalysis işaretleri artık onu tarif
    etmiyor — atılırlar (tekrar koşularda dedupe'suz şişmeyi de keser).
    Müşteri kararı kalıcıdır. user_correction* girdileri savunma amaçlı
    korunur; aday sorgusu bu satırları normalde zaten dışlar."""
    kept: list[dict[str, object]] = [
        entry
        for entry in (existing or [])
        if isinstance(entry, dict)
        and (
            entry.get("layer") == CUSTOMER_VOICE_OVERRIDE
            or str(entry.get("layer", "")).startswith("user_correction")
        )
    ]
    return [
        *kept,
        *(hit.model_dump() for hit in analysis.overrides_applied),
        {"layer": "reanalysis", "detail": model_name},
    ]


# ---------------------------------------------------------------------------
# Önbellek temizliği
# ---------------------------------------------------------------------------


async def _bust_stale_caches(tenant_id: UUID, context: WorkerContext) -> None:
    """Üç terminal dalda da (başarı, iptal, kalıcı hata) koşar: iptal/
    hata yolunda da checkpoint'e kadarki satırlar güncellenmiş durumda.
    Tamamı best-effort — önbellek hijyeni iş durumunu değiştirmemeli;
    terminal durum yazıldıktan SONRA çağrılır ve buradan istisna sızarsa
    catch-all COMPLETED/CANCELLED bir işi FAILED'a çevirebilirdi."""
    try:
        async with context.admin_session_factory() as session, session.begin():
            await set_current_tenant(session, tenant_id)
            await _bust_snapshot_cache(session, tenant_id)
    except Exception:
        log.warning(
            "reanalysis: snapshot cache bust failed (non-fatal)",
            extra={"tenant_id": str(tenant_id)},
        )
    await _bust_redis_caches(tenant_id)


async def _bust_snapshot_cache(session: AsyncSession, tenant_id: UUID) -> None:
    """Yeniden analiz GEÇMİŞİ değiştirir (herhangi bir ``review_date``),
    bu yüzden ``SnapshotService.invalidate`` (yalnız bugün) yetmez —
    kurumun tüm anlık görüntüleri düşer, bir sonraki okuma taze
    hesaplar."""
    from imga_db.models import ExecutiveSnapshot

    await session.execute(delete(ExecutiveSnapshot).where(ExecutiveSnapshot.tenant_id == tenant_id))


# Yorumlardan türeyen Redis önbelleklerinin anahtar önekleri; hepsi
# ``{etiket}:{tenant_id}:...`` şemasını izler (executive_briefing_service,
# cohort_analyzer, heatmap_generator, word_cloud.generator). SWOT
# bilinçli dışarıda: anahtarı istatistik hash'i içerir, veri değişince
# kendiliğinden ıskalar ve eski girdi TTL ile düşer.
_REDIS_CACHE_PREFIXES = ("briefing", "cohort", "heatmap", "wordcloud")


async def _bust_redis_caches(tenant_id: UUID) -> None:
    """Redis'teki yorum-türevi analitik önbellekler (yönetici brifingi,
    cohort, heatmap, kelime bulutu). Best-effort: Redis erişilemezse iş
    durumu değişmez, en fazla TTL dolana kadar bayat veri görünür."""
    from imga_api.cache.redis_client import get_redis_client

    try:
        client = get_redis_client()
        keys = [
            key
            for prefix in _REDIS_CACHE_PREFIXES
            async for key in client.scan_iter(f"{prefix}:{tenant_id}:*")
        ]
        if keys:
            await client.delete(*keys)
    except Exception:
        log.warning(
            "reanalysis: redis cache bust failed (non-fatal)",
            extra={"tenant_id": str(tenant_id)},
        )


__all__ = [
    "REANALYSIS_CHUNK_SIZE",
    "REANALYSIS_PATH_PREFIX",
    "REANALYSIS_REVIEW_SCOPE_PREFIX",
    "REANALYSIS_SCOPE_ALL",
    "NoReanalysisCandidatesError",
    "ReanalysisScope",
    "candidate_stmt",
    "count_candidates",
    "create_reanalysis_job",
    "is_reanalysis_job",
    "parse_reanalysis_scope",
    "process_reanalysis_job",
    "reanalysis_file_path",
]
