"""Kurumun kategori kurulum durumu ve ilk analiz beklemesi.

Kurulum ``pending`` iken kurumun batch'leri işlenmez; bir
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

from imga_db.models import AnalyzeBatchJob, BatchJobStatus, CategoryTaxonomy, Tenant
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.workers.file_parser import iter_rows

_logger = logging.getLogger(__name__)

SETTINGS_KEY = "category_setup"

CategorySetupStatus = Literal["pending", "applied", "skipped", "not_required"]
CategorySetupOutcome = Literal["applied", "skipped"]

_DECIDED: frozenset[str] = frozenset({"applied", "skipped"})
_MAIN_LIMIT = 50
_SUBCATEGORY_LIMIT = 200


class SetupTopCategory(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    label_tr: str = Field(min_length=1, max_length=255)
    description: str | None = None


class SetupSubcategory(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    code: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    label_tr: str = Field(min_length=1, max_length=128)
    primary_category_code: str = Field(min_length=1, max_length=64)


class CategorySetupSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled_category_codes: list[str] = Field(max_length=_MAIN_LIMIT)
    active_subcategory_codes: list[str] = Field(max_length=_SUBCATEGORY_LIMIT)
    top_categories: list[SetupTopCategory] = Field(default_factory=list, max_length=_MAIN_LIMIT)
    subcategories: list[SetupSubcategory] = Field(
        default_factory=list, max_length=_SUBCATEGORY_LIMIT
    )


class SetupAlreadyDecidedError(Exception):
    """Another administrator has already decided for this Kurum."""


async def setup_taxonomies(session: AsyncSession, tenant_id: UUID) -> list[CategoryTaxonomy]:
    # Include retired rows so operators can re-enable a default.
    return list(
        await session.scalars(
            select(CategoryTaxonomy)
            .where(CategoryTaxonomy.tenant_id == tenant_id)
            .order_by(CategoryTaxonomy.priority, CategoryTaxonomy.code)
        )
    )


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

    # İşaret yoksa ölçüt, kurumun herhangi bir batch'inde başarıyla
    # analiz edilmiş satır olup olmadığıdır. Bekleme sırasında hiçbir
    # batch koşamadığı için bu değer yalnız karardan sonra değişebilir:
    # yorum, özel kategori ya da kapatılmış global gibi bekleme
    # sürerken (Ayarlar'dan, tek metin analizinden, yarım kalmış bir
    # "uygula"dan) değişebilen ölçütler işi sessizce kuyrukta bırakırdı.
    analyzed = await session.scalar(
        select(AnalyzeBatchJob.id)
        .where(
            AnalyzeBatchJob.tenant_id == tenant_id,
            AnalyzeBatchJob.succeeded_rows > 0,
        )
        .limit(1)
    )
    return "not_required" if analyzed is not None else "pending"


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


@dataclass(frozen=True, slots=True)
class AwaitingTenant:
    tenant_id: UUID
    name: str
    slug: str
    waiting_batches: int
    waiting_rows: int
    waiting_since: datetime | None


async def list_tenants_awaiting_setup(session: AsyncSession) -> list[AwaitingTenant]:
    """Kurulumu ``pending`` olan kurumlar; verisi bekleyenler önce.

    ``category_setup_status`` ile aynı ölçütü kurumlar arası uygular,
    bu yüzden RLS'i aşan (admin) oturum ister.
    """
    tenants = (
        await session.execute(
            select(Tenant.id, Tenant.name, Tenant.slug, Tenant.settings).where(
                Tenant.deleted_at.is_(None)
            )
        )
    ).all()
    undecided = [t for t in tenants if _marker_status(t.settings) is None]
    if not undecided:
        return []
    ids = [t.id for t in undecided]

    analyzed = set(
        (
            await session.scalars(
                select(AnalyzeBatchJob.tenant_id)
                .where(
                    AnalyzeBatchJob.tenant_id.in_(ids),
                    AnalyzeBatchJob.succeeded_rows > 0,
                )
                .distinct()
            )
        ).all()
    )
    waiting = {
        row.tenant_id: row
        for row in (
            await session.execute(
                select(
                    AnalyzeBatchJob.tenant_id,
                    func.count().label("batches"),
                    func.coalesce(func.sum(AnalyzeBatchJob.total_rows), 0).label("rows"),
                    func.min(AnalyzeBatchJob.created_at).label("since"),
                )
                .where(
                    AnalyzeBatchJob.tenant_id.in_(ids),
                    AnalyzeBatchJob.status == BatchJobStatus.QUEUED,
                )
                .group_by(AnalyzeBatchJob.tenant_id)
            )
        ).all()
    }

    out: list[AwaitingTenant] = []
    for tenant in undecided:
        if tenant.id in analyzed:
            continue
        held = waiting.get(tenant.id)
        out.append(
            AwaitingTenant(
                tenant_id=tenant.id,
                name=tenant.name,
                slug=tenant.slug,
                waiting_batches=int(held.batches) if held else 0,
                waiting_rows=int(held.rows) if held else 0,
                waiting_since=held.since if held else None,
            )
        )
    far_future = datetime.max.replace(tzinfo=UTC)
    out.sort(key=lambda t: (t.waiting_since or far_future, t.name.casefold()))
    return out


async def record_category_setup_decision(
    session: AsyncSession,
    tenant_id: UUID,
    *,
    outcome: CategorySetupOutcome,
    actor_user_id: UUID | None,
    selection_key: str | None = None,
) -> bool:
    tenant = await session.scalar(select(Tenant).where(Tenant.id == tenant_id).with_for_update())
    if tenant is None:
        raise LookupError("tenant not found")
    # Serialize simultaneous submissions, including retries after a lost response.
    previous = _marker_status(tenant.settings)
    if previous:
        if (
            previous == outcome
            and tenant.settings[SETTINGS_KEY].get("selection_key") == selection_key
        ):
            return False
        raise SetupAlreadyDecidedError
    if selection_key is not None and not await category_setup_pending(session, tenant_id):
        raise SetupAlreadyDecidedError
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: {
            "status": outcome,
            "decided_at": datetime.now(UTC).isoformat(),
            "decided_by": str(actor_user_id) if actor_user_id else None,
            "selection_key": selection_key,
        },
    }
    await session.flush()
    return True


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
