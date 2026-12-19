from __future__ import annotations

import httpx
import pytest

from imga_api.services import x_oembed
from imga_api.services.x_oembed import Author, EmbedError, XEmbed

_EMBED = {
    "author_url": "https://x.com/Mixed_3",
    "author_name": "Gönderi Yazarı",
    "html": (
        '<p>@outside text</p><blockquote class="twitter-tweet">'
        '<p lang="tr"><a href="https://x.com/one">&#64;One</a>&nbsp;'
        '<a href="https://x.com/two">@Two</a><br>Merhaba &amp; iyi günler @later</p>'
        "<p>@second text</p> &mdash; Gönderi Yazarı</blockquote>"
    ),
}


@pytest.fixture(autouse=True)
def fake_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    elapsed = 0

    async def sleep(seconds: float) -> None:
        nonlocal elapsed
        elapsed += round(seconds * 1_000_000_000)

    monkeypatch.setattr(x_oembed, "_next_request_ns", 0)
    monkeypatch.setattr(x_oembed, "monotonic_ns", lambda: elapsed)
    monkeypatch.setattr(x_oembed.asyncio, "sleep", sleep)


async def test_resolve_uses_public_endpoint_and_first_paragraph_only() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "authorization" not in request.headers
        assert request.url.scheme == "https" and request.url.host == "publish.x.com"
        assert request.url.path == "/oembed"
        assert dict(request.url.params) == {
            "url": "https://twitter.com/i/status/123",
            "omit_script": "1",
        }
        assert set(request.extensions["timeout"].values()) == {10.0}
        return httpx.Response(200, json=_EMBED)

    author = await XEmbed(httpx.MockTransport(respond)).resolve("123")
    assert author == Author("Mixed_3", "Gönderi Yazarı", ["@One", "@Two"])


async def test_rate_limit_shared_by_clients_and_retries() -> None:
    times: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        times.append(x_oembed.monotonic_ns())
        if len(times) % 3:
            return httpx.Response(503)
        if len(times) == 3:
            return httpx.Response(
                200,
                json={
                    "author_url": "https://twitter.com/Handle/",
                    "html": "<blockquote><p>Metin @son</p></blockquote>",
                },
            )
        return httpx.Response(404)

    async with XEmbed(httpx.MockTransport(respond)) as client:
        assert await client.resolve("123") == Author("Handle", None, [])
        assert await client.resolve("456") == "not_found"
    assert await XEmbed(httpx.MockTransport(respond)).resolve("789") == "not_found"
    assert times == [200_000_000 * index for index in range(9)]


@pytest.mark.parametrize(
    ("status", "attempts"), [(404, 1), (429, 1), (403, 1), (500, 3), (502, 3), (200, 1)]
)
async def test_non_json_and_retry_handling(status: int, attempts: int) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="not json")

    client = XEmbed(httpx.MockTransport(respond))
    if status == 404:
        assert await client.resolve("123") == "not_found"
    else:
        with pytest.raises(EmbedError):
            await client.resolve("123")
    assert calls == attempts


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (403, {"error": "Post unavailable", "extra": True}, "unavailable"),
        (404, {"error": "Post unavailable"}, "not_found"),
        (403, {"error": "Forbidden"}, None),
        (403, {"message": "Post unavailable"}, None),
        (403, ["Post unavailable"], None),
        (400, {"error": "Post unavailable"}, None),
        (429, {"error": "Post unavailable"}, None),
    ],
)
async def test_final_reason_requires_matching_status_and_body(
    status: int, body: object, reason: str | None
) -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json=body)

    client = XEmbed(httpx.MockTransport(respond))
    if reason:
        assert await client.resolve("123") == reason
    else:
        with pytest.raises(EmbedError):
            await client.resolve("123")
    assert calls == 1


@pytest.mark.parametrize(
    "override",
    [
        {"author_url": "https://x.com.invalid/Bad"},
        {"author_url": "https://x.com/Bad/status/123"},
        {"author_url": "https://x.com/@Bad"},
        {"author_url": "https://x.com/" + "a" * 65},
        {"html": "<p>@outside text</p>"},
    ],
)
async def test_bad_payload_is_a_failure(override: dict[str, str]) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**_EMBED, **override})

    with pytest.raises(EmbedError):
        await XEmbed(httpx.MockTransport(respond)).resolve("123")


async def test_transport_timeout_and_invalid_id() -> None:
    calls = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("timeout")

    client = XEmbed(httpx.MockTransport(respond))
    with pytest.raises(EmbedError):
        await client.resolve("123/wrong")
    assert calls == 0
    with pytest.raises(EmbedError):
        await client.resolve("123")
    assert calls == 1
