"""Geçmiş X gönderilerinin herkese açık oEmbed bilgilerinden yazar çözümleme."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from threading import Lock
from time import monotonic_ns
from types import TracebackType
from typing import Self

import httpx

from imga_api.services.x_api import leading_mentions
from imga_api.services.x_reviews import XPostState

_AUTHOR_URL = re.compile(r"https://(?:x|twitter)\.com/(\w{1,64})/?", re.ASCII | re.IGNORECASE)
_INTERVAL_NS = 1_000_000_000 // 5
_rate_lock = Lock()
_next_request_ns = 0


class EmbedError(Exception):
    """Gönderinin erişilemez olduğu doğrulanamadı; daha sonra tekrar denenebilir."""


@dataclass(frozen=True, slots=True)
class Author:
    handle: str
    name: str | None
    leading_mentions: list[str]


class _PostText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.in_quote = False
        self.in_paragraph = False
        self.complete = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "blockquote":
            self.in_quote = True
        elif tag == "p" and self.in_quote and not self.complete:
            self.in_paragraph = True
        elif tag == "br" and self.in_paragraph:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.in_paragraph:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("p", "blockquote") and self.in_paragraph:
            self.in_paragraph = False
            self.complete = True
        if tag == "blockquote":
            self.in_quote = False


def _author(payload: object) -> Author:
    if not isinstance(payload, dict):
        raise EmbedError()
    url = payload.get("author_url")
    handle = _AUTHOR_URL.fullmatch(url) if isinstance(url, str) else None
    html = payload.get("html")
    if not handle or not isinstance(html, str):
        raise EmbedError()
    parser = _PostText()
    parser.feed(html)
    parser.close()
    if not parser.complete:
        raise EmbedError()
    name = payload.get("author_name")
    return Author(
        handle=handle.group(1),
        name=name if isinstance(name, str) else None,
        leading_mentions=leading_mentions("".join(parser.parts).strip()),
    )


async def _pace() -> None:
    global _next_request_ns
    while True:
        with _rate_lock:
            now = monotonic_ns()
            if now >= _next_request_ns:
                _next_request_ns = now + _INTERVAL_NS
                return
            delay = _next_request_ns - now
        await asyncio.sleep(delay / 1_000_000_000)


async def _resolve(client: httpx.AsyncClient, post_id: str) -> Author | XPostState:
    params = {"url": f"https://twitter.com/i/status/{post_id}", "omit_script": "1"}
    for attempt in range(3):
        await _pace()
        try:
            response = await client.get("https://publish.x.com/oembed", params=params)
        except httpx.HTTPError:
            raise EmbedError() from None
        if response.status_code == 404:
            return "not_found"
        if response.is_server_error and attempt < 2:
            continue
        if not response.is_success and response.status_code != 403:
            raise EmbedError()
        try:
            payload = response.json()
        except (ValueError, RecursionError):
            raise EmbedError() from None
        if response.status_code == 403:
            if isinstance(payload, dict) and payload.get("error") == "Post unavailable":
                return "unavailable"
            raise EmbedError()
        return _author(payload)
    raise EmbedError()


class XEmbed:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=10.0, trust_env=False)

    async def __aenter__(self) -> Self:
        self._client = self._new_client()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def resolve(self, post_id: str) -> Author | XPostState:
        if not re.fullmatch(r"[0-9]+", post_id):
            raise EmbedError()
        if self._client is not None:
            return await _resolve(self._client, post_id)
        async with self._new_client() as client:
            return await _resolve(client, post_id)
