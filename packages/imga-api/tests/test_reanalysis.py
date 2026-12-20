"""2026-08-10 — siniflandirma kalite elden gecirmesinin DB + API ayagi.

Kapsam:

  * Migration 0041 — ``reviews.experience_type`` kolonu + CHECK +
    kismi indeks; global 9 kategorinin ``description`` backfill'i.
  * Migration 0042 — ``reviews.quality_flag`` (CHECK + kismi indeks +
    'skipped_dedup' backfill'i), ``entered_by``/``source`` kolonlari,
    genisleyen ``ck_reviews_decision`` ('skipped_quality'),
    ``tenants.terminology`` JSONB. (review_corrections / tenant_
    business_dimensions / analyze_batch_jobs kolonlari bu dosyada
    dogrudan test edilmiyor — DB-seviyesinde alembic upgrade head
    suitin kurulumunda dolayli dogrulanir.)
  * Yukleme yolu — birlesik LLM tahminindeki ``experience_type``
    reviews satirina duser (unified yol mock'lanir).
  * Yeniden analiz — yetki (viewer/analyst 403, tenant_admin 201,
    kimliksiz 401), insan duzeltmeli satira DOKUNULMAMASI, yonetici
    ozeti snapshot'larinin dusurulmesi.
  * ``GET /analytics/experience-distribution`` — NULL satirlarin
    eski kategori eslemesine dusmesi, negatif alt sayimi, RLS
    izolasyonu.

pytest bu dosyayi konteyner suitinden kosar; beyaz liste
``infra/imga/test/docker-compose.yml`` icinde.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_core.models import (
    AnalysisResult,
    CategoryClassification,
    OverrideHit,
)
from imga_db.models import (
    AnalyzeBatchJob,
    ExecutiveSnapshot,
    Review,
    ReviewCorrection,
    ReviewDecision,
    Tenant,
    User,
    UserTenantRole,
)
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.workers import batch_analyzer
from imga_api.workers.batch_analyzer import WorkerContext
from imga_api.workers.reanalyzer import process_reanalysis_job
from tests.batch_helpers import login_token, upload_csv, write_csv

# ---------------------------------------------------------------------
# Yardimcilar
# ---------------------------------------------------------------------


async def _seed_review(
    admin_session: AsyncSession,
    *,
    tenant_id: UUID,
    text_value: str,
    sentiment_label: str = "NÖTR",
    sentiment_score: float = 0.0,
    primary_category: str = "kargo",
    experience_type: str | None = None,
    overrides_applied: list[dict[str, object]] | None = None,
    review_date: datetime | None = None,
    decision: ReviewDecision = ReviewDecision.SKIPPED_THRESHOLD,
    quality_flag: str | None = None,
    perspective: str | None = None,
    content_type: str | None = None,
    entered_by: str | None = None,
    source: str | None = None,
) -> UUID:
    """Tek bir reviews satiri (admin oturumu, RLS baglami set edilir)."""
    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tenant_id)},
        )
        moment = review_date or datetime.now(UTC)
        row = Review(
            tenant_id=tenant_id,
            text=text_value,
            text_hash=review_text_hash(text_value),
            sentiment_label=sentiment_label,
            sentiment_score=sentiment_score,
            primary_category=primary_category,
            primary_confidence=0.7,
            automation_mode="semi_auto",
            decision=decision,
            decision_reason=None,
            ticket_id=None,
            submitted_by_user_id=None,
            batch_job_id=None,
            analyzed_at=moment,
            review_date=moment,
            experience_type=experience_type,
            overrides_applied=overrides_applied,
            quality_flag=quality_flag,
            company_perspective_code=perspective,
            content_type=content_type,
            entered_by=entered_by,
            source=source,
        )
        admin_session.add(row)
        await admin_session.flush()
        review_id = row.id
        admin_session.expunge(row)
    return review_id


async def _fetch_review(admin_session: AsyncSession, review_id: UUID) -> Review:
    async with admin_session.begin():
        row = await admin_session.get(Review, review_id)
        assert row is not None
        admin_session.expunge(row)
    return row


async def _add_member(
    admin_session: AsyncSession,
    tenant_id: UUID,
    role: UserTenantRole,
) -> tuple[str, str, UUID]:
    """Kuruma verilen rolde ikinci bir kullanici ekler."""
    from imga_api.services import AuditService, UserService

    audit = AuditService(admin_session)
    usvc = UserService(admin_session, audit)
    plain = "Member-Password-123!"
    email = f"role-{uuid4().hex[:8]}@example.com"
    async with admin_session.begin():
        member = await usvc.create(email=email, password=plain, full_name=f"Test {role}")
        await usvc.attach_to_tenant(user_id=member.id, tenant_id=tenant_id, role=role)
        member_id = member.id
    return email, plain, member_id


async def _drop_user(admin_session: AsyncSession, user_id: UUID) -> None:
    async with admin_session.begin():
        await admin_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": str(user_id)})


def _fake_unified(
    *,
    sentiment_label: Literal["NEGATIF", "NÖTR", "POZITIF"] = "NEGATIF",
    sentiment_score: float = -0.8,
    category: str = "kargo",
    experience: str | None = "dijital",
    perspective: str | None = None,
    overrides: list[OverrideHit] | None = None,
    journey: str | None = "kullanim",
    employee: bool = False,
    question: bool = False,
) -> Any:
    """``AnalysisPipeline.analyze_batch_unified_async`` yerine gecen
    sahte.

    KRITIK: gercek imza gibi ``perspective_sink`` / ``experience_sink``
    out-param'larini DOLDURUR. Doldurmazsa experience testleri
    "NULL == NULL" ile bos yere gecerdi."""

    async def _impl(
        _self: Any,
        texts: list[str],
        *,
        engine: Any = None,
        available_categories: list[str] | None = None,
        few_shot: tuple[Any, ...] = (),
        stats_sink: dict[str, int] | None = None,
        perspective_options: Any = None,
        perspective_sink: list[str | None] | None = None,
        category_descriptions: dict[str, str] | None = None,
        experience_sink: list[str | None] | None = None,
        journey_sink: list[str | None] | None = None,
        **_ignored: Any,
    ) -> list[AnalysisResult]:
        if perspective_sink is not None:
            perspective_sink.clear()
            perspective_sink.extend([perspective] * len(texts))
        if experience_sink is not None:
            experience_sink.clear()
            experience_sink.extend([experience] * len(texts))
        if journey_sink is not None:
            journey_sink.clear()
            journey_sink.extend([journey] * len(texts))
        if stats_sink is not None:
            stats_sink["llm_calls"] = 1
        return [
            AnalysisResult(
                text=t,
                employee_voice=employee,
                genuine_question=question,
                sentiment_label=sentiment_label,
                sentiment_score=sentiment_score,
                overrides_applied=list(overrides or []),
                categorization=CategoryClassification(primary=category, primary_confidence=0.9),
            )
            for t in texts
        ]

    return _impl


async def run_reanalysis_worker(client: TestClient, job_id: UUID) -> None:
    """``tests.batch_helpers.run_worker``'in yeniden analiz ikizi.

    Ayni gerekce: TestClient lifespan'i BlockingPortal'in kendi event
    loop'unda kosar; oradaki WorkerContext'i test loop'undan await
    etmek 'Future attached to a different loop' uretir. Taze context
    her primitifi test loop'una baglar."""
    test_app = client.app  # type: ignore[attr-defined]
    context: WorkerContext = await batch_analyzer.build_worker_context(
        pipeline=test_app.state.pipeline,
        tenant_config_cache=test_app.state.tenant_config_cache,
        settings=test_app.state.settings.batch,
    )
    try:
        await process_reanalysis_job(job_id, context)
    finally:
        await context.dispose()


def _no_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    """RAG embedding cagrisini kes — testte gercek Gemini anahtari yok,
    aksi halde her chunk bir ag zaman asimi bekler."""
    import imga_api.services.embedding_service as embedding_service

    async def _empty(_texts: list[str], _keys: list[Any]) -> list[list[float]]:
        return []

    monkeypatch.setattr(embedding_service, "embed_texts", _empty)


# ---------------------------------------------------------------------
# 1. Migration 0041
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_migration_adds_experience_type_column(
    admin_session: AsyncSession,
) -> None:
    async with admin_session.begin():
        col = (
            await admin_session.execute(
                text(
                    "SELECT data_type, character_maximum_length, is_nullable "
                    "FROM information_schema.columns "
                    "WHERE table_name = 'reviews' "
                    "AND column_name = 'experience_type'"
                )
            )
        ).one_or_none()
    assert col is not None, "reviews.experience_type kolonu yok (0041)"
    assert col.character_maximum_length == 16
    assert col.is_nullable == "YES"


@pytest.mark.asyncio
async def test_migration_adds_check_constraint_and_partial_index(
    admin_session: AsyncSession,
) -> None:
    async with admin_session.begin():
        check = (
            await admin_session.execute(
                text(
                    "SELECT conname FROM pg_constraint WHERE conname = 'ck_reviews_experience_type'"
                )
            )
        ).scalar_one_or_none()
        index = (
            await admin_session.execute(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE indexname = 'ix_reviews_tenant_experience_type'"
                )
            )
        ).scalar_one_or_none()
    assert check == "ck_reviews_experience_type"
    assert index is not None
    assert "experience_type IS NOT NULL" in index


@pytest.mark.asyncio
async def test_check_constraint_rejects_unknown_experience_value(
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """Kasitli IntegrityError paylasilan admin_session'i zehirleyip
    fixture teardown'ini MissingGreenlet'e dusuruyordu — tek
    kullanimlik oturumla izole edilir."""
    from imga_db import create_engine, create_session_factory

    _user, tid, _pw = semi_auto_tenant
    engine = create_engine("admin")
    try:
        factory = create_session_factory(engine)
        async with factory() as throwaway:
            with pytest.raises(IntegrityError):
                await _seed_review(
                    throwaway,
                    tenant_id=tid,
                    text_value="gecersiz deneyim tipi denemesi",
                    experience_type="hibrit",
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_global_category_descriptions_backfilled(
    admin_session: AsyncSession,
) -> None:
    """0041 ve 0059 backfill'i: global kategorilerin tanimi dolu ve kod
    tabanindaki CATEGORY_DESCRIPTIONS_TR ile ayni."""
    from imga_core.categories.taxonomy import CATEGORY_DESCRIPTIONS_TR

    async with admin_session.begin():
        rows = (
            await admin_session.execute(
                text(
                    "SELECT code, description FROM categories "
                    "WHERE tenant_id IS NULL AND deleted_at IS NULL"
                )
            )
        ).all()
    by_code = {r.code: r.description for r in rows}
    assert set(CATEGORY_DESCRIPTIONS_TR) <= set(by_code), "global kategori satirlari eksik"
    for code, expected in CATEGORY_DESCRIPTIONS_TR.items():
        assert by_code[code] is not None, f"{code} tanimi backfill edilmemis"
        assert by_code[code] == expected, f"{code} tanimi kod ile ayrismis"


# ---------------------------------------------------------------------
# 1b. Migration 0042 — kalite bayragi + terim sozlugu + skipped_quality
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_quality_flag_check_constraint_rejects_unknown_value(
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """0042 CHECK ck_reviews_quality_flag: gecersiz deger IntegrityError
    firlatir. 0041'deki ayni gerekceyle ayri throwaway oturum kullanilir
    — kasitli IntegrityError paylasilan admin_session'i zehirleyip
    fixture teardown'ini MissingGreenlet'e dusuruyordu."""
    from imga_db import create_engine, create_session_factory

    _user, tid, _pw = semi_auto_tenant
    engine = create_engine("admin")
    try:
        factory = create_session_factory(engine)
        async with factory() as throwaway:
            with pytest.raises(IntegrityError):
                await _seed_review(
                    throwaway,
                    tenant_id=tid,
                    text_value="gecersiz kalite bayragi denemesi",
                    quality_flag="spam",
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_entered_by_source_and_quality_flag_roundtrip(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """reviews.entered_by / reviews.source / reviews.quality_flag (0042)
    yazilir ve okunur."""
    _user, tid, _pw = semi_auto_tenant
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="calisan tarafindan girilen, kaynak email olan yorum",
        quality_flag="duplicate",
        entered_by="Ayse Yilmaz",
        source="email",
    )
    row = await _fetch_review(admin_session, review_id)
    assert row.quality_flag == "duplicate"
    assert row.entered_by == "Ayse Yilmaz"
    assert row.source == "email"


@pytest.mark.asyncio
async def test_skipped_quality_decision_value_accepted(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """0042'de genisleyen ck_reviews_decision: 'skipped_quality' artik
    gecerli bir deger — bos icerik satiri artik ticket koprusune hic
    girmeden bu decision'la satir olarak yazilabiliyor."""
    _user, tid, _pw = semi_auto_tenant
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="",
        sentiment_label="NÖTR",
        sentiment_score=0.0,
        primary_category="belirsiz",
        decision=ReviewDecision.SKIPPED_QUALITY,
        quality_flag="empty",
    )
    row = await _fetch_review(admin_session, review_id)
    assert row.decision == ReviewDecision.SKIPPED_QUALITY
    assert row.quality_flag == "empty"


@pytest.mark.asyncio
async def test_tenant_terminology_jsonb_roundtrip(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """tenants.terminology (0042) — list[{term, note}] JSONB yazilir ve
    okunur. Tenant tablosu RLS'siz (cross-tenant kok varlik)."""
    _user, tid, _pw = semi_auto_tenant
    terms = [
        {"term": "navlun", "note": "kargo ucreti anlaminda kullanilir"},
        {"term": "gumruk", "note": "customs; iade sureciyle karistirilmasin"},
    ]
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.terminology = terms
    async with admin_session.begin():
        refetched = await admin_session.get(Tenant, tid)
        assert refetched is not None
        assert refetched.terminology == terms


# ---------------------------------------------------------------------
# 2. Yukleme yolunda experience_type kalicilastirma
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_experience_type_persisted_from_unified_prediction(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(experience="operasyonel", category="iade", journey="teslimat"),
    )

    token = login_token(batch_client, user.email, pw, tid)
    path = write_csv(
        tmp_path / "exp.csv",
        ["yorum"],
        [["Iade surecini bir turlu baslatamadim"], ["Paket eksik geldi"]],
    )
    r = upload_csv(batch_client, token=token, path=path, text_column="yorum")
    assert r.status_code == 201, r.text
    job_id = UUID(r.json()["job_id"])

    from tests.batch_helpers import run_worker

    await run_worker(batch_client, job_id)

    async with admin_session.begin():
        rows = (
            await admin_session.execute(
                select(Review.experience_type, Review.primary_category, Review.journey_stage).where(
                    Review.tenant_id == tid
                )
            )
        ).all()
    assert len(rows) == 2
    assert {row.experience_type for row in rows} == {"operasyonel"}
    assert {row.primary_category for row in rows} == {"iade"}
    # 2026-10-14 (migration 0052) — yolculuk asamasi ayni yoldan kalici olur.
    assert {row.journey_stage for row in rows} == {"teslimat"}


@pytest.mark.asyncio
async def test_invalid_experience_value_lands_as_null(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    """Model sozlesme disi bir deger dondururse CHECK ihlali ile TUM
    chunk transaction'i patlamamali — satir NULL'a duser."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(experience="DIJITAL-ISH"),
    )

    token = login_token(batch_client, user.email, pw, tid)
    path = write_csv(tmp_path / "bad.csv", ["yorum"], [["Kargo gec geldi"]])
    r = upload_csv(batch_client, token=token, path=path, text_column="yorum")
    assert r.status_code == 201, r.text

    from tests.batch_helpers import run_worker

    await run_worker(batch_client, UUID(r.json()["job_id"]))

    async with admin_session.begin():
        values = (
            (
                await admin_session.execute(
                    select(Review.experience_type).where(Review.tenant_id == tid)
                )
            )
            .scalars()
            .all()
        )
    assert values == [None]


def test_normalize_experience_type_contract() -> None:
    from imga_api.workers.batch_analyzer import normalize_experience_type

    assert normalize_experience_type("dijital") == "dijital"
    assert normalize_experience_type("  Operasyonel  ") == "operasyonel"
    assert normalize_experience_type("hibrit") is None
    assert normalize_experience_type(None) is None


# ---------------------------------------------------------------------
# 2b. Yeniden analiz kapsam kodlamasi -- tek yorum (2026-09-01)
# ---------------------------------------------------------------------


def test_reanalysis_scope_roundtrip_all_three_forms() -> None:
    from imga_api.workers.reanalyzer import (
        ReanalysisScope,
        is_reanalysis_job,
        parse_reanalysis_scope,
        reanalysis_file_path,
    )

    all_path = reanalysis_file_path()
    assert all_path == "reanalysis:all"
    assert parse_reanalysis_scope(all_path) == ReanalysisScope()
    assert is_reanalysis_job(all_path)

    batch_id = uuid4()
    batch_path = reanalysis_file_path(source_batch_job_id=batch_id)
    assert batch_path == f"reanalysis:{batch_id}"
    batch_scope = parse_reanalysis_scope(batch_path)
    assert batch_scope.batch_job_id == batch_id
    assert batch_scope.review_id is None
    assert is_reanalysis_job(batch_path)

    review_id = uuid4()
    review_path = reanalysis_file_path(review_id=review_id)
    assert review_path == f"reanalysis:review:{review_id}"
    review_scope = parse_reanalysis_scope(review_path)
    assert review_scope.review_id == review_id
    # KRITIK guvenlik regresyonu: review kapsami ASLA tum-kuruma
    # (batch_job_id de review_id de None) cozulmemeli -- eski
    # reanalysis_scope() bunu yapardi (UUID() ValueError -> None).
    assert review_scope.batch_job_id is None
    assert review_scope != ReanalysisScope()
    assert is_reanalysis_job(review_path)


def test_reanalysis_scope_corrupted_review_marker_never_widens_to_tenant() -> None:
    """Bozuk bir review isareti (gecersiz UUID) sessizce tum-kurum
    kapsamina DUSMEMELI -- ValueError yukselir (process_reanalysis_job'in
    genel except'i isi FAILED yapar). Eski (batch/all kolundaki) None-
    fallback davranisi review kapsamina TASINMAZ -- bkz. modul basindaki
    CRITICAL SAFETY notu."""
    from imga_api.workers.reanalyzer import parse_reanalysis_scope

    with pytest.raises(ValueError):
        parse_reanalysis_scope("reanalysis:review:not-a-uuid")


def test_reanalysis_scope_legacy_batch_garbage_still_falls_back_to_tenant() -> None:
    """Eski/bozuk BATCH isareti (review: oneki tasimayan) eskisi gibi
    tum-kuruma duser -- bu davranis 2026-08-10'dan beri kasitli, burada
    degistirilmedi (yalniz review kolu icin sikilastirildi)."""
    from imga_api.workers.reanalyzer import ReanalysisScope, parse_reanalysis_scope

    assert parse_reanalysis_scope("reanalysis:not-a-uuid-either") == ReanalysisScope()


@pytest.mark.asyncio
async def test_candidate_stmt_with_review_id_returns_exactly_that_row(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """review_id verilince batch filtresi YOK SAYILIR, sonuc tam olarak
    o tek satira daralir (diger aday satir sonuca girmez)."""
    from imga_api.workers.reanalyzer import candidate_stmt, count_candidates

    _user, tid, _pw = semi_auto_tenant
    target_id = await _seed_review(admin_session, tenant_id=tid, text_value="hedef yorum")
    await _seed_review(admin_session, tenant_id=tid, text_value="diger aday yorum")

    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        ids = (
            (
                await admin_session.execute(
                    candidate_stmt(
                        tenant_id=tid,
                        source_batch_job_id=None,
                        review_id=target_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        total = await count_candidates(
            admin_session,
            tenant_id=tid,
            source_batch_job_id=None,
            review_id=target_id,
        )
    assert ids == [target_id]
    assert total == 1


# ---------------------------------------------------------------------
# 3. Yeniden analiz — yetki
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reanalyze_all_requires_authentication(
    batch_client: TestClient,
) -> None:
    r = batch_client.post("/tenants/me/reviews/reanalyze-all")
    assert r.status_code == 401, r.text


@pytest.mark.parametrize("role", [UserTenantRole.VIEWER, UserTenantRole.ANALYST])
@pytest.mark.asyncio
async def test_reanalyze_all_forbidden_for_non_admin(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    role: UserTenantRole,
) -> None:
    _user, tid, _pw = semi_auto_tenant
    email, plain, member_id = await _add_member(admin_session, tid, role)
    try:
        token = login_token(batch_client, email, plain, tid)
        r = batch_client.post(
            "/tenants/me/reviews/reanalyze-all",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 403, r.text
    finally:
        await _drop_user(admin_session, member_id)


@pytest.mark.asyncio
async def test_reanalyze_all_creates_job_for_tenant_admin(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant
    await _seed_review(admin_session, tenant_id=tid, text_value="Kargom hala gelmedi")
    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "queued"
    assert body["total_rows"] == 1
    assert body["file_name"].startswith("yeniden-analiz:")


@pytest.mark.asyncio
async def test_reanalyze_all_400_when_no_candidates(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """Aday yoksa aninda COMPLETED'a dusecek sahte is acilmaz."""
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_batch_scoped_reanalyze_authz_and_scope(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Any,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    path = write_csv(tmp_path / "scope.csv", ["yorum"], [["Kargo cok gec geldi"]])
    up = upload_csv(batch_client, token=token, path=path, text_column="yorum")
    assert up.status_code == 201, up.text
    source_job_id = UUID(up.json()["job_id"])

    from tests.batch_helpers import run_worker

    await run_worker(batch_client, source_job_id)

    # analyst reddedilir
    email, plain, member_id = await _add_member(admin_session, tid, UserTenantRole.ANALYST)
    try:
        analyst_token = login_token(batch_client, email, plain, tid)
        forbidden = batch_client.post(
            f"/tenants/me/analyze/batch/{source_job_id}/reanalyze",
            headers={"Authorization": f"Bearer {analyst_token}"},
        )
        assert forbidden.status_code == 403, forbidden.text
    finally:
        await _drop_user(admin_session, member_id)

    ok = batch_client.post(
        f"/tenants/me/analyze/batch/{source_job_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert ok.status_code == 201, ok.text
    new_job_id = UUID(ok.json()["job_id"])
    assert new_job_id != source_job_id
    assert ok.json()["total_rows"] == 1

    # Yeniden analizin yeniden analizi 409
    again = batch_client.post(
        f"/tenants/me/analyze/batch/{new_job_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert again.status_code == 409, again.text

    missing = batch_client.post(
        f"/tenants/me/analyze/batch/{uuid4()}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert missing.status_code == 404, missing.text


# ---------------------------------------------------------------------
# 3b. Yeniden analiz -- tek yorum ucu (2026-09-01)
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reanalyze_review_creates_job_with_review_scope(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="tek yorum yeniden analiz denemesi",
    )
    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        f"/tenants/me/reviews/{review_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "queued"
    assert body["total_rows"] == 1
    job_id = UUID(body["job_id"])

    async with admin_session.begin():
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job is not None
        assert job.file_path == f"reanalysis:review:{review_id}"


@pytest.mark.asyncio
async def test_reanalyze_review_404_for_other_tenant_review(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user_a, tid_a, pw_a = semi_auto_tenant
    _user_b, tid_b, _pw_b = manual_tenant
    other_review_id = await _seed_review(
        admin_session, tenant_id=tid_b, text_value="B kurumunun yorumu"
    )
    token = login_token(batch_client, user_a.email, pw_a, tid_a)
    r = batch_client.post(
        f"/tenants/me/reviews/{other_review_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_reanalyze_review_409_for_human_corrected_review(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="insan tarafindan elle duzeltilmis yorum",
        overrides_applied=[{"layer": "user_correction", "detail": "elle"}],
    )
    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        f"/tenants/me/reviews/{review_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 409, r.text


@pytest.mark.parametrize("role", [UserTenantRole.VIEWER, UserTenantRole.ANALYST])
@pytest.mark.asyncio
async def test_reanalyze_review_forbidden_for_non_admin(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    role: UserTenantRole,
) -> None:
    _user, tid, _pw = semi_auto_tenant
    review_id = await _seed_review(admin_session, tenant_id=tid, text_value="yetki testi yorumu")
    email, plain, member_id = await _add_member(admin_session, tid, role)
    try:
        token = login_token(batch_client, email, plain, tid)
        r = batch_client.post(
            f"/tenants/me/reviews/{review_id}/reanalyze",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 403, r.text
    finally:
        await _drop_user(admin_session, member_id)


@pytest.mark.asyncio
async def test_reanalyze_review_worker_touches_only_target_row(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CRITICAL SAFETY duz kaniti: iki aday yorum varken tek birine
    yeniden analiz istenirse DIGER satira hicbir sekilde dokunulmamis
    kalmali (skor/etiket/kategori/override izi). Aksi halde review
    kapsami yanlislikla tum-kuruma genislemis olurdu -- tam olarak bu
    dosyanin basindaki CRITICAL SAFETY notunun kanitladigi sey."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    target_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="hedef yorum, yeniden analiz edilecek",
        sentiment_label="NÖTR",
        sentiment_score=0.0,
        primary_category="belirsiz",
    )
    other_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="diger yorum, DOKUNULMAMALI",
        sentiment_label="NÖTR",
        sentiment_score=0.0,
        primary_category="belirsiz",
    )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(
            sentiment_label="NEGATIF",
            sentiment_score=-0.8,
            category="kargo",
            experience="dijital",
        ),
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        f"/tenants/me/reviews/{target_id}/reanalyze",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["total_rows"] == 1
    job_id = UUID(r.json()["job_id"])

    await run_reanalysis_worker(batch_client, job_id)

    target = await _fetch_review(admin_session, target_id)
    assert target.sentiment_label == "NEGATIF"
    assert target.primary_category == "kargo"
    assert target.experience_type == "dijital"

    other = await _fetch_review(admin_session, other_id)
    assert other.sentiment_label == "NÖTR"
    assert other.sentiment_score == 0.0
    assert other.primary_category == "belirsiz"
    assert other.overrides_applied is None

    async with admin_session.begin():
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job is not None
        assert job.status == "completed"
        assert job.processed_rows == 1


# ---------------------------------------------------------------------
# 4. Yeniden analiz mekanigi
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reanalysis_updates_rows_but_skips_human_corrections(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    fresh_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Uygulamada kargo statusu yanlis gorunuyor",
        sentiment_label="NÖTR",
        sentiment_score=0.0,
        primary_category="belirsiz",
    )
    corrected_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Insan bu yorumu elle duzeltti, dokunulmasin",
        sentiment_label="POZITIF",
        sentiment_score=0.9,
        primary_category="musteri_hizmetleri",
        overrides_applied=[{"layer": "user_correction", "detail": "elle"}],
    )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(
            sentiment_label="NEGATIF",
            sentiment_score=-0.8,
            category="kargo",
            experience="dijital",
        ),
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    # Aday sayimi insan duzeltmeli satiri DISLAR.
    assert r.json()["total_rows"] == 1
    job_id = UUID(r.json()["job_id"])

    await run_reanalysis_worker(batch_client, job_id)

    fresh = await _fetch_review(admin_session, fresh_id)
    assert fresh.sentiment_label == "NEGATIF"
    assert fresh.primary_category == "kargo"
    assert fresh.experience_type == "dijital"
    layers = [o.get("layer") for o in (fresh.overrides_applied or [])]
    assert "reanalysis" in layers

    corrected = await _fetch_review(admin_session, corrected_id)
    assert corrected.sentiment_label == "POZITIF"
    assert corrected.sentiment_score == 0.9
    assert corrected.primary_category == "musteri_hizmetleri"
    assert corrected.experience_type is None
    corrected_layers = [o.get("layer") for o in (corrected.overrides_applied or [])]
    assert "reanalysis" not in corrected_layers

    async with admin_session.begin():
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job is not None
        assert job.status == "completed"
        assert job.processed_rows == 1
        assert job.succeeded_rows == 1
        assert job.last_checkpoint_row == 1


@pytest.mark.asyncio
async def test_reanalysis_preserves_review_date_and_nps(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yeniden analiz SINIFLANDIRMAYI tazeler; tarih/NPS/karar kalir."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    original_date = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Eski arsiv yorumu, tarihi korunmali",
        review_date=original_date,
    )
    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        await admin_session.execute(
            text("UPDATE reviews SET nps_score = 3 WHERE id = :i"),
            {"i": str(review_id)},
        )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", _fake_unified())

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    row = await _fetch_review(admin_session, review_id)
    assert row.review_date == original_date
    assert row.nps_score == 3
    assert row.decision == ReviewDecision.SKIPPED_THRESHOLD
    assert row.sentiment_label == "NEGATIF"


@pytest.mark.asyncio
async def test_reanalysis_busts_executive_snapshots(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yeniden analiz GECMISI degistirir — bugunun degil TUM
    tarihlerin snapshot'lari dusmeli."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    await _seed_review(admin_session, tenant_id=tid, text_value="Snapshot bust denemesi")
    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        admin_session.add(
            ExecutiveSnapshot(
                tenant_id=tid,
                snapshot_date=datetime(2026, 1, 5, tzinfo=UTC).date(),
                period="daily",
                metrics={"stale": True},
                review_count_at_snapshot=1,
            )
        )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", _fake_unified())

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    async with admin_session.begin():
        remaining = (
            (
                await admin_session.execute(
                    select(ExecutiveSnapshot.id).where(ExecutiveSnapshot.tenant_id == tid)
                )
            )
            .scalars()
            .all()
        )
    assert remaining == []


@pytest.mark.asyncio
async def test_reanalysis_fails_cleanly_without_llm_credentials(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BERT yedegi ACIK olsa bile yeniden analiz ona DUSMEZ."""
    user, tid, pw = semi_auto_tenant
    monkeypatch.setenv("IMGA_BATCH_BERT_FALLBACK", "true")
    await _seed_review(admin_session, tenant_id=tid, text_value="Anahtarsiz kurum yorumu")

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    job_id = UUID(r.json()["job_id"])
    await run_reanalysis_worker(batch_client, job_id)

    detail = batch_client.get(
        f"/tenants/me/analyze/batch/{job_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "failed"
    assert body["last_error"] is not None
    assert "BERT" in body["last_error"]


@pytest.mark.asyncio
async def test_candidate_predicate_keeps_null_overrides_rows(
    admin_session: AsyncSession,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """``overrides_applied`` NULL olan eski satirlar aday KALMALI —
    ``NOT (col @> ...)`` NULL uretip onlari sessizce elerdi."""
    from imga_api.workers.reanalyzer import candidate_stmt, count_candidates

    _user, tid, _pw = semi_auto_tenant
    legacy_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="0014 oncesi arsiv satiri, overrides NULL",
        overrides_applied=None,
    )
    empty_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Override calismis ama hicbiri tetiklenmemis",
        overrides_applied=[],
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Anlamsal duzeltme damgali satir",
        overrides_applied=[{"layer": "user_correction_semantic"}],
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="KB duzeltmesi damgali satir",
        overrides_applied=[{"layer": "user_correction_kb"}],
    )

    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        ids = (
            (await admin_session.execute(candidate_stmt(tenant_id=tid, source_batch_job_id=None)))
            .scalars()
            .all()
        )
        total = await count_candidates(admin_session, tenant_id=tid, source_batch_job_id=None)
    assert set(ids) == {legacy_id, empty_id}
    # Route'un sayimi ile iscinin listesi AYNI yuklemi kullanmali.
    assert total == len(ids) == 2


def test_rewritten_overrides_contract() -> None:
    """Iz-yeniden-yazma sozlesmesi (DB'siz): eski kural izleri + eski
    reanalysis isaretleri atilir (tekrar kosularda sisme olmaz), yeni
    analizin TUM hit'leri yazilir (yalniz user_correction* degil), TEK
    reanalysis isareti eklenir; mevcut user_correction* girdileri
    savunma amacli korunur."""
    from imga_api.workers.reanalyzer import _rewritten_overrides

    existing: list[Any] = [
        {"layer": "critical", "score": -0.9, "detail": "eski kosu"},
        {"layer": "reanalysis", "detail": "eski-model"},
        {"layer": "reanalysis", "detail": "daha-eski-model"},
        {"layer": "user_correction", "detail": "elle"},
        {"layer": "user_correction_semantic", "score": -0.5},
        "bozuk-girdi",
    ]
    analysis = AnalysisResult(
        text="t",
        sentiment_label="NEGATIF",
        sentiment_score=-0.8,
        overrides_applied=[
            OverrideHit(layer="knowledge_base", score=-0.6, matched_keywords=["kargo"]),
            OverrideHit(layer="user_correction_kb", score=-0.4),
        ],
    )

    result = _rewritten_overrides(existing, analysis, "glm-4.6")

    layers = [e["layer"] for e in result]
    assert layers == [
        "user_correction",
        "user_correction_semantic",
        "knowledge_base",
        "user_correction_kb",
        "reanalysis",
    ]
    assert result[-1] == {"layer": "reanalysis", "detail": "glm-4.6"}
    assert result[0] == {"layer": "user_correction", "detail": "elle"}
    assert result[2]["score"] == -0.6
    assert result[2]["matched_keywords"] == ["kargo"]

    customer = {"layer": "customer_voice_override", "actor_user_id": str(uuid4())}
    rewritten = _rewritten_overrides([customer], analysis, "m1")
    assert _rewritten_overrides(rewritten, analysis, "m2").count(customer) == 1

    # NULL iz (0014 oncesi satir) — yalniz yeni isaret yazilir.
    bare = AnalysisResult(text="t", sentiment_label="NÖTR", sentiment_score=0.0)
    assert _rewritten_overrides(None, bare, "m") == [{"layer": "reanalysis", "detail": "m"}]


@pytest.mark.asyncio
async def test_reanalysis_rewrites_override_trace(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yeniden analiz izi YENIDEN YAZAR: onceki kosulardan kalan kural
    izleri ve (siskin) reanalysis isaretleri atilir; satirda yeni
    analizin hit'leri + TEK reanalysis isareti kalir."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Eski kosudan kalma izlerle dolu satir",
        overrides_applied=[
            {"layer": "critical", "score": -0.9, "detail": "eski kosu"},
            {"layer": "reanalysis", "detail": "eski-model"},
            {"layer": "reanalysis", "detail": "daha-eski-model"},
        ],
    )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(
            overrides=[OverrideHit(layer="knowledge_base", score=-0.6, matched_keywords=["kargo"])]
        ),
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    row = await _fetch_review(admin_session, review_id)
    trace = row.overrides_applied or []
    layers = [e.get("layer") for e in trace]
    assert layers == ["knowledge_base", "reanalysis"]
    assert trace[0]["score"] == -0.6
    # Isaret yeni modeli tarif eder; eski isaretler tumden gitti.
    details = {e.get("detail") for e in trace}
    assert "eski-model" not in details
    assert "daha-eski-model" not in details
    assert isinstance(trace[1]["detail"], str) and trace[1]["detail"]


@pytest.mark.asyncio
async def test_reanalysis_busts_caches_on_cancel(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Iptal dalinda da checkpoint'e kadarki satirlar guncellenmis
    olabilir — snapshot + Redis temizligi basari daliyla ayni sekilde
    kosmali."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    await _seed_review(admin_session, tenant_id=tid, text_value="iptal senaryosu satiri")

    from imga_api.workers import reanalyzer

    calls: list[str] = []

    async def _always_cancelled(*_a: Any, **_kw: Any) -> bool:
        return True

    async def _spy_snapshot(_session: Any, _tid: UUID) -> None:
        calls.append("snapshot")

    async def _spy_redis(_tid: UUID) -> None:
        calls.append("redis")

    monkeypatch.setattr(reanalyzer, "_is_cancelled", _always_cancelled)
    monkeypatch.setattr(reanalyzer, "_bust_snapshot_cache", _spy_snapshot)
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", _spy_redis)

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    assert calls == ["snapshot", "redis"]


@pytest.mark.asyncio
async def test_reanalysis_busts_caches_on_permanent_chunk_failure(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kalici chunk hatasinda is FAILED olur ama checkpoint'e kadarki
    guncellemeler kalicidir — temizlik burada da kosmali."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    await _seed_review(admin_session, tenant_id=tid, text_value="kalici hata senaryosu")

    from imga_core.pipeline import AnalysisPipeline

    from imga_api.workers import reanalyzer

    calls: list[str] = []

    async def _spy_snapshot(_session: Any, _tid: UUID) -> None:
        calls.append("snapshot")

    async def _spy_redis(_tid: UUID) -> None:
        calls.append("redis")

    async def _boom(_self: Any, *_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("LLM kalici olarak coktu")

    monkeypatch.setattr(reanalyzer, "_bust_snapshot_cache", _spy_snapshot)
    monkeypatch.setattr(reanalyzer, "_bust_redis_caches", _spy_redis)
    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", _boom)

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    job_id = UUID(r.json()["job_id"])
    await run_reanalysis_worker(batch_client, job_id)

    assert calls == ["snapshot", "redis"]
    async with admin_session.begin():
        job = await admin_session.get(AnalyzeBatchJob, job_id)
        assert job is not None
        assert job.status == "failed"


# ---------------------------------------------------------------------
# 4b. 2026-08-18 adversarial inceleme FX1 — quality_flag backfill +
# duzeltme (correction_overrides) parity
# ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("category", "employee", "question", "message", "decision"),
    [
        ("kargo", True, False, "Kuryenizim, mesai ücretim hâlâ ödenmedi.", "skipped_quality"),
        ("diger", False, False, "Başka markada böyle rezalet olur mu?", "skipped_belirsiz"),
        ("diger", False, True, "Bu konuda hangi Kurum yetkili", "skipped_belirsiz"),
    ],
)
@pytest.mark.asyncio
async def test_manual_classifier_decisions(
    batch_client: TestClient,
    full_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    category: str,
    employee: bool,
    question: bool,
    message: str,
    decision: str,
) -> None:
    from imga_core.pipeline import AnalysisPipeline

    user, tid, pw = full_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(category=category, employee=employee, question=question),
    )
    token = login_token(batch_client, user.email, pw, tid)
    headers = {"Authorization": f"Bearer {token}"}
    response = batch_client.post("/tenants/me/analyze", headers=headers, json={"text": message})
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == decision
    row = await _fetch_review(admin_session, UUID(response.json()["review_id"]))
    assert row.tenant_id == tid
    assert row.employee_voice is employee
    assert row.quality_flag == ("employee" if employee else None)
    assert row.ticket_id is None
    assert row.content_type == ("question" if question else None)
    if employee:
        promotion = batch_client.post(
            f"/tenants/me/reviews/{row.id}/create-ticket", headers=headers
        )
        assert promotion.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_create", [True, False])
async def test_batch_employee_voice_survives_duplicate_priority(
    batch_client: TestClient,
    full_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    auto_create: bool,
) -> None:
    from imga_core.pipeline import AnalysisPipeline

    from tests.batch_helpers import run_worker

    user, tid, pw = full_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    monkeypatch.setattr(
        AnalysisPipeline, "analyze_batch_unified_async", _fake_unified(employee=True)
    )
    token = login_token(batch_client, user.email, pw, tid)
    message = "Bu kadar uzun mesai olur mu?"
    path = write_csv(tmp_path / "employee.csv", ["text"], [[message], [message]])
    response = upload_csv(batch_client, token=token, path=path, auto_create_tickets=auto_create)
    assert response.status_code == 201, response.text
    job_id = UUID(response.json()["job_id"])
    await run_worker(batch_client, job_id)
    async with admin_session.begin():
        rows = (
            await admin_session.scalars(select(Review).where(Review.batch_job_id == job_id))
        ).all()
        assert sorted(row.quality_flag or "" for row in rows) == ["duplicate", "employee"]
        assert all(row.tenant_id == tid and row.employee_voice for row in rows)
        assert all(row.ticket_id is None and row.content_type is None for row in rows)
        review_id = next(row.id for row in rows if row.quality_flag == "employee")
        admin_session.expunge_all()

    # The override belongs to this review only. The model continues to answer w=true.
    headers = {"Authorization": f"Bearer {token}"}
    url = f"/tenants/me/reviews/{review_id}"
    marked = batch_client.post(url + "/mark-customer", headers=headers)
    assert marked.status_code == 200, marked.text
    assert marked.json()["quality_flag"] is None
    for endpoint in (url + "/reanalyze", f"/tenants/me/analyze/batch/{job_id}/reanalyze"):
        queued = batch_client.post(endpoint, headers=headers)
        assert queued.status_code == 201, queued.text
        assert queued.json()["total_rows"] == 1
        await run_reanalysis_worker(batch_client, UUID(queued.json()["job_id"]))
        updated = await _fetch_review(admin_session, review_id)
        assert not updated.employee_voice and updated.quality_flag is None
        trace = updated.overrides_applied or []
        assert any(entry["layer"] == "reanalysis" for entry in trace)
        assert [
            entry["actor_user_id"] for entry in trace if entry["layer"] == "customer_voice_override"
        ] == [str(user.id)]


@pytest.mark.parametrize(
    ("checkpoint", "total_rows", "candidates", "expected"),
    [(0, 12, 12, 0), (4, 12, 12, 4), (4, 12, 10, 2), (4, 12, 8, 0), (4, 12, 14, 4)],
)
def test_reanalysis_resume_after_employees_leave_candidate_list(
    checkpoint: int, total_rows: int, candidates: int, expected: int
) -> None:
    from imga_api.workers.reanalyzer import _resume_offset

    assert (
        _resume_offset(checkpoint=checkpoint, total_rows=total_rows, candidates=candidates)
        == expected
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("previous_flag", [None, "duplicate"])
async def test_reanalysis_clears_stale_perspective_and_rhetorical_question(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
    previous_flag: str | None,
) -> None:
    from imga_core.pipeline import AnalysisPipeline

    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)
    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Kuryeyim, günlük on altı saat mesai olur mu?",
        perspective="shipment_not_arrived",
        content_type="question",
        quality_flag=previous_flag,
    )
    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(category="diger", employee=True),
    )
    token = login_token(batch_client, user.email, pw, tid)
    response = batch_client.post(
        "/tenants/me/reviews/reanalyze-all", headers={"Authorization": f"Bearer {token}"}
    )
    assert response.status_code == 201, response.text
    await run_reanalysis_worker(batch_client, UUID(response.json()["job_id"]))
    row = await _fetch_review(admin_session, review_id)
    assert row.primary_category == "diger"
    assert row.company_perspective_code is None
    assert row.content_type is None
    assert row.quality_flag == (previous_flag or "employee") and row.employee_voice
    from imga_api.workers.reanalyzer import count_candidates

    async with admin_session.begin():
        assert (
            await count_candidates(
                admin_session, tenant_id=tid, source_batch_job_id=None, review_id=review_id
            )
            == 0
        )


@pytest.mark.asyncio
async def test_reanalysis_writes_informational_quality_flag(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Yeniden analiz artik quality_flag'i de backfill eder: satirin
    metni classify_data_quality'nin sablon/otomasyon isaretiyle
    esletigi (ve sikayet gövdesi tasimadigi) bir metinse, satir
    baslangicta bayraksiz (None) olsa bile 'informational' yazilir."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Değerli müşterimiz, siparişiniz kargoya verildi.",
        quality_flag=None,
    )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", _fake_unified())

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    row = await _fetch_review(admin_session, review_id)
    assert row.quality_flag == "informational"


@pytest.mark.asyncio
async def test_reanalysis_preserves_duplicate_quality_flag(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """'duplicate' bayragi yalniz yukleme iscisinin dedup karariyla
    yazilir; yeniden analiz onu HICBIR sekilde ezmez, metin heuristigin
    normalde None dondurecegi gercek bir yorum olsa bile."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    review_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="Kargom hala gelmedi, cok magdur oldum",
        quality_flag="duplicate",
    )

    from imga_core.pipeline import AnalysisPipeline

    monkeypatch.setattr(AnalysisPipeline, "analyze_batch_unified_async", _fake_unified())

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    row = await _fetch_review(admin_session, review_id)
    assert row.quality_flag == "duplicate"
    # Siniflandirma yine de tazelendi (yeniden analizin asil isi).
    assert row.sentiment_label == "NEGATIF"


@pytest.mark.asyncio
async def test_reanalysis_excludes_empty_quality_flag_from_candidates(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    """quality_flag='empty' satirlar aday sorgusuna hic girmez — bos
    metni LLM'e gondermek israf. total_rows yalniz gercek satiri
    sayar."""
    user, tid, pw = semi_auto_tenant
    empty_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="",
        sentiment_label="NÖTR",
        sentiment_score=0.0,
        primary_category="belirsiz",
        decision=ReviewDecision.SKIPPED_QUALITY,
        quality_flag="empty",
    )
    await _seed_review(admin_session, tenant_id=tid, text_value="Gercek bir yorum metni burada")

    from imga_api.workers.reanalyzer import candidate_stmt, count_candidates

    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        ids = (
            (await admin_session.execute(candidate_stmt(tenant_id=tid, source_batch_job_id=None)))
            .scalars()
            .all()
        )
        total = await count_candidates(admin_session, tenant_id=tid, source_batch_job_id=None)
    assert empty_id not in ids
    assert total == len(ids) == 1

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["total_rows"] == 1


@pytest.mark.asyncio
async def test_reanalysis_applies_correction_experience_and_perspective(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """_apply_corrections'in dondurdugu correction_overrides artik
    TUKETILIYOR: bir satirin metni tenantin duzeltme sozlugundeki
    (birebir hash) bir kayitla eslesirse, experience_type +
    company_perspective_code + quality_flag INSAN KARARINDAN yazilir —
    LLM'in kendi tahmini (fake unified'in donduruguu farkli deger)
    ONUNE GECMEZ. batch_analyzer._process_chunk ile birebir parite."""
    user, tid, pw = semi_auto_tenant
    await mock_gemini_credential(tid, "fake-key-for-unified-path-123")
    _no_embeddings(monkeypatch)

    review_text = "Tamam"
    review_id = await _seed_review(admin_session, tenant_id=tid, text_value=review_text)

    async with admin_session.begin():
        await admin_session.execute(
            text("SELECT set_config('app.current_tenant_id', :t, true)"),
            {"t": str(tid)},
        )
        admin_session.add(
            ReviewCorrection(
                tenant_id=tid,
                review_id=review_id,
                text_hash=review_text_hash(review_text),
                review_text=review_text,
                old_sentiment_label="NÖTR",
                new_sentiment_label="POZITIF",
                old_category="belirsiz",
                new_category="musteri_hizmetleri",
                reason=None,
                embedding=None,
                new_experience="dijital",
                new_perspective="store_issues",
            )
        )

    from imga_core.pipeline import AnalysisPipeline

    # LLM farkli bir deneyim/perspektif dondurur — insan karari bunu
    # ezmeli.
    monkeypatch.setattr(
        AnalysisPipeline,
        "analyze_batch_unified_async",
        _fake_unified(experience="operasyonel", perspective="llm_kodu"),
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.post(
        "/tenants/me/reviews/reanalyze-all",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 201, r.text
    await run_reanalysis_worker(batch_client, UUID(r.json()["job_id"]))

    row = await _fetch_review(admin_session, review_id)
    assert row.experience_type == "dijital"
    assert row.company_perspective_code == "store_issues"
    # "Tamam" heuristigin normalde 'meaningless' damgalayacagi tek
    # tokenlik bir metin — duzeltme eslesmesi bunu None'a sabitler
    # (insan bu satiri gercek yorum saydi).
    assert row.quality_flag is None


# ---------------------------------------------------------------------
# 5. /analytics/experience-distribution
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_experience_distribution_math_and_null_fallback(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant

    # Kolonu DOLU satirlar — model karari her zaman kazanir. Kategorisi
    # 'kargo' olmasina ragmen dijital sayilmali.
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="model dijital der 1",
        primary_category="kargo",
        experience_type="dijital",
        sentiment_label="NEGATIF",
        sentiment_score=-0.9,
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="model dijital der 2",
        primary_category="kargo",
        experience_type="dijital",
        sentiment_label="POZITIF",
        sentiment_score=0.9,
    )
    # Kolonu DOLU + operasyonel, kategorisi teknik_destek (yedek yol
    # dijital derdi) — model karari yine kazanmali.
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="model operasyonel der",
        primary_category="teknik_destek",
        experience_type="operasyonel",
        sentiment_label="NEGATIF",
        sentiment_score=-0.7,
    )
    # NULL satirlar — kategori eslemesine duser.
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="eski satir teknik",
        primary_category="teknik_destek",
        experience_type=None,
        sentiment_label="NEGATIF",
        sentiment_score=-0.5,
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="eski satir fatura",
        primary_category="faturalama",
        experience_type=None,
        sentiment_label="NÖTR",
        sentiment_score=0.0,
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="eski satir iade",
        primary_category="iade",
        experience_type=None,
        sentiment_label="POZITIF",
        sentiment_score=0.6,
    )
    # belirsiz hicbir kovaya girmez -> atanmamis
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="eski satir belirsiz",
        primary_category="belirsiz",
        experience_type=None,
        sentiment_label="NEGATIF",
        sentiment_score=-0.4,
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.get(
        "/tenants/me/analytics/experience-distribution",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()

    # dijital: 2 model karari + 2 NULL yedek (teknik_destek, faturalama)
    assert body["dijital"]["total"] == 4
    assert body["dijital"]["negatif"] == 2
    # operasyonel: 1 model karari + 1 NULL yedek (iade)
    assert body["operasyonel"]["total"] == 2
    assert body["operasyonel"]["negatif"] == 1
    # atanmamis: yalniz 'belirsiz'
    assert body["atanmamis"]["total"] == 1
    assert body["atanmamis"]["negatif"] == 1


@pytest.mark.asyncio
async def test_experience_distribution_accepts_iso_datetime_window(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    """Frontend ISO datetime yollar — ``date`` tipi 422 uretirdi."""
    user, tid, pw = semi_auto_tenant
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="ocak yorumu",
        primary_category="teknik_destek",
        review_date=datetime(2026, 1, 10, 9, 30, tzinfo=UTC),
    )
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="mart yorumu",
        primary_category="iade",
        review_date=datetime(2026, 3, 10, 9, 30, tzinfo=UTC),
    )

    token = login_token(batch_client, user.email, pw, tid)
    r = batch_client.get(
        "/tenants/me/analytics/experience-distribution",
        params={
            "date_from": "2026-03-01T00:00:00Z",
            "date_to": "2026-03-31T23:59:59Z",
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["operasyonel"]["total"] == 1
    assert body["dijital"]["total"] == 0


@pytest.mark.asyncio
async def test_experience_distribution_accepts_batch_job_id(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Any,
) -> None:
    """Frontend daha sonra baglayacak; parametre simdiden calismali."""
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)

    path = write_csv(tmp_path / "b.csv", ["yorum"], [["Kargo gec geldi"]])
    up = upload_csv(batch_client, token=token, path=path, text_column="yorum")
    assert up.status_code == 201, up.text
    job_id = UUID(up.json()["job_id"])

    from tests.batch_helpers import run_worker

    await run_worker(batch_client, job_id)

    # Batch disinda ekstra bir satir
    await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="manuel satir",
        primary_category="teknik_destek",
    )

    scoped = batch_client.get(
        "/tenants/me/analytics/experience-distribution",
        params={"batch_job_id": str(job_id)},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert scoped.status_code == 200, scoped.text
    scoped_total = sum(scoped.json()[k]["total"] for k in ("dijital", "operasyonel", "atanmamis"))
    assert scoped_total == 1

    unscoped = batch_client.get(
        "/tenants/me/analytics/experience-distribution",
        headers={"Authorization": f"Bearer {token}"},
    )
    unscoped_total = sum(
        unscoped.json()[k]["total"] for k in ("dijital", "operasyonel", "atanmamis")
    )
    assert unscoped_total == 2


@pytest.mark.asyncio
async def test_experience_distribution_is_rls_isolated(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user_a, tid_a, pw_a = semi_auto_tenant
    _user_b, tid_b, _pw_b = manual_tenant

    await _seed_review(
        admin_session,
        tenant_id=tid_a,
        text_value="A kurumunun yorumu",
        primary_category="teknik_destek",
    )
    for i in range(3):
        await _seed_review(
            admin_session,
            tenant_id=tid_b,
            text_value=f"B kurumu yorumu {i}",
            primary_category="teknik_destek",
        )

    token = login_token(batch_client, user_a.email, pw_a, tid_a)
    r = batch_client.get(
        "/tenants/me/analytics/experience-distribution",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["dijital"]["total"] == 1
    total = sum(body[k]["total"] for k in ("dijital", "operasyonel", "atanmamis"))
    assert total == 1, "baska kurumun satirlari sizdi"


@pytest.mark.asyncio
async def test_experience_distribution_open_to_viewer(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    _user, tid, _pw = semi_auto_tenant
    email, plain, member_id = await _add_member(admin_session, tid, UserTenantRole.VIEWER)
    try:
        token = login_token(batch_client, email, plain, tid)
        r = batch_client.get(
            "/tenants/me/analytics/experience-distribution",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
    finally:
        await _drop_user(admin_session, member_id)


# ---------------------------------------------------------------------
# 6. Review wire shape
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_list_and_detail_expose_experience_type(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    user, tid, pw = semi_auto_tenant
    filled_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="deneyim tipi dolu satir",
        experience_type="dijital",
    )
    legacy_id = await _seed_review(
        admin_session,
        tenant_id=tid,
        text_value="deneyim tipi bos satir",
    )

    token = login_token(batch_client, user.email, pw, tid)
    listing = batch_client.get(
        "/tenants/me/reviews",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert listing.status_code == 200, listing.text
    by_id = {item["id"]: item for item in listing.json()["items"]}
    assert by_id[str(filled_id)]["experience_type"] == "dijital"
    assert by_id[str(legacy_id)]["experience_type"] is None

    detail = batch_client.get(
        f"/tenants/me/reviews/{filled_id}",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail.status_code == 200, detail.text
    assert detail.json()["experience_type"] == "dijital"
