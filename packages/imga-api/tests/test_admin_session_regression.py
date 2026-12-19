"""§8 admin auth ↔ handler paylaşılan-session regresyonu (prod C1/C2 bug'ı).

Prod'da `POST /v1/admin/tenants` ve `/v1/admin/tokens/rotate` 500 döndü:
``sqlalchemy.exc.InvalidRequestError: A transaction is already begun on this
Session``. Kök neden: `get_partner_principal` içindeki `verify()` bir SELECT
koşup (AsyncSession autobegin) admin_session'da transaction AÇIK bırakıyor; bu
session FastAPI dependency-cache'iyle handler'la paylaşılıyor ve handler
`async with admin_session.begin()` çağırınca çakışıyor. Fix: auth read'i
`admin_session.rollback()` ile kapat (v1/auth.py).

Bu test ENDPOINT seviyesinde (servis-seviyesi test_api_tokens_service bunu
yakalayamadı çünkü paylaşılan dependency akışından geçmiyor). Gerçek app +
:5433 DB ister.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Settings.from_env() (e2e_client lifespan'inde) IMGA_TOKEN_PEPPER okur — app
# boot ETMEDEN, collection anında set edilmeli. min-32.
_TEST_PEPPER = "regr-pepper-0123456789abcdef0123456789abcdef"
os.environ["IMGA_TOKEN_PEPPER"] = _TEST_PEPPER


@pytest_asyncio.fixture
async def ops_bearer(admin_session: AsyncSession) -> str:
    """admin_tokens'a bir ops token INSERT et, plaintext döndür. environment
    'development' → imga_ops_stg_ öneki (settings.environment ile eşleşir)."""
    from imga_api.services.api_tokens import ApiTokenService

    svc = ApiTokenService(pepper=_TEST_PEPPER, environment="development")
    async with admin_session.begin():
        minted = await svc.mint(admin_session, scope="ops", label="regr-ops")
    return minted.plaintext


@pytest_asyncio.fixture
async def created_slugs(admin_session: AsyncSession) -> AsyncIterator[list[str]]:
    """Test'in oluşturduğu tenant slug'larını topla, teardown'da sil (CASCADE)."""
    slugs: list[str] = []
    yield slugs
    if slugs:
        async with admin_session.begin():
            await admin_session.execute(
                text("DELETE FROM tenants WHERE slug = ANY(:s)"), {"s": slugs}
            )


def test_admin_create_tenant_and_rotate_no_session_conflict(
    e2e_client: TestClient,
    ops_bearer: str,
    created_slugs: list[str],
) -> None:
    auth = {"Authorization": f"Bearer {ops_bearer}"}
    name = f"ZZZ Regr {uuid.uuid4().hex[:8]}"

    # C1 — tenant create: prod'da 500'dü, fix sonrası 201 olmalı.
    created = e2e_client.post(
        "/v1/admin/tenants",
        headers=auth,
        json={"name": name, "contact_email": "regr@example.com"},
    )
    assert created.status_code == 201, created.text
    slug = created.json()["tenant_id"]
    created_slugs.append(slug)

    # C2 — token rotate: aynı paylaşılan-session yolu, prod'da 500'dü → 200.
    rotated = e2e_client.post(
        "/v1/admin/tokens/rotate",
        headers=auth,
        json={"tenant_id": slug, "overlap_window_hours": 24},
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["new_token"].startswith("imga_stg_")


def test_admin_requires_ops_scope(e2e_client: TestClient) -> None:
    # Geçersiz/eksik bearer → 401 AnalyzeError (500 değil).
    r = e2e_client.post(
        "/v1/admin/tenants",
        json={"name": "X", "contact_email": "x@example.com"},
    )
    assert r.status_code == 401, r.text
    assert r.json()["error"]["code"] == "auth_failed"


# --- anahtar ömrü: ttl_days, bitiş başlığı, token_expired ipucu -------------

_ROTATE = "/v1/admin/tokens/rotate"
_ANALYZE = "/v1/analyze/free-analyze"


def _create_tenant(client: TestClient, auth: dict[str, str], created_slugs: list[str]) -> str:
    created = client.post(
        "/v1/admin/tenants",
        headers=auth,
        json={"name": f"ZZZ Ttl {uuid.uuid4().hex[:8]}", "contact_email": "ttl@example.com"},
    )
    assert created.status_code == 201, created.text
    slug: str = created.json()["tenant_id"]
    created_slugs.append(slug)
    return slug


def _analyze_body(slug: str) -> dict[str, Any]:
    return {
        "tenant_id": slug,
        "use_case": "free-analyze",
        "period": "custom",
        "period_start": "2026-01-01",
        "period_end": "2026-01-02",
        "context": {},
        "user_prompt": "Özetle.",
        "client_request_id": str(uuid.uuid4()),
    }


@pytest_asyncio.fixture
async def expired_tenant_bearer(
    e2e_client: TestClient,
    ops_bearer: str,
    created_slugs: list[str],
    admin_session: AsyncSession,
) -> str:
    """Süresi geçmiş ama iptal edilmemiş bir tenant token'ı."""
    auth = {"Authorization": f"Bearer {ops_bearer}"}
    slug = _create_tenant(e2e_client, auth, created_slugs)
    rotated = e2e_client.post(_ROTATE, headers=auth, json={"tenant_id": slug})
    assert rotated.status_code == 200, rotated.text
    async with admin_session.begin():
        await admin_session.execute(
            text(
                "UPDATE api_tokens SET expires_at = :expired_at WHERE id = CAST(:token_id AS uuid)"
            ),
            {
                "expired_at": datetime.now(UTC) - timedelta(days=1),
                "token_id": rotated.json()["new_token_id"],
            },
        )
    bearer: str = rotated.json()["new_token"]
    return bearer


def test_rotate_accepts_ttl_days_and_reports_expiry(
    e2e_client: TestClient, ops_bearer: str, created_slugs: list[str]
) -> None:
    auth = {"Authorization": f"Bearer {ops_bearer}"}
    slug = _create_tenant(e2e_client, auth, created_slugs)
    now = datetime.now(UTC)

    long_lived = e2e_client.post(_ROTATE, headers=auth, json={"tenant_id": slug, "ttl_days": 200})
    assert long_lived.status_code == 200, long_lived.text
    lifetime = datetime.fromisoformat(long_lived.json()["new_token_expires_at"]) - now
    assert timedelta(days=199, hours=23) < lifetime < timedelta(days=200, minutes=5)

    default = e2e_client.post(_ROTATE, headers=auth, json={"tenant_id": slug})
    assert default.status_code == 200, default.text
    lifetime = datetime.fromisoformat(default.json()["new_token_expires_at"]) - now
    assert timedelta(days=89, hours=23) < lifetime < timedelta(days=90, minutes=5)

    for out_of_range in (0, 366):
        rejected = e2e_client.post(
            _ROTATE, headers=auth, json={"tenant_id": slug, "ttl_days": out_of_range}
        )
        assert rejected.status_code == 400, rejected.text
        assert rejected.json()["error"]["code"] == "invalid_input"
        # Auth geçtikten sonraki hata yanıtı da (ops) anahtarın bitişini taşır.
        assert "X-Imga-Token-Expires-At" in rejected.headers


def test_tenant_response_carries_the_token_expiry(
    e2e_client: TestClient,
    ops_bearer: str,
    created_slugs: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from imga_api.v1 import analyze
    from imga_api.v1.envelope import TokenUsage

    async def fake_run_use_case(
        *, use_case: str, user_prompt: str
    ) -> tuple[dict[str, Any], TokenUsage, str]:
        return (
            {"answer_markdown": "Tamam.", "follow_up_prompts": []},
            TokenUsage(prompt=3, completion=2),
            "fixture-model",
        )

    monkeypatch.setattr(analyze, "run_use_case", fake_run_use_case)
    auth = {"Authorization": f"Bearer {ops_bearer}"}
    slug = _create_tenant(e2e_client, auth, created_slugs)
    rotated = e2e_client.post(
        _ROTATE, headers=auth, json={"tenant_id": slug, "ttl_days": 200}
    ).json()

    answered = e2e_client.post(
        _ANALYZE,
        headers={"Authorization": f"Bearer {rotated['new_token']}"},
        json=_analyze_body(slug),
    )
    assert answered.status_code == 200, answered.text
    shown = datetime.fromisoformat(answered.headers["X-Imga-Token-Expires-At"])
    issued = datetime.fromisoformat(rotated["new_token_expires_at"])
    assert abs(shown - issued) < timedelta(seconds=1)
    # Başlık kayıtlı satırdan gelir: 200 günlük ömür gerçekten saklanmış.
    assert timedelta(days=199, hours=23) < shown - datetime.now(UTC) < timedelta(days=200)


def test_expired_tenant_token_is_named_in_the_401(
    e2e_client: TestClient, expired_tenant_bearer: str
) -> None:
    expired = e2e_client.post(
        _ANALYZE,
        headers={"Authorization": f"Bearer {expired_tenant_bearer}"},
        json=_analyze_body("ignored"),
    )
    assert expired.status_code == 401, expired.text
    assert expired.json()["error"] == {
        "code": "auth_failed",
        "message": "invalid or revoked token",
        "details": {"hint": "token_expired"},
    }
    assert "X-Imga-Token-Expires-At" not in expired.headers

    # Aynı önekli ama hiç üretilmemiş bir token: süre ipucu verilmez.
    tail = "AAAA" if not expired_tenant_bearer.endswith("AAAA") else "BBBB"
    unknown = e2e_client.post(
        _ANALYZE,
        headers={"Authorization": f"Bearer {expired_tenant_bearer[:-4]}{tail}"},
        json=_analyze_body("ignored"),
    )
    assert unknown.status_code == 401, unknown.text
    assert unknown.json()["error"] == {
        "code": "auth_failed",
        "message": "invalid or revoked token",
    }
