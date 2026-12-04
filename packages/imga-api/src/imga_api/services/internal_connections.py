import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, Self
from uuid import UUID

from imga_db.models import DataConnection, DataSyncRun, Tenant
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.connection_sync import new_internal_run
from imga_api.services.internal_connector import PROFILE_STREAM, RECORD_STREAMS
from imga_api.services.tenant_service import TenantNotFoundError

Interval = Annotated[int, Field(ge=60, le=10080)]


class SourceAccountConflictError(ValueError):
    def __init__(self, code: Literal["source_account_conflict", "connection_exists"]) -> None:
        self.code = code
        super().__init__(code)


def validate_streams(kind: str, streams: list[str]) -> list[str]:
    allowed = (*RECORD_STREAMS[kind], PROFILE_STREAM[kind])
    if not streams or len(set(streams)) != len(streams) or any(s not in allowed for s in streams):
        raise ValueError("invalid_streams")
    return streams


class SourceConnectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["messai", "asakai"]
    external_account_id: str = Field(min_length=1, max_length=160)
    streams: list[str] | None = None
    sync_interval_minutes: Interval | None = None
    backfill_days: int = Field(default=365, ge=1, le=365)

    @field_validator("external_account_id", mode="before")
    @classmethod
    def accept_integer_account(cls, value: object) -> object:
        return str(value) if type(value) is int else value

    @model_validator(mode="after")
    def validate_source(self) -> Self:
        if self.kind == "messai":
            self.external_account_id = str(UUID(self.external_account_id))
        else:
            raw = self.external_account_id
            if not re.fullmatch(r"[+-]?[0-9]+", raw) or not -(2**63) <= int(raw) < 2**63:
                raise ValueError("invalid_account")
            self.external_account_id = str(int(raw))
        if self.streams is not None:
            validate_streams(self.kind, self.streams)
        return self


def next_sync_at(interval: int | None) -> datetime | None:
    return datetime.now(UTC) + timedelta(minutes=interval) if interval is not None else None


async def lock_source_tenant(db: AsyncSession, tenant_id: UUID) -> None:
    found = await db.scalar(
        select(Tenant.id)
        .where(Tenant.id == tenant_id, Tenant.deleted_at.is_(None))
        .with_for_update(read=True)
    )
    if found is None:
        raise TenantNotFoundError("tenant_not_found")


async def audit_connection(
    db: AsyncSession,
    connection: DataConnection,
    action: Literal["create", "update", "pause", "activate", "delete", "sync"],
    actor_id: UUID | None,
) -> None:
    await AuditService(db).log(
        action=f"data_connection.{action}",
        resource_type="data_connection",
        resource_id=connection.id,
        actor_user_id=actor_id,
        tenant_id=connection.tenant_id,
        details={"kind": connection.kind, "external_account_id": connection.external_account_id},
    )


async def queue_manual_sync(
    db: AsyncSession, connection: DataConnection, actor_id: UUID | None
) -> DataSyncRun:
    run = await new_internal_run(db, connection, "manual", actor_id)
    await audit_connection(db, connection, "sync", actor_id)
    return run


async def ensure_connection(
    db: AsyncSession, tenant_id: UUID, body: SourceConnectionInput, actor_id: UUID | None = None
) -> tuple[DataConnection, bool]:
    await lock_source_tenant(db, tenant_id)
    row = await db.scalar(
        insert(DataConnection)
        .values(
            tenant_id=tenant_id,
            kind=body.kind,
            external_account_id=body.external_account_id,
            display_name={"asakai": "AsakAI", "messai": "MessAI"}[body.kind],
            config={
                "streams": body.streams or list(RECORD_STREAMS[body.kind]),
                "backfill_days": body.backfill_days,
            },
            sync_interval_minutes=body.sync_interval_minutes,
            next_sync_at=next_sync_at(body.sync_interval_minutes),
            created_by_user_id=actor_id,
        )
        .on_conflict_do_nothing()
        .returning(DataConnection)
    )
    if row is not None:
        await audit_connection(db, row, "create", actor_id)
        return row, True
    existing = await db.scalar(
        select(DataConnection)
        .where(
            DataConnection.tenant_id == tenant_id,
            DataConnection.kind == body.kind,
        )
        .with_for_update()
    )
    if existing is None:
        raise SourceAccountConflictError("source_account_conflict")
    if existing.external_account_id != body.external_account_id:
        raise SourceAccountConflictError("connection_exists")
    return existing, False
