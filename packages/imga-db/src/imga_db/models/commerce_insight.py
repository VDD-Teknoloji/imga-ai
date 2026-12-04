from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from imga_db.base import Base


class CommerceInsight(Base):
    __tablename__ = "commerce_insights"
    __table_args__ = (
        CheckConstraint("lens IN ('returns','sales')", name="ck_commerce_insights_lens"),
        CheckConstraint("days IN (30,90,180,365)", name="ck_commerce_insights_days"),
        Index("ix_commerce_insights_latest", "tenant_id", "lens", "days", text("created_at DESC")),
    )

    id: Mapped[UUID] = mapped_column(
        primary_key=True, default=uuid4, server_default=text("gen_random_uuid()")
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    lens: Mapped[str] = mapped_column(String(16))
    days: Mapped[int]
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    review_count: Mapped[int]
    sample_count: Mapped[int]
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB())
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB())
    model_provider: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(128))
    prompt_version: Mapped[str] = mapped_column(String(32))
    created_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
