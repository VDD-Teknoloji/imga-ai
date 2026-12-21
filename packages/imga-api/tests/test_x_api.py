from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from imga_api.services import x_api
from imga_api.services.x_api import SearchPage, SearchProvider, TwitterFetchError, XApi


@pytest.fixture(autouse=True)
def reset_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(x_api, "_field_style", "tweet")
    monkeypatch.setattr(x_api, "_next_archive_request", 0.0)


async def _search(
    respond: Callable[[httpx.Request], httpx.Response],
    *,
    query: str = '"marka" lang:tr -is:retweet',
    days: int = 1,
    page_size: int = 20,
    read_limit: int = 90,
    token: str = "fixture-value",
    include_authors: bool = True,
) -> list[SearchPage]:
    provider: SearchProvider = XApi(token, transport=httpx.MockTransport(respond))
    return [
        page
        async for page in provider.search(
            query=query,
            period_days=days,
            start_time=datetime.now(UTC) - timedelta(days=days),
            read_limit=read_limit,
            page_size=page_size,
            include_authors=include_authors,
        )
    ]


@pytest.mark.parametrize(("days", "endpoint"), [(7, "recent"), (8, "all"), (1, "recent")])
async def test_period_selects_endpoint_and_stable_start(days: int, endpoint: str) -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path.endswith("/" + endpoint)
        if days == 7:
            assert "start_time" not in request.url.params
        else:
            assert request.url.params["start_time"] == "2020-01-01T00:00:00Z"
        meta = {"next_token": "more"} if calls == 1 else {}
        return httpx.Response(200, json={"meta": meta})

    provider = XApi("stub", transport=httpx.MockTransport(respond))
    async for page in provider.search(
        query="marka", period_days=days, start_time=start, read_limit=30, page_size=10
    ):
        assert page.endpoint == endpoint
    assert calls == 2


async def test_empty_page_does_not_end_pagination() -> None:
    requests: list[dict[str, str]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.host == "api.x.com"
        assert request.url.path == "/2/tweets/search/recent"
        assert request.headers["Authorization"] == "Bearer fixture-value"
        params = dict(request.url.params)
        requests.append(params)
        assert params["max_results"] == "100"
        assert params["sort_order"] == "recency"
        assert params["start_time"].endswith("Z")
        assert params["expansions"] == "author_id"
        assert "in_reply_to_user_id" not in params["tweet.fields"]
        assert params["user.fields"] == "id,username,name"
        assert "post.fields" not in params
        assert "note_tweet" in params["tweet.fields"]
        assert "referenced_tweets" in params["tweet.fields"]
        if len(requests) == 1:
            return httpx.Response(200, json={"meta": {"result_count": 0, "next_token": "page2"}})
        assert params == {**requests[0], "next_token": "page2"}
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "123",
                        "text": "short",
                        "note_tweet": {"text": "@Foo @Bar\nmarka hakkındaki yorum"},
                        "author_id": "7",
                        "lang": "tr",
                        "created_at": "2026-01-01T00:00:00.000Z",
                        "referenced_tweets": [{"type": "replied_to", "id": "42"}],
                        "public_metrics": {
                            "retweet_count": 2,
                            "like_count": 3,
                            "reply_count": 0,
                            "impression_count": 100,
                        },
                    },
                    {"id": "456", "referenced_tweets": [{"type": "retweeted"}]},
                ],
                "includes": {
                    "users": [
                        {"id": "7", "username": "Test_User", "name": "Example"},
                    ]
                },
                "meta": {"result_count": 2},
            },
        )

    first, last = await _search(respond, page_size=500, read_limit=300)
    assert not first.exhausted and not first.posts
    assert last.exhausted and not last.bound_reached
    assert last.provider == "x_api_v2" and last.endpoint == "recent"
    assert last.author_ids == {"7"}
    post, repost = last.posts
    assert post.text == "@Foo @Bar\nmarka hakkındaki yorum"
    assert post.leading_mentions == ["@Foo", "@Bar"]
    assert post.in_reply_to == "Foo" and not post.is_retweet
    assert post.lang == "tr" and post.id == "123"
    assert post.created_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert post.author_id == "7" and post.author_name == "Example"
    assert post.author_handle == "Test_User"
    assert post.url == "https://x.com/Test_User/status/123"
    assert (post.like_count, post.reply_count, post.retweet_count, post.view_count) == (
        3,
        0,
        2,
        100,
    )
    assert repost.is_retweet and repost.author_handle is None
    assert repost.url == "https://x.com/i/web/status/456"


async def test_post_without_includes_gets_reply_target_from_text() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert "expansions" not in request.url.params
        assert "user.fields" not in request.url.params
        return httpx.Response(
            200,
            json={
                "data": [{"id": "123", "text": "@Destek @Birim Paketim gelmedi"}],
                "meta": {"result_count": 1},
            },
        )

    [page] = await _search(respond, include_authors=False)
    [post] = page.posts
    assert not page.author_ids
    assert post.author_id is post.author_handle is post.author_name is None
    assert post.url == "https://x.com/i/web/status/123"
    assert post.in_reply_to == "Destek"
    assert post.leading_mentions == ["@Destek", "@Birim"]
    assert x_api.clean_tweet_text(post.text) == "Paketim gelmedi"


@pytest.mark.parametrize(
    "raw",
    [
        "@marka 'dan aldığım ürün eksik",
        "@marka dan aldığım ürün eksik",
        "@a @b @c ile ortak çalışıyoruz",
        "@marka üzerinden aldığım ürünü iade ettim",
        "@marka tarafından gönderildi",
        "@marka ‘a soruyorum",
        "@marka ’nın ürünü",
        "@marka `den aldım",
        "@marka  İLE,\nortak çalışma https://example.org/1",
        "@marka İÇİN… önerilerim var",
        "@marka YÜZÜNDEN! geç kaldım",
        "@marka aracılığı ile aldığım ürün",
        "@banka kuruluşu @marka iade almıyor",
        "@marka ; ödemelerde puan kullanılamıyor",
        "@marka , siparişim nerede",
    ],
)
def test_bound_mentions_stay_in_the_text(raw: str) -> None:
    assert x_api.clean_tweet_text(raw) == " ".join(x_api._URL_RE.sub("", raw).split())
    assert x_api.clean_tweet_text(raw).startswith(raw.split()[0])
    assert x_api.leading_mentions(raw) == []


@pytest.mark.parametrize(
    ("raw", "mentions", "body"),
    [
        ("@marka siparişim gelmedi", ["@marka"], "siparişim gelmedi"),
        ("@marka @kargo ürün nerede", ["@marka", "@kargo"], "ürün nerede"),
        ("@marka iletişim  sorunu https://example.org/1", ["@marka"], "iletişim sorunu"),
    ],
)
def test_normal_replies_are_still_stripped(raw: str, mentions: list[str], body: str) -> None:
    assert x_api.clean_tweet_text(raw) == body
    assert x_api.leading_mentions(raw) == mentions
    assert x_api.repaired_tweet_text(body, mentions) is None


async def test_reply_target_survives_bound_mention_without_expansions() -> None:
    raw = "@Marka 'dan aldığım ürün kusurlu"
    [page] = await _search(
        lambda _: httpx.Response(200, json={"data": [{"id": "7", "text": raw}], "meta": {}}),
        include_authors=False,
    )
    [post] = page.posts
    assert post.in_reply_to == "Marka"
    assert post.leading_mentions == [] and x_api.clean_tweet_text(post.text) == raw


def test_repair_requires_a_bound_word_and_a_valid_mention_list() -> None:
    body = "tarafından gönderildi"
    assert x_api.repaired_tweet_text(body, ["@a", "@b"]) == f"@a @b {body}"
    for invalid in (None, "@a", [], [""], ["@a", 5], ["@a extra"]):
        assert x_api.repaired_tweet_text(body, invalid) is None
    assert x_api.repaired_tweet_text("@a " + body, ["@a"]) is None


@pytest.mark.parametrize("include_authors", [True, False])
async def test_fields_fallback_is_sticky_across_clients(include_authors: bool) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        params = request.url.params
        style = "tweet" if calls == 1 else "post"
        fields = params[f"{style}.fields"].split(",")
        assert "in_reply_to_user_id" not in fields
        if include_authors:
            assert "author_id" in fields
            assert params["expansions"] == "author_id"
            assert params["user.fields"] == "id,username,name"
        else:
            assert "author_id" not in fields
            assert "expansions" not in params and "user.fields" not in params
        if calls == 1:
            assert "tweet.fields" in params
            return httpx.Response(400, json={"errors": [{"parameters": {"tweet.fields": []}}]})
        assert "tweet.fields" not in params
        assert "note_post" in params["post.fields"]
        assert "referenced_posts" in params["post.fields"]
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "99",
                        "text": "short",
                        "note_post": {"text": "full"},
                        "referenced_posts": [{"type": "reposted"}],
                        "public_metrics": {"repost_count": 4},
                    }
                ],
                "meta": {"result_count": 1},
            },
        )

    for _ in range(2):
        [page] = await _search(respond, include_authors=include_authors)
        [post] = page.posts
        assert post.is_retweet and post.text == "full" and post.retweet_count == 4
    assert calls == 3


@pytest.mark.parametrize(("reason", "expected"), [("tweet.fields", 2), ("query", 1)])
async def test_field_fallback_only_once_and_only_for_fields(reason: str, expected: int) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"errors": [{"parameter": reason}]})

    with pytest.raises(TwitterFetchError, match="fetch_failed"):
        await _search(respond)
    assert calls == expected and x_api._field_style == "tweet"


async def test_archive_rate_includes_retries_and_pagination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    elapsed = 1.0
    times: list[float] = []
    requests: list[httpx.URL] = []

    async def sleep(delay: float) -> None:
        nonlocal elapsed
        elapsed += delay

    monkeypatch.setattr(x_api, "monotonic", lambda: elapsed)
    monkeypatch.setattr(x_api.asyncio, "sleep", sleep)

    def respond(request: httpx.Request) -> httpx.Response:
        times.append(elapsed)
        requests.append(request.url)
        assert request.headers["Authorization"] == "Bearer fixture-value"
        assert request.url.path == "/2/tweets/search/all"
        assert request.url.params["max_results"] == "500"
        if len(times) == 1:
            return httpx.Response(200, json={"meta": {"next_token": "more"}})
        assert request.url.params["next_token"] == "more"
        if len(times) < 4:
            return httpx.Response(503)
        return httpx.Response(200, json={"meta": {"result_count": 0}})

    pages = await _search(respond, days=30, page_size=999, read_limit=3000, query="x" * 1024)
    assert len(pages) == 2 and pages[-1].endpoint == "all"
    assert times == [1.0, 2.0, 3.0, 4.0]
    assert requests[1] == requests[2] == requests[3]


@pytest.mark.parametrize(
    ("status", "problem", "code", "attempts"),
    [
        (401, "", "token_rejected", 1),
        (429, "", "rate_limited", 1),
        (403, "credits-depleted", "credits_exhausted", 1),
        (429, "spend-cap-reached", "credits_exhausted", 1),
        (403, "", "access_denied", 1),
        (400, "client-forbidden", "access_denied", 1),
        (400, "not enrolled", "access_denied", 1),
        (503, "usage-capped", "access_denied", 1),
        (500, "", "fetch_failed", 3),
        (200, "", "fetch_failed", 1),
    ],
)
async def test_errors(
    status: int, problem: str, code: str, attempts: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    delay = AsyncMock()
    monkeypatch.setattr(x_api.asyncio, "sleep", delay)
    reset = int(datetime.now(UTC).timestamp()) + 120

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            status,
            json={
                "type": f"https://api.x.com/problems/{problem}",
                "errors": [{"code": 89}],
                "detail": "not-for-display",
            },
            headers={"x-rate-limit-reset": str(reset), "retry-after": "10"},
        )

    with pytest.raises(TwitterFetchError) as error:
        await _search(respond)
    assert error.value.code == code and str(error.value) == code
    assert calls == attempts and delay.await_count == attempts - 1
    if code == "rate_limited":
        assert error.value.retry_at == datetime.fromtimestamp(reset, UTC)


async def test_retry_after_without_reset_and_transport_error() -> None:
    def limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "15"})

    start = datetime.now(UTC)
    with pytest.raises(TwitterFetchError, match="rate_limited") as error:
        await _search(limited)
    assert error.value.retry_at is not None
    assert (
        start + timedelta(seconds=15)
        <= error.value.retry_at
        <= datetime.now(UTC) + timedelta(seconds=15)
    )

    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("not-for-display")

    with pytest.raises(TwitterFetchError, match=r"^fetch_failed$"):
        await _search(offline)


async def test_validation_before_sending() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("unexpected request")

    with pytest.raises(TwitterFetchError, match="token_missing"):
        await _search(unexpected, token=" ")
    with pytest.raises(TwitterFetchError, match="query_too_long"):
        await _search(unexpected, query="x" * 513)
    with pytest.raises(TwitterFetchError, match="query_too_long"):
        await _search(unexpected, days=8, query="x" * 1025)


@pytest.mark.parametrize("last_size", [10, 13])
async def test_read_budget_never_rounds_up(last_size: int) -> None:
    sizes = []

    def respond(request: httpx.Request) -> httpx.Response:
        sizes.append(int(request.url.params["max_results"]))
        count = 17 if len(sizes) == 1 else last_size
        return httpx.Response(
            200,
            json={
                "data": [{"id": str(i)} for i in range(count)],
                "meta": {"next_token": str(len(sizes)), "result_count": count},
            },
        )

    pages = await _search(respond, read_limit=30)
    assert sizes == [20, 13]
    assert pages[-1].bound_reached and not pages[-1].exhausted
    assert sum(len(page.posts) for page in pages) <= 30
