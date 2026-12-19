"""Super-admin operations on a single Kurum's X reviews."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, require_super_admin
from imga_api.db_deps import get_admin_session
from imga_api.schemas import XAuthorHandle
from imga_api.services import x_authors
from imga_api.services.x_authors import AuthorChange, Preview
from imga_api.workers.x_backfill import BackfillRun, latest_run, process_x_backfill

router = APIRouter(prefix="/admin/tenants/{tenant_id}", tags=["Admin: X"])
Admin = Annotated[CurrentUser, Depends(require_super_admin)]
Session = Annotated[AsyncSession, Depends(get_admin_session)]


async def _require_tenant(tenant_id: UUID, current: Admin, db: Session) -> UUID:
    if await x_authors.resolve_tenant(db, tenant_id) is None:
        raise HTTPException(404, "tenant_not_found")
    return tenant_id


Target = Annotated[UUID, Depends(_require_tenant)]


@router.get("/x-authors/backfill")
async def backfill_status(target: Target, db: Session) -> BackfillRun | None:
    return await latest_run(db, target)


@router.post("/x-authors/backfill", status_code=202)
async def start_backfill(
    request: Request, target: Target, current: Admin, db: Session, retry_unresolved: bool = False
) -> BackfillRun:
    state = request.app.state

    def schedule(job_id: UUID) -> None:
        state.batch_scheduler.add_job(
            process_x_backfill,
            trigger="date",
            args=[job_id, target, current.user_id, retry_unresolved, state.batch_worker_context],
            id=f"x-backfill-{job_id}",
            replace_existing=True,
        )

    try:
        return await x_authors.start_backfill(
            db,
            target,
            current.user_id,
            retry_unresolved,
            getattr(state, "arq_pool", None),
            schedule,
        )
    except x_authors.BackfillUnavailableError as exc:
        raise HTTPException(503, "backfill_unavailable") from exc


class AuthorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handle: XAuthorHandle


class HideRequest(AuthorRequest):
    expected_count: int = Field(ge=0, strict=True)


@router.get("/reviews/by-author")
async def by_author(target: Target, handle: XAuthorHandle, db: Session) -> Preview:
    return await x_authors.list_author(db, target, handle)


@router.post("/reviews/hide-by-author")
async def hide_by_author(
    target: Target, body: HideRequest, current: Admin, db: Session
) -> AuthorChange:
    try:
        return await x_authors.change_visibility(
            db, target, current.user_id, body.handle, expected_count=body.expected_count
        )
    except x_authors.CountMismatchError as exc:
        raise HTTPException(409, {"current_count": exc.current_count}) from exc


@router.post("/reviews/restore-by-author")
async def restore_by_author(
    target: Target, body: AuthorRequest, current: Admin, db: Session
) -> AuthorChange:
    return await x_authors.change_visibility(
        db, target, current.user_id, body.handle, expected_count=None
    )
