from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from imga_db.base import Base
from imga_db.models.mixins import TimestampMixin


class DataConnection(Base, TimestampMixin):
    __tablename__ = "data_connections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_data_connections_tenant_id"),
        UniqueConstraint(
            "tenant_id", "kind", "external_account_id", name="uq_data_connections_account"
        ),
        CheckConstraint(
            "external_account_id = (CASE kind WHEN 'messai' THEN external_account_id::uuid::text "
            "WHEN 'asakai' THEN external_account_id::bigint::text ELSE external_account_id END)",
            name="ck_internal_source_canonical",
        ),
        Index(
            "uq_internal_source_account",
            "kind",
            "external_account_id",
            unique=True,
            postgresql_where=text("kind IN ('messai','asakai')"),
        ),
        Index(
            "uq_internal_source_tenant_kind",
            "tenant_id",
            "kind",
            unique=True,
            postgresql_where=text("kind IN ('messai','asakai')"),
        ),
        CheckConstraint(
            "kind IN ('trendyol','messai','asakai','adgents')", name="ck_connection_kind"
        ),
        CheckConstraint("status IN ('active','paused','error')", name="ck_connection_status"),
        CheckConstraint(
            "sync_interval_minutes BETWEEN 60 AND 10080", name="ck_connection_interval"
        ),
        Index(
            "ix_data_connections_due",
            "next_sync_at",
            postgresql_where=text(
                "status = 'active' AND next_sync_at IS NOT NULL AND sync_interval_minutes IS NOT NULL"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))
    display_name: Mapped[str] = mapped_column(String(256))
    external_account_id: Mapped[str] = mapped_column(String(160))
    config: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    credential_version: Mapped[int] = mapped_column(server_default="1")
    status: Mapped[str] = mapped_column(String(16), server_default="active")
    sync_interval_minutes: Mapped[int | None]
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    cursor: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class DataSyncRun(Base):
    __tablename__ = "data_sync_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["data_connections.tenant_id", "data_connections.id"],
            name="fk_data_sync_run_connection",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id", "batch_job_id"],
            [
                "analyze_batch_jobs.tenant_id",
                "analyze_batch_jobs.connection_id",
                "analyze_batch_jobs.id",
            ],
            name="fk_data_sync_run_batch_scope",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint(
            "tenant_id", "connection_id", "id", name="uq_data_sync_runs_connection_id"
        ),
        CheckConstraint("trigger IN ('manual','schedule')", name="ck_sync_run_trigger"),
        CheckConstraint(
            "status IN ('queued','fetching','delivering','done','empty','failed')",
            name="ck_sync_run_status",
        ),
        Index(
            "uq_data_sync_runs_active",
            "connection_id",
            unique=True,
            postgresql_where=text("status IN ('queued','fetching','delivering')"),
        ),
        Index("ix_data_sync_runs_history", "tenant_id", "connection_id", "started_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID]
    connection_id: Mapped[UUID]
    trigger: Mapped[str] = mapped_column(String(16))
    triggered_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    status: Mapped[str] = mapped_column(String(16), server_default="queued")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_count: Mapped[int] = mapped_column(server_default="0")
    new_count: Mapped[int] = mapped_column(server_default="0")
    skipped_existing_count: Mapped[int] = mapped_column(server_default="0")
    batch_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("analyze_batch_jobs.id", ondelete="SET NULL")
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict[str, object]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))


class DataSourceRecord(Base):
    __tablename__ = "data_source_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id", "run_id"],
            ["data_sync_runs.tenant_id", "data_sync_runs.connection_id", "data_sync_runs.id"],
            name="fk_source_record_sync_run",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    connection_id: Mapped[UUID] = mapped_column(primary_key=True)
    record_kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    run_id: Mapped[UUID]
