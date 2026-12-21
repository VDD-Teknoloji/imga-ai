"""X araması için terim, alaka ve içe aktarma kuralları."""

from __future__ import annotations

import asyncio
import logging
import re
import unicodedata
from collections.abc import Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import groupby

from imga_core.text_utils import normalize_turkish

from imga_api.services.smart_parser.base import normalize_header
from imga_api.services.x_api import SearchProvider, TwitterFetchError, XPost, clean_tweet_text
from imga_api.services.x_budget import ReadBudget

_logger = logging.getLogger("imga-api.services.twitter_import")

MIN_TEXT_LENGTH = 5
MIN_TERM_LENGTH = 2

_KNOWN_TLDS = (
    "com.tr",
    "net.tr",
    "org.tr",
    "gov.tr",
    "edu.tr",
    "com",
    "net",
    "org",
    "io",
    "co",
    "app",
    "dev",
    "ai",
    "info",
    "biz",
    "tv",
    "me",
    "ly",
    "tr",
)
_STRICT_URL_RE = re.compile(
    r"(?<![\w-])(?<![\w-]\.)(?:(?:[a-z][a-z0-9+.-]*://|www\.)\S+"
    r"|(?P<host>(?P<labels>[\w-]+(?:\.[\w-]+)*?)\."
    rf"(?:{'|'.join(map(re.escape, _KNOWN_TLDS))}))"
    r"(?![\w-]|\.[\w-])(?::\d+)?(?:[/?#]\S*)?)",
    re.IGNORECASE,
)
_MENTION_RE = re.compile(r"@\w+")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class TwitterTweet:
    text: str
    created_at: datetime | None
    url: str | None = None
    raw_text: str = ""
    like_count: int | None = None
    retweet_count: int | None = None
    reply_count: int | None = None
    view_count: int | None = None
    id: str = ""
    author_handle: str | None = None
    author_id: str | None = None
    author_name: str | None = None
    leading_mentions: list[str] = field(default_factory=list)


def read_bound(count: int) -> int:
    return min(3 * count, 3000)


@dataclass(frozen=True, slots=True)
class TwitterFetchResult:
    tweets: list[TwitterTweet]
    fetched_total: int
    pages: int
    exhausted: bool
    filtered_out: int = 0
    excluded_collab: int = 0
    oldest_tweet_at: datetime | None = None
    newest_tweet_at: datetime | None = None
    provider: str = ""
    endpoint: str = ""
    query: str = ""
    start_time: datetime | None = None
    dropped: dict[str, int] = field(default_factory=dict)
    bound_reached: bool = False
    daily_limit_reached: bool = False
    period_days: int = 90
    provider_error: str | None = None
    retry_at: datetime | None = None
    distinct_authors: int = 0

    def accounting(
        self, requested: int, accepted: int, price_per_post: float, price_per_user: float
    ) -> dict[str, object]:
        return {
            "provider": self.provider,
            "provider_error": self.provider_error,
            "retry_at": self.retry_at.isoformat() if self.retry_at else None,
            "endpoint": self.endpoint,
            "query": self.query,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "requested": requested,
            "pages": self.pages,
            "fetched": self.fetched_total,
            "distinct_authors": self.distinct_authors,
            "dropped": {
                **self.dropped,
                "relevance": self.filtered_out,
                "collab": self.excluded_collab,
                "ai": len(self.tweets) - accepted,
            },
            "accepted": accepted,
            "oldest_at": self.oldest_tweet_at.isoformat() if self.oldest_tweet_at else None,
            "newest_at": self.newest_tweet_at.isoformat() if self.newest_tweet_at else None,
            "estimated_cost_usd": float(
                Decimal(str(price_per_post)) * self.fetched_total
                + Decimal(str(price_per_user)) * self.distinct_authors
            ),
            "read_limit": read_bound(requested),
            "bound_reached": self.bound_reached,
            "daily_limit_reached": self.daily_limit_reached,
            "period_days": self.period_days,
        }


@dataclass(frozen=True, slots=True)
class TwitterFetchProgress:
    """``fetch_tweets``'in ``on_page`` kancasına verdiği anlık durum —
    her sayfa sonunda bir kez, çekimin tamamı bitene kadar arka plan
    işinin ilerleme yayınlayabilmesi için (bkz. ``workers/twitter_fetch.py``).
    """

    pages_done: int
    fetched_total: int
    tweets_found: int
    filtered_out: int
    excluded_collab: int
    oldest_tweet_at: datetime | None
    newest_tweet_at: datetime | None


@dataclass(frozen=True, slots=True)
class SearchTerms:
    """Kullanıcının terim alanından çözülen sorgu parçaları.

    Alan virgülle birden çok terim alır; ``-`` ile başlayanlar hariç
    tutma terimidir: ``karaca, -cem karaca, -hidayet karaca``."""

    positive: tuple[str, ...]
    negative: tuple[str, ...]


def parse_search_terms(raw: str) -> SearchTerms:
    """Virgülle ayrılmış terim alanını pozitif/negatif listelere böl.

    Tırnaklar atılır, ``MIN_TERM_LENGTH`` altındaki parçalar yok
    sayılır, sıra ve tekrar korunmaz (dedupe). Hiç pozitif terim
    kalmazsa ``positive`` boş döner — route 422 üretir."""
    positive: list[str] = []
    negative: list[str] = []
    for chunk in raw.split(","):
        term = _WS_RE.sub(" ", chunk.replace('"', "")).strip()
        is_negative = term.startswith("-")
        if is_negative:
            term = term[1:].strip()
        if len(term) < MIN_TERM_LENGTH:
            continue
        bucket = negative if is_negative else positive
        if term not in bucket:
            bucket.append(term)
    return SearchTerms(positive=tuple(positive), negative=tuple(negative))


def _quote_term(term: str) -> str:
    # @hesap / #etiket X operatörüdür, tırnaklanmaz.
    if re.fullmatch(r"[@#]\w+", term):
        return term
    return f'"{term}"'


# --- Kök marka adı: yazar-adı gürültüsüne karşı ekli biçimler ----------

#

# 2026-09-03 — "Karaca" vakası: X araması bir kelimeyi YAZAR ADINDA da

# eşler; yaygın soyadı olan bir marka adı tek başına sorguya girince 80

# sayfa yalnız son 1-2 günü kapsıyor ve %94'ü Karaca soyadlı kişilerin

# gönderisi çıkıyordu (500 istenen çekimde 11 kaldı). AI planı bu

# durumu "belirsiz ad" olarak işaretliyor ama çıktı çalıştırmadan

# çalıştırmaya değişiyor; dün "karaca tencere" ile başlayan liste 464

# gönderi getirmişti, bugün listeye çıplak "karaca" da girdi. Karar

# kod tarafında deterministik: bir pozitif terim tek kelimeyse VE başka

# bir pozitif terim onunla başlıyorsa ("karaca tencere") o terim KÖK

# sayılır; X sorgusuna çıplak hâli değil, yalnız gönderi METNİNDE

# geçebilecek Türkçe ekli biçimleri ("karaca'dan", "karacanın", ...)

# ve #etiketi girer. Yerel metin filtresi (``tweet_matches_terms``)

# ise kökün kendisini aramaya devam eder — "karaca berbat" gibi eksiz

# bir yorum X'ten gelirse yine kabul edilir.

_VOWELS = "aeıioöuü"

_BACK_VOWELS = "aıou"

_VOICELESS = "çfhkpsşt"


def _turkish_suffix_forms(word: str) -> list[str]:
    """Ablatif/genitif/datif/lokatif/akuzatif — hem kesme işaretli hem

    bitişik yazım (kullanıcılar çoğu zaman kesmeyi atlar). Ünlü uyumu

    son ünlüye, ünsüz sertleşmesi son harfe göre."""

    w = word.lower()

    last_vowel = next((c for c in reversed(w) if c in _VOWELS), "a")

    back = last_vowel in _BACK_VOWELS

    rounded = last_vowel in "ouöü"

    ends_vowel = w[-1] in _VOWELS

    hard = w[-1] in _VOICELESS

    a = "a" if back else "e"

    i = ("u" if back else "ü") if rounded else ("ı" if back else "i")

    d = "t" if hard else "d"

    suffixes = [
        f"{d}{a}n",  # -dan / -den / -tan / -ten
        (f"n{i}n" if ends_vowel else f"{i}n"),  # -nın / -ın
        (f"y{a}" if ends_vowel else a),  # -ya / -a
        f"{d}{a}",  # -da / -de
        (f"y{i}" if ends_vowel else i),  # -yı / -ı
    ]

    forms: list[str] = []

    for suffix in suffixes:
        forms.append(f"{word}'{suffix}")

        forms.append(f"{word}{suffix}")

    return forms


def root_terms(positive: tuple[str, ...]) -> set[str]:
    """Tek kelimelik ve başka bir pozitif terimin öneki olan terimler."""

    lowered = [t.lower() for t in positive]

    roots: set[str] = set()

    for t in positive:
        tl = t.lower()

        if " " in tl or tl.startswith(("@", "#")):
            continue

        if any(o != tl and o.startswith(tl + " ") for o in lowered):
            roots.add(t)

    return roots


def expand_root_term(term: str) -> list[str]:
    """X sorgusu için kökün yerine geçen tırnaklı biçimler + #etiket."""

    return [f'"{form}"' for form in _turkish_suffix_forms(term)] + [f"#{term.lower()}"]


def build_search_query(term: str, exclude_handle: str | None) -> str:
    """Olumlu terimler tek OR grubunda, her dışlama ayrı bir operatör."""
    terms = parse_search_terms(term)
    handle = (exclude_handle or "").lstrip("@").strip()
    if not re.fullmatch(r"[A-Za-z0-9_]+", handle):
        handle = ""
    roots = root_terms(terms.positive)
    positives: list[str] = []
    root_forms: list[str] = []
    for t in terms.positive:
        if t in roots:
            root_forms.extend(expand_root_term(t))
        else:
            positives.append(_quote_term(t))
    if not positives and not root_forms:
        positives = [_quote_term(term.strip())]
    negatives = [f"-{_quote_term(t)}" for t in terms.negative]
    tail = [f"-from:{handle}"] if handle else []
    tail.append("lang:tr -is:retweet")
    all_pos = positives + root_forms
    head = all_pos[0] if len(all_pos) == 1 else "(" + " OR ".join(all_pos) + ")"
    return " ".join([head, *negatives, *tail])


_HASHTAG_RE = re.compile(r"#(\w+)")

RepeatKey = tuple[str, str]


def repeat_key(text: str, author_handle: str | None, author_id: object) -> RepeatKey | None:
    handle = (author_handle or "").strip().removeprefix("@").lower()
    identifier = str(author_id).strip() if isinstance(author_id, (str, int)) else ""
    if not handle and not identifier:
        return None
    lowered = normalize_turkish(unicodedata.normalize("NFC", text))
    body = _STRICT_URL_RE.sub(" ", lowered)
    body = _HASHTAG_RE.sub("", _MENTION_RE.sub("", body))
    letters = "".join(letter for letter, _ in groupby(c for c in body if c.isalpha()))
    if len(letters) < 20:
        return None
    # Shorter complaints must match in full. Longer ones can have different endings.
    return ("@" + handle if handle else identifier, letters[:80])


# Türkçe-aware fold sonrası (bkz. normalize_header) tam eşleşme —
# startswith DEĞİL: "#reklamsız" ("reklam yok" anlamında, markayla
# ilgili meşru bir gönderi olabilir) "reklam" ile başlar ama
# normalize_header sonrası "reklamsiz" != "reklam", yanlış elenmez.
# "iş birliği" iki ayrı kelime olarak bir hashtag'e HİÇ giremez
# (``#\w+`` boşluk üzerinden asla eşleşmez) — bilerek ayrı bir
# ifade-arama kuralı eklenmedi; sıradan "iş birliği yaptık" gibi
# markayla ilgili cümlelerde yanlış pozitif üretmemesi için.
_COLLAB_HASHTAG_STEMS = frozenset({"isbirligi", "reklam", "sponsor", "sponsorlu"})


def is_collab_hashtag(raw_text: str) -> bool:
    """Gönderi #işbirliği/#reklam/#sponsor/#sponsorlu etiketlerinden
    birini taşıyor mu (büyük/küçük harf, Türkçe İ/ı ve aksan
    duyarsız). Böyle gönderiler sponsorlu içeriktir — marka hakkında
    olsa bile gerçek müşteri sesi değildir, alaka hakemine hiç
    gitmeden elenir (bkz. ``fetch_tweets``, ``excluded_collab``)."""
    for match in _HASHTAG_RE.finditer(raw_text):
        if normalize_header(match.group(1)) in _COLLAB_HASHTAG_STEMS:
            return True
    return False


def _strict_text_and_hosts(raw_text: str) -> tuple[str, set[str]]:
    literal_hosts: set[str] = set()

    def replace_link(match: re.Match[str]) -> str:
        labels = match.group("labels")
        if labels is None or (match.start() and raw_text[match.start() - 1] == "@"):
            return " "
        literal_hosts.add(normalize_header(match.group("host")))
        return " " + labels.replace(".", " ") + " "

    return _STRICT_URL_RE.sub(replace_link, raw_text), literal_hosts


def _matches_token_start(folded: str, term: str, literal_hosts: set[str]) -> bool:
    needle = normalize_header(term)
    if re.search(r"(?:^|[\W_])" + re.escape(needle), folded):
        return True
    # destek.n11.com için n11.com da geçerli; yalnız TLD bir marka terimi sayılmaz.
    if "." not in needle or needle in _KNOWN_TLDS:
        return False
    return any(host == needle or host.endswith("." + needle) for host in literal_hosts)


def tweet_matches_terms(
    raw_text: str,
    terms: SearchTerms,
    official_handle: str | None,
    *,
    in_reply_to: str | None = None,
    strict_match: bool = False,
) -> bool:
    """Alaka kuralı: pozitif terimlerden biri HAM metinde (mention'lar
    atılmadan önce) geçiyor ya da gönderi resmi hesaba yazılmış
    (``@hesap`` metinde ya da yanıt hedefi). Karşılaştırma büyük/küçük
    harf, Türkçe İ/ı ve aksan duyarsız düz alt-dizi eşleşmesidir —
    "Karaca'nın" da "#karacahome" da eşleşir. Demo modunda bağlantı
    yolları ve hesap adları terim sayılmaz; çıplak alan adlarındaki
    marka sözcükleri korunur."""
    if strict_match:
        without_urls, literal_hosts = _strict_text_and_hosts(raw_text)
        own_text = normalize_header(_MENTION_RE.sub(" ", without_urls))
        if any(_matches_token_start(own_text, term, literal_hosts) for term in terms.negative):
            return False
        if any(_matches_token_start(own_text, term, literal_hosts) for term in terms.positive):
            return True
        handle = (official_handle or "").lstrip("@").strip().lower()
        if not handle:
            return False
        if in_reply_to and normalize_header(in_reply_to.lstrip("@")) == normalize_header(handle):
            return True
        return re.search(rf"(?<!\w)@{re.escape(handle)}(?!\w)", without_urls.lower()) is not None

    folded = normalize_header(raw_text)
    for term in terms.positive:
        if normalize_header(term) in folded:
            return True
    handle = normalize_header((official_handle or "").lstrip("@"))
    if handle:
        if f"@{handle}" in folded:
            return True
        if in_reply_to and normalize_header(in_reply_to.lstrip("@")) == handle:
            return True
    return False


def _drop_reason(
    post: XPost,
    seen: set[str],
    existing: set[str],
    terms: SearchTerms,
    handle: str | None,
    strict_match: bool,
) -> str | None:
    if not post.id:
        return "invalid"
    if post.id in seen:
        return "duplicate"
    seen.add(post.id)
    if post.id in existing:
        return "already_imported"
    if post.is_retweet:
        return "retweet"
    if post.lang and post.lang != "tr":
        return "language"
    if is_collab_hashtag(post.text):
        return "collab"
    if not tweet_matches_terms(
        post.text, terms, handle, in_reply_to=post.in_reply_to, strict_match=strict_match
    ):
        return "relevance"
    if len(clean_tweet_text(post.text)) < MIN_TEXT_LENGTH:
        return "too_short"
    return None


async def fetch_tweets(
    *,
    provider: SearchProvider,
    term: str,
    count: int,
    period_days: int = 90,
    exclude_handle: str | None = None,
    lookup_existing: Callable[[set[str]], Awaitable[set[str]]] | None = None,
    lookup_repeats: Callable[[set[RepeatKey]], Awaitable[dict[RepeatKey, datetime]]] | None = None,
    on_page: Callable[[TwitterFetchProgress], Awaitable[None]] | None = None,
    max_pages: int | None = None,
    read_limit: int | None = None,
    budget: ReadBudget | None = None,
    include_authors: bool = True,
    strict_match: bool = False,
    deadline: float | None = None,
) -> TwitterFetchResult:
    """Hedefe ulaşılan sayfanın tamamı ücretli ve hesaba dahildir."""
    query = build_search_query(term, exclude_handle)
    terms = parse_search_terms(term)
    tweets: list[TwitterTweet] = []
    positions: dict[RepeatKey, int] = {}
    seen: set[str] = set()
    author_ids: set[str] = set()
    dropped = dict.fromkeys(
        (
            "already_imported",
            "duplicate",
            "retweet",
            "language",
            "collab",
            "relevance",
            "too_short",
            "over_target",
            "invalid",
        ),
        0,
    )
    fetched_total = pages = 0
    oldest: datetime | None = None
    newest: datetime | None = None
    start_time = datetime.now(UTC).replace(microsecond=0) - timedelta(days=period_days)
    provider_error: str | None = None
    retry_at: datetime | None = None
    timeout = asyncio.timeout_at(deadline)
    search = provider.search(
        query=query,
        period_days=period_days,
        budget=budget,
        include_authors=include_authors,
        start_time=start_time,
        read_limit=read_bound(count) if read_limit is None else min(read_limit, read_bound(count)),
        page_size=count,
    )
    try:
        async with timeout, aclosing(search):
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            async for page in search:
                existing = (
                    await lookup_existing({post.id for post in page.posts if post.id})
                    if lookup_existing
                    else set()
                )
                pages += 1
                fetched_total += len(page.posts)
                author_ids.update(page.author_ids)
                candidates: list[tuple[XPost, RepeatKey | None]] = []
                for post in page.posts:
                    if post.created_at is not None:
                        if oldest is None or post.created_at < oldest:
                            oldest = post.created_at
                        if newest is None or post.created_at > newest:
                            newest = post.created_at
                    reason = _drop_reason(
                        post,
                        seen,
                        existing,
                        terms,
                        exclude_handle,
                        strict_match,
                    )
                    if reason:
                        dropped[reason] += 1
                        continue
                    key = repeat_key(
                        clean_tweet_text(post.text), post.author_handle, post.author_id
                    )
                    candidates.append((post, key))
                keys = {key for _, key in candidates if key is not None}
                stored = await lookup_repeats(keys) if keys and lookup_repeats else {}
                for post, key in candidates:
                    position = positions.get(key) if key else None
                    if (
                        key
                        and key in stored
                        and (post.created_at is None or stored[key] <= post.created_at)
                    ):
                        dropped["duplicate"] += 1
                        continue
                    if position is not None:
                        # Search pages are newest-first. Replace the winner in place,
                        # even if the last paid page has already filled the target.
                        dropped["duplicate"] += 1
                        date = tweets[position].created_at
                        if post.created_at is None or (date and date <= post.created_at):
                            continue
                    elif len(tweets) >= count:
                        dropped["over_target"] += 1
                        continue
                    tweet = TwitterTweet(
                        id=post.id,
                        text=clean_tweet_text(post.text),
                        created_at=post.created_at,
                        url=post.url,
                        raw_text=_WS_RE.sub(" ", post.text).strip(),
                        author_handle=post.author_handle,
                        author_id=post.author_id,
                        author_name=post.author_name,
                        leading_mentions=post.leading_mentions,
                        like_count=post.like_count,
                        retweet_count=post.retweet_count,
                        reply_count=post.reply_count,
                        view_count=post.view_count,
                    )
                    if position is not None:
                        tweets[position] = tweet
                    else:
                        if key:
                            positions[key] = len(tweets)
                        tweets.append(tweet)
                if on_page is not None:
                    try:
                        await on_page(
                            TwitterFetchProgress(
                                pages_done=pages,
                                fetched_total=fetched_total,
                                tweets_found=len(tweets),
                                filtered_out=dropped["relevance"],
                                excluded_collab=dropped["collab"],
                                oldest_tweet_at=oldest,
                                newest_tweet_at=newest,
                            )
                        )
                    except Exception:
                        _logger.warning(
                            "twitter fetch: on_page hook failed (non-fatal)", exc_info=True
                        )
                if len(tweets) >= count or (max_pages is not None and pages >= max_pages):
                    break
    except TwitterFetchError as exc:
        if pages == 0:
            raise
        # Önceki sayfalar ücretlendirildi. Kısmi sonuçla birlikte kesilme nedenini de sakla.
        provider_error, retry_at = exc.code, exc.retry_at
    except TimeoutError:
        if not timeout.expired() or pages == 0:
            raise

    if not pages:
        raise TwitterFetchError()
    return TwitterFetchResult(
        provider_error="budget_unavailable" if page.budget_unavailable else provider_error,
        daily_limit_reached=page.daily_limit_reached or provider_error == "daily_limit_reached",
        period_days=period_days,
        retry_at=retry_at,
        tweets=tweets,
        fetched_total=fetched_total,
        distinct_authors=len(author_ids),
        pages=pages,
        exhausted=page.exhausted,
        filtered_out=dropped["relevance"],
        excluded_collab=dropped["collab"],
        oldest_tweet_at=oldest,
        newest_tweet_at=newest,
        dropped=dropped,
        provider=page.provider,
        endpoint=page.endpoint,
        query=query,
        start_time=start_time,
        bound_reached=page.bound_reached,
    )
