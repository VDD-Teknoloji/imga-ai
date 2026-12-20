"""/admin/category-setup — kategori onayı bekleyen kurumlar.

Uyarı şeridi yalnız etkin kurumda görünür; yöneticisi panele girmeyen
(yalnız bağlantıyla beslenen) bir kurumun ilk verisi fark edilmeden
bekleyebilir. Bu liste süper yöneticiye hepsini tek yerde gösterir;
karar yine kurumun kendi ``category-setup/decide`` ucundan verilir.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, require_super_admin
from imga_api.db_deps import get_admin_session
from imga_api.services.category_setup import list_tenants_awaiting_setup

router = APIRouter(prefix="/admin/category-setup", tags=["Admin: Tenants"])


class AwaitingTenantView(BaseModel):
    tenant_id: UUID
    name: str
    slug: str
    waiting_batches: int
    waiting_rows: int
    waiting_since: datetime | None


class AwaitingTenantsResponse(BaseModel):
    tenants: list[AwaitingTenantView]


@router.get(
    "/pending",
    response_model=AwaitingTenantsResponse,
    summary="Kategori kurulumu onay bekleyen kurumlar.",
    description=(
        "Kurulumu ``pending`` olan her kurum; ``waiting_batches`` > 0 ise "
        "o kurumun verisi şu an analiz edilmeden bekliyor demektir."
    ),
)
async def list_pending_category_setups(
    _current: Annotated[CurrentUser, Depends(require_super_admin)],
    admin_session: Annotated[AsyncSession, Depends(get_admin_session)],
) -> AwaitingTenantsResponse:
    rows = await list_tenants_awaiting_setup(admin_session)
    return AwaitingTenantsResponse(
        tenants=[
            AwaitingTenantView(
                tenant_id=r.tenant_id,
                name=r.name,
                slug=r.slug,
                waiting_batches=r.waiting_batches,
                waiting_rows=r.waiting_rows,
                waiting_since=r.waiting_since,
            )
            for r in rows
        ]
    )
