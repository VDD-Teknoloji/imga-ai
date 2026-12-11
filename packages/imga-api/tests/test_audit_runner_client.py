from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from imga_api.services import audit_runner_client as runner


@pytest.mark.parametrize(
    "doc",
    [
        {},
        {
            "state": [],
            "phase": 4,
            "started_at": "not a timestamp",
            "finished_at": "2026-01-01",
            "activity": [{"text": None}, True],
            "usage": {"input_tokens": True, "turns": -1, "cost_usd": "0.75"},
            "summary": {},
            "error_message": [],
            "error_code": ["timeout"],
            "artifacts": [{"name": []}, None],
        },
    ],
)
async def test_optional_and_malformed_fields(doc: dict[str, object]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer fixture-value"
        assert set(request.extensions["timeout"].values()) == {10.0}
        return httpx.Response(200, json=doc)

    async with runner.AuditRunnerClient(
        "https://example.com", "fixture-value", transport=httpx.MockTransport(respond)
    ) as client:
        assert await client.get(uuid4()) == runner.RunnerJob()


async def test_runner_metadata_is_bounded_and_credentials_redacted() -> None:
    job_id = uuid4()
    token = "fixture-value"

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": str(job_id),
                "state": "failed",
                "phase": "a" * 400,
                "summary": token + "a" * 20000,
                "error_message": "bad\u0000" + token,
                "error_code": "agent_failed",
                "activity": [
                    {"at": str(i), "kind": "error", "text": token + "x" * 2500} for i in range(45)
                ],
                "artifacts": [
                    {"name": "../deck.html"},
                    {"name": "deck.html", "filename": "../Rapor.html"},
                    {"name": "deck.html", "filename": "duplicate.html"},
                    {"name": "brief.md", "filename": "wrong.exe"},
                ],
            },
        )

    async with runner.AuditRunnerClient(
        "https://example.com", token, transport=httpx.MockTransport(respond)
    ) as client:
        job = await client.get(job_id)
    assert job.job_id == job_id and job.state == "failed"
    assert job.phase == "a" * 300
    assert job.summary is not None and len(job.summary) == 16000
    assert job.error_message == "bad[redacted]"
    assert job.error_code == "agent_failed"
    assert [event.at for event in job.activity] == [str(i) for i in range(5, 45)]
    assert all(len(event.text) == 2000 and event.kind == "error" for event in job.activity)
    assert token not in job.model_dump_json()
    assert [(file.name, file.filename) for file in job.artifacts] == [
        ("deck.html", "Rapor.html"),
        ("brief.md", ""),
    ]


async def test_wrong_job_id_is_retryable() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"job_id": str(uuid4()), "state": "succeeded"})

    async with runner.AuditRunnerClient(
        "https://example.com", "fixture-value", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(runner.RunnerError, match="runner_unavailable"):
            await client.get(uuid4())


class _Stream(httpx.AsyncByteStream):
    def __init__(self, last_chunk: bytes | None) -> None:
        self.last_chunk = last_chunk

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield b"x" * 65536
        if self.last_chunk is None:
            raise asyncio.CancelledError
        yield self.last_chunk


@pytest.mark.parametrize("interrupted", [False, True], ids=["oversize", "cancelled"])
async def test_partial_stream_never_replaces_completed_artifact(
    interrupted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id = uuid4()
    cap = 65537
    monkeypatch.setattr(runner, "MAX_ARTIFACT_BYTES", cap)
    directory = tmp_path / str(job_id)
    directory.mkdir()
    stored = directory / "deck.html"
    stored.write_bytes(b"old")
    artifact = runner.RunnerArtifact(name="deck.html", kind="deck", size=cap)
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["authorization"] == "Bearer fixture-value"
        assert set(request.extensions["timeout"].values()) == {120.0}
        if len(calls) == 1:
            return httpx.Response(200, stream=_Stream(None if interrupted else b"xx"))
        return httpx.Response(200, stream=_Stream(b"y"))

    async with runner.AuditRunnerClient(
        "https://example.com", "fixture-value", transport=httpx.MockTransport(respond)
    ) as client:
        if interrupted:
            with pytest.raises(asyncio.CancelledError):
                await client.download(job_id, artifact, directory)
        else:
            with pytest.raises(runner.RunnerError, match="artifact_rejected"):
                await client.download(job_id, artifact, directory)
        assert list(directory.iterdir()) == [stored]
        assert stored.read_bytes() == b"old"
        assert (await client.download(job_id, artifact, directory)).size == cap
        assert stored.read_bytes() == b"x" * 65536 + b"y"
        assert (await client.download(job_id, artifact, directory)).size == cap
        assert calls == [f"/jobs/{job_id}/artifacts/deck.html"] * 2


async def test_symlinked_audit_directory_is_rejected(tmp_path: Path) -> None:
    job_id = uuid4()
    outside = tmp_path / "outside"
    outside.mkdir()
    directory = tmp_path / str(job_id)
    try:
        directory.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Creating a symlink requires Windows Developer Mode or elevated privileges")
        raise

    def respond(request: httpx.Request) -> httpx.Response:
        pytest.fail("A symlinked output directory must be refused before download")

    async with runner.AuditRunnerClient(
        "https://example.com", "fixture-value", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(runner.RunnerError, match="artifact_rejected"):
            await client.download(
                job_id, runner.RunnerArtifact(name="brief.md", kind="brief"), directory
            )
    assert not list(outside.iterdir())
