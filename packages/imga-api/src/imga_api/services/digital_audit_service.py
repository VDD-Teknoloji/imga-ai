from __future__ import annotations

import asyncio
import re
import shutil
import unicodedata
from contextlib import suppress
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from imga_db.models import DigitalAudit, User
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, joinedload

from imga_api.services.digital_audit_tick import tick as tick
from imga_api.settings import Settings

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_NUMERIC_LABEL = re.compile(r"[0-9]+|0x[0-9a-f]+")
MAX_COMPETITORS = 4


class AuditCreate(BaseModel):
    url: str
    competitors: list[str] = Field(default_factory=list)
    notes: str = ""
    mode: Literal["full", "quick"] = "full"
    quality: Literal["standard", "high"] = "standard"
    language: Literal["tr", "en"] = "tr"


class AuditError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _url(value: str, error: str) -> tuple[str, str]:
    if len(value) > 500 or any(
        ch.isspace() or ch == "\\" or unicodedata.category(ch) in {"Cc", "Cs"} for ch in value
    ):
        raise AuditError(error)
    if value.startswith("//"):
        value = "https:" + value
    elif not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", value):
        # A bare host may include a numeric port. Other colon prefixes are URI schemes.
        if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", value) and not re.match(
            r"^[^:/?#]+:[0-9]+(?:[/?#]|$)", value
        ):
            raise AuditError(error)
        value = "https://" + value
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").removesuffix(".").encode("idna").decode("ascii").lower()
        port = parts.port
    except (ValueError, UnicodeError):
        raise AuditError(error) from None
    labels = host.split(".")
    if (
        parts.scheme not in {"http", "https"}
        or parts.username is not None
        or "[" in parts.netloc
        or len(host) > 253
        or any(not _LABEL.fullmatch(label) for label in labels)
        or host in {"localhost", "local", "internal"}
        or host.endswith((".localhost", ".local", ".internal"))
        # Browsers also accept shortened, octal and hexadecimal IPv4 literals.
        or _NUMERIC_LABEL.fullmatch(labels[-1])
    ):
        raise AuditError(error)
    netloc = host if port is None else f"{host}:{port}"
    url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
    if len(url) > 500:
        raise AuditError(error)
    return url, host


async def create(
    session: AsyncSession, user_id: UUID, payload: AuditCreate, *, settings: Settings | None = None
) -> DigitalAudit:
    settings = settings or Settings.from_env()
    if not settings.audit_runner_url:
        raise AuditError("audit_runner_unconfigured")
    url, host = _url(payload.url, "invalid_url")
    if len(payload.competitors) > MAX_COMPETITORS:
        raise AuditError("invalid_competitors")
    competitors: dict[str, str] = {}
    for value in payload.competitors:
        competitor, competitor_host = _url(value, "invalid_competitors")
        if competitor_host == host:
            raise AuditError("invalid_competitors")
        competitors.setdefault(competitor_host, competitor)
    if len(payload.notes) > 2000:
        raise AuditError("invalid_notes")
    notes = "".join(ch for ch in payload.notes if unicodedata.category(ch) not in {"Cc", "Cs"})

    # Serialize admission so simultaneous submissions cannot overfill the queue.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('digital_audit_create', 0))")
    )
    queued = await session.scalar(
        select(func.count()).select_from(DigitalAudit).where(DigitalAudit.status == "queued")
    )
    if queued is not None and queued > 10:
        raise AuditError("queue_full")
    audit = DigitalAudit(
        created_by_user_id=user_id,
        target_url=url,
        target_host=host,
        competitors=list(competitors.values()),
        notes=notes,
        mode=payload.mode,
        quality=payload.quality,
        language=payload.language,
        model=settings.audit_model_high
        if payload.quality == "high"
        else settings.audit_model_standard,
    )
    session.add(audit)
    await session.flush()
    return await get(session, audit.id)


async def list_audits(session: AsyncSession, limit: int = 50) -> list[DigitalAudit]:
    result = await session.scalars(
        select(DigitalAudit)
        .options(
            defer(DigitalAudit.activity), joinedload(DigitalAudit.created_by).load_only(User.email)
        )
        .order_by(DigitalAudit.created_at.desc(), DigitalAudit.id.desc())
        .limit(max(0, min(50, limit)))
    )
    return list(result)


async def get(session: AsyncSession, id: UUID, *, for_update: bool = False) -> DigitalAudit:
    query = (
        select(DigitalAudit)
        .where(DigitalAudit.id == id)
        .options(joinedload(DigitalAudit.created_by).load_only(User.email))
    )
    if for_update:
        query = query.with_for_update(of=DigitalAudit).execution_options(populate_existing=True)
    audit = await session.scalar(query)
    if audit is None:
        raise AuditError("not_found")
    return audit


async def request_cancel(session: AsyncSession, id: UUID) -> DigitalAudit:
    audit = await get(session, id, for_update=True)
    if audit.status == "queued":
        audit.status = "cancelled"
        audit.finished_at = datetime.now(UTC)
    elif audit.status == "running":
        audit.cancel_requested = True
    await session.flush()
    # The timestamp mixin uses a SQL expression which expires updated_at on flush.
    await session.refresh(audit, ["updated_at"])
    return audit


async def delete(session: AsyncSession, id: UUID, *, settings: Settings | None = None) -> None:
    settings = settings or Settings.from_env()
    directory = settings.audits_dir / str(id)
    try:
        audit = await get(session, id, for_update=True)
    except AuditError:
        # A prior commit may have succeeded just before file cleanup was interrupted.
        with suppress(FileNotFoundError):
            await asyncio.to_thread(shutil.rmtree, directory)
        raise
    if audit.status in {"queued", "running"}:
        raise AuditError("audit_active")
    await session.delete(audit)
    await session.commit()
    with suppress(FileNotFoundError):
        await asyncio.to_thread(shutil.rmtree, directory)
