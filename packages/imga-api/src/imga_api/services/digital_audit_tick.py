from __future__ import annotations

from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
from imga_db.models import DigitalAudit
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from imga_api.services.audit_runner_client import (
    AuditRunnerClient,
    RunnerError,
    RunnerJob,
    StartJob,
)
from imga_api.settings import Settings

_TICK_LOCK = 0x494D474144415554


def _fail(row: DigitalAudit, code: str, detail: str | None = None) -> None:
    row.status = "failed"
    row.error_code = code
    row.error_message = detail
    row.finished_at = datetime.now(UTC)


async def _start(client: AuditRunnerClient, row: DigitalAudit, settings: Settings) -> None:
    job = StartJob.model_validate(
        {
            "job_id": row.id,
            "url": row.target_url,
            "competitors": row.competitors,
            "notes": row.notes,
            "mode": row.mode,
            "language": row.language,
            "model": row.model,
            "max_budget_usd": (
                settings.audit_max_budget_usd_high
                if row.quality == "high"
                else settings.audit_max_budget_usd_standard
            ),
            "max_minutes": settings.audit_max_minutes,
        }
    )
    try:
        await client.start(job)
    except RunnerError as exc:
        if exc.code in {"runner_rejected", "skill_missing", "llm_key_missing"}:
            _fail(row, exc.code, exc.detail)
        return
    row.status = "running"
    row.started_at = datetime.now(UTC)


def _progress(row: DigitalAudit, job: RunnerJob) -> None:
    row.phase = job.phase
    row.activity = [item.model_dump(mode="json") for item in job.activity[-40:]]
    row.usage = job.usage.model_dump(mode="json")
    row.summary = job.summary


async def _poll(client: AuditRunnerClient, row: DigitalAudit, settings: Settings) -> UUID | None:
    if row.cancel_requested:
        with suppress(RunnerError):
            await client.cancel(row.id)
    try:
        job = await client.get(row.id)
        if job.state in {"succeeded", "failed", "cancelled"}:
            directory = settings.audits_dir / str(row.id)
            files = []
            for artifact in job.artifacts:
                try:
                    stored = await client.download(row.id, artifact, directory)
                except RunnerError as exc:
                    if exc.code == "artifact_rejected":
                        continue
                    raise
                files.append(stored.model_dump(mode="json"))
            _progress(row, job)
            row.artifacts = files
            row.status = job.state
            row.error_code = job.error_code
            row.error_message = job.error_message
            row.finished_at = job.finished_at or datetime.now(UTC)
            return row.id
        if job.state == "running":
            _progress(row, job)
            return None
    except RunnerError as exc:
        if exc.code == "runner_lost":
            _fail(row, "runner_lost")
            return None
        if exc.code != "runner_unavailable":
            raise

    deadline = (row.started_at or row.created_at) + timedelta(
        minutes=settings.audit_max_minutes + 20
    )
    if datetime.now(UTC) > deadline:
        _fail(row, "timeout")
        return row.id
    return None


async def _advance(
    session: AsyncSession, client: AuditRunnerClient, settings: Settings
) -> UUID | None:
    running = await session.scalar(select(DigitalAudit).where(DigitalAudit.status == "running"))
    if running is not None:
        return await _poll(client, running, settings)
    queued = await session.scalar(
        select(DigitalAudit)
        .where(DigitalAudit.status == "queued")
        .order_by(DigitalAudit.created_at, DigitalAudit.id)
        .limit(1)
        .with_for_update()
    )
    if queued is not None:
        await _start(client, queued, settings)
    return None


async def tick(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    settings = settings or Settings.from_env()
    if not settings.audit_runner_url:
        return
    token = settings.audit_runner_token
    async with AuditRunnerClient(
        settings.audit_runner_url, token.get_secret_value() if token else "", transport=transport
    ) as client:
        # Keep the physical connection through commit: session-level locks survive pool check-in.
        engine = session_factory.kw["bind"]
        if not isinstance(engine, AsyncEngine):
            raise TypeError("Digital audit ticks require an engine-bound admin session factory.")
        async with engine.connect() as connection, session_factory(bind=connection) as session:
            try:
                if not await session.scalar(
                    text("SELECT pg_try_advisory_lock(:key)"), {"key": _TICK_LOCK}
                ):
                    return
                try:
                    finished_id = await _advance(session, client, settings)
                    await session.commit()
                    if finished_id is not None:
                        with suppress(RunnerError):
                            await client.delete(finished_id)
                finally:
                    await session.rollback()
                    await session.execute(
                        text("SELECT pg_advisory_unlock(:key)"), {"key": _TICK_LOCK}
                    )
            except BaseException:
                # A cancelled or failed unlock must never put a locked connection back in the pool.
                await connection.invalidate()
                raise
