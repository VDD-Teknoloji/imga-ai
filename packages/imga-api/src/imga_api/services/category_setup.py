"""Kurumun kategori kurulum durumu ve ilk analiz beklemesi.

Sınıflandırıcı her kurumu dokuz genel (e-ticaret biçimli) kategoriyle
başlatır. Kurulum ``pending`` iken kurumun batch'leri işlenmez; bir
kurum yöneticisi öneriyi uygular ya da varsayılanla devam eder, karar
``tenants.settings["category_setup"]`` içine yazılır ve bekleyen
batch'ler serbest kalır.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID

from imga_db.models import (
    AnalyzeBatchJob,
    BatchJobStatus,
    Category,
    Review,
    Tenant,
    TenantCategory,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.workers.file_parser import iter_rows

_logger = logging.getLogger(__name__)

SETTINGS_KEY = "category_setup"

CategorySetupStatus = Literal["pending", "applied", "skipped", "not_required"]
CategorySetupOutcome = Literal["applied", "skipped"]

_DECIDED: frozenset[str] = frozenset({"applied", "skipped"})


@dataclass(frozen=True, slots=True)
class PendingBatch:
    job_id: UUID
    file_name: str
    total_rows: int
    created_at: datetime
    file_path: str
    text_column: str
    import_profile: str | None
    connection_id: UUID | None


def _marker_status(settings: dict[str, Any] | None) -> str | None:
    marker = (settings or {}).get(SETTINGS_KEY)
    if not isinstance(marker, dict):
        return None
    status = marker.get("status")
    return status if isinstance(status, str) and status in _DECIDED else None


async def category_setup_status(session: AsyncSession, tenant_id: UUID) -> CategorySetupStatus:
    settings = await session.scalar(select(Tenant.settings).where(Tenant.id == tenant_id))
    marker = _marker_status(settings)
    if marker is not None:
        return cast(CategorySetupStatus, marker)

    # Soft-deleted satırlar da sayılır: veri temizliği yapan eski bir
    # kurum yeniden "ilk analiz" beklemesine düşmemeli.
    has_review = await session.scalar(
        select(Review.id).where(Review.tenant_id == tenant_id).limit(1)
    )
    if has_review is not None:
        return "not_required"
    has_custom = await session.scalar(
        select(Category.id).where(Category.tenant_id == tenant_id).limit(1)
    )
    if has_custom is not None:
        return "not_required"
    has_disabled_global = await session.scalar(
        select(TenantCategory.category_id)
        .join(Category, Category.id == TenantCategory.category_id)
        .where(
            TenantCategory.tenant_id == tenant_id,
            TenantCategory.is_enabled.is_(False),
            Category.tenant_id.is_(None),
        )
        .limit(1)
    )
    if has_disabled_global is not None:
        return "not_required"
    return "pending"


async def category_setup_pending(session: AsyncSession, tenant_id: UUID) -> bool:
    return await category_setup_status(session, tenant_id) == "pending"


async def list_queued_batches(session: AsyncSession, tenant_id: UUID) -> list[PendingBatch]:
    rows = (
        (
            await session.execute(
                select(AnalyzeBatchJob)
                .where(
                    AnalyzeBatchJob.tenant_id == tenant_id,
                    AnalyzeBatchJob.status == BatchJobStatus.QUEUED,
                )
                .order_by(AnalyzeBatchJob.created_at)
            )
        )
        .scalars()
        .all()
    )
    return [
        PendingBatch(
            job_id=job.id,
            file_name=job.file_name,
            total_rows=job.total_rows,
            created_at=job.created_at,
            file_path=job.file_path,
            text_column=job.text_column,
            import_profile=job.import_profile,
            connection_id=job.connection_id,
        )
        for job in rows
    ]


async def record_category_setup_decision(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    outcome: CategorySetupOutcome,
    actor_user_id: UUID | None,
) -> None:
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise LookupError("tenant not found")
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: {
            "status": outcome,
            "decided_at": datetime.now(UTC).isoformat(),
            "decided_by": str(actor_user_id) if actor_user_id else None,
        },
    }
    await session.flush()


def _iter_texts(batch: PendingBatch) -> Iterator[str]:
    rows = iter_rows(
        Path(batch.file_path),
        text_column=batch.text_column,
        import_profile=batch.import_profile,
        connection_id=batch.connection_id,
    )
    for row in rows:
        text = (row.text or "").strip()
        if text:
            yield text


def sample_batch_texts(batch: PendingBatch, limit: int) -> list[str]:
    """Dosyanın bütününe yayılmış en çok ``limit`` tekil metin.

    Dosya akışla iki kez okunur (belleğe alınmaz): ilk geçiş metin
    sayısını, ikincisi eşit aralıklı örneği verir. İlk N satırı almak
    tarihe göre sıralı bir dışa aktarımda tek bir dönemi örneklerdi.
    Okunamayan dosya boş örnek döndürür; öneri yine üretilebilmeli.
    """
    if limit <= 0:
        return []
    try:
        total = sum(1 for _ in _iter_texts(batch))
        if total == 0:
            return []
        stride = max(1, total // limit)
        picked: list[str] = []
        seen: set[str] = set()
        for index, text in enumerate(_iter_texts(batch)):
            if index % stride:
                continue
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            picked.append(text)
            if len(picked) >= limit:
                break
        return picked
    except Exception:
        _logger.warning("category setup: could not sample batch %s", batch.job_id, exc_info=True)
        return []


def sample_pending_texts(batches: Sequence[PendingBatch], limit: int) -> list[str]:
    if not batches or limit <= 0:
        return []
    per_batch = max(1, limit // len(batches))
    texts: list[str] = []
    seen: set[str] = set()
    for batch in batches:
        for text in sample_batch_texts(batch, per_batch):
            key = text.casefold()
            if key in seen:
                continue
            seen.add(key)
            texts.append(text)
            if len(texts) >= limit:
                return texts
    return texts
