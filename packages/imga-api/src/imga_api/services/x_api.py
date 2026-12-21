"""X v2 araması. Sayfalama ve sağlayıcıya özgü alan adları burada kalır."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from time import monotonic
from typing import Protocol

import httpx
from imga_core.text_utils import normalize_turkish

from imga_api.services.x_budget import MIN_PAGE_SIZE, BudgetError, ReadBudget

_URL_RE = re.compile(r"https?://\S+")
_LEADING_MENTIONS_RE = re.compile(r"^(?:@\w+\s+)+")
# X autocomplete can separate a suffix from the handle it belongs to.
# Match whole words only, including postpositions and connectors that need a noun.
_SUFFIXES = (
    "dan den tan ten da de ta te ya ye a e ı i u ü yı yi yu yü ın in un ün "
    "nın nin nun nün la le yla yle ca ce lar ler"
)
_CONNECTORS = (
    "ile ve veya için gibi kadar üzerinden tarafından aracılığı aracılığıyla sayesinde "
    "yüzünden hakkında adına ise bile ki kuruluşu iştiraki"
)
_BOUND_WORDS = frozenset(_SUFFIXES.split() + _CONNECTORS.split())
_HANDLE_RE = re.compile(r"[A-Za-z0-9_]{1,64}")
_CREDIT_PROBLEMS = ("credits-depleted", "spend-cap-reached")
_field_style = "tweet"
_archive_lock = asyncio.Lock()
_next_archive_request = 0.0


def starts_with_bound_word(text: str) -> bool:
    words = text.split(maxsplit=1)
    if not words:
        return False
    first = words[0]
    return first.startswith(("'", "’", "‘", "`", ";", ":", ",", "-", "–")) or (
        normalize_turkish(re.sub(r"[^\w]+$", "", first)) in _BOUND_WORDS
    )


def _split_post(raw: str) -> tuple[str, list[str], str | None]:
    """Return stored text, detached mentions and the original reply target."""
    text = _URL_RE.sub("", raw)
    match = _LEADING_MENTIONS_RE.match(text)
    mentions = match.group().split() if match else []
    target = mentions[0][1:] if mentions else None
    if match:
        text = text[match.end() :]
        if starts_with_bound_word(text):
            return re.sub(r"\s+", " ", _URL_RE.sub("", raw)).strip(), [], target
    return re.sub(r"\s+", " ", text).strip(), mentions, target


def leading_mentions(text: str) -> list[str]:
    return _split_post(text)[1]


def clean_tweet_text(raw: str) -> str:
    return _split_post(raw)[0]


def repaired_tweet_text(text: str, mentions: object) -> str | None:
    if not isinstance(mentions, list) or not mentions or not starts_with_bound_word(text):
        return None
    if not all(isinstance(item, str) and re.fullmatch(r"@\w+", item) for item in mentions):
        return None
    return " ".join(mentions) + " " + text


class TwitterFetchError(Exception):
    def __init__(self, code: str = "fetch_failed", retry_at: datetime | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.retry_at = retry_at


@dataclass(frozen=True, slots=True)
class XPost:
    id: str
    text: str
    created_at: datetime | None
    author_id: str | None
    author_name: str | None
    author_handle: str | None
    url: str
    lang: str | None
    like_count: int | None
    retweet_count: int | None
    reply_count: int | None
    view_count: int | None
    in_reply_to: str | None
    leading_mentions: list[str]
    is_retweet: bool


@dataclass(frozen=True, slots=True)
class SearchPage:
    posts: list[XPost]
    endpoint: str
    exhausted: bool
    bound_reached: bool
    provider: str = "x_api_v2"
    daily_limit_reached: bool = False
    budget_unavailable: bool = False
    author_ids: frozenset[str] = frozenset()


class SearchProvider(Protocol):
    def search(
        self,
        *,
        query: str,
        start_time: datetime,
        period_days: int,
        read_limit: int,
        page_size: int,
        include_authors: bool = True,
        budget: ReadBudget | None = None,
    ) -> AsyncGenerator[SearchPage, None]: ...


def _fields(style: str, include_authors: bool) -> dict[str, str]:
    author = "author_id," if include_authors else ""
    fields = {
        f"{style}.fields": (
            f"id,text,created_at,{author}lang,public_metrics,referenced_{style}s,note_{style}"
        )
    }
    if include_authors:
        fields["expansions"] = "author_id"
        fields["user.fields"] = "id,username,name"
    return fields


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _handle(user: dict[str, object]) -> str | None:
    handle = _string(user.get("username"))
    return handle if handle and _HANDLE_RE.fullmatch(handle) else None


def _count(value: object) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and len(value) <= 19 and value.isdecimal():
        return int(value)
    return None


def _date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _post(item: dict[str, object], users: dict[str, dict[str, object]]) -> XPost:
    raw_id = str(item.get("id"))
    post_id = raw_id if raw_id.isdecimal() else ""
    author_id = _string(item.get("author_id"))
    author = users.get(author_id or "", {})
    handle = _handle(author)
    text = (
        _string(_mapping(item.get("note_tweet")).get("text"))
        or _string(_mapping(item.get("note_post")).get("text"))
        or _string(item.get("text"))
        or ""
    )
    metrics = _mapping(item.get("public_metrics"))
    refs = item.get("referenced_tweets") or item.get("referenced_posts")
    _, mentions, target = _split_post(text)
    return XPost(
        id=post_id,
        text=text,
        created_at=_date(item.get("created_at")),
        author_id=author_id,
        author_name=_string(author.get("name")),
        author_handle=handle,
        url=f"https://x.com/{handle or 'i/web'}/status/{post_id}",
        lang=_string(item.get("lang")),
        like_count=_count(metrics.get("like_count")),
        retweet_count=_count(metrics.get("retweet_count", metrics.get("repost_count"))),
        reply_count=_count(metrics.get("reply_count")),
        view_count=_count(metrics.get("impression_count", metrics.get("view_count"))),
        in_reply_to=target,
        leading_mentions=mentions,
        is_retweet=isinstance(refs, list)
        and any(_mapping(ref).get("type") in ("retweeted", "reposted") for ref in refs),
    )


def _retry_at(headers: httpx.Headers) -> datetime:
    now = datetime.now(UTC)
    retry = headers.get("retry-after", "")
    candidates = []
    with suppress(KeyError, ValueError, OverflowError, OSError):
        candidates.append(datetime.fromtimestamp(int(headers["x-rate-limit-reset"]), UTC))
    if retry:
        with suppress(TypeError, ValueError, OverflowError, OSError):
            if retry.isdecimal():
                candidates.append(now + timedelta(seconds=int(retry)))
            else:
                candidates.append(parsedate_to_datetime(retry).astimezone(UTC))
    return max((dt for dt in candidates if dt > now), default=now + timedelta(minutes=15))


async def _pace_archive() -> None:
    # Bir sonraki sayfa kadar alan adı denemesi ve 5xx tekrarı da kotaya dahildir.
    global _next_archive_request
    async with _archive_lock:
        delay = _next_archive_request - monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        _next_archive_request = monotonic() + 1


async def _request(
    client: httpx.AsyncClient, endpoint: str, params: dict[str, str], include_authors: bool
) -> dict[str, object]:
    global _field_style
    style = _field_style
    retries = 0
    while True:
        if endpoint == "all":
            await _pace_archive()
        try:
            response = await client.get(
                endpoint, params={**params, **_fields(style, include_authors)}
            )
        except httpx.HTTPError:
            raise TwitterFetchError() from None
        try:
            payload = _mapping(response.json())
        except (ValueError, RecursionError):
            payload = {}
        if response.is_success:
            if not isinstance(payload.get("meta"), dict):
                raise TwitterFetchError()
            if style == "post":
                _field_style = style
            return payload

        problem = str(payload.get("type", "")).lower().rstrip("/")
        if problem.endswith(_CREDIT_PROBLEMS):
            raise TwitterFetchError("credits_exhausted")
        if response.status_code == 401:
            raise TwitterFetchError("token_rejected")
        if (
            response.status_code == 403
            or problem.endswith(("client-forbidden", "not-enrolled", "usage-capped"))
            or re.search(r"\b(?:not[ _-]+enrolled|usage[ _-]+capped)\b", response.text, re.I)
        ):
            raise TwitterFetchError("access_denied")
        if response.status_code == 429:
            raise TwitterFetchError("rate_limited", _retry_at(response.headers))
        if (
            response.status_code == 400
            and style == "tweet"
            and re.search(r"(?<![\w.])(?:tweet\.|post\.)?fields\b", response.text, re.IGNORECASE)
        ):
            style = "post"
            continue
        if response.is_server_error and retries < 2:
            retries += 1
            await asyncio.sleep(0.25 * retries)
            continue
        raise TwitterFetchError()


class XApi:
    def __init__(self, token: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._token = token.strip()
        self._transport = transport

    async def search(
        self,
        *,
        query: str,
        start_time: datetime,
        period_days: int,
        read_limit: int,
        page_size: int,
        include_authors: bool = True,
        budget: ReadBudget | None = None,
    ) -> AsyncGenerator[SearchPage, None]:
        if not self._token:
            raise TwitterFetchError("token_missing")
        if not self._token.isascii() or not self._token.isprintable():
            raise TwitterFetchError("token_rejected")
        recent = period_days <= 7
        endpoint = "recent" if recent else "all"
        if len(query) > (512 if recent else 1024):
            raise TwitterFetchError("query_too_long")
        params = {
            "query": query,
            "sort_order": "recency",
        }
        # Tam yedi günde sabit başlangıç, sonraki sayfalarda pencerenin dışında kalır.
        if period_days != 7:
            params["start_time"] = start_time.astimezone(UTC).isoformat().replace("+00:00", "Z")
        size = min(max(MIN_PAGE_SIZE, page_size), 100 if recent else 500)
        remaining = read_limit
        tokens: set[str] = set()
        async with httpx.AsyncClient(
            base_url="https://api.x.com/2/tweets/search/",
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=25.0,
            transport=self._transport,
            trust_env=False,
        ) as client:
            while remaining >= MIN_PAGE_SIZE:
                maximum = min(size, remaining)
                try:
                    reservation = await budget.reserve(maximum) if budget else None
                except BudgetError as exc:
                    raise TwitterFetchError(exc.code, exc.reset_at) from exc
                if reservation:
                    maximum = reservation.size
                params["max_results"] = str(maximum)
                daily_left = None
                budget_unavailable = False
                actual = 0
                try:
                    payload = await _request(client, endpoint, params, include_authors)
                    data = payload.get("data", [])
                    if not isinstance(data, list) or len(data) > maximum:
                        raise TwitterFetchError()
                    actual = len(data)
                finally:
                    if reservation:
                        try:
                            daily_left = await reservation.settle(actual)
                        except BudgetError:
                            # Ücretli sayfayı koru, sayaç doğrulanmadan devam etme.
                            budget_unavailable = True
                included = (
                    _mapping(payload.get("includes")).get("users") if include_authors else None
                )
                users = {
                    str(user["id"]): user
                    for user in (included if isinstance(included, list) else [])
                    if isinstance(user, dict) and "id" in user
                }
                posts = [_post(_mapping(item), users) for item in data]
                remaining -= len(data)
                token = _string(_mapping(payload["meta"]).get("next_token"))
                daily_stop = daily_left is not None and daily_left < MIN_PAGE_SIZE
                yield SearchPage(
                    posts=posts,
                    author_ids=frozenset(
                        post.author_id
                        for post in posts
                        if post.author_id and post.author_id in users
                    ),
                    endpoint=endpoint,
                    exhausted=not token,
                    bound_reached=remaining < MIN_PAGE_SIZE and (remaining == 0 or bool(token)),
                    daily_limit_reached=daily_stop and (daily_left == 0 or bool(token)),
                    budget_unavailable=budget_unavailable,
                )
                if not token or daily_stop or budget_unavailable:
                    break
                if token in tokens:
                    raise TwitterFetchError()
                tokens.add(token)
                params["next_token"] = token
