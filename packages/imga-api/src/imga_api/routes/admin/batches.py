"""Super-admin controls for one Kurum's upload history."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, require_super_admin
from imga_api.db_deps import get_admin_session
from imga_api.services import batches, x_authors
from imga_api.services.batch_service import BatchJobNotFoundError

router = APIRouter(prefix="/admin/tenants/{tenant_id}/batches", tags=["Admin: Batches"])
Admin = Annotated[CurrentUser, Depends(require_super_admin)]
Session = Annotated[AsyncSession, Depends(get_admin_session)]


async def _require_tenant(tenant_id: UUID, current: Admin, db: Session) -> UUID:
    if await x_authors.resolve_tenant(db, tenant_id) is None:
        raise HTTPException(404, "tenant_not_found")
    return tenant_id


Target = Annotated[UUID, Depends(_require_tenant)]


class RemoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    move_from: datetime | None = None
    move_into: UUID | None = None

    @model_validator(mode="after")
    def require_both(self) -> Self:
        if (self.move_from is None) != (self.move_into is None):
            raise ValueError("move_from and move_into must be supplied together")
        return self


@contextmanager
def _batch_errors() -> Iterator[None]:
    try:
        yield
    except BatchJobNotFoundError as exc:
        raise HTTPException(404, "batch_not_found") from exc
    except batches.BatchConflictError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("")
async def list_batches(target: Target, db: Session) -> list[batches.BatchSummary]:
    return await batches.list_batches(db, target)


@router.post("/{batch_id}/remove")
async def remove_batch(
    target: Target, batch_id: UUID, current: Admin, db: Session, body: RemoveRequest | None = None
) -> batches.BatchChange:
    with _batch_errors():
        return await batches.remove_batch(
            db,
            target,
            batch_id,
            current.user_id,
            move_from=body.move_from if body else None,
            move_into=body.move_into if body else None,
        )


@router.post("/{batch_id}/restore")
async def restore_batch(
    target: Target, batch_id: UUID, current: Admin, db: Session
) -> batches.BatchChange:
    with _batch_errors():
        return await batches.restore_batch(db, target, batch_id, current.user_id)
