from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

import pytest_asyncio
from fastapi.testclient import TestClient
from imga_db.models import AuditLog, DigitalAudit, User
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import get_settings
from imga_api.main import app
from tests.conftest import E2ESeed
from tests.e2e_helpers import auth_header, login

_URL = "/admin/digital-audits"


@pytest_asyncio.fixture
async def admin_headers(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    tmp_path: Path,
) -> AsyncIterator[dict[str, str]]:
    # Overrides the dependency, not app.state: the e2e client owns and tears down app.state.
    configured = replace(
        app.state.settings, audit_runner_url="http://runner.example.com", audits_dir=tmp_path
    )
    app.dependency_overrides[get_settings] = lambda: configured
    user_id = e2e_seed.bob.user_id
    async with admin_session.begin():
        user = await admin_session.get(User, user_id)
        assert user is not None
        user.is_super_admin = True
    try:
        yield auth_header(login(e2e_client, e2e_seed.bob.email, e2e_seed.bob.password))
    finally:
        app.dependency_overrides.pop(get_settings, None)
    async with admin_session.begin():
        await admin_session.execute(
            delete(DigitalAudit).where(DigitalAudit.created_by_user_id == user_id)
        )
        await admin_session.execute(
            delete(AuditLog).where(
                AuditLog.actor_user_id == user_id, AuditLog.resource_type == "digital_audit"
            )
        )


def _endpoints() -> list[tuple[str, str]]:
    item = f"{_URL}/{uuid4()}"
    return [
        ("GET", f"{_URL}/config"),
        ("GET", _URL),
        ("POST", _URL),
        ("GET", item),
        ("POST", f"{item}/cancel"),
        ("DELETE", item),
        ("GET", f"{item}/files/deck.html"),
    ]


def test_anonymous_forbidden(e2e_client: TestClient) -> None:
    for method, path in _endpoints():
        assert e2e_client.request(method, path, json={"url": "example.com"}).status_code == 403


def test_tenant_admin_forbidden(e2e_client: TestClient, e2e_seed: E2ESeed) -> None:
    tenant_admin = auth_header(
        login(
            e2e_client,
            e2e_seed.alice.email,
            e2e_seed.alice.password,
            active_tenant_id=e2e_seed.acme_tenant_id,
        )
    )
    for method, path in _endpoints():
        response = e2e_client.request(
            method, path, headers=tenant_admin, json={"url": "example.com"}
        )
        assert response.status_code == 403


def test_config_and_errors(e2e_client: TestClient, admin_headers: dict[str, str]) -> None:
    config = e2e_client.get(f"{_URL}/config", headers=admin_headers)
    assert config.status_code == 200
    assert config.json() == {
        "enabled": True,
        "qualities": [
            {"key": "standard", "model": "anthropic/claude-sonnet-5.5", "max_budget_usd": 12.0},
            {"key": "high", "model": "anthropic/claude-opus-5.5", "max_budget_usd": 25.0},
        ],
        "max_minutes": 75,
        "max_competitors": 4,
    }
    for body, code in [
        ({}, "invalid_url"),
        ({"url": "ftp://example.com"}, "invalid_url"),
        ({"url": "example.com", "competitors": ["example.com"]}, "invalid_competitors"),
        ({"url": "example.com", "competitors": False}, "invalid_competitors"),
        ({"url": "example.com", "notes": "x" * 2001}, "invalid_notes"),
        ({"url": "example.com", "notes": []}, "invalid_notes"),
    ]:
        response = e2e_client.post(_URL, headers=admin_headers, json=body)
        assert (response.status_code, response.json()) == (422, {"code": code})

    disabled_settings = replace(app.state.settings, audit_runner_url="")
    app.dependency_overrides[get_settings] = lambda: disabled_settings
    assert e2e_client.get(f"{_URL}/config", headers=admin_headers).json()["enabled"] is False
    disabled = e2e_client.post(_URL, headers=admin_headers, json={"url": "example.com"})
    assert (disabled.status_code, disabled.json()) == (503, {"code": "audit_runner_unconfigured"})


async def test_lifecycle_and_audit_trail(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
) -> None:
    previous = e2e_client.post(_URL, headers=admin_headers, json={"url": "prior.example.com"})
    assert previous.status_code == 201
    created = e2e_client.post(
        _URL,
        headers=admin_headers,
        json={
            "url": "example.com#fragment",
            "quality": "high",
            "competitors": ["other.example.com"],
        },
    )
    assert created.status_code == 201, created.text
    detail = created.json()
    item_id = UUID(detail["id"])
    item = f"{_URL}/{item_id}"
    assert detail["status"] == "queued" and detail["activity"] == []
    assert detail["created_by_email"] == e2e_seed.bob.email
    assert detail["created_by_user_id"] == str(e2e_seed.bob.user_id)
    assert detail["target_host"] == "example.com" and "#" not in detail["target_url"]
    assert detail["model"] == "anthropic/claude-opus-5.5"
    assert detail["summary"] is None and detail["artifacts"] == []
    assert datetime.fromisoformat(detail["created_at"]).tzinfo is not None
    assert detail["usage"] == {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_usd": 0.0,
        "turns": 0,
    }
    assert e2e_client.get(item, headers=admin_headers).json() == detail
    listed = e2e_client.get(_URL, headers=admin_headers, params={"limit": 1})
    assert listed.json() == {"items": [{k: v for k, v in detail.items() if k != "activity"}]}
    conflict = e2e_client.delete(item, headers=admin_headers)
    assert (conflict.status_code, conflict.json()) == (409, {"code": "audit_active"})
    cancel = e2e_client.post(f"{item}/cancel", headers=admin_headers)
    assert cancel.status_code == 202
    assert cancel.json()["status"] == "cancelled" and cancel.json()["finished_at"]
    deleted = e2e_client.delete(item, headers=admin_headers)
    assert (deleted.status_code, deleted.content) == (204, b"")
    for method, path in [("GET", item), ("DELETE", item), ("POST", f"{item}/cancel")]:
        response = e2e_client.request(method, path, headers=admin_headers)
        assert (response.status_code, response.json()) == (404, {"code": "not_found"})
    async with admin_session.begin():
        logs = (
            await admin_session.scalars(select(AuditLog).where(AuditLog.resource_id == item_id))
        ).all()
        assert sorted(log.action for log in logs) == [
            "digital_audit.cancel",
            "digital_audit.create",
            "digital_audit.delete",
        ]
        assert all(
            log.actor_user_id == e2e_seed.bob.user_id and log.tenant_id is None for log in logs
        )


async def test_downloads(
    e2e_client: TestClient,
    admin_headers: dict[str, str],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    created = e2e_client.post(_URL, headers=admin_headers, json={"url": "example.com"})
    assert created.status_code == 201
    audit_id = UUID(created.json()["id"])
    item = f"{_URL}/{audit_id}"
    folder = tmp_path / str(audit_id)
    folder.mkdir()
    deck = folder / "deck.html"
    deck.write_bytes(b"<html></html>")
    evidence = folder / "evidence.md"
    evidence.write_bytes(b"Evidence")
    (folder / "brief.md").write_bytes(b"Not listed")
    deck_filename = "Örnek sunum.html"
    async with admin_session.begin():
        await admin_session.execute(
            update(DigitalAudit)
            .where(DigitalAudit.id == audit_id)
            .values(
                status="failed",
                artifacts=[
                    {"name": "deck.html", "filename": deck_filename, "size": 13, "kind": "deck"},
                    {"name": "evidence.md", "filename": "", "size": 8, "kind": "evidence"},
                    {"name": "other.md", "filename": "other.md", "size": 0, "kind": "evidence"},
                ],
            )
        )
    for file, filename in [(deck, deck_filename), (evidence, "kanit-defteri.md")]:
        response = e2e_client.get(f"{item}/files/{file.name}", headers=admin_headers)
        assert response.status_code == 200 and response.content == file.read_bytes()
        assert response.headers["content-type"] == "application/octet-stream"
        assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''" + quote(
            filename, safe=""
        )
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert response.headers["cache-control"] == "no-store"
    for name in ["brief.md", "other.md", "..%2Fdeck.html", "%2Fdeck.html", "..%5Cdeck.html"]:
        assert e2e_client.get(f"{item}/files/{name}", headers=admin_headers).status_code == 404
    evidence.unlink()
    assert e2e_client.get(f"{item}/files/evidence.md", headers=admin_headers).status_code == 404
    deleted = e2e_client.delete(item, headers=admin_headers)
    assert deleted.status_code == 204 and not folder.exists()
