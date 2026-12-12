from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.routing import APIRoute
from pydantic import AliasPath, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, get_settings, require_super_admin
from imga_api.db_deps import get_admin_session
from imga_api.routes.trendyol_common import ErrorBody
from imga_api.services import digital_audit_service as audits
from imga_api.services.audit_runner_client import (
    ARTIFACT_KINDS,
    RunnerActivity,
    RunnerArtifact,
    RunnerUsage,
    sanitize_filename,
)
from imga_api.services.audit_service import AuditService
from imga_api.settings import Settings

_ERROR_STATUS = {
    "invalid_url": 422,
    "invalid_competitors": 422,
    "invalid_notes": 422,
    "audit_runner_unconfigured": 503,
    "queue_full": 409,
    "audit_active": 409,
    "not_found": 404,
}


class DigitalAuditRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await handler(request)
            except audits.AuditError as exc:
                return JSONResponse({"code": exc.code}, status_code=_ERROR_STATUS[exc.code])
            except RequestValidationError as exc:
                code = "invalid_request"
                for error in exc.errors():
                    loc = error["loc"]
                    if (
                        len(loc) >= 2
                        and loc[0] == "body"
                        and loc[1]
                        in (
                            "url",
                            "competitors",
                            "notes",
                        )
                    ):
                        code = f"invalid_{loc[1]}"
                        break
                return JSONResponse({"code": code}, status_code=422)
            except HTTPException as exc:
                if exc.status_code == 401 and exc.detail == "missing access token":
                    raise HTTPException(403, "super admin required") from None
                raise

        return handle


router = APIRouter(
    prefix="/admin/digital-audits",
    tags=["Admin: Digital Audits"],
    route_class=DigitalAuditRoute,
    responses={422: {"model": ErrorBody}},
)
Admin = Annotated[CurrentUser, Depends(require_super_admin)]
Session = Annotated[AsyncSession, Depends(get_admin_session)]
Config = Annotated[Settings, Depends(get_settings)]


class AuditQuality(BaseModel):
    key: Literal["standard", "high"]
    model: str
    max_budget_usd: float


class AuditConfig(BaseModel):
    enabled: bool
    qualities: list[AuditQuality]
    max_minutes: int
    max_competitors: int


class AuditSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    created_by_user_id: UUID | None
    created_by_email: str | None = Field(
        default=None, validation_alias=AliasPath("created_by", "email")
    )
    target_url: str
    target_host: str
    competitors: list[str]
    notes: str
    mode: Literal["full", "quick"]
    quality: Literal["standard", "high"]
    model: str
    language: Literal["tr", "en"]
    status: Literal["queued", "running", "succeeded", "failed", "cancelled"]
    cancel_requested: bool
    phase: str | None
    usage: RunnerUsage
    summary: str | None
    error_code: str | None
    error_message: str | None
    artifacts: list[RunnerArtifact]
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AuditDetail(AuditSummary):
    activity: list[RunnerActivity]


class AuditList(BaseModel):
    items: list[AuditSummary]


async def _log(db: AsyncSession, action: str, audit_id: UUID, current: CurrentUser) -> None:
    await AuditService(db).log(
        action=f"digital_audit.{action}",
        resource_type="digital_audit",
        resource_id=audit_id,
        actor_user_id=current.user_id,
    )


@router.get("/config")
async def audit_config(current: Admin, settings: Config) -> AuditConfig:
    return AuditConfig(
        enabled=bool(settings.audit_runner_url),
        qualities=[
            AuditQuality(
                key="standard",
                model=settings.audit_model_standard,
                max_budget_usd=settings.audit_max_budget_usd_standard,
            ),
            AuditQuality(
                key="high",
                model=settings.audit_model_high,
                max_budget_usd=settings.audit_max_budget_usd_high,
            ),
        ],
        max_minutes=settings.audit_max_minutes,
        max_competitors=audits.MAX_COMPETITORS,
    )


@router.post("", status_code=201)
async def create_audit(
    body: audits.AuditCreate, current: Admin, db: Session, settings: Config
) -> AuditDetail:
    row = await audits.create(db, current.user_id, body, settings=settings)
    await _log(db, "create", row.id, current)
    return AuditDetail.model_validate(row)


@router.get("")
async def list_audits(
    current: Admin, db: Session, limit: Annotated[int, Query(ge=1, le=50)] = 50
) -> AuditList:
    return AuditList(
        items=[AuditSummary.model_validate(r) for r in await audits.list_audits(db, limit)]
    )


@router.get("/{audit_id}")
async def get_audit(audit_id: UUID, current: Admin, db: Session) -> AuditDetail:
    return AuditDetail.model_validate(await audits.get(db, audit_id))


@router.post("/{audit_id}/cancel", status_code=202)
async def cancel_audit(audit_id: UUID, current: Admin, db: Session) -> AuditDetail:
    row = await audits.request_cancel(db, audit_id)
    await _log(db, "cancel", audit_id, current)
    return AuditDetail.model_validate(row)


@router.delete("/{audit_id}", status_code=204)
async def delete_audit(audit_id: UUID, current: Admin, db: Session, settings: Config) -> Response:
    await _log(db, "delete", audit_id, current)
    try:
        await audits.delete(db, audit_id, settings=settings)
    except audits.AuditError:
        await db.rollback()
        raise
    return Response(status_code=204)


@router.get(
    "/{audit_id}/files/{name}",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            }
        }
    },
)
async def download_file(
    audit_id: UUID, name: str, current: Admin, db: Session, settings: Config
) -> FileResponse:
    if name not in ARTIFACT_KINDS:
        raise audits.AuditError("not_found")
    row = await audits.get(db, audit_id)
    artifact = next((a for a in row.artifacts if a.get("name") == name), None)
    path = settings.audits_dir / str(row.id) / name
    if artifact is None or path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        raise audits.AuditError("not_found")
    fallback = {
        "deck.html": f"dijital-denetim-{row.target_host}.html",
        "evidence.md": "kanit-defteri.md",
        "brief.md": "gorusme-brifi.md",
    }
    filename = sanitize_filename(artifact.get("filename"), name) or fallback[name]
    return FileResponse(
        path,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox; default-src 'none'",
            "Cache-Control": "no-store",
        },
    )
