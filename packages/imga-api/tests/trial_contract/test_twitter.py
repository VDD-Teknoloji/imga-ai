"""Protected demo adapters must use the same Twitter services as the SaaS."""

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from imga_api.db_deps import get_admin_session
from imga_api.routes import public_trial_twitter as adapter
from imga_api.routes.public_trial import router
from imga_api.services import x_budget
from imga_api.services.llm_credentials import NoCredentialsError
from imga_api.services.trial_analysis_service import TRIAL_TENANT_ID
from imga_api.services.twitter_brand_service import (
    BrandPlanError,
    BrandSearchPlan,
    RelevanceLabel,
    RelevanceVerdict,
)
from imga_api.services.twitter_import import TwitterFetchResult, TwitterTweet, build_search_query
from imga_api.services.x_api import TwitterFetchError, XApi
from imga_api.settings import Settings

KEY = "local-twitter-contract-key"
HEADERS = {"Authorization": f"Bearer {KEY}"}
BODY = {
    "brand": "Karaca",
    "term": "karaca, karaca home, -cem karaca",
    "handle": "@karacaonline",
    "count": 10,
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    app = FastAPI()
    redis = fakeredis.aioredis.FakeRedis()
    monkeypatch.setattr(x_budget, "get_redis_client", lambda: redis)
    app.state.settings = SimpleNamespace(
        imga_api_trial_key=KEY,
        x_api_bearer_token="stub-provider-key",
        x_trial_daily_read_limit=2000,
        x_trial_period_days=7,
    )
    app.include_router(router)
    app.dependency_overrides[get_admin_session] = lambda: AsyncMock()
    with TestClient(app) as value:
        yield value


@pytest.mark.parametrize("action", ["plan", "preview", "fetch"])
def test_all_twitter_adapters_require_bearer(client: TestClient, action: str) -> None:
    assert client.post(f"/public/trial/twitter/{action}", json=BODY).status_code == 401


def test_preview_matches_shared_query_builder(client: TestClient) -> None:
    result = client.post("/public/trial/twitter/preview", headers=HEADERS, json=BODY)
    assert result.status_code == 200
    assert result.json()["query_preview"] == build_search_query(BODY["term"], "karacaonline")
    assert (
        client.post(
            "/public/trial/twitter/preview", headers=HEADERS, json={**BODY, "term": "-exclude"}
        ).status_code
        == 422
    )


def test_plan_uses_fixed_trial_tenant(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    planner = AsyncMock(
        return_value=BrandSearchPlan(
            "Karaca", "Homeware brand", ["karaca home"], ["cem karaca"], "karacaonline", True
        )
    )
    monkeypatch.setattr(adapter, "plan_brand_search", planner)
    result = client.post(
        "/public/trial/twitter/plan",
        headers=HEADERS,
        json={**BODY, "tenant_id": "caller-controlled"},
    )
    assert result.status_code == 200
    assert planner.call_args.args[1] == TRIAL_TENANT_ID
    assert planner.call_args.kwargs["actor_user_id"] is None
    assert planner.call_args.kwargs["trial_mode"] is True
    assert result.json()["plan_source"] == "llm"
    assert result.json()["bare_name_ambiguous"] is True
    assert "-cem karaca" in result.json()["term"]


@pytest.mark.parametrize(
    ("error", "invalid_status"),
    [
        (NoCredentialsError("missing"), 503),
        (BrandPlanError("api_error", "failed"), 502),
        (TimeoutError(), 502),
    ],
)
def test_plan_fallback_uses_sanitized_brand_and_supplied_handle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception, invalid_status: int
) -> None:
    monkeypatch.setattr(adapter, "plan_brand_search", AsyncMock(side_effect=error))
    brand = '--"Türk, Telekom"'
    result = client.post(
        "/public/trial/twitter/plan", headers=HEADERS, json={"brand": brand, "handle": " @destek "}
    )
    assert result.status_code == 200
    assert result.json() == {
        "brand": brand,
        "brand_summary": "",
        "include": ["Türk Telekom"],
        "exclude": [],
        "handle": "destek",
        "bare_name_ambiguous": False,
        "notes": None,
        "term": "Türk Telekom",
        "query_preview": build_search_query("Türk Telekom", "destek"),
        "plan_source": "fallback",
    }
    invalid = client.post("/public/trial/twitter/plan", headers=HEADERS, json={"brand": "--"})
    assert invalid.status_code == invalid_status


def test_fetch_applies_shared_relevance_and_returns_safe_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tweets = [
        TwitterTweet(
            "Ürün çok iyi",
            None,
            "https://x.com/PrivateAuthor/status/123",
            id="123",
            author_handle="PrivateAuthor",
            author_name="Private Name",
            author_id="123456",
            leading_mentions=["@karacaonline"],
            raw_text="@karacaonline Ürün çok iyi",
            like_count=2,
        ),
        TwitterTweet("Alakasız yorum", None, raw_text="@private_user Alakasız yorum"),
    ]

    async def partial_fetch(*, deadline: float, **kwargs: object) -> TwitterFetchResult:
        assert deadline - asyncio.get_running_loop().time() == pytest.approx(90, abs=1)
        return TwitterFetchResult(tweets, 20, 1, False, filtered_out=10, excluded_collab=8)

    fetcher = AsyncMock(side_effect=partial_fetch)
    judge = AsyncMock(
        return_value=RelevanceVerdict(
            [True, False], 1, 0, dropped=1, labels=["customer_voice", "other_entity"]
        )
    )
    monkeypatch.setattr(adapter, "fetch_tweets", fetcher)
    monkeypatch.setattr(adapter, "judge_tweet_relevance", judge)
    result = client.post("/public/trial/twitter/fetch", headers=HEADERS, json=BODY)
    assert result.status_code == 200, result.text
    assert fetcher.call_args.kwargs["max_pages"] == 20
    assert fetcher.call_args.kwargs["period_days"] == 7
    assert fetcher.call_args.kwargs["include_authors"] is False
    assert fetcher.call_args.kwargs["read_limit"] == 30
    assert fetcher.call_args.kwargs["count"] == 20
    assert fetcher.call_args.kwargs["strict_match"] is True
    assert fetcher.call_args.kwargs["exclude_handle"] == "karacaonline"
    assert judge.call_args.args[1] == TRIAL_TENANT_ID
    assert judge.call_args.kwargs["mode"] == "customer_voice"
    assert judge.call_args.kwargs["deadline"] == pytest.approx(
        fetcher.call_args.kwargs["deadline"] + 60, abs=1e-6
    )
    assert judge.call_args.kwargs["tweets"][0].startswith("@karacaonline")
    data = result.json()
    assert data["texts"] == ["Ürün çok iyi"]
    assert data["details"]["filtered_by_ai"] == 1
    assert data["details"]["kept"] == 1
    assert data["details"]["relevance_status"] == "judged"
    assert data["details"]["relevance_mode"] == "customer_voice"
    assert data["details"]["ai_check_skipped"] is False
    assert data["details"]["candidates"] == 2
    assert data["details"]["pages"] == 1
    assert data["details"]["period_days"] == 7
    assert data["details"]["exhausted"] is False
    assert data["details"]["unjudged"] == 0
    assert data["details"]["judge_breakdown"] == {"brand_content": 0, "other_entity": 1, "noise": 0}
    assert data["details"]["removed_samples"] == [
        {"reason": "other_entity", "text": "Alakasız yorum"}
    ]
    assert data["details"]["tweets"][0]["like_count"] == 2
    assert "raw_text" not in result.text and "author" not in result.text
    assert "x_post_state" not in result.text and "unresolved_reason" not in result.text
    assert "@private_user" not in result.text
    assert "PrivateAuthor" not in result.text and "Private Name" not in result.text
    assert data["details"]["tweets"][0]["url"] == "https://x.com/i/web/status/123"
    assert set(data["details"]["tweets"][0]) == {
        "text",
        "url",
        "created_at",
        "like_count",
        "retweet_count",
        "reply_count",
        "view_count",
    }
    assert (
        client.post(
            "/public/trial/twitter/fetch", headers=HEADERS, json={**BODY, "count": 101}
        ).status_code
        == 422
    )


@pytest.mark.parametrize("error", [NoCredentialsError("missing"), TimeoutError()])
def test_unavailable_judge_returns_no_candidates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(
        adapter,
        "fetch_tweets",
        AsyncMock(
            return_value=TwitterFetchResult([TwitterTweet("Marka yorumu", None)], 1, 1, True)
        ),
    )
    monkeypatch.setattr(adapter, "judge_tweet_relevance", AsyncMock(side_effect=error))
    result = client.post("/public/trial/twitter/fetch", headers=HEADERS, json=BODY)
    assert result.status_code == 200
    assert result.json()["texts"] == []
    details = result.json()["details"]
    assert details["tweets"] == details["removed_samples"] == []
    assert details["relevance_status"] == "unavailable"
    assert details["relevance_mode"] == "customer_voice"
    assert details["ai_check_skipped"] is True
    assert details["kept"] == details["filtered_by_ai"] == 0
    assert details["candidates"] == details["unjudged"] == 1


def test_fetch_drops_unjudged_and_spreads_removed_samples(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels: list[RelevanceLabel | None] = [
        *(["brand_content"] * 14),
        "other_entity",
        "noise",
        "noise",
        None,
        "customer_voice",
        None,
    ]
    tweets = [TwitterTweet(f"Yorum {i}", None) for i in range(len(labels))]
    monkeypatch.setattr(
        adapter, "fetch_tweets", AsyncMock(return_value=TwitterFetchResult(tweets, 20, 1, True))
    )
    verdict = RelevanceVerdict(
        [label == "customer_voice" for label in labels], 1, 0, dropped=17, labels=labels, unjudged=2
    )
    monkeypatch.setattr(adapter, "judge_tweet_relevance", AsyncMock(return_value=verdict))
    result = client.post("/public/trial/twitter/fetch", headers=HEADERS, json=BODY)
    assert result.status_code == 200
    assert result.json()["texts"] == ["Yorum 18"]
    details = result.json()["details"]
    assert details["relevance_status"] == "partial"
    assert details["ai_check_skipped"] is True
    assert details["candidates"] == 20
    assert details["unjudged"] == 2
    assert details["filtered_by_ai"] == 17
    assert details["judge_breakdown"] == {"brand_content": 14, "other_entity": 1, "noise": 2}
    samples = details["removed_samples"]
    assert len(samples) == 12
    assert {sample["reason"] for sample in samples} == {"brand_content", "other_entity", "noise"}
    for sample in samples:
        index = int(sample["text"].split()[-1])
        assert sample == {"text": tweets[index].text, "reason": labels[index]}


def test_fetch_keeps_original_order_and_caps_after_judging(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tweets = [TwitterTweet(f"Yorum {i}", None) for i in range(200)]
    labels: list[RelevanceLabel | None] = ["brand_content", *(["customer_voice"] * 199)]
    fetcher = AsyncMock(return_value=TwitterFetchResult(tweets, 200, 10, False))
    judge = AsyncMock(
        return_value=RelevanceVerdict([False] + [True] * 199, 8, 1, dropped=1, labels=labels)
    )
    monkeypatch.setattr(adapter, "fetch_tweets", fetcher)
    monkeypatch.setattr(adapter, "judge_tweet_relevance", judge)
    result = client.post(
        "/public/trial/twitter/fetch", headers=HEADERS, json={**BODY, "count": 100}
    )
    assert result.status_code == 200
    assert fetcher.call_args.kwargs["count"] == len(judge.call_args.kwargs["tweets"]) == 200
    assert result.json()["texts"] == [t.text for t in tweets[1:101]]
    details = result.json()["details"]
    assert details["relevance_status"] == "judged"
    assert details["ai_check_skipped"] is False
    assert details["kept"] == 100
    assert details["filtered_by_ai"] == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_fetch_without_judge_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    tweets = [] if enabled else [TwitterTweet("Marka yorumu", None)]
    fetcher = AsyncMock(return_value=TwitterFetchResult(tweets, len(tweets), 1, True))
    judge = AsyncMock()
    monkeypatch.setattr(adapter, "fetch_tweets", fetcher)
    monkeypatch.setattr(adapter, "judge_tweet_relevance", judge)
    result = client.post(
        "/public/trial/twitter/fetch", headers=HEADERS, json={**BODY, "relevance_check": enabled}
    )
    assert result.status_code == 200
    judge.assert_not_awaited()
    assert fetcher.call_args.kwargs["count"] == (20 if enabled else 10)
    assert fetcher.call_args.kwargs["strict_match"] is True
    assert result.json()["texts"] == [tweet.text for tweet in tweets]
    details = result.json()["details"]
    assert details["relevance_status"] == ("judged" if enabled else "disabled")
    assert details["relevance_mode"] == ("customer_voice" if enabled else "none")
    assert details["candidates"] == details["unjudged"] == details["filtered_by_ai"] == 0
    assert details["ai_check_skipped"] is False
    assert details["removed_samples"] == []


def test_trial_period_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    for value, expected in [("", 7), ("1", 1), ("30", 30)]:
        monkeypatch.setenv("IMGA_X_TRIAL_PERIOD_DAYS", value)
        assert Settings.from_env().x_trial_period_days == expected
    for invalid in ["0", "-1", "31", "1.5", "NaN"]:
        monkeypatch.setenv("IMGA_X_TRIAL_PERIOD_DAYS", invalid)
        with pytest.raises(ValueError):
            Settings.from_env()


@pytest.mark.parametrize(
    ("days", "endpoint"), [(1, "recent"), (7, "recent"), (8, "all"), (30, "all")]
)
def test_trial_search_window_and_author_free_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, days: int, endpoint: str
) -> None:
    client.app.state.settings.x_trial_period_days = days

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/" + endpoint)
        params = request.url.params
        assert ("start_time" in params) == (days != 7)
        assert "expansions" not in params and "user.fields" not in params
        assert "author_id" not in params["tweet.fields"]
        assert "in_reply_to_user_id" not in params["tweet.fields"]
        posts = [
            {"id": "123", "text": "@KaracaOnline Ürün çok iyi"},
            {"id": "456", "text": "@Baska Ürün çok iyi"},
        ]
        return httpx.Response(200, json={"meta": {}, "data": posts})

    monkeypatch.setattr(
        adapter, "XApi", lambda _: XApi("stub", transport=httpx.MockTransport(respond))
    )
    result = client.post(
        "/public/trial/twitter/fetch", headers=HEADERS, json={**BODY, "relevance_check": False}
    )
    assert result.status_code == 200
    details = result.json()["details"]
    assert type(details["period_days"]) is int and details["period_days"] == days
    assert result.json()["texts"] == ["Ürün çok iyi"]
    assert details["tweets"][0]["url"] == "https://x.com/i/web/status/123"
    assert "author" not in result.text and "leading_mentions" not in result.text


def test_unconfigured_trial_is_unavailable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.app.state.settings.x_api_bearer_token = None
    fetcher = AsyncMock()
    monkeypatch.setattr(adapter, "fetch_tweets", fetcher)
    result = client.post("/public/trial/twitter/fetch", headers=HEADERS, json=BODY)
    assert result.status_code == 503 and result.json()["detail"] == "twitter_unavailable"
    fetcher.assert_not_awaited()


@pytest.mark.parametrize(
    ("code", "detail"),
    [
        ("daily_limit_reached", "twitter_quota_reached"),
        ("budget_unavailable", "twitter_unavailable"),
    ],
)
@pytest.mark.parametrize("partial", [True, False])
def test_budget_errors_during_search(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, code: str, detail: str, partial: bool
) -> None:
    fetcher = AsyncMock()
    if partial:
        fetcher.return_value = TwitterFetchResult([], 10, 1, False, provider_error=code)
    else:
        fetcher.side_effect = TwitterFetchError(code)
    monkeypatch.setattr(adapter, "fetch_tweets", fetcher)
    result = client.post("/public/trial/twitter/fetch", headers=HEADERS, json=BODY)
    assert result.status_code == 503 and result.json()["detail"] == detail


def test_global_trial_budget_and_offline_refusal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes: list[int] = []
    client.app.state.settings.x_trial_daily_read_limit = 16

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/recent") and "start_time" not in request.url.params
        size = int(request.url.params["max_results"])
        sizes.append(size)
        posts = [{"id": str(i), "text": "örnek gönderi"} for i in range(size)]
        return httpx.Response(200, json={"meta": {"next_token": "more"}, "data": posts})

    monkeypatch.setattr(
        adapter, "XApi", lambda _: XApi("stub", transport=httpx.MockTransport(respond))
    )
    url = "/public/trial/twitter/fetch"
    first = client.post(
        url, headers=HEADERS, json={**BODY, "term": "örnek", "relevance_check": False}
    )
    assert first.status_code == 200
    assert first.json()["details"]["fetched_total"] == 10
    second = client.post(url, headers=HEADERS, json={**BODY, "term": "başka"})
    assert second.status_code == 503 and second.json()["detail"] == "twitter_quota_reached"
    broken = AsyncMock()
    broken.get.side_effect = ConnectionError()
    monkeypatch.setattr(x_budget, "get_redis_client", lambda: broken)
    failed = client.post(url, headers=HEADERS, json=BODY)
    assert failed.status_code == 503 and failed.json()["detail"] == "twitter_unavailable"
    assert sizes == [10]
