from __future__ import annotations

import ntpath
import os
import sys
import tempfile
import unicodedata
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import datetime
from pathlib import Path, PureWindowsPath
from types import TracebackType
from typing import Literal, Self, cast
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

ARTIFACT_KINDS = {"deck.html": "deck", "evidence.md": "evidence", "brief.md": "brief"}
MAX_ARTIFACT_BYTES = 30 * 1024 * 1024


class StartJob(BaseModel):
    job_id: UUID
    url: str
    competitors: list[str]
    notes: str
    mode: Literal["full", "quick"]
    language: Literal["tr", "en"]
    model: str
    max_budget_usd: float
    max_minutes: int


class RunnerActivity(BaseModel):
    at: str | None = None
    kind: Literal["text", "tool", "error"] = "text"
    text: str


class RunnerUsage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    turns: int = 0


class RunnerArtifact(BaseModel):
    name: str
    kind: str
    filename: str = ""
    size: int = 0


class RunnerJob(BaseModel):
    job_id: UUID | None = None
    state: Literal["running", "succeeded", "failed", "cancelled"] | None = None
    phase: str | None = None
    activity: list[RunnerActivity] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    usage: RunnerUsage = Field(default_factory=RunnerUsage)
    error_code: str | None = None
    error_message: str | None = None
    summary: str | None = None
    artifacts: list[RunnerArtifact] = Field(default_factory=list)


class RunnerError(Exception):
    def __init__(self, code: str, detail: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def sanitize_filename(value: object, name: str) -> str:
    if not isinstance(value, str) or name not in ARTIFACT_KINDS:
        return ""
    leaf = value.replace("\\", "/").rsplit("/", 1)[-1]
    leaf = "".join(c for c in leaf if c.isalnum() or c in " -_.()").strip()
    suffix = Path(name).suffix
    if not leaf.lower().endswith(suffix) or leaf.startswith("."):
        return ""
    stem = leaf[: -len(suffix)][:160].rstrip(". ")
    if sys.version_info >= (3, 13):
        reserved = ntpath.isreserved(stem + suffix)
    else:
        reserved = PureWindowsPath(stem + suffix).is_reserved()
    if not stem or reserved:
        return ""
    return stem + suffix


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _text(value: object, limit: int, secret: str) -> str | None:
    if not isinstance(value, str):
        return None
    # Postgres text/JSONB cannot store NUL or unpaired Unicode surrogates.
    clean = "".join(
        c
        for c in value[: limit + len(secret)]
        if c in "\n\t" or unicodedata.category(c) not in {"Cc", "Cs"}
    )
    return (clean.replace(secret, "[redacted]") if secret else clean)[:limit]


def _timestamp(value: object) -> datetime | None:
    if isinstance(value, str) and len(value) <= 64:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is not None:
            return parsed
    return None


def _integer(value: object) -> int:
    if type(value) is int and 0 <= value <= 2**63 - 1:
        return value
    return 0


def _usage(value: object) -> RunnerUsage:
    doc = _mapping(value)
    cost = doc.get("cost_usd")
    return RunnerUsage(
        input_tokens=_integer(doc.get("input_tokens")),
        output_tokens=_integer(doc.get("output_tokens")),
        cache_read_tokens=_integer(doc.get("cache_read_tokens")),
        cache_write_tokens=_integer(doc.get("cache_write_tokens")),
        cost_usd=(
            float(cost)
            if isinstance(cost, (float, int)) and not isinstance(cost, bool) and 0 <= cost <= 1e308
            else 0.0
        ),
        turns=_integer(doc.get("turns")),
    )


def _activity(value: object, secret: str) -> list[RunnerActivity]:
    result: list[RunnerActivity] = []
    if isinstance(value, list):
        for entry in value[-40:]:
            doc = _mapping(entry)
            text = _text(doc.get("text"), 2000, secret)
            if text is not None:
                kind = doc.get("kind")
                result.append(
                    RunnerActivity(
                        at=_text(doc.get("at"), 64, secret),
                        kind="tool" if kind == "tool" else "error" if kind == "error" else "text",
                        text=text,
                    )
                )
    return result


def _artifacts(value: object, secret: str) -> list[RunnerArtifact]:
    result: dict[str, RunnerArtifact] = {}
    if isinstance(value, list):
        for entry in value:
            doc = _mapping(entry)
            name = doc.get("name")
            if isinstance(name, str) and name in ARTIFACT_KINDS and name not in result:
                artifact = RunnerArtifact(
                    name=name,
                    kind=ARTIFACT_KINDS[name],
                    filename=sanitize_filename(_text(doc.get("filename"), 1024, secret), name),
                )
                size = doc.get("size")
                if type(size) is int and size >= 0:
                    artifact.size = size
                result[name] = artifact
    return list(result.values())


def _json(response: httpx.Response) -> dict[str, object]:
    try:
        return _mapping(response.json())
    except (ValueError, RecursionError):
        return {}


class AuditRunnerClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=10.0,
            transport=transport,
            trust_env=False,
        )

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._client.__aexit__(exc_type, exc, tb)

    async def _request(
        self, method: str, path: str, payload: StartJob | None = None
    ) -> httpx.Response:
        try:
            return await self._client.request(
                method, path, json=payload.model_dump(mode="json") if payload else None
            )
        except httpx.HTTPError:
            raise RunnerError("runner_unavailable") from None

    async def start(self, payload: StartJob) -> None:
        response = await self._request("POST", "/jobs", payload)
        if response.status_code in (200, 202):
            self._check_job_id(_json(response), payload.job_id)
            return
        if response.status_code == 409:
            raise RunnerError("busy")
        doc = _json(response)
        if response.status_code == 400:
            raise RunnerError("runner_rejected", _text(doc.get("detail"), 2000, self._token))
        error = doc.get("error")
        if (
            response.status_code == 503
            and isinstance(error, str)
            and error
            in (
                "skill_missing",
                "llm_key_missing",
            )
        ):
            raise RunnerError(error)
        raise RunnerError("runner_unavailable")

    @staticmethod
    def _check_job_id(doc: dict[str, object], expected: UUID) -> None:
        job_id = doc.get("job_id")
        if job_id is not None and job_id != str(expected):
            raise RunnerError("runner_unavailable")

    async def get(self, job_id: UUID) -> RunnerJob:
        response = await self._request("GET", f"/jobs/{job_id}")
        if response.status_code == 404:
            raise RunnerError("runner_lost")
        if response.status_code != 200:
            raise RunnerError("runner_unavailable")
        doc = _json(response)
        self._check_job_id(doc, job_id)
        state = doc.get("state")
        error = doc.get("error_code")
        return RunnerJob.model_validate(
            {
                "job_id": doc.get("job_id"),
                "state": state
                if state in ("running", "succeeded", "failed", "cancelled")
                else None,
                "phase": _text(doc.get("phase"), 300, self._token),
                "activity": _activity(doc.get("activity"), self._token),
                "started_at": _timestamp(doc.get("started_at")),
                "finished_at": _timestamp(doc.get("finished_at")),
                "usage": _usage(doc.get("usage")),
                "error_code": error
                if error
                in (
                    "timeout",
                    "budget_exceeded",
                    "agent_failed",
                    "no_output",
                    "cancelled",
                    "runner_restarted",
                )
                else None,
                "error_message": _text(doc.get("error_message"), 2000, self._token),
                "summary": _text(doc.get("summary"), 16000, self._token),
                "artifacts": _artifacts(doc.get("artifacts"), self._token),
            }
        )

    async def cancel(self, job_id: UUID) -> None:
        response = await self._request("POST", f"/jobs/{job_id}/cancel")
        if response.status_code == 404:
            raise RunnerError("runner_lost")
        if response.status_code != 202:
            raise RunnerError("runner_unavailable")

    async def delete(self, job_id: UUID) -> None:
        response = await self._request("DELETE", f"/jobs/{job_id}")
        if response.status_code not in (204, 404):
            raise RunnerError("runner_unavailable")

    async def download(
        self, job_id: UUID, artifact: RunnerArtifact, directory: Path
    ) -> RunnerArtifact:
        if artifact.name not in ARTIFACT_KINDS or artifact.size > MAX_ARTIFACT_BYTES:
            raise RunnerError("artifact_rejected")
        if directory.resolve() != directory.parent.resolve() / directory.name:
            raise RunnerError("artifact_rejected")
        destination = directory / artifact.name
        # A worker timeout can interrupt collection between immutable terminal artifacts.
        if not destination.is_symlink() and destination.is_file():
            existing_size = destination.stat().st_size
            if existing_size <= MAX_ARTIFACT_BYTES and (
                "size" not in artifact.model_fields_set or artifact.size == existing_size
            ):
                return artifact.model_copy(update={"size": existing_size})
        temporary: Path | None = None
        try:
            async with self._client.stream(
                "GET", f"/jobs/{job_id}/artifacts/{artifact.name}", timeout=120.0
            ) as response:
                if response.status_code == 404:
                    raise RunnerError("artifact_rejected")
                if response.status_code != 200:
                    raise RunnerError("runner_unavailable")
                declared = response.headers.get("Content-Length")
                if (
                    declared
                    and declared.isascii()
                    and declared.isdigit()
                    and (len(declared) > 20 or int(declared) > MAX_ARTIFACT_BYTES)
                ):
                    raise RunnerError("artifact_rejected")
                directory.mkdir(parents=True, exist_ok=True)
                size = 0
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as output:
                    temporary = Path(output.name)
                    chunks = cast(AsyncGenerator[bytes, None], response.aiter_bytes(65536))
                    async with aclosing(chunks):
                        async for chunk in chunks:
                            size += len(chunk)
                            if size > MAX_ARTIFACT_BYTES:
                                raise RunnerError("artifact_rejected")
                            output.write(chunk)
                os.replace(temporary, destination)
                return artifact.model_copy(update={"size": size})
        except httpx.HTTPError:
            raise RunnerError("runner_unavailable") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
