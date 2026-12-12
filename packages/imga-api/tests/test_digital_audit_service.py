from pathlib import Path
from uuid import uuid4

import pytest
from imga_db.models import DigitalAudit
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services import digital_audit_service as audits
from imga_api.settings import Settings
from imga_api.workers.arq_worker import WorkerSettings, digital_audit_tick
from tests.conftest import E2ESeed

_SETTINGS = Settings(audit_runner_url="https://runner.example.com")


@pytest.mark.parametrize(
    "value",
    [
        "",
        "/path",
        "http://",
        "ftp://example.com",
        "file:/example.com",
        "https:/example.com",
        "https://user@example.com",
        "https://:pw@example.com",
        "localhost",
        "localhost.",
        "x.LOCAL",
        "x.internal:8080",
        "test.localhost",
        "https://127.0.0.1/",
        "127.1",
        "0x7f000001",
        "http://[::1]",
        "http://[v1.example]",
        "example.com:70000",
        "https://exam ple.com",
        "exam\nple.com",
        "example.com/\ud800",
        "example.com\\@other.example.com",
        "https://example.com/" + "x" * 500,
    ],
)
async def test_invalid_urls(value: str) -> None:
    async with AsyncSession() as session:
        with pytest.raises(audits.AuditError, match="invalid_url"):
            await audits.create(session, uuid4(), audits.AuditCreate(url=value), settings=_SETTINGS)


@pytest.mark.parametrize(
    "competitors",
    [
        ["EXAMPLE.com:123/path"],
        ["http://127.0.0.1"],
        ["https://user@sub.example.com"],
        ["sub.example.com"] * 5,
    ],
)
async def test_invalid_competitors(competitors: list[str]) -> None:
    async with AsyncSession() as session:
        payload = audits.AuditCreate(url="example.com", competitors=competitors)
        with pytest.raises(audits.AuditError, match="invalid_competitors"):
            await audits.create(session, uuid4(), payload, settings=_SETTINGS)


async def test_invalid_notes_and_disabled() -> None:
    async with AsyncSession() as session:
        payload = audits.AuditCreate(url="example.com", notes="a" * 2001)
        with pytest.raises(audits.AuditError, match="invalid_notes"):
            await audits.create(session, uuid4(), payload, settings=_SETTINGS)
        with pytest.raises(audits.AuditError, match="audit_runner_unconfigured"):
            await audits.create(session, uuid4(), payload, settings=Settings())


async def test_normalize_and_limit_queue(e2e_seed: E2ESeed, admin_session: AsyncSession) -> None:
    payload = audits.AuditCreate(
        url="Example.COM:8443/path?q=1#fragment",
        competitors=["https://sub.example.com#anchor", "http://SUB.example.com", "example.net/x"],
        notes="a\x00b\x85c" + "d" * 1995,
    )
    async with admin_session.begin():
        for _ in range(10):
            admin_session.add(
                DigitalAudit(
                    target_url="https://example.org",
                    target_host="example.org",
                    mode="full",
                    quality="standard",
                    model="example",
                )
            )
        await admin_session.flush()
        row = await audits.create(admin_session, e2e_seed.bob.user_id, payload, settings=_SETTINGS)
        assert row.target_url == "https://example.com:8443/path?q=1"
        assert row.target_host == "example.com"
        assert row.competitors == ["https://sub.example.com", "https://example.net/x"]
        assert row.notes == "abc" + "d" * 1995
        assert (row.mode, row.quality, row.language) == ("full", "standard", "tr")
        assert row.model == _SETTINGS.audit_model_standard
        with pytest.raises(audits.AuditError, match="queue_full"):
            await audits.create(admin_session, e2e_seed.bob.user_id, payload, settings=_SETTINGS)
        await admin_session.rollback()


async def test_worker_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMGA_AUDIT_RUNNER_URL", "")
    await digital_audit_tick({})
    cron = next(job for job in WorkerSettings.cron_jobs if job.coroutine is digital_audit_tick)
    assert cron.second == {0, 20, 40}
    assert cron.unique and not cron.run_at_startup and cron.timeout_s == 300


def test_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    token = uuid4().hex
    monkeypatch.setenv("IMGA_AUDIT_RUNNER_TOKEN", token)
    monkeypatch.setenv("IMGA_AUDIT_MODEL_STANDARD", "example-standard")
    monkeypatch.setenv("IMGA_AUDIT_MODEL_HIGH", "example-high")
    monkeypatch.setenv("IMGA_AUDIT_MAX_BUDGET_USD_STANDARD", "1.25")
    monkeypatch.setenv("IMGA_AUDIT_MAX_BUDGET_USD_HIGH", "3")
    monkeypatch.setenv("IMGA_AUDIT_MAX_MINUTES", "45")
    monkeypatch.setenv("IMGA_AUDITS_DIR", str(tmp_path / "audits"))
    settings = Settings.from_env()
    assert settings.audit_runner_token and settings.audit_runner_token.get_secret_value() == token
    assert token not in repr(settings)
    assert (settings.audit_model_standard, settings.audit_model_high) == (
        "example-standard",
        "example-high",
    )
    assert (settings.audit_max_budget_usd_standard, settings.audit_max_budget_usd_high) == (1.25, 3)
    assert settings.audit_max_minutes == 45 and settings.audits_dir == tmp_path / "audits"
    monkeypatch.setenv("IMGA_UPLOAD_DIR", str(tmp_path))
    with pytest.raises(ValueError, match="cleanup roots"):
        Settings.from_env()
