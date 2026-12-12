from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from imga_db import create_session_factory
from imga_db.models import DigitalAudit
from pydantic import SecretStr
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from imga_api.services.digital_audit_service import request_cancel
from imga_api.services.digital_audit_tick import tick
from imga_api.settings import Settings

Handler = (
    Callable[[httpx.Request], httpx.Response]
    | Callable[[httpx.Request], Coroutine[None, None, httpx.Response]]
)


@dataclass
class Queue:
    factory: async_sessionmaker[AsyncSession]
    settings: Settings
    ids: list[UUID] = field(default_factory=list)

    async def add(self, status: str = "queued", **fields: object) -> UUID:
        audit_id = uuid4()
        self.ids.append(audit_id)
        values: dict[str, object] = {
            "id": audit_id,
            "target_url": "https://example.com",
            "target_host": "example.com",
            "mode": "full",
            "quality": "high",
            "model": "audit-model-at-creation",
            "status": status,
            "started_at": datetime.now(UTC) if status == "running" else None,
        }
        async with self.factory.begin() as session:
            session.add(DigitalAudit(**(values | fields)))
        return audit_id

    async def get(self, audit_id: UUID) -> DigitalAudit:
        async with self.factory() as session:
            row = await session.get(DigitalAudit, audit_id)
            assert row is not None
            return row

    async def tick(self, handler: Handler) -> None:
        await tick(self.factory, settings=self.settings, transport=httpx.MockTransport(handler))


@pytest_asyncio.fixture
async def queue(_e2e_env: None, admin_engine: AsyncEngine, tmp_path: Path) -> AsyncIterator[Queue]:
    state = Queue(
        create_session_factory(admin_engine),
        Settings(
            audit_runner_url="https://runner.example.com",
            audit_runner_token=SecretStr(uuid4().hex),
            audits_dir=tmp_path,
        ),
    )
    try:
        yield state
    finally:
        async with state.factory.begin() as session:
            await session.execute(delete(DigitalAudit).where(DigitalAudit.id.in_(state.ids)))


async def test_lifecycle(queue: Queue) -> None:
    audit_id = await queue.add()
    second = await queue.add()
    calls = []
    path = f"/jobs/{audit_id}"
    token = queue.settings.audit_runner_token
    assert token is not None
    artifacts = [
        {"name": "deck.html", "kind": "deck", "filename": "example.html", "size": 4},
        {"name": "evidence.md", "kind": "evidence", "filename": "evidence.md", "size": 4},
    ]
    activity = [{"at": "2026-01-01T00:00:00Z", "kind": "text", "text": str(i)} for i in range(52)]

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        assert request.headers["Authorization"] == f"Bearer {token.get_secret_value()}"
        timeout = 120 if "/artifacts/" in request.url.path else 10
        assert request.extensions["timeout"]["read"] == timeout
        if request.method == "POST" and request.url.path == "/jobs":
            assert json.loads(request.content) == {
                "job_id": str(audit_id),
                "url": "https://example.com",
                "competitors": [],
                "notes": "",
                "mode": "full",
                "language": "tr",
                "model": "audit-model-at-creation",
                "max_budget_usd": 25.0,
                "max_minutes": 75,
            }
            return httpx.Response(202, json={"job_id": str(audit_id), "state": "running"})
        if request.method == "GET" and request.url.path == path:
            return httpx.Response(
                200,
                json={
                    "state": "succeeded",
                    "phase": "done",
                    "activity": activity,
                    "usage": {"input_tokens": 4, "cost_usd": 1.5},
                    "summary": "Completed",
                    "artifacts": artifacts,
                },
            )
        if request.url.path in {f"{path}/artifacts/{f['name']}" for f in artifacts}:
            return httpx.Response(200, content=b"test")
        assert request.method == "DELETE" and request.url.path == path
        assert (await queue.get(audit_id)).status == "succeeded"
        return httpx.Response(204)

    await queue.tick(handler)
    running = await queue.get(audit_id)
    assert running.status == "running" and running.started_at is not None
    assert calls == [("POST", "/jobs")]
    await queue.tick(handler)
    stored = await queue.get(audit_id)
    assert stored.status == "succeeded" and stored.finished_at is not None
    assert stored.phase == "done" and stored.summary == "Completed"
    assert [a["text"] for a in stored.activity] == [str(i) for i in range(12, 52)]
    assert stored.usage["input_tokens"] == 4 and stored.usage["cost_usd"] == 1.5
    assert stored.usage["cache_read_tokens"] == 0
    assert stored.artifacts == artifacts
    for artifact in stored.artifacts:
        assert (
            queue.settings.audits_dir / str(audit_id) / artifact["name"]
        ).read_bytes() == b"test"
    assert calls[-1] == ("DELETE", path)
    assert (await queue.get(second)).status == "queued"


@pytest.mark.parametrize(
    ("code", "body", "status", "error", "detail"),
    [
        (200, {"state": "running"}, "running", None, None),
        (409, {"error": "busy"}, "queued", None, None),
        (502, {}, "queued", None, None),
        (
            400,
            {"error": "invalid", "detail": "invalid input"},
            "failed",
            "runner_rejected",
            "invalid input",
        ),
        (503, {"error": "skill_missing"}, "failed", "skill_missing", None),
        (503, {"error": "llm_key_missing"}, "failed", "llm_key_missing", None),
        (503, {}, "queued", None, None),
    ],
)
async def test_start_responses(
    queue: Queue,
    code: int,
    body: dict[str, object],
    status: str,
    error: str | None,
    detail: str | None,
) -> None:
    audit_id = await queue.add()
    await queue.tick(lambda _: httpx.Response(code, json=body))
    row = await queue.get(audit_id)
    assert (row.status, row.error_code, row.error_message) == (status, error, detail)
    assert (row.started_at is not None) == (status == "running")
    assert (row.finished_at is not None) == (status == "failed")


async def test_lost_running_job(queue: Queue) -> None:
    audit_id = await queue.add("running")
    await queue.tick(lambda _: httpx.Response(404))
    row = await queue.get(audit_id)
    assert (row.status, row.error_code) == ("failed", "runner_lost")
    assert row.finished_at is not None


async def test_unreachable_before_and_after_deadline(queue: Queue) -> None:
    audit_id = await queue.add("running", phase="research", usage={"turns": 3})
    methods = []

    def offline(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        raise httpx.ConnectError("offline")

    await queue.tick(offline)
    row = await queue.get(audit_id)
    assert (row.status, row.phase, row.usage, row.error_code) == (
        "running",
        "research",
        {"turns": 3},
        None,
    )
    async with queue.factory.begin() as session:
        await session.execute(
            update(DigitalAudit)
            .where(DigitalAudit.id == audit_id)
            .values(started_at=datetime.now(UTC) - timedelta(minutes=96))
        )
    await queue.tick(offline)
    row = await queue.get(audit_id)
    assert (row.status, row.error_code) == ("failed", "timeout")
    assert row.finished_at is not None
    assert methods == ["GET", "GET", "DELETE"]


async def test_cancel_queued_and_running(queue: Queue) -> None:
    queued = await queue.add()
    running = await queue.add("running")
    async with queue.factory.begin() as session:
        await request_cancel(session, queued)
        await request_cancel(session, running)
    assert (await queue.get(queued)).status == "cancelled"
    assert (await queue.get(running)).cancel_requested
    calls = []

    def cancel(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            return httpx.Response(202)
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"state": "cancelled", "error_code": "cancelled"})

    await queue.tick(cancel)
    assert calls == [
        ("POST", f"/jobs/{running}/cancel"),
        ("GET", f"/jobs/{running}"),
        ("DELETE", f"/jobs/{running}"),
    ]
    assert (await queue.get(running)).status == "cancelled"


class OversizeStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        block = bytes(1024 * 1024)
        for _ in range(31):
            yield block


async def test_failed_with_partial_and_untrusted_artifacts(queue: Queue) -> None:
    audit_id = await queue.add("running")
    seen = []

    def failed(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if request.method == "DELETE":
            return httpx.Response(204)
        if path.endswith("/deck.html"):
            return httpx.Response(200, stream=OversizeStream())
        if path.endswith("/evidence.md"):
            return httpx.Response(200, content=b"notes")
        assert path == f"/jobs/{audit_id}"
        return httpx.Response(
            200,
            json={
                "state": "failed",
                "error_code": "agent_failed",
                "error_message": "Stopped",
                "artifacts": [
                    {"name": "deck.html", "kind": "deck", "size": 8},
                    {"name": "../outside.md", "kind": "brief"},
                    {"name": "evidence.md", "kind": "evidence", "filename": "../untrusted.md"},
                ],
            },
        )

    await queue.tick(failed)
    row = await queue.get(audit_id)
    assert (row.status, row.error_code, row.error_message) == ("failed", "agent_failed", "Stopped")
    assert [a["name"] for a in row.artifacts] == ["evidence.md"]
    assert row.artifacts[0]["size"] == 5
    assert not any("outside" in p for p in seen)
    directory = queue.settings.audits_dir / str(audit_id)
    assert [p.name for p in directory.iterdir()] == ["evidence.md"]
    assert (directory / "evidence.md").read_bytes() == b"notes"


async def test_interrupted_download_keeps_job_for_retry(queue: Queue) -> None:
    audit_id = await queue.add("running", phase="research")
    attempts = 0
    deleted = False

    def flaky(request: httpx.Request) -> httpx.Response:
        nonlocal attempts, deleted
        if request.method == "DELETE":
            deleted = True
            return httpx.Response(204)
        if request.url.path.endswith("/brief.md"):
            attempts += 1
            if attempts == 1:
                raise httpx.ReadTimeout("retry")
            return httpx.Response(200, content=b"brief")
        return httpx.Response(
            200,
            json={
                "state": "succeeded",
                "phase": "done",
                "artifacts": [{"name": "brief.md", "kind": "brief"}],
            },
        )

    await queue.tick(flaky)
    row = await queue.get(audit_id)
    assert (row.status, row.phase, row.artifacts, deleted) == ("running", "research", [], False)
    await queue.tick(flaky)
    row = await queue.get(audit_id)
    assert row.status == "succeeded" and row.artifacts[0]["size"] == 5 and deleted


async def test_overlapping_ticks_start_one_job(queue: Queue) -> None:
    audit_id = await queue.add()
    entered = asyncio.Event()
    release = asyncio.Event()
    starts = []

    async def start(request: httpx.Request) -> httpx.Response:
        starts.append(request.url.path)
        entered.set()
        await release.wait()
        return httpx.Response(202, json={"job_id": str(audit_id), "state": "running"})

    task = asyncio.create_task(queue.tick(start))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await asyncio.wait_for(queue.tick(start), timeout=5)
    finally:
        release.set()
        await task
    assert starts == ["/jobs"]
    assert (await queue.get(audit_id)).status == "running"


async def test_worker_interruption_releases_lock_and_retries_same_id(queue: Queue) -> None:
    audit_id = await queue.add()
    entered = asyncio.Event()

    async def interrupted(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["job_id"] == str(audit_id)
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("the worker was expected to be cancelled")

    task = asyncio.create_task(queue.tick(interrupted))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert (await queue.get(audit_id)).status == "queued"

    def already_started(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["job_id"] == str(audit_id)
        return httpx.Response(200, json={"job_id": str(audit_id), "state": "running"})

    await queue.tick(already_started)
    assert (await queue.get(audit_id)).status == "running"
