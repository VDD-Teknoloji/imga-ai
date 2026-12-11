from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Text, false, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from imga_db.base import Base
from imga_db.models.mixins import TimestampMixin
from imga_db.models.user import User


class DigitalAudit(TimestampMixin, Base):
    __tablename__ = "digital_audits"
    __table_args__ = (
        CheckConstraint("mode IN ('full','quick')", name="ck_digital_audits_mode"),
        CheckConstraint("quality IN ('standard','high')", name="ck_digital_audits_quality"),
        CheckConstraint("language IN ('tr','en')", name="ck_digital_audits_language"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="ck_digital_audits_status",
        ),
        Index("ix_digital_audits_created_at", text("created_at DESC")),
        Index(
            "uq_digital_audits_running",
            "status",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    created_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_by: Mapped[User | None] = relationship(lazy="raise")
    target_url: Mapped[str] = mapped_column(Text)
    target_host: Mapped[str] = mapped_column(Text)
    competitors: Mapped[list[str]] = mapped_column(JSONB(), server_default="[]")
    notes: Mapped[str] = mapped_column(Text, server_default="")
    mode: Mapped[str] = mapped_column(Text)
    quality: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(Text, server_default="tr")
    status: Mapped[str] = mapped_column(Text, server_default="queued")
    cancel_requested: Mapped[bool] = mapped_column(Boolean, server_default=false())
    phase: Mapped[str | None] = mapped_column(Text)
    activity: Mapped[list[dict[str, Any]]] = mapped_column(JSONB(), server_default="[]")
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB(), server_default="{}")
    summary: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    artifacts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB(), server_default="[]")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
