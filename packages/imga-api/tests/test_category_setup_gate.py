"""İlk analiz beklemesi: kategori kurulumu kararı verilmeden hiçbir
batch işlenmez; karar bekleyen işi serbest bırakır."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from imga_db import set_current_tenant
from imga_db.models import (
    BatchJobStatus,
    Category,
    DataConnection,
    Tenant,
    TenantCategory,
    User,
    UserTenantRole,
)
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.main import app
from imga_api.services.audit_service import AuditService
from imga_api.services.batch_service import BatchAnalyzeService
from imga_api.services.category_setup import category_setup_status
from imga_api.services.source_record import SourceRecord, canonical_csv
from imga_api.services.user_service import UserService
from tests.batch_helpers import (
    cleanup_tenant,
    fetch_job,
    login_token,
    run_worker,
    seed_tenant_with_admin,
    upload_csv,
    write_csv,
)

pytestmark = pytest.mark.asyncio

_TEXTS = [
    "Randevu saatim iki kez ertelendi, kimse haber vermedi.",
    "Burs başvurumun sonucu ne zaman açıklanacak?",
    "Bağış makbuzum e-postama ulaşmadı.",
    "Gönüllü eğitim programı çok faydalıydı, teşekkürler.",
    "Yurt başvurusunda belge yükleme ekranı hata veriyor.",
    "Aylık bağış talimatımı nasıl iptal ederim?",
]


@pytest_asyncio.fixture
async def pending_tenant(
    admin_session: AsyncSession,
) -> AsyncIterator[tuple[User, UUID, str]]:
    user, tid, pw = await seed_tenant_with_admin(admin_session, category_setup=None)
    yield user, tid, pw
    async with admin_session.begin():
        await admin_session.execute(
            text("DELETE FROM category_taxonomies WHERE tenant_id = :t"), {"t": str(tid)}
        )
        await admin_session.execute(
            text("DELETE FROM tenant_categories WHERE tenant_id = :t"), {"t": str(tid)}
        )
        await admin_session.execute(
            text("DELETE FROM categories WHERE tenant_id = :t"), {"t": str(tid)}
        )
        await admin_session.execute(
            text("DELETE FROM data_connections WHERE tenant_id = :t"), {"t": str(tid)}
        )
    await cleanup_tenant(admin_session, user.id, tid)


async def _status(admin_session: AsyncSession, tenant_id: UUID) -> str:
    async with admin_session.begin():
        await set_current_tenant(admin_session, tenant_id)
        return await category_setup_status(admin_session, tenant_id)


def _upload(client: TestClient, token: str, tmp_path: Path) -> dict[str, Any]:
    path = write_csv(tmp_path / f"ilk-{uuid4().hex[:6]}.csv", ["yorum"], [[t] for t in _TEXTS])
    response = upload_csv(client, token=token, path=path, text_column="yorum")
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_fresh_kurum_is_pending_and_marker_decides(
    admin_session: AsyncSession, pending_tenant: tuple[User, UUID, str]
) -> None:
    _user, tid, _pw = pending_tenant
    assert await _status(admin_session, tid) == "pending"

    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "category_setup": {"status": "applied"}}
    assert await _status(admin_session, tid) == "applied"

    # Tanınmayan işaret karar sayılmaz.
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "category_setup": {"status": "belki"}}
    assert await _status(admin_session, tid) == "pending"


async def test_settings_activity_before_first_batch_keeps_setup_pending(
    admin_session: AsyncSession, pending_tenant: tuple[User, UUID, str]
) -> None:
    """Özel kategori eklemek ya da bir globali kapatmak kapıyı düşürmez:
    veriye dayalı öneri ilk batch'te yine sunulmalı."""
    _user, tid, _pw = pending_tenant
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        admin_session.add(Category(tenant_id=tid, code="burs_sureci", label_tr="Burs Süreci"))
        global_id = await admin_session.scalar(
            select(Category.id).where(Category.tenant_id.is_(None), Category.code == "kargo")
        )
        assert global_id is not None
        link = await admin_session.scalar(
            select(TenantCategory).where(
                TenantCategory.tenant_id == tid, TenantCategory.category_id == global_id
            )
        )
        if link is None:
            admin_session.add(
                TenantCategory(tenant_id=tid, category_id=global_id, is_enabled=False)
            )
        else:
            link.is_enabled = False
    assert await _status(admin_session, tid) == "pending"


async def test_apply_without_decision_keeps_the_batch_waiting(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Öneri yazıldı ama karar isteği düştü (ya da yönetici Ayarlar'dan
    kategori ekledi): iş sessizce kuyrukta kalmamalı, kapı açık kalmalı."""
    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)
    job_id = UUID(_upload(batch_client, token, tmp_path)["job_id"])

    applied = batch_client.post(
        "/tenants/me/onboarding/apply-categories",
        headers=_auth(token),
        json={
            "top_categories": [{"code": "burs_sureci", "label_tr": "Burs Süreci"}],
            "subcategories": [],
            "disable_global_codes": ["kargo"],
        },
    )
    assert applied.status_code == 201, applied.text

    setup = batch_client.get("/tenants/me/onboarding/category-setup", headers=_auth(token))
    assert setup.json()["status"] == "pending"
    assert [b["job_id"] for b in setup.json()["pending_batches"]] == [str(job_id)]
    await run_worker(batch_client, job_id)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.QUEUED

    decided = batch_client.post(
        "/tenants/me/onboarding/category-setup/decide",
        headers=_auth(token),
        json={"outcome": "applied"},
    )
    assert decided.json()["released_batches"] == [str(job_id)]
    await run_worker(batch_client, job_id)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.COMPLETED


async def test_single_analysis_while_waiting_does_not_end_the_hold(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
    mock_gemini_credential: Any,
) -> None:
    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)
    job_id = UUID(_upload(batch_client, token, tmp_path)["job_id"])

    single = batch_client.post(
        "/tenants/me/analyze",
        headers=_auth(token),
        json={"text": "Randevu sistemi iki gündür açılmıyor."},
    )
    assert single.status_code == 200, single.text
    async with admin_session.begin():
        stored = await admin_session.scalar(
            text("SELECT count(*) FROM reviews WHERE tenant_id = :t"), {"t": str(tid)}
        )
    assert stored == 1

    assert await _status(admin_session, tid) == "pending"
    await run_worker(batch_client, job_id)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.QUEUED

    # Öneri, o tek kayıttan değil bekleyen dosyadan örneklenir.
    from imga_api.services.onboarding_service import OnboardingService

    await mock_gemini_credential(tid, "fake-key", priority=0)
    provider = _mock_provider(
        {"top_categories": [], "subcategories": [], "disable_global_codes": [], "rationale": ""}
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        suggestion = await OnboardingService(
            admin_session, tid, provider=provider
        ).suggest_categories(sample_limit=100)
    assert suggestion.sample_source == "pending_batches"
    assert suggestion.sample_count == len(_TEXTS)


async def test_first_upload_waits_then_runs_after_decision(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)

    body = _upload(batch_client, token, tmp_path)
    job_id = UUID(body["job_id"])
    assert body["status"] == "queued"
    assert body["awaiting_category_setup"] is True

    # İşçi doğrudan çağrılsa da iş dokunulmadan bekler.
    await run_worker(batch_client, job_id)
    held = await fetch_job(admin_session, job_id)
    assert held.status == BatchJobStatus.QUEUED
    assert held.processed_rows == 0
    assert held.started_at is None
    assert not held.error_summary

    setup = batch_client.get("/tenants/me/onboarding/category-setup", headers=_auth(token))
    assert setup.status_code == 200, setup.text
    assert setup.json()["status"] == "pending"
    assert setup.json()["can_decide"] is True
    assert [b["job_id"] for b in setup.json()["pending_batches"]] == [str(job_id)]

    polled = batch_client.get(f"/tenants/me/analyze/batch/{job_id}", headers=_auth(token))
    assert polled.json()["awaiting_category_setup"] is True

    dispatched_before = len(app.state.batch_scheduler.added)
    decided = batch_client.post(
        "/tenants/me/onboarding/category-setup/decide",
        headers=_auth(token),
        json={"outcome": "skipped"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json() == {"status": "skipped", "released_batches": [str(job_id)]}
    assert len(app.state.batch_scheduler.added) == dispatched_before + 1

    await run_worker(batch_client, job_id)
    done = await fetch_job(admin_session, job_id)
    assert done.status == BatchJobStatus.COMPLETED
    assert done.succeeded_rows == len(_TEXTS)

    after = batch_client.get("/tenants/me/onboarding/category-setup", headers=_auth(token))
    assert after.json()["status"] == "skipped"
    assert after.json()["pending_batches"] == []
    polled = batch_client.get(f"/tenants/me/analyze/batch/{job_id}", headers=_auth(token))
    assert polled.json()["awaiting_category_setup"] is False

    # Karar işareti silinse de analiz edilmiş yorumu olan kurum
    # yeniden beklemeye düşmez.
    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.settings = {
            k: v for k, v in (tenant.settings or {}).items() if k != "category_setup"
        }
    assert await _status(admin_session, tid) == "not_required"


async def test_applied_categories_reach_the_classifier_after_release(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    from imga_api.workers.batch_analyzer import _load_tenant_category_snapshot

    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)
    job_id = UUID(_upload(batch_client, token, tmp_path)["job_id"])

    applied = batch_client.post(
        "/tenants/me/onboarding/apply-categories",
        headers=_auth(token),
        json={
            "top_categories": [
                {
                    "code": "burs_sureci",
                    "label_tr": "Burs Süreci",
                    "description": "Burs başvurusu, sonucu ve ödemesi.",
                }
            ],
            "subcategories": [],
            "disable_global_codes": ["kargo"],
        },
    )
    assert applied.status_code == 201, applied.text
    decided = batch_client.post(
        "/tenants/me/onboarding/category-setup/decide",
        headers=_auth(token),
        json={"outcome": "applied"},
    )
    assert decided.status_code == 200, decided.text

    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        snapshot = await _load_tenant_category_snapshot(admin_session, tid)
    assert "burs_sureci" in snapshot.codes
    assert "kargo" not in snapshot.codes
    assert "belirsiz" in snapshot.codes

    await run_worker(batch_client, job_id)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.COMPLETED


async def test_connector_batch_waits_for_decision(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tid, _pw = pending_tenant
    path = tmp_path / "baglanti.csv"
    records = [
        SourceRecord(
            kind="reviews",
            external_id=f"r:{index}",
            text=body,
            occurred_at=datetime(2026, 11, 3, 8, index, tzinfo=UTC),
            channel="Sentetik Kanal",
            product=None,
            url=None,
            customer_external_id="sentetik-musteri",
            star_rating=None,
        )
        for index, body in enumerate(_TEXTS[:2])
    ]
    path.write_bytes(canonical_csv(records, source="trendyol"))
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        connection = DataConnection(
            tenant_id=tid, kind="trendyol", display_name="Test", external_account_id="123"
        )
        admin_session.add(connection)
        await admin_session.flush()
        job = await BatchAnalyzeService(admin_session, AuditService(admin_session)).create_job(
            tenant_id=tid,
            triggered_by_user_id=user.id,
            file_name=path.name,
            file_path=str(path),
            file_size_bytes=path.stat().st_size,
            text_column="yorum",
            source_column="kaynak",
            date_column="tarih",
            auto_create_tickets=False,
            total_rows=len(records),
            import_profile="connector_v1",
            connection_id=connection.id,
        )
        job_id = job.id

    await run_worker(batch_client, job_id)
    held = await fetch_job(admin_session, job_id)
    assert held.status == BatchJobStatus.QUEUED
    assert held.processed_rows == 0

    async with admin_session.begin():
        tenant = await admin_session.get(Tenant, tid)
        assert tenant is not None
        tenant.settings = {**(tenant.settings or {}), "category_setup": {"status": "skipped"}}

    await run_worker(batch_client, job_id)
    assert (await fetch_job(admin_session, job_id)).status == BatchJobStatus.COMPLETED


def _mock_provider(payload: dict[str, Any]) -> Any:
    from imga_core.llm.gemini import GeminiProvider

    provider = GeminiProvider.__new__(GeminiProvider)
    provider.generate_root_cause = AsyncMock(return_value=(payload, None))  # type: ignore[method-assign]
    return provider


async def test_suggestion_samples_the_waiting_batch_file(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    mock_gemini_credential: Any,
    tmp_path: Path,
) -> None:
    from imga_api.services.onboarding_service import OnboardingService

    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _upload(batch_client, token, tmp_path)
    await mock_gemini_credential(tid, "fake-key", priority=0)

    provider = _mock_provider(
        {
            "top_categories": [
                {
                    "code": "burs_sureci",
                    "label_tr": "Burs Süreci",
                    "description": "Burs başvurusu ve sonucu.",
                    "approx_share_pct": 34,
                },
                {
                    "code": "bagis_islemleri",
                    "label_tr": "Bağış İşlemleri",
                    "description": "Bağış, makbuz ve talimat.",
                    "approx_share_pct": "çok",
                },
                {
                    "code": "randevu",
                    "label_tr": "Randevu",
                    "description": "Randevu planlama.",
                    "approx_share_pct": 140,
                },
                {
                    "code": "gonulluluk",
                    "label_tr": "Gönüllülük",
                    "description": "Gönüllü programları.",
                    "approx_share_pct": True,
                },
            ],
            "subcategories": [],
            "disable_global_codes": ["kargo", "iade"],
            "rationale": "Kurum e-ticaret yapmıyor.",
            "global_usage": [
                {"code": "teknik_destek", "approx_share_pct": 17},
                {"code": "kargo", "approx_share_pct": 0},
                {"code": "musteri_hizmetleri", "approx_share_pct": "?"},
                {"code": "olmayan_kod", "approx_share_pct": 5},
                "bozuk",
            ],
        }
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        suggestion = await OnboardingService(
            admin_session, tid, provider=provider
        ).suggest_categories(sample_limit=100)

    assert suggestion.sample_source == "pending_batches"
    assert suggestion.sample_count == len(_TEXTS)
    prompt = provider.generate_root_cause.await_args.kwargs["user_prompt"]
    for body in _TEXTS:
        assert body in prompt
    assert "HENÜZ ANALİZ EDİLMEMİŞ" in prompt

    shares = {c.code: c.approx_share_pct for c in suggestion.top_categories}
    assert shares == {
        "burs_sureci": 34,
        "bagis_islemleri": None,
        "randevu": None,
        "gonulluluk": None,
    }
    assert [(u.code, u.approx_share_pct) for u in suggestion.global_usage] == [
        ("teknik_destek", 17)
    ]
    assert suggestion.disable_global_codes == ["kargo", "iade"]


async def test_suggestion_without_any_sample_reports_none(
    admin_session: AsyncSession,
    pending_tenant: tuple[User, UUID, str],
    mock_gemini_credential: Any,
) -> None:
    from imga_api.services.onboarding_service import OnboardingService

    _user, tid, _pw = pending_tenant
    await mock_gemini_credential(tid, "fake-key", priority=0)
    provider = _mock_provider(
        {
            "top_categories": [],
            "subcategories": [],
            "disable_global_codes": [],
            "rationale": "Örneklem yok.",
        }
    )
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        suggestion = await OnboardingService(
            admin_session, tid, provider=provider
        ).suggest_categories(sample_limit=100)
    assert suggestion.sample_source == "none"
    assert suggestion.sample_count == 0
    assert suggestion.global_usage == []


async def test_non_admin_can_read_but_cannot_decide(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    _user, tid, _pw = pending_tenant
    plain = "Analyst-Pwd-123456"
    email = f"analyst-{uuid4().hex[:8]}@example.com"
    async with admin_session.begin():
        usvc = UserService(admin_session, AuditService(admin_session))
        analyst = await usvc.create(email=email, password=plain, full_name="Analyst")
        await usvc.attach_to_tenant(user_id=analyst.id, tenant_id=tid, role=UserTenantRole.ANALYST)
        analyst_id = analyst.id
    try:
        token = login_token(batch_client, email, plain, tid)
        setup = batch_client.get("/tenants/me/onboarding/category-setup", headers=_auth(token))
        assert setup.status_code == 200, setup.text
        assert setup.json()["status"] == "pending"
        assert setup.json()["can_decide"] is False

        decided = batch_client.post(
            "/tenants/me/onboarding/category-setup/decide",
            headers=_auth(token),
            json={"outcome": "skipped"},
        )
        assert decided.status_code == 403
        assert await _status(admin_session, tid) == "pending"
    finally:
        async with admin_session.begin():
            await admin_session.execute(
                text("DELETE FROM users WHERE id = :id"), {"id": str(analyst_id)}
            )


async def test_decided_kurum_upload_is_not_flagged(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    tmp_path: Path,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    body = _upload(batch_client, token, tmp_path)
    assert body["status"] == "queued"
    assert body["awaiting_category_setup"] is False


_PENDING_LIST = "/admin/category-setup/pending"


async def _super_token(
    client: TestClient, admin_session: AsyncSession, seeded: tuple[User, UUID, str]
) -> str:
    user, tid, pw = seeded
    async with admin_session.begin():
        row = await admin_session.get(User, user.id)
        assert row is not None
        row.is_super_admin = True
    return login_token(client, user.email, pw, tid)


def _awaiting(client: TestClient, token: str) -> list[dict[str, Any]]:
    response = client.get(_PENDING_LIST, headers=_auth(token))
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["tenants"]
    return rows


async def test_super_admin_lists_kurums_awaiting_setup(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tid, pw = pending_tenant
    _super_user, decided_tid, _ = semi_auto_tenant
    super_token = await _super_token(batch_client, admin_session, semi_auto_tenant)
    token = login_token(batch_client, user.email, pw, tid)

    # Verisi hiç gelmemiş ikinci bir kurum: listede kalır ama sona düşer.
    idle_user, idle_tid, _ = await seed_tenant_with_admin(admin_session, category_setup=None)
    try:
        before = {row["tenant_id"]: row for row in _awaiting(batch_client, super_token)}
        assert str(decided_tid) not in before
        assert before[str(tid)]["waiting_batches"] == 0
        assert before[str(tid)]["waiting_since"] is None

        body = _upload(batch_client, token, tmp_path)
        rows = _awaiting(batch_client, super_token)
        ids = [r["tenant_id"] for r in rows]
        row = rows[ids.index(str(tid))]
        assert row["waiting_batches"] == 1
        assert row["waiting_rows"] == body["total_rows"]
        assert row["waiting_since"] is not None
        idle = rows[ids.index(str(idle_tid))]
        assert idle["waiting_batches"] == 0
        assert idle["waiting_since"] is None
        assert ids.index(str(tid)) < ids.index(str(idle_tid))
    finally:
        await cleanup_tenant(admin_session, idle_user.id, idle_tid)
    # Liste, kurumun kendi ekranındaki durumla aynı şeyi söyler.
    assert await _status(admin_session, tid) == "pending"
    setup = batch_client.get("/tenants/me/onboarding/category-setup", headers=_auth(token))
    assert len(setup.json()["pending_batches"]) == row["waiting_batches"]

    decided = batch_client.post(
        "/tenants/me/onboarding/category-setup/decide",
        headers=_auth(token),
        json={"outcome": "skipped"},
    )
    assert decided.status_code == 200, decided.text
    after = {r["tenant_id"] for r in _awaiting(batch_client, super_token)}
    assert str(tid) not in after


async def test_awaiting_list_skips_analyzed_and_deleted_kurums(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    user, tid, pw = pending_tenant
    super_token = await _super_token(batch_client, admin_session, semi_auto_tenant)
    _upload(batch_client, login_token(batch_client, user.email, pw, tid), tmp_path)

    def listed() -> bool:
        return any(r["tenant_id"] == str(tid) for r in _awaiting(batch_client, super_token))

    assert listed()

    async with admin_session.begin():
        await admin_session.execute(
            text("UPDATE analyze_batch_jobs SET succeeded_rows = 1 WHERE tenant_id = :t"),
            {"t": str(tid)},
        )
    assert await _status(admin_session, tid) == "not_required"
    assert not listed()

    async with admin_session.begin():
        await admin_session.execute(
            text("UPDATE analyze_batch_jobs SET succeeded_rows = 0 WHERE tenant_id = :t"),
            {"t": str(tid)},
        )
        await admin_session.execute(
            text("UPDATE tenants SET deleted_at = now() WHERE id = :t"), {"t": str(tid)}
        )
    try:
        assert not listed()
    finally:
        async with admin_session.begin():
            await admin_session.execute(
                text("UPDATE tenants SET deleted_at = NULL WHERE id = :t"), {"t": str(tid)}
            )
    assert listed()


async def test_awaiting_list_requires_super_admin(
    batch_client: TestClient,
    pending_tenant: tuple[User, UUID, str],
) -> None:
    user, tid, pw = pending_tenant
    token = login_token(batch_client, user.email, pw, tid)
    response = batch_client.get(_PENDING_LIST, headers=_auth(token))
    assert response.status_code == 403
