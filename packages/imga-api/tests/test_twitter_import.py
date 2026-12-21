""" "Twitter'dan Çek" entegrasyonu — route seviyesi testler.

Gerçek X API çağrısı yok: ``fetch_tweets``/``judge_tweet_relevance``
``imga_api.workers.twitter_fetch`` üzerinden monkeypatch'lenir (ARTIK route
modülünde değil — 2026-09-02'den beri o zincir arka planda koşuyor). Kapsam:
  * 503 — IMGA_X_API_BEARER_TOKEN yapılandırılmamış
  * 202 — mutlu yol: POST anında job_id döner, arka plan işi (elle
    tetiklenir — ``_run_twitter_fetch_worker``) CSV'yi diske yazar +
    Redis ilerleme kaydını "done"a taşır
  * GET .../jobs/{job_id} — queued/running/done/failed anlık durumu
  * 422 — sorgu sözdizimi geçersiz (POST'ta hâlâ senkron doğrulanır)
  * arka planda: no_results / no_relevant_results → status="failed"
  * 403 — viewer rolü yazamaz
  * birim — build_search_query / clean_tweet_text / is_collab_hashtag /
    fetch_tweets'in on_page kancası
"""

from __future__ import annotations

import asyncio
import csv
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import fakeredis
import fakeredis.aioredis
import httpx
import pytest
from fastapi.testclient import TestClient
from imga_db import set_current_tenant
from imga_db.models import Review, User, UserTenantRole
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.cache.redis_client import set_redis_client
from imga_api.main import app
from imga_api.routes import tenant_twitter
from imga_api.services import AuditService, UserService
from imga_api.services.llm_credentials import NoCredentialsError
from imga_api.services.twitter_brand_service import BrandSearchPlan, RelevanceVerdict
from imga_api.services.twitter_import import (
    SearchTerms,
    TwitterFetchProgress,
    TwitterFetchResult,
    TwitterTweet,
    _turkish_suffix_forms,
    build_search_query,
    fetch_tweets,
    is_collab_hashtag,
    parse_search_terms,
    root_terms,
    tweet_matches_terms,
)
from imga_api.services.x_api import XApi, clean_tweet_text
from imga_api.workers import batch_analyzer, twitter_fetch
from tests.batch_helpers import fetch_job, login_token, run_worker
from tests.test_admin_x_reviews import _seed_review

# --- Redis ilerleme HASH'i — event-loop'a bağlı olmayan stub ----------
#
# route testleri Redis'e İKİ FARKLI event loop'tan dokunur: POST/GET
# TestClient'ın kendi BlockingPortal loop'unda (init_job/read_job),
# ``_run_twitter_fetch_worker`` ise testin KENDİ loop'unda (update_*/
# mark_* — worker'ın taze WorkerContext'i test loop'una bağlı, bkz.
# o fonksiyonun docstring'i). fakeredis'in bağlantıları oluşturuldukları
# loop'a bağlıdır; ikinci loop'tan kullanmak "Future attached to a
# different loop" ile patlar (MEMORY.md: "SSE tüketicisine polling
# emniyeti şart" dersiyle aynı köke sahip önceki bir kesinti —
# tenant_twitter git geçmişindeki 4d9d3e8 committeki döngü-bağımsız
# Redis stub deseni; ikiz bir kopyası test_root_cause_overview.py'de).
# Aynı sunucuyu paylaşan iki ayrı bağlantı ile WATCH/MULTI de sınanır.


class _StubRedis:
    def __init__(self) -> None:
        self.server = fakeredis.FakeServer()
        self.clients: dict[asyncio.AbstractEventLoop, Any] = {}

    def __getattr__(self, name: str) -> Any:
        loop = asyncio.get_running_loop()
        if loop not in self.clients:
            self.clients[loop] = fakeredis.aioredis.FakeRedis(server=self.server)
        return getattr(self.clients[loop], name)


@pytest.fixture(autouse=True)
def _twitter_fetch_redis_stub() -> Any:
    """Bu dosyadaki HER test için process-singleton Redis client'ı
    döngü-bağımsız bir stub'a çevirir; birim testler Redis'e hiç
    dokunmadığından etkilenmez, route testleri için ise şart."""
    set_redis_client(_StubRedis())
    yield
    set_redis_client(None)


# --- birim: sorgu + temizlik -----------------------------------------


def test_build_search_query_quotes_term_and_filters() -> None:
    q = build_search_query("Ornekmarka", None)
    assert q == '"Ornekmarka" lang:tr -is:retweet'


def test_build_search_query_excludes_official_handle() -> None:
    q = build_search_query("Ornekmarka", "@ornekmarka")
    assert q == '"Ornekmarka" -from:ornekmarka lang:tr -is:retweet'


def test_parse_search_terms_splits_positive_and_negative() -> None:
    terms = parse_search_terms(' karaca , -"cem karaca", -hidayet karaca, k, karaca ')
    assert terms.positive == ("karaca",)
    assert terms.negative == ("cem karaca", "hidayet karaca")


def test_parse_search_terms_all_negative_has_no_positive() -> None:
    assert parse_search_terms("-cem karaca, -x").positive == ()


def test_build_search_query_multi_term_or_group_and_negatives() -> None:
    q = build_search_query("karaca tencere, @karacaonline, -cem karaca", "karacaonline")
    assert q == (
        '("karaca tencere" OR @karacaonline) -"cem karaca" -from:karacaonline lang:tr -is:retweet'
    )


def test_build_search_query_root_brand_term_is_replaced_by_suffixed_forms() -> None:
    # "Karaca" vakası (2026-09-03): çıplak kök X'te yazar adlarını
    # eşleyip aramayı boğar; sorguya yalnız metinde geçen ekli biçimler
    # girer, ürün birleşimleri ve @hesap aynen kalır.
    q = build_search_query("karaca, karaca tencere, @karacaonline, -cem karaca", "karacaonline")
    assert '"karaca" OR' not in q and '("karaca"' not in q
    assert '"karaca tencere"' in q and "@karacaonline" in q
    for form in (
        '"karaca\'dan"',
        '"karacadan"',
        '"karaca\'nın"',
        '"karaca\'ya"',
        '"karaca\'da"',
        '"karaca\'yı"',
        "#karaca",
    ):
        assert form in q, form
    assert q.endswith('-"cem karaca" -from:karacaonline lang:tr -is:retweet')


def test_build_search_query_single_bare_term_is_unchanged() -> None:
    # Kök tespiti başka bir pozitif terim ister — tek başına "karaca"
    # (kullanıcı bilinçli yazdıysa) eski davranışıyla kalır.
    assert build_search_query("karaca", None) == '"karaca" lang:tr -is:retweet'


def test_turkish_suffix_forms_vowel_harmony_and_hardening() -> None:
    assert "karaca'dan" in _turkish_suffix_forms("karaca")
    assert "karaca'nın" in _turkish_suffix_forms("karaca")
    assert "beko'dan" in _turkish_suffix_forms("beko") and "beko'nun" in _turkish_suffix_forms(
        "beko"
    )
    forms = _turkish_suffix_forms("market")
    assert "market'ten" in forms and "market'in" in forms and "market'e" in forms


def test_root_terms_requires_single_word_prefix_of_another_positive() -> None:
    assert root_terms(("karaca", "karaca home", "@karacaonline")) == {"karaca"}
    assert root_terms(("ornekmarka", "@ornekmarka")) == set()
    assert root_terms(("karaca home", "karaca tencere")) == set()


# --- birim: alaka filtresi + bağlantı --------------------------------


_TERMS = SearchTerms(positive=("karaca",), negative=())


def test_tweet_matches_when_term_in_raw_text_with_suffix_and_case() -> None:
    assert tweet_matches_terms("KARACA'nın tencereleri berbat", _TERMS, None)
    assert tweet_matches_terms("#karacahome çaydanlık sızdırıyor", _TERMS, None)


def test_tweet_does_not_match_author_name_only_hit() -> None:
    # X araması yazar adında eşledi ("Tuğçe Karaca"); metinde terim yok.
    assert not tweet_matches_terms(
        "ÖSYMyi de akademiye al sayın @Yusuf__Tekin", _TERMS, "karacaonline"
    )


def test_tweet_matches_when_addressed_to_official_handle() -> None:
    assert tweet_matches_terms("@KaracaOnline ürün 2 ayda bozuldu", _TERMS, "karacaonline")
    assert tweet_matches_terms(
        "ürün 2 ayda bozuldu", _TERMS, "@karacaonline", in_reply_to="karacaonline"
    )
    assert not tweet_matches_terms("ürün 2 ayda bozuldu", _TERMS, None, in_reply_to="baska")


def test_tweet_matches_is_accent_insensitive() -> None:
    terms = SearchTerms(positive=("çaydanlık",), negative=())
    assert tweet_matches_terms("caydanlik sızdırıyor", terms, None)


@pytest.mark.parametrize(
    ("post", "reply_to", "matches"),
    [
        ("destroy yazıyor", None, False),
        ("2Troy ve öTroy", None, False),
        ("#KIZILAYA bugün gittim", None, True),
        ("kart_Troy artık çalışıyor", None, True),
        ("Bebeto'nun tadı değişmiş", None, True),
        ("@baska_troy ve @TroyDestekEkibi cevap yazdı", None, False),
        ("Bu bağlantıyı açın https://ornek.com/@troydestek/troy", None, False),
        ("Bu adresi gördüm www.ornek.com/troy", None, False),
        ("Bu adresi gördüm t.co/troy", None, False),
        ("Bu adresi gördüm x.com/@troydestek", None, False),
        ("Bu adresi gördüm example.org/troy", None, False),
        ("Bu adresi gördüm troy.example.org", None, True),
        ("Bu adresi gördüm example.org?brand=troy", None, False),
        ("Bu adresi gördüm example.org#troy", None, False),
        ("posta@troydestek.com adresine yazdım", None, False),
        ("Yardım eder misiniz @TROYDESTEK?", None, True),
        ("Yardım eder misiniz?", "@TroyDestek", True),
        ("Yardım eder misiniz?", "troydestek2", False),
        ("@TroyDestek konser biletleri hazır mı?", None, False),
        ("Troy bu konser biletlerini nereden alıyor?", None, False),
        ("Troy bu önkonser biletini kabul ediyor", None, True),
        ("Troy @konser biletimi geri alın", None, True),
    ],
)
def test_strict_match_uses_own_text_or_exact_official_account(
    post: str, reply_to: str | None, matches: bool
) -> None:
    terms = parse_search_terms("troy, kızılay, bebeto, -konser bilet")
    assert (
        tweet_matches_terms(post, terms, "@troydestek", in_reply_to=reply_to, strict_match=True)
        is matches
    )


@pytest.mark.parametrize(
    ("term", "post", "matches"),
    [
        ("turkcell", "Turkcell.Hat kapanmıyor", True),
        ("turkcell", "bitti.Turkcell hat yok", True),
        ("n11", "n11.com kötü", True),
        ("n11.com", "n11.com kötü", True),
        ("sahibinden", "sahibinden.com'da ilan verdim", True),
        ("turkcell", "turkcell.com.tr'den fatura ödedim", True),
        ("turkcell", "kampanya için https://example.com/turkcell-firsat", False),
        ("turkcell", "detay: ftp://turkcell.com/dosya", False),
        ("turkcell", "detay: www.haber.com/turkcell-zam", False),
        ("turkcell", "bit.ly/turkcell-kampanya", False),
        ("turkcell", "...bit.ly/turkcell-kampanya", False),
        ("turkcell", "...www.haber.com/turkcell-zam", False),
        ("turkcell", "...https://turkcell.com", False),
        ("turkcell", "example.com/turkcell", False),
        ("turkcell", "@turkcelldestek yardım", False),
        ("fatura, -turkcell", "turkcell.com.tr'den fatura ödedim", False),
        ("kart, -n11.com", "n11.com'da kart çalışmıyor", False),
        ("kart, -n11.com", "kart bilgim için bit.ly/n11.com", True),
        ("n11.com", "destek.n11.com açılmıyor", True),
        ("n11.com", "n11.com.baska.org açılmıyor", False),
        ("n11.com", "n11.org ve com.info açılmıyor", False),
        ("n11.com", "www.n11.com açılmıyor", False),
        ("com", "turkcell.com.tr'den fatura ödedim", False),
        ("com.tr", "turkcell.com.tr'den fatura ödedim", False),
        ("n11", "posta@n11.com adresine yazdım", False),
    ],
)
def test_strict_match_distinguishes_sentence_dots_and_domains(
    term: str, post: str, matches: bool
) -> None:
    assert tweet_matches_terms(post, parse_search_terms(term), None, strict_match=True) is matches


@pytest.mark.parametrize(
    ("term", "post"), [("turkcell", "example.com/turkcell"), ("karaca", "@karacadestek yardım")]
)
def test_non_strict_match_accepts_raw_link_and_mention_substrings(term: str, post: str) -> None:
    assert tweet_matches_terms(post, parse_search_terms(term), None, strict_match=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(("strict", "filtered_out"), [(True, 3), (False, 0)])
async def test_fetch_tweets_counts_strict_matches_only_when_requested(
    strict: bool, filtered_out: int
) -> None:
    texts = ["destroy yazıyor", "selam @x_troy", "troy konseri", "Troy kart çalışıyor"]
    page = {"data": [{"id": str(i), "text": text} for i, text in enumerate(texts)], "meta": {}}
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=page))
    result = await fetch_tweets(
        provider=XApi("stub", transport=transport),
        period_days=7,
        term="troy, -konser",
        count=10,
        strict_match=strict,
    )
    assert result.filtered_out == filtered_out
    assert [tweet.text for tweet in result.tweets] == (texts[-1:] if strict else texts)


@pytest.mark.parametrize("strict", [True, False])
async def test_reply_relevance_uses_leading_mentions_without_expanded_targets(strict: bool) -> None:
    page = {
        "data": [
            {"id": "1", "text": "@Destek @Kargo Paket teslim edilmedi"},
            {"id": "2", "text": "@Baska Paket teslim edilmedi"},
            {"id": "3", "text": "@Baska Marka ürünü kusurlu"},
        ],
        "meta": {},
    }
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=page))
    result = await fetch_tweets(
        provider=XApi("stub", transport=transport),
        period_days=7,
        term="marka",
        exclude_handle="destek",
        count=10,
        strict_match=strict,
        include_authors=not strict,
    )
    assert [tweet.id for tweet in result.tweets] == ["1", "3"]
    assert result.filtered_out == 1
    assert result.tweets[0].leading_mentions == ["@Destek", "@Kargo"]
    assert result.tweets[0].text == "Paket teslim edilmedi"


# --- birim: #işbirliği/#reklam ön-filtresi ---------------------------


@pytest.mark.parametrize(
    "tag",
    [
        "işbirliği",
        "İşbirliği",
        "ISBIRLIGI",
        "reklam",
        "REKLAM",
        "sponsor",
        "sponsorlu",
        "Sponsorlu",
    ],
)
def test_is_collab_hashtag_matches_case_and_diacritic_variants(tag: str) -> None:
    assert is_collab_hashtag(f"Bu ürün harika #{tag}")


def test_is_collab_hashtag_does_not_match_reklamsiz() -> None:
    # "#reklamsız" ("reklamsız" = reklam yok) markayla ilgili meşru bir
    # gönderi olabilir — startswith değil, tam eşleşme kuralı.
    assert not is_collab_hashtag("Bu ürün #reklamsız gerçekten iyi")


def test_is_collab_hashtag_ignores_two_word_phrase() -> None:
    # "iş birliği" iki ayrı kelime bir hashtag'e hiç giremez (#\w+ boşluk
    # üzerinden eşleşmez) — sıradan bir cümlede yanlış pozitif üretmez.
    assert not is_collab_hashtag("Bu markayla iş birliği yaptık, çok iyi gitti")


def test_is_collab_hashtag_false_without_hashtag() -> None:
    assert not is_collab_hashtag("Karaca ürünü harika, tavsiye ederim")


@pytest.mark.asyncio
async def test_post_id_filters_progress_and_accounting() -> None:
    data = [
        {"id": "1", "text": "@B @Shop Marka teslimat kötü", "author_id": "42"},
        {"id": "2", "text": "Marka teslimat kötü", "author_id": "43"},
        {"id": "1", "text": "Marka değişen metin"},
        {"id": "3", "text": "Marka zaten kayıtlı"},
        {"id": "4", "text": "Marka repost", "referenced_posts": [{"type": "reposted"}]},
        {"id": "5", "text": "@Shop ok"},
        {"id": "6", "text": "ilgisiz"},
        {"id": "7", "text": "Marka is good", "lang": "en"},
        {"id": "8", "text": "#reklam ilgisiz"},
        {"text": "Marka kimliksiz"},
    ]
    page = {
        "data": data,
        "meta": {},
        "includes": {
            "users": [
                {"id": "42", "username": "UserOne", "name": "Ada"},
                {"id": "43", "username": "UserTwo"},
            ]
        },
    }
    provider = XApi("stub", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=page)))
    progress: list[TwitterFetchProgress] = []

    async def on_page(update: TwitterFetchProgress) -> None:
        progress.append(update)
        raise RuntimeError("progress write failed")

    async def existing(ids: set[str]) -> set[str]:
        return ids & {"3"}

    result = await fetch_tweets(
        provider=provider,
        term="marka",
        count=10,
        period_days=7,
        exclude_handle="Shop",
        on_page=on_page,
        lookup_existing=existing,
    )
    assert [t.id for t in result.tweets] == ["1", "2"]
    assert [t.text for t in result.tweets] == ["Marka teslimat kötü"] * 2
    assert result.tweets[0].leading_mentions == ["@B", "@Shop"]
    assert result.tweets[0].author_handle == "UserOne"
    assert result.tweets[0].author_name == "Ada"
    assert result.tweets[0].author_id == "42"
    assert progress[0].tweets_found == 2
    assert progress[0].excluded_collab == progress[0].filtered_out == 1
    meta = result.accounting(requested=10, accepted=1, price_per_post=0.01, price_per_user=0.012)
    assert meta["distinct_authors"] == 2
    assert meta["estimated_cost_usd"] == 0.124
    assert meta["endpoint"] == "recent"
    assert meta["dropped"] == {
        "already_imported": 1,
        "duplicate": 1,
        "retweet": 1,
        "too_short": 1,
        "language": 1,
        "relevance": 1,
        "collab": 1,
        "ai": 1,
        "invalid": 1,
        "over_target": 0,
    }
    assert meta["fetched"] == 1 + sum(result.dropped.values()) + 1


async def test_late_rate_limit_keeps_paid_results_and_retry_time() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if "next_token" in request.url.params:
            return httpx.Response(429, headers={"retry-after": "40"})
        return httpx.Response(
            200,
            json={
                "data": [{"id": "123", "text": "Kargo gelmedi", "author_id": "42"}],
                "meta": {"next_token": "next"},
            },
        )

    result = await fetch_tweets(
        provider=XApi("stub", transport=httpx.MockTransport(respond)),
        term="kargo",
        count=10,
        period_days=7,
    )
    meta = result.accounting(10, len(result.tweets), 0.01, 0.02)
    assert meta["distinct_authors"] == 0
    assert meta["accepted"] == meta["fetched"] == 1
    assert meta["estimated_cost_usd"] == 0.01
    assert meta["provider_error"] == "rate_limited"
    assert result.retry_at and meta["retry_at"] == result.retry_at.isoformat()


async def test_read_guard_accounts_for_every_paid_post() -> None:
    def page(request: httpx.Request) -> httpx.Response:
        n = int(request.url.params.get("next_token", "0"))
        assert n < 3
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": str(i + n * 10), "text": "diğer", "author_id": str(i % 2 + n)}
                    for i in range(10)
                ],
                "includes": {"users": [{"id": str(n)}, {"id": str(n + 1)}]},
                "meta": {"next_token": str(n + 1)},
            },
        )

    result = await fetch_tweets(
        provider=XApi("stub", transport=httpx.MockTransport(page)),
        term="marka",
        count=10,
        period_days=7,
    )
    meta = result.accounting(10, 0, 0.005, 0.01)
    assert meta["bound_reached"] is True
    assert meta["fetched"] == meta["read_limit"] == 30
    assert meta["distinct_authors"] == 4
    assert meta["estimated_cost_usd"] == 0.19
    assert result.dropped["relevance"] == 30


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_page", [1, 2, None])
async def test_fetch_tweets_page_deadline(blocked_page: int | None) -> None:
    cursors: list[str | None] = []
    cancelled: list[int] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("next_token")
        cursors.append(cursor)
        page = 1 if cursor is None else 2
        if page == blocked_page:
            try:
                await asyncio.sleep(0.25)
            except asyncio.CancelledError:
                cancelled.append(page)
                raise
        return httpx.Response(
            200,
            json={
                "data": [{"id": str(page), "text": f"Karaca yorumu {page}"}],
                "meta": {"next_token": "c2"} if page == 1 else {},
            },
        )

    provider = XApi("stub", transport=httpx.MockTransport(handler))
    deadline = asyncio.get_running_loop().time() + 0.1 if blocked_page else None
    fetch = fetch_tweets(
        provider=provider, period_days=7, term="karaca", count=10, deadline=deadline
    )
    if blocked_page == 1:
        with pytest.raises(TimeoutError):
            await fetch
        assert cursors == [None]
    else:
        result = await fetch
        assert cursors == [None, "c2"]
        if blocked_page == 2:
            assert result.pages == result.fetched_total == 1
            assert [t.text for t in result.tweets] == ["Karaca yorumu 1"]
            assert not result.exhausted
        else:
            assert result.pages == result.fetched_total == 2
            assert [t.text for t in result.tweets] == ["Karaca yorumu 1", "Karaca yorumu 2"]
            assert result.exhausted
            assert (
                result.tweets
                == (
                    await fetch_tweets(provider=provider, period_days=7, term="karaca", count=10)
                ).tweets
            )
            assert cursors == [None, "c2"] * 2
    assert cancelled == ([blocked_page] if blocked_page else [])


@pytest.mark.asyncio
async def test_fetch_tweets_expired_deadline_requests_no_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("expired collection started a page")

    with pytest.raises(TimeoutError):
        await fetch_tweets(
            provider=XApi("stub", transport=httpx.MockTransport(handler)),
            term="karaca",
            count=10,
            deadline=asyncio.get_running_loop().time(),
        )


def test_clean_tweet_text_strips_urls_and_leading_mentions() -> None:
    raw = "@destek @kargo  Paket hâlâ gelmedi https://t.co/abc123 çok kötü"
    assert clean_tweet_text(raw) == "Paket hâlâ gelmedi çok kötü"


def _enable_key(client: TestClient) -> None:
    test_app = client.app  # type: ignore[attr-defined]
    test_app.state.settings = replace(test_app.state.settings, x_api_bearer_token="test-key")


def _post(client: TestClient, token: str, payload: dict[str, object]) -> httpx.Response:
    return client.post(
        "/tenants/me/analyze/twitter-import",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


def _post_plan(client: TestClient, token: str, payload: dict[str, object]) -> httpx.Response:
    return client.post(
        "/tenants/me/analyze/twitter-import/plan",
        headers={"Authorization": f"Bearer {token}"},
        json=payload,
    )


def _get_job(client: TestClient, token: str, job_id: UUID | str) -> httpx.Response:
    return client.get(
        f"/tenants/me/analyze/twitter-import/jobs/{job_id}",
        headers={"Authorization": f"Bearer {token}"},
    )


async def _run_twitter_fetch_worker(client: TestClient, entry: dict[str, Any]) -> None:
    """``RecordingScheduler``'ın yakaladığı ``process_twitter_fetch_job``
    çağrısını (route'un arq'sız APScheduler yedeği — bkz. ``batch_client``
    fixture'ının hiç ``arq_pool`` kurmaması) test'in KENDİ event loop'una
    bağlı taze bir ``WorkerContext`` ile koştur.

    ``batch_helpers.run_worker`` ile AYNI gerekçe: yakalanan
    ``app.state.batch_worker_context`` TestClient'ın BlockingPortal
    loop'una bağlı — doğrudan await etmek 'Future attached to a
    different loop' ile patlar. ``entry["kwargs"]["args"]``'daki
    ``payload`` düz bir dataclass (event loop'a bağlı hiçbir kaynak
    taşımaz), bu yüzden loop'lar arası güvenle taşınabilir; yalnız
    context'i taze kurmak yeterli."""
    call_args = entry["kwargs"]["args"]
    call_kwargs = entry["kwargs"]["kwargs"]
    job_id, tenant_id, payload, _stale_context = call_args

    test_app = client.app  # type: ignore[attr-defined]
    pipeline = test_app.state.pipeline
    cache = test_app.state.tenant_config_cache
    settings = test_app.state.settings.batch
    context = await batch_analyzer.build_worker_context(
        pipeline=pipeline,
        tenant_config_cache=cache,
        settings=settings,
    )
    try:
        await twitter_fetch.process_twitter_fetch_job(
            job_id, tenant_id, payload, context, **call_kwargs
        )
    finally:
        await context.dispose()


async def _keep_all_judge(session: object, tenant_id: object, **kwargs: object) -> RelevanceVerdict:
    tweets = kwargs["tweets"]
    assert isinstance(tweets, list)
    return RelevanceVerdict(relevant=[True] * len(tweets), batches=1, failed_batches=0)


def _two_tweets_fetch(**_: object) -> TwitterFetchResult:
    return TwitterFetchResult(
        tweets=[
            TwitterTweet(
                text="tencerenin dibi tuttu",
                created_at=datetime(2026, 8, 26, 8, 0, tzinfo=UTC),
                url="https://x.com/i/web/status/1",
                raw_text="@karacaonline tencerenin dibi tuttu",
            ),
            TwitterTweet(text="Cem Karaca konseri harikaydı", created_at=None),
        ],
        fetched_total=5,
        pages=1,
        exhausted=True,
        filtered_out=3,
    )


# --- route testleri --------------------------------------------------


@pytest.mark.asyncio
async def test_twitter_import_requires_configuration(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    r = _post(batch_client, token, {"term": "Ornekmarka"})
    assert r.status_code == 503, r.text
    assert "IMGA_X_API_BEARER_TOKEN" in r.text
    app.state.settings = replace(
        app.state.settings,
        x_api_bearer_token="stub",
        x_api_price_per_post_usd=0.012,
        x_api_price_per_user_usd=0.019,
    )
    config = batch_client.get(
        "/tenants/me/analyze/twitter-import/config", headers={"Authorization": f"Bearer {token}"}
    )
    values = config.json()
    assert values["configured"] is True and values["price_per_post_usd"] == 0.012
    assert values["price_per_user_usd"] == 0.019
    assert values["daily_limit"] == values["daily_remaining"] == 10_000
    assert datetime.fromisoformat(values["reset_at"]).hour == 0
    assert _post(batch_client, token, {"term": "Ornekmarka", "period_days": 8}).status_code == 422


@pytest.mark.asyncio
async def test_x_import_keeps_earliest_across_pages_and_rechecks_before_writing(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    manual_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    _, other, _ = manual_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)
    body = "Paketim hâlâ teslim edilmedi"

    async def seed(tenant_id: UUID, post: str, handle: str, *, hidden: bool = False) -> UUID:
        async with admin_session.begin():
            await set_current_tenant(admin_session, tenant_id)
            rid = _seed_review(
                admin_session,
                tenant_id,
                post,
                handle,
                text=body,
                deleted_at=datetime.now(UTC) if hidden else None,
            )
            await admin_session.flush()
            row = await admin_session.get(Review, rid)
            assert row
            row.review_date = datetime(2026, 5, 10, tzinfo=UTC)
            return rid

    await seed(tid, "500", "Seen")
    await seed(other, "501", "Visible")
    await seed(tid, "502", "Visible", hidden=True)
    later = await seed(tid, "503", "History")

    def post(identifier: int, author: int, day: int) -> dict[str, str]:
        return {
            "id": str(identifier),
            "text": f"@Hedef {body}! #tag{identifier}",
            "author_id": str(author),
            "created_at": f"2026-05-{day:02}T00:00:00Z",
        }

    def respond(request: httpx.Request) -> httpx.Response:
        first = "next_token" not in request.url.params
        return httpx.Response(
            200,
            json={
                "meta": {"next_token": "next"} if first else {},
                "data": [post(601, 1, 15), post(602, 2, 14), post(603, 3, 13), post(604, 4, 12)]
                if first
                else [post(605, 1, 11), post(606, 5, 9)],
                "includes": {
                    "users": [
                        {"id": "2", "username": "SEEN"},
                        {"id": "3", "username": "Visible"},
                        {"id": "4", "username": "Race"},
                        {"id": "5", "username": "History"},
                    ]
                },
            },
        )

    monkeypatch.setattr(
        tenant_twitter, "XApi", lambda _: XApi("stub", transport=httpx.MockTransport(respond))
    )
    judge = AsyncMock(side_effect=_keep_all_judge)
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", judge)
    response = _post(batch_client, token, {"term": "Hedef", "count": 100})
    assert response.status_code == 202, response.text
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])
    status = _get_job(batch_client, token, response.json()["job_id"]).json()
    assert status["status"] == "done"
    meta = status["import_meta"]
    assert meta["accepted"] == 4 and meta["dropped"]["duplicate"] == 2
    assert meta["fetched"] == meta["accepted"] + sum(meta["dropped"].values()) == 6
    assert judge.await_args.kwargs["tweets"] == [
        f"@Hedef {body}! #tag{i}" for i in (605, 603, 604, 606)
    ]

    await seed(tid, "504", "race")
    job_id = UUID(status["batch_job_id"])
    await run_worker(batch_client, job_id)
    job = await fetch_job(admin_session, job_id)
    assert job.status == "completed" and job.duplicates_skipped == 1
    meta = job.import_meta
    assert meta["accepted"] == 3 and meta["dropped"]["duplicate"] == 3
    assert meta["fetched"] == meta["accepted"] + sum(meta["dropped"].values()) == 6
    async with admin_session.begin():
        await set_current_tenant(admin_session, tid)
        stored = await admin_session.scalars(select(Review).where(Review.batch_job_id == job_id))
        assert {r.source_url.rsplit("/", 1)[1] for r in stored} == {"605", "603", "606"}
        previous = await admin_session.get(Review, later)
        assert previous and previous.quality_flag == "duplicate"


@pytest.mark.asyncio
async def test_twitter_import_happy_path(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)
    app.state.settings = replace(
        app.state.settings, x_api_price_per_post_usd=0.007, x_api_price_per_user_usd=0.023
    )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/all")
        assert request.url.params["expansions"] == "author_id"
        assert request.url.params["query"] == build_search_query("Ornekmarka", None)
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "123",
                        "text": "@Ornekmarka @Kargo kargo çok iyi geldi",
                        "created_at": "2026-05-12T08:15:00Z",
                        "author_id": "55",
                    },
                    {"id": "124", "text": "@Ornekmarka teslimat kötü ve geç"},
                    {"id": "125", "text": "başka konu"},
                ],
                "meta": {"result_count": 3},
                "includes": {"users": [{"id": "55", "username": "CaseUser", "name": "Ad Soyad"}]},
            },
        )

    monkeypatch.setattr(
        tenant_twitter, "XApi", lambda _: XApi("stub", transport=httpx.MockTransport(respond))
    )
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", _keep_all_judge)

    r = _post(batch_client, token, {"term": "Ornekmarka", "count": 100})
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "queued"
    job_id = body["job_id"]

    # POST ANINDA henüz hiçbir şey çekilmedi — iş "queued" görünür.
    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "queued"
    assert status_body["requested"] == 100
    conflict = _post(batch_client, token, {"term": "örnek"})
    assert conflict.status_code == 409 and conflict.json()["detail"]["code"] == "fetch_active"

    scheduler = app.state.batch_scheduler
    assert len(scheduler.added) == 1
    await _run_twitter_fetch_worker(batch_client, scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "done"
    assert status_body["tweets_found"] == 2
    assert status_body["kept_after_filter"] == 2
    assert status_body["exhausted"] is True
    assert status_body["filtered_out"] == 1
    assert status_body["excluded_collab"] == 0
    assert status_body["fetched_total"] == 3
    assert status_body["filtered_by_ai"] == 0
    assert status_body["ai_check_skipped"] is False
    batch_job_id = status_body["batch_job_id"]
    assert batch_job_id is not None

    # Dosya şablon kolonlarıyla diske inmiş olmalı — worker'ın
    # okuyacağı gerçek CSV.
    job = await fetch_job(admin_session, UUID(batch_job_id))
    assert job.status == "queued"
    assert scheduler.added[-1]["args"][0] is batch_analyzer.process_batch_job
    assert scheduler.added[-1]["kwargs"]["args"][0] == job.id
    assert job.total_rows == 2
    assert job.text_column == "yorum"
    assert job.source_column == "kaynak"
    assert job.file_name == "twitter-ornekmarka.csv"
    file_path = Path(job.file_path)
    assert file_path.exists()
    with file_path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == [
        "yorum",
        "tarih",
        "kaynak",
        "bağlantı",
        "beğeni",
        "retweet",
        "yanıt",
        "görüntülenme",
        "author_handle",
        "customer_external_id",
        "author_id",
        "author_name",
        "leading_mentions",
    ]
    assert rows[1] == [
        "kargo çok iyi geldi",
        "2026-05-12T08:15:00+00:00",
        "twitter",
        "https://x.com/CaseUser/status/123",
        "",
        "",
        "",
        "",
        "CaseUser",
        "x-@caseuser",
        "55",
        "Ad Soyad",
        "@Ornekmarka @Kargo",
    ]
    assert rows[2] == [
        "teslimat kötü ve geç",
        "",
        "twitter",
        "https://x.com/i/web/status/124",
        *[""] * 8,
        "@Ornekmarka",
    ]
    meta = status_body["import_meta"]
    assert job.import_meta == meta
    assert meta["fetched"] == meta["accepted"] + sum(meta["dropped"].values())
    assert meta["accepted"] == 2
    assert meta["distinct_authors"] == 1 and meta["estimated_cost_usd"] == 0.044
    assert meta["period_days"] == 90 and not meta["daily_limit_reached"]
    config = batch_client.get(
        "/tenants/me/analyze/twitter-import/config", headers={"Authorization": f"Bearer {token}"}
    )
    assert config.json()["daily_remaining"] == 9_997
    assert meta["endpoint"] == "all"
    assert meta["query"] == build_search_query("Ornekmarka", None)
    assert meta["oldest_at"] == meta["newest_at"] == "2026-05-12T08:15:00+00:00"
    assert len(rows) == 3
    await run_worker(batch_client, UUID(batch_job_id))
    repeated = _post(batch_client, token, {"term": "Ornekmarka", "count": 100})
    await _run_twitter_fetch_worker(batch_client, scheduler.added[-1])
    second = _get_job(batch_client, token, repeated.json()["job_id"]).json()["import_meta"]
    assert second["accepted"] == 0
    assert second["dropped"]["already_imported"] == 2
    assert second["distinct_authors"] == 1 and second["estimated_cost_usd"] == 0.044
    assert second["fetched"] == sum(second["dropped"].values())


@pytest.mark.asyncio
async def test_twitter_import_dispatches_via_arq_when_available_and_never_leaks_api_key(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    """arq bağlıysa ONUN üzerinden kuyruklanır (in-process yedeğe hiç
    düşülmez) ve sır (api key) arq argümanlarında ASLA taşınmaz — işçi
    kendi ortamından okur (bkz. workers/twitter_fetch.py)."""
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    test_app = batch_client.app  # type: ignore[attr-defined]
    arq_pool = AsyncMock()
    arq_pool.enqueue_job.return_value = SimpleNamespace(job_id="arq-job-1")
    test_app.state.arq_pool = arq_pool
    try:
        r = _post(batch_client, token, {"term": "Ornekmarka", "count": 50, "period_days": 365})
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]

        arq_pool.enqueue_job.assert_awaited_once()
        call_args, call_kwargs = arq_pool.enqueue_job.call_args
        assert call_args[0] == "process_twitter_fetch_task"
        assert call_args[1] == job_id
        assert call_args[2] == str(tid)
        assert call_args[3] == "Ornekmarka"
        assert call_args[4] == 50
        assert call_args[-1] == 365
        assert "test-key" not in call_args
        assert call_kwargs["_job_id"] == f"twitter-fetch:{job_id}"
        assert call_kwargs["_queue_name"] == "imga-batch"

        # arq yolu alındı — in-process yedeğe HİÇ düşülmedi.
        assert app.state.batch_scheduler.added == []
    finally:
        test_app.state.arq_pool = None


@pytest.mark.asyncio
async def test_twitter_fetch_job_status_404_when_unknown(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    r = _get_job(batch_client, token, uuid4())
    assert r.status_code == 404, r.text


@pytest.mark.asyncio
async def test_twitter_import_ai_judge_drops_irrelevant_and_reports_counts(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return _two_tweets_fetch()

    captured: dict[str, object] = {}

    async def fake_judge(session: object, tenant_id: object, **kwargs: object) -> RelevanceVerdict:
        captured.update(kwargs)
        return RelevanceVerdict(relevant=[True, False], batches=1, failed_batches=0, dropped=1)

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", fake_judge)

    r = _post(
        batch_client,
        token,
        {
            "term": "karaca tencere, -cem karaca",
            "count": 50,
            "exclude_handle": "@karacaonline",
            "brand_summary": "Ev eşyası markası.",
        },
    )
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "done"
    assert status_body["kept_after_filter"] == 1
    assert status_body["fetched_total"] == 5
    assert status_body["filtered_out"] == 3
    assert status_body["filtered_by_ai"] == 1
    meta = status_body["import_meta"]
    assert meta["dropped"]["ai"] == 1
    assert meta["fetched"] == meta["accepted"] + sum(meta["dropped"].values())
    assert status_body["ai_check_skipped"] is False
    # Hakem HAM metni görür (mention atılmamış), plan bağlamı geçer.
    assert captured["tweets"] == [
        "@karacaonline tencerenin dibi tuttu",
        "Cem Karaca konseri harikaydı",
    ]
    assert captured["brand"] == "karaca tencere"
    assert captured["include"] == ["karaca tencere"]
    assert captured["exclude"] == ["cem karaca"]
    assert captured["handle"] == "karacaonline"
    assert captured["brand_summary"] == "Ev eşyası markası."

    job = await fetch_job(admin_session, UUID(status_body["batch_job_id"]))
    with Path(job.file_path).open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    assert rows[1][0] == "tencerenin dibi tuttu"
    assert len(rows) == 2
    assert job.file_name == "twitter-karaca-tencere.csv"


@pytest.mark.asyncio
async def test_twitter_import_relevance_check_off_skips_judge(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return _two_tweets_fetch()

    async def judge_must_not_run(*args: object, **kwargs: object) -> RelevanceVerdict:
        raise AssertionError("judge çağrılmamalıydı")

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", judge_must_not_run)

    r = _post(batch_client, token, {"term": "karaca", "relevance_check": False})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "done"
    assert status_body["kept_after_filter"] == 2
    assert status_body["filtered_by_ai"] == 0
    assert status_body["ai_check_skipped"] is False


@pytest.mark.asyncio
async def test_twitter_import_no_llm_key_skips_judge_but_imports(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return _two_tweets_fetch()

    async def no_keys(*args: object, **kwargs: object) -> RelevanceVerdict:
        raise NoCredentialsError("yok")

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", no_keys)

    r = _post(batch_client, token, {"term": "karaca"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "done"
    assert status_body["kept_after_filter"] == 2
    assert status_body["ai_check_skipped"] is True


@pytest.mark.asyncio
async def test_twitter_import_all_dropped_by_ai_marks_job_failed(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return _two_tweets_fetch()

    async def drop_all(session: object, tenant_id: object, **kwargs: object) -> RelevanceVerdict:
        return RelevanceVerdict(relevant=[False, False], batches=1, failed_batches=0, dropped=2)

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)
    monkeypatch.setattr(twitter_fetch, "judge_tweet_relevance", drop_all)

    r = _post(batch_client, token, {"term": "karaca"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "failed"
    assert status_body["error"] == "no_relevant_results"
    assert status_body["kept_after_filter"] == 0
    # Donmuş fetch-aşaması sayısı: 2 gönderi çekildi, hakem HEPSİNİ
    # eledi — 0 değil (analyze.twitter.noRelevantError "{found} gönderi
    # çekildi ama..." mesajı bu alanı okur).
    assert status_body["tweets_found"] == 2
    assert status_body["batch_job_id"] is None


@pytest.mark.asyncio
async def test_twitter_import_empty_fetch_marks_job_failed_with_counts(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return TwitterFetchResult(
            tweets=[], fetched_total=40, pages=2, exhausted=True, filtered_out=40
        )

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)
    r = _post(batch_client, token, {"term": "karaca"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "failed"
    assert status_body["error"] == "no_results"
    assert status_body["fetched_total"] == 40
    assert status_body["filtered_out"] == 40


# --- /plan ------------------------------------------------------------


@pytest.mark.asyncio
async def test_twitter_plan_returns_term_and_query_preview(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)

    async def fake_plan(session: object, tenant_id: object, **kwargs: object) -> BrandSearchPlan:
        assert kwargs["brand"] == "Karaca"
        assert kwargs["handle"] == "karacaonline"
        return BrandSearchPlan(
            brand="Karaca",
            brand_summary="Züccaciye ve ev tekstili markası.",
            include=["karaca tencere", "@karacaonline"],
            exclude=["cem karaca", "hidayet karaca"],
            handle="karacaonline",
            bare_name_ambiguous=True,
            notes="Soyadı olarak yaygın.",
        )

    monkeypatch.setattr(tenant_twitter, "plan_brand_search", fake_plan)
    r = _post_plan(batch_client, token, {"brand": "  Karaca ", "handle": "karacaonline"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["term"] == "karaca tencere, @karacaonline, -cem karaca, -hidayet karaca"
    assert body["query_preview"] == (
        '("karaca tencere" OR @karacaonline) -"cem karaca" -"hidayet karaca" '
        "-from:karacaonline lang:tr -is:retweet"
    )
    assert body["bare_name_ambiguous"] is True
    assert body["handle"] == "karacaonline"


@pytest.mark.asyncio
async def test_twitter_plan_without_llm_key_is_412(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)

    async def no_keys(*args: object, **kwargs: object) -> BrandSearchPlan:
        raise NoCredentialsError("yok")

    monkeypatch.setattr(tenant_twitter, "plan_brand_search", no_keys)
    r = _post_plan(batch_client, token, {"brand": "Karaca"})
    assert r.status_code == 412, r.text
    assert r.json()["detail"]["code"] == "no_llm_credentials"


@pytest.mark.asyncio
async def test_twitter_import_all_negative_terms_is_422(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)
    r = _post(batch_client, token, {"term": "-cem karaca, -hidayet karaca"})
    assert r.status_code == 422, r.text


@pytest.mark.asyncio
async def test_twitter_import_empty_results_marks_job_failed(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, tid, pw = semi_auto_tenant
    token = login_token(batch_client, user.email, pw, tid)
    _enable_key(batch_client)

    async def fake_fetch(**kwargs: object) -> TwitterFetchResult:
        return TwitterFetchResult(tweets=[], fetched_total=0, pages=1, exhausted=True)

    monkeypatch.setattr(twitter_fetch, "fetch_tweets", fake_fetch)

    # POST hâlâ ANINDA 202 döner — çekim henüz hiç çalışmadı, sonuç
    # yalnız arka plan işi koştuktan SONRA "failed" olarak görülür.
    r = _post(batch_client, token, {"term": "hiçsonuçyokterim"})
    assert r.status_code == 202, r.text
    job_id = r.json()["job_id"]
    await _run_twitter_fetch_worker(batch_client, app.state.batch_scheduler.added[-1])

    status_body = _get_job(batch_client, token, job_id).json()
    assert status_body["status"] == "failed"
    assert status_body["error"] == "no_results"


@pytest.mark.asyncio
async def test_twitter_import_viewer_forbidden(
    batch_client: TestClient,
    semi_auto_tenant: tuple[User, UUID, str],
    admin_session: AsyncSession,
) -> None:
    _user, tid, _pw = semi_auto_tenant
    plain = "Viewer-Password-123!"
    usvc = UserService(admin_session, AuditService(admin_session))
    async with admin_session.begin():
        viewer = await usvc.create(
            email="twitter-viewer@example.com",
            password=plain,
            full_name="Viewer",
        )
        await usvc.attach_to_tenant(user_id=viewer.id, tenant_id=tid, role=UserTenantRole.VIEWER)
        viewer_email = viewer.email
        viewer_id = viewer.id
    try:
        token = login_token(batch_client, viewer_email, plain, tid)
        _enable_key(batch_client)
        r = _post(batch_client, token, {"term": "Ornekmarka"})
        assert r.status_code == 403, r.text
    finally:
        from sqlalchemy import text as sql_text

        async with admin_session.begin():
            await admin_session.execute(
                sql_text("DELETE FROM users WHERE id = :id"),
                {"id": str(viewer_id)},
            )
