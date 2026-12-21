"""Repeat normalization and X accounting without a database or live provider."""

from datetime import UTC, datetime

import httpx

from imga_api.services.twitter_import import RepeatKey, fetch_tweets, repeat_key
from imga_api.services.x_api import XApi


def test_repeat_key_requires_a_known_author_and_twenty_letters() -> None:
    text = "IŞIKLAR İKİ GÜNDÜR YANMIYOR"
    key = repeat_key(text, "Author", "11")
    assert key == ("@author", "ışıklarikigündüryanmıyor")
    assert repeat_key(text.replace("İ", "I\u0307"), "Author", None) == key
    assert repeat_key("“Işıklar” iki gündür, yanmıyor!", "AUTHOR", "22") == key
    assert (
        repeat_key(
            "@Destek ışıklar iki @Diger gündür yanmıyor! #Çözüm https://t.co/xyz", "author", None
        )
        == key
    )
    assert repeat_key(text + " www.example.org #yeni", "Author", None) == key
    assert repeat_key(text, "Someone", "11") != key
    assert repeat_key(text, None, None) is None
    assert repeat_key(text, None, "11") == repeat_key(text + "!", "", "11")
    assert repeat_key(text, None, "11") != repeat_key(text, None, "12")
    assert repeat_key("a" * 80, "Author", None) is None
    assert repeat_key("ab" * 9 + "aaa12 #etiket", "Author", None) is None
    assert repeat_key("ab" * 9 + "aa!a@user a#tag bbb", "Author", None) == ("@author", "ab" * 10)


def test_letter_runs_collapse_before_matching_the_first_eighty_letters() -> None:
    text = "Adresime gönderilen paketi teslim alamadım"
    stretched = text.replace("gönderilen", "gönderilennnnn")
    assert repeat_key(stretched, "Author", None) == repeat_key(text, "author", None)

    prefix = "ab" * 39 + "a"
    key = repeat_key(prefix + "b", "Author", None)
    assert key == ("@author", "ab" * 40)
    assert repeat_key(prefix, "Author", None) != key
    assert repeat_key(prefix + "aaaac", "Author", None) != key
    assert repeat_key(prefix + "aaaab yeni son", "Author", None) == key
    assert repeat_key(prefix + "b farklı son", "Other", None) != key


async def test_repeats_before_target_and_earliest_replaces_a_full_page_winner() -> None:
    text = "Paketim hâlâ teslim edilmedi. " * 4
    stored = repeat_key(text, None, "3")
    assert stored

    async def lookup(keys: set[RepeatKey]) -> dict[RepeatKey, datetime]:
        assert stored in keys
        return {stored: datetime(2026, 1, 1, tzinfo=UTC)}

    def post(day: int, author: int, body: str = text) -> dict[str, str]:
        return {
            "id": str(day),
            "author_id": str(author),
            "created_at": f"2026-02-{day:02}T10:00:00Z",
            "text": f"@Hedef {body} #tag{day}",
        }

    data = [
        post(9, 1),
        post(8, 2),
        post(7, 3, text + "İade istiyorum."),
        post(6, 1, text.replace("teslim", "teslimmmmm") + "Hâlâ bekliyorum."),
        post(5, 1, "Kısa metin"),
        post(4, 1, "Kısa metin"),
        post(3, 1, text + "Yardım eder misiniz?"),
        post(2, 4),
    ]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": data, "meta": {}}))
    result = await fetch_tweets(
        provider=XApi("stub", transport=transport), term="Hedef", count=4, lookup_repeats=lookup
    )
    assert [t.id for t in result.tweets] == ["3", "8", "5", "4"]
    meta = result.accounting(4, 3, 0, 0)
    counts = meta["dropped"]
    assert isinstance(counts, dict)
    assert counts["duplicate"] == 3 and counts["ai"] == counts["over_target"] == 1
    assert meta["fetched"] == 3 + sum(counts.values()) == 8
