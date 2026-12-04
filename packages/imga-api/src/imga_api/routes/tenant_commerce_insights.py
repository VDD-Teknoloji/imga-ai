from __future__ import annotations

from datetime import date, datetime
from enum import IntEnum
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from imga_core.llm import AllKeysExhaustedError, LLMError
from imga_db.models import UserTenantRole
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.auth_deps import CurrentUser, bind_tenant, require_role
from imga_api.db_deps import get_app_session
from imga_api.services import commerce_insight_service as commerce
from imga_api.services.llm_credentials import NoCredentialsError

router = APIRouter(prefix="/tenants/me/insights/commerce", tags=["Insights"])
_Reader = Depends(
    require_role(UserTenantRole.TENANT_ADMIN, UserTenantRole.ANALYST, UserTenantRole.VIEWER)
)
_Writer = Depends(require_role(UserTenantRole.TENANT_ADMIN, UserTenantRole.ANALYST))
Session = Annotated[AsyncSession, Depends(get_app_session)]
Lens = Literal["returns", "sales"]


class Days(IntEnum):
    DAYS_30 = 30
    DAYS_90 = 90
    DAYS_180 = 180
    DAYS_365 = 365


class CommerceRequest(BaseModel):
    lens: Lens
    days: Days = Days.DAYS_90


class Period(BaseModel):
    start: datetime
    end: datetime


class KindCount(BaseModel):
    kind: str
    count: int


class CategoryCount(BaseModel):
    code: str
    count: int
    negative: int


class ChannelCount(BaseModel):
    channel: str
    count: int


class ProductCount(BaseModel):
    product: str
    count: int
    negative: int


class Stats(BaseModel):
    total: int
    negative: int
    previous_total: int
    with_product: int
    by_kind: list[KindCount]
    by_category: list[CategoryCount]
    by_channel: list[ChannelCount]
    by_product: list[ProductCount]


class Evidence(BaseModel):
    review_id: UUID
    quote: str
    channel: str | None
    date: date


class Finding(BaseModel):
    title: str
    description: str
    products: list[str]
    suggested_action: str
    effect: Literal["returns", "sales", "both"]
    priority: Literal["high", "medium", "low"]
    evidence: list[Evidence]


class CommerceReport(BaseModel):
    id: UUID
    generated_at: datetime
    period: Period
    review_count: int
    sample_count: int
    model_label: str
    summary: str
    findings: list[Finding]


class CommerceResponse(CommerceRequest):
    period: Period
    stats: Stats
    report: CommerceReport | None


def _tenant_id(current: CurrentUser) -> UUID:
    if current.active_tenant_id is None:
        raise HTTPException(400, "Aktif kurum gerekli.")
    return current.active_tenant_id


@router.get("", response_model=CommerceResponse)
async def get_commerce_insight(
    current: Annotated[CurrentUser, _Reader],
    session: Session,
    lens: Lens,
    days: Days = Days.DAYS_90,
) -> CommerceResponse:
    tenant_id = _tenant_id(current)
    async with session.begin():
        await bind_tenant(session, current)
        result = await commerce.get_latest(session, tenant_id, lens, days)
        return CommerceResponse.model_validate(result)


@router.post("", response_model=CommerceResponse, status_code=status.HTTP_201_CREATED)
async def generate_commerce_insight(
    body: CommerceRequest,
    current: Annotated[CurrentUser, _Writer],
    session: Session,
) -> CommerceResponse:
    tenant_id = _tenant_id(current)
    async with session.begin():
        await bind_tenant(session, current)
        try:
            result = await commerce.generate(
                session, tenant_id, current.user_id, body.lens, body.days
            )
        except commerce.InsufficientDataError:
            error = HTTPException(400, {"code": "insufficient_data"})
        except NoCredentialsError:
            error = HTTPException(412, {"code": "llm_key_missing"})
        except commerce.InsightInvalidError:
            error = HTTPException(502, {"code": "insight_invalid"})
        except (AllKeysExhaustedError, LLMError):
            error = HTTPException(503, {"code": "llm_unavailable"})
        else:
            return CommerceResponse.model_validate(result)
    raise error
