"""Marketing demo adapters over the application's Twitter services."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from itertools import zip_longest
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.db_deps import get_admin_session
from imga_api.services.llm_credentials import NoCredentialsError
from imga_api.services.trial_analysis_service import TRIAL_TENANT_ID
from imga_api.services.twitter_brand_service import (
    BrandPlanError,
    BrandSearchPlan,
    RelevanceLabel,
    compose_term,
    judge_tweet_relevance,
    normalize_handle,
    plan_brand_search,
    sanitize_term,
)
from imga_api.services.twitter_import import (
    TwitterTweet,
    build_search_query,
    fetch_tweets,
    parse_search_terms,
    read_bound,
)
from imga_api.services.x_api import TwitterFetchError, XApi
from imga_api.services.x_budget import BudgetError, ReadBudget

router = APIRouter(prefix="/twitter")


class PlanInput(BaseModel):
    brand: str = Field(min_length=2, max_length=120)
    handle: str | None = Field(default=None, max_length=50)


class SearchInput(PlanInput):
    term: str = Field(min_length=2, max_length=400)
    count: int = Field(default=100, ge=10, le=100)
    brand_summary: str | None = Field(default=None, max_length=1000)
    relevance_check: bool = True


async def bind_trial(session: AsyncSession) -> None:
    await session.execute(
        text("SELECT set_config('app.current_tenant_id', :tenant, true)"),
        {"tenant": str(TRIAL_TENANT_ID)},
    )


@router.post("/plan")
async def plan(
    body: PlanInput, session: Annotated[AsyncSession, Depends(get_admin_session)]
) -> dict[str, Any]:
    await bind_trial(session)
    brand = body.brand.strip()
    source = "llm"
    try:
        async with asyncio.timeout(60):
            result = await plan_brand_search(
                session,
                TRIAL_TENANT_ID,
                brand=brand,
                handle=body.handle,
                actor_user_id=None,
                trial_mode=True,
            )
    except (NoCredentialsError, BrandPlanError, TimeoutError) as exc:
        term = sanitize_term(brand)
        if term is None:
            if isinstance(exc, NoCredentialsError):
                raise HTTPException(503, "planning_unavailable") from exc
            raise HTTPException(502, "planning_failed") from exc
        result = BrandSearchPlan(
            brand=brand,
            brand_summary="",
            include=[term],
            exclude=[],
            handle=normalize_handle(body.handle),
            bare_name_ambiguous=False,
        )
        source = "fallback"
    term = compose_term(result.include, result.exclude)
    return {
        **asdict(result),
        "plan_source": source,
        "term": term,
        "query_preview": build_search_query(term, result.handle),
    }


@router.post("/preview")
async def preview(body: SearchInput) -> dict[str, str]:
    terms = parse_search_terms(body.term)
    if not terms.positive:
        raise HTTPException(422, "invalid_terms")
    return {"query_preview": build_search_query(body.term, normalize_handle(body.handle))}


def _select_tweets(
    tweets: list[TwitterTweet], labels: list[RelevanceLabel | None] | None, count: int
) -> tuple[list[TwitterTweet], dict[str, object]]:
    removed: dict[str, list[str]] = {"brand_content": [], "other_entity": [], "noise": []}
    unjudged = 0
    if labels is None:
        kept = tweets[:count]
        status = "disabled"
    else:
        kept = []
        for tweet, label in zip(tweets, labels, strict=True):
            if label is None:
                unjudged += 1
            elif label == "customer_voice":
                if len(kept) < count:
                    kept.append(tweet)
            else:
                removed[label].append(tweet.text)
        if unjudged == 0:
            status = "judged"
        elif unjudged == len(tweets):
            status = "unavailable"
        else:
            status = "partial"

    samples = []
    for row in zip_longest(*removed.values()):
        for reason, excerpt in zip(removed, row, strict=True):
            if excerpt is not None:
                samples.append({"text": excerpt, "reason": reason})
        if len(samples) >= 12:
            break
    breakdown = {reason: len(texts) for reason, texts in removed.items()}
    return kept, {
        "relevance_status": status,
        "relevance_mode": "none" if labels is None else "customer_voice",
        "candidates": 0 if labels is None else len(labels),
        "unjudged": unjudged,
        "judge_breakdown": breakdown,
        "removed_samples": samples[:12],
        "filtered_by_ai": sum(breakdown.values()),
        "ai_check_skipped": status in ("unavailable", "partial"),
        "kept": len(kept),
    }


def _budget_error(code: str) -> HTTPException:
    detail = "twitter_quota_reached" if code == "daily_limit_reached" else "twitter_unavailable"
    return HTTPException(503, detail)


@router.post("/fetch")
async def fetch(
    body: SearchInput,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_admin_session)],
) -> dict[str, Any]:
    settings = request.app.state.settings
    key = settings.x_api_bearer_token
    if not key:
        raise HTTPException(503, "twitter_unavailable")
    terms = parse_search_terms(body.term)
    if not terms.positive:
        raise HTTPException(422, "invalid_terms")
    handle = normalize_handle(body.handle)
    await bind_trial(session)
    start = asyncio.get_running_loop().time()
    deadline = start + 150
    budget = ReadBudget(settings.x_trial_daily_read_limit)
    period_days = settings.x_trial_period_days
    try:
        async with asyncio.timeout_at(deadline):
            await budget.require_available()
            result = await fetch_tweets(
                provider=XApi(key),
                period_days=period_days,
                include_authors=False,
                budget=budget,
                read_limit=read_bound(body.count),
                term=body.term,
                count=min(200, 2 * body.count) if body.relevance_check else body.count,
                exclude_handle=handle,
                max_pages=20,
                strict_match=True,
                deadline=start + 90,
            )
            if result.provider_error in ("budget_unavailable", "daily_limit_reached"):
                raise _budget_error(result.provider_error)
    except BudgetError as exc:
        raise _budget_error(exc.code) from exc
    except TwitterFetchError as exc:
        if exc.code in ("budget_unavailable", "daily_limit_reached"):
            raise _budget_error(exc.code) from exc
        raise HTTPException(502, "twitter_failed") from exc
    except TimeoutError as exc:
        raise HTTPException(504, "twitter_timeout") from exc

    labels: list[RelevanceLabel | None] | None = None
    if body.relevance_check:
        labels = []
        if result.tweets:
            try:
                async with asyncio.timeout_at(deadline):
                    verdict = await judge_tweet_relevance(
                        session,
                        TRIAL_TENANT_ID,
                        brand=body.brand,
                        brand_summary=body.brand_summary,
                        include=list(terms.positive),
                        exclude=list(terms.negative),
                        handle=handle,
                        tweets=[tweet.raw_text or tweet.text for tweet in result.tweets],
                        actor_user_id=None,
                        mode="customer_voice",
                        deadline=deadline,
                    )
                labels = verdict.labels
            except (NoCredentialsError, TimeoutError):
                labels = [None] * len(result.tweets)
    kept, relevance = _select_tweets(result.tweets, labels, body.count)
    return {
        "texts": [tweet.text for tweet in kept],
        "details": {
            "brand": body.brand,
            "brand_summary": body.brand_summary,
            "term": body.term,
            "handle": handle,
            "query": build_search_query(body.term, handle),
            "requested": body.count,
            "period_days": period_days,
            "fetched_total": result.fetched_total,
            "pages": result.pages,
            "filtered_out": result.filtered_out,
            "excluded_collab": result.excluded_collab,
            "relevance_check": body.relevance_check,
            **relevance,
            "exhausted": result.exhausted,
            "oldest_tweet_at": result.oldest_tweet_at,
            "newest_tweet_at": result.newest_tweet_at,
            # Public previews never include the author's handle, even in the URL.
            "tweets": [
                {
                    "text": tweet.text,
                    "url": f"https://x.com/i/web/status/{tweet.id}" if tweet.id else None,
                    "created_at": tweet.created_at,
                    "like_count": tweet.like_count,
                    "retweet_count": tweet.retweet_count,
                    "reply_count": tweet.reply_count,
                    "view_count": tweet.view_count,
                }
                for tweet in kept
            ],
        },
    }
