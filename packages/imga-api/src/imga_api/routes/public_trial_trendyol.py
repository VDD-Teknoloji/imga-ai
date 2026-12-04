from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from imga_api.routes.public_trial import _require_trial_api_key
from imga_api.routes.trendyol_common import (
    CredentialsInput,
    ErrorBody,
    FetchedCounts,
    FetchKinds,
    TrendyolRoute,
    default_kinds,
)
from imga_api.services.trendyol_connector import fetch_trendyol, interactive_slot

router = APIRouter(
    prefix="/public/trial/trendyol",
    tags=["Public Trial"],
    dependencies=[Depends(_require_trial_api_key)],
    route_class=TrendyolRoute,
    responses={422: {"model": ErrorBody}},
)


class TrialFetchRequest(CredentialsInput):
    kinds: FetchKinds = Field(default_factory=default_kinds)
    lookback_days: int = Field(default=30, ge=1, le=90)
    max_items: int = Field(default=100, ge=1, le=100)


class TrialDetail(BaseModel):
    text: str
    kind: str
    product: str | None
    date: datetime | None
    url: str | None


class TrialFetchResponse(BaseModel):
    texts: list[str]
    details: list[TrialDetail]
    counts: FetchedCounts
    truncated: bool


@router.post("/fetch")
async def fetch_trial(body: TrialFetchRequest) -> TrialFetchResponse:
    with interactive_slot():
        result = await fetch_trendyol(
            body.credentials(),
            list(dict.fromkeys(body.kinds)),
            body.lookback_days,
            max_items=body.max_items,
        )
    return TrialFetchResponse(
        texts=[record.text for record in result.records],
        details=[
            TrialDetail(
                text=record.text,
                kind=record.kind,
                product=record.product,
                date=record.occurred_at,
                url=record.url,
            )
            for record in result.records
        ],
        counts=FetchedCounts.model_validate(result.counts),
        truncated=result.truncated or result.partial,
    )
