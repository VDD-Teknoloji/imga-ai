"""AnalyzeBatchJob model — bulk CSV/XLSX upload pipeline.

Sprint 8.3.1. Each ``POST /tenants/me/analyze/batch`` upload writes one
row here; the in-process APScheduler worker drains the file row-by-row
through ``AnalysisPipeline.analyze_batch`` and ``ReviewService``. Reviews
emitted by the job carry ``batch_job_id`` so the UI can filter "show
me everything from THIS upload" without a tickets join.

Lifecycle:
    queued     — uploaded, awaiting worker (bounded by concurrency policy:
                 1 paralel job per tenant, 2 server-wide)
    processing — worker holds tenant + global locks; progress columns
                 advance as chunks complete
    completed  — finished without crash (failed_rows may be > 0; row
                 errors don't fail the job, only worker crashes do)
    failed     — worker hit an unrecoverable error (file unreadable,
                 tenant config missing, BERT load failed, ...)
    cancelled  — user hit DELETE before worker finished. The worker
                 checks the cancel flag at every chunk boundary.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from imga_db.base import Base


class BatchJobStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AnalyzeBatchJob(Base):
    """One row per CSV/XLSX upload. Tenant-scoped via RLS+FORCE
    (migration 0012). Removing an upload hides its history entry;
    the separate file cleanup cron still retains the path for audit."""

    __tablename__ = "analyze_batch_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["data_connections.tenant_id", "data_connections.id"],
            name="fk_batch_connection_scope",
            deferrable=True,
            initially="DEFERRED",
        ),
        UniqueConstraint("tenant_id", "connection_id", "id", name="uq_batch_connection_id"),
        Index(
            "ix_batch_connection_id",
            "connection_id",
            postgresql_where=text("connection_id IS NOT NULL"),
        ),
    )

    import_profile: Mapped[str | None] = mapped_column(String(32))
    import_meta: Mapped[dict[str, object] | None] = mapped_column(JSONB(), nullable=True)
    connection_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("data_connections.id", name="fk_batch_connection", ondelete="SET NULL")
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )
    triggered_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )

    status: Mapped[BatchJobStatus] = mapped_column(
        String(16), default=BatchJobStatus.QUEUED, nullable=False
    )

    # Original upload metadata. file_path never gets nulled — even after
    # the cleanup cron reaps the on-disk blob, the column lives on so
    # audit reports can reconstruct what was uploaded where.
    file_name: Mapped[str] = mapped_column(String(256), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_path: Mapped[str] = mapped_column(String(512), nullable=False)
    text_column: Mapped[str] = mapped_column(String(64), nullable=False)
    source_column: Mapped[str | None] = mapped_column(String(64), nullable=True)
    auto_create_tickets: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    total_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    processed_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    succeeded_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tickets_created: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    duplicates_skipped: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # First 100 row-level errors. Worker truncates beyond that —
    # past 100 errors, the failure rate itself is the signal, not the
    # individual row payloads.
    error_summary: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, nullable=False)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by_user_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("users.id", name="fk_batch_deleted_by_user", ondelete="SET NULL"),
        nullable=True,
    )

    # Sprint 8.3.5. NPS auto-detection results, populated by the worker
    # at job start (detected_nps_column) and incremented as rows persist
    # (rows_with_nps). NULL detected_nps_column == "no recognizable NPS
    # header in the upload"; rows_with_nps stays at 0 when no column
    # was detected and counts NPS-bearing rows otherwise.
    detected_nps_column: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rows_with_nps: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Sprint 9.0 — recovery + retry. last_checkpoint_row advances on
    # every chunk commit so a worker restart can resume from the next
    # row instead of replaying from the start. retry_count counts
    # operator-initiated retries from /batches/{id}/retry. last_error
    # is the human-readable failure message (job-level summary
    # complementing error_summary's per-row entries).
    last_checkpoint_row: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(2048), nullable=True)

    # Sprint 9.0.5-A — arq worker handle. ``worker_job_id`` is the
    # arq-side enqueue id (non-null once the route enqueued the job;
    # null on the legacy in-process scheduler path that tests still
    # use). ``queued_at`` separates "row created" from "queued for
    # work" so a route crash between create + enqueue leaves a
    # consistent QUEUED row that an operator can re-submit.
    worker_job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # 2026-08-18 (migration 0042) — veri kalitesi sayaçları. Worker her
    # bayrak türünü ayrı sayar (quality_flag'e göre); toplamı
    # succeeded_rows'un ALT KÜMESİ — flag'li satırlar da Review olarak
    # yazılır (failed_rows'a değil buraya gider). Kalite raporu
    # endpoint'i bu dört sayaç + quality_summary'yi okur.
    quality_duplicate_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    quality_empty_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    quality_informational_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    quality_meaningless_rows: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    # Kalite raporu — TEK cached LLM özeti (neden tekrar/boş, öneriler)
    # + en çok tekrarlanan metinler/çalışan bazlı kırılım istatistiği.
    # NULL = rapor henüz üretilmedi (job kalite bayrağı taşımıyor ya da
    # özet endpoint'i hiç çağrılmadı).
    quality_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)

    # 2026-08-20 (migration 0044) — kullanıcının Step-2'de elle seçtiği
    # tarih kolonu başlığı (``text_column``/``source_column`` ile aynı
    # sözleşme). NULL = seçim yok, worker mevcut otomatik tespite düşer
    # (bkz. workers.file_parser._detect_date_column). Doluysa otomatik
    # tespitin ÖNÜNE geçer; dosyada bulunamazsa satırlar tarihsiz kalır
    # ve worker error_summary'ye bir uyarı ekler — iş başarısız SAYILMAZ.
    # Kitap1.xlsx (21.684 satır) vakası: başlık-tabanlı otomatik tespit
    # sessizce None'a düşmüş, dönem karşılaştırmaları haftalarca boş
    # kalmıştı; bu kolon o riski elle seçimle tamamen ortadan kaldırır.
    date_column: Mapped[str | None] = mapped_column(String(64), nullable=True)
