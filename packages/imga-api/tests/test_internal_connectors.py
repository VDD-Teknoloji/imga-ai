from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch
from uuid import UUID

import asyncpg
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

# isort: split
from imga_api.services.internal_connector import (
    ExistingRecords,
    InternalSourceError,
    fetch_internal,
    source_session,
)
from imga_api.services.source_record import SourceRecord
from imga_api.services.trendyol_mask import MAX_TEXT

if TYPE_CHECKING:
    from tests.internal_source_fixture import SourceFixture

pytest_plugins = ("tests.internal_source_fixture",)

END = datetime(2024, 5, 2, 3, tzinfo=UTC)


def ledger(*accepted: SourceRecord) -> ExistingRecords:
    known = {(record.kind, record.external_id) for record in accepted}

    async def existing(stream: str, ids: list[str]) -> set[str]:
        return {key for key in ids if (stream, key) in known}

    return existing


async def test_messai_completed_days_comments_profiles_and_cursor(sources: SourceFixture) -> None:
    tenant, foreign, channel, conversation, contact = (UUID(int=i) for i in range(1, 6))
    async with sources.seed("messai") as db:
        await db.execute(
            text("INSERT INTO tenants (id) VALUES (:a), (:b)"), {"a": tenant, "b": foreign}
        )
        await db.execute(
            text(
                "INSERT INTO channel_connections (id, tenant_id, channel) VALUES (:c, :t, 'whatsapp')"
            ),
            {"t": tenant, "c": channel},
        )
        await db.execute(
            text("""INSERT INTO conversations
                (id, tenant_id, contact_id, channel_connection_id, deleted_at, spam_at)
                VALUES (:id, :tenant, :contact, :channel, :deleted, :spam)"""),
            [
                {
                    "id": cid,
                    "tenant": tenant,
                    "contact": contact,
                    "channel": channel,
                    "deleted": deleted,
                    "spam": spam,
                }
                for cid, deleted, spam in (
                    (conversation, None, None),
                    (UUID(int=6), END, None),
                    (UUID(int=7), None, END),
                )
            ],
        )
        valid_time = datetime(2024, 4, 30, 23, 58, tzinfo=UTC)
        await db.execute(
            text("""INSERT INTO messages
                (id, tenant_id, conversation_id, body, direction, source, created_at, sent_at)
                VALUES (:id, :tenant, :cid, :body, :direction, :source, :created, :sent)"""),
            [
                {
                    "id": UUID(int=n),
                    "tenant": tid,
                    "cid": cid,
                    "body": body,
                    "direction": direction,
                    "source": author,
                    "created": time,
                    "sent": None,
                }
                for n, (tid, cid, body, direction, author, time) in enumerate(
                    [
                        (
                            tenant,
                            conversation,
                            "son",
                            "in",
                            "customer",
                            valid_time + timedelta(minutes=5),
                        ),
                        (tenant, conversation, "ilk", "in", "customer", valid_time),
                        (
                            tenant,
                            conversation,
                            "henüz bitmedi",
                            "in",
                            "customer",
                            END - timedelta(minutes=2),
                        ),
                        (tenant, conversation, "giden", "out", "customer", valid_time),
                        (tenant, conversation, "sistem", "in", "system", valid_time),
                        (tenant, conversation, "   ", "in", "customer", valid_time),
                        (tenant, UUID(int=6), "silinmiş", "in", "customer", valid_time),
                        (tenant, UUID(int=7), "spam", "in", "customer", valid_time),
                        (foreign, conversation, "diğer kiracı", "in", "customer", valid_time),
                    ],
                    20,
                )
            ],
        )
        await db.execute(
            text("""INSERT INTO social_comments
                (id, tenant_id, platform, text, permalink, created_at, is_hidden, status, rating)
                VALUES (:id, :tenant, 'instagram', :body, :link, :time, :hidden, :status, 4)"""),
            [
                {
                    "id": UUID(int=n),
                    "tenant": tid,
                    "body": body,
                    "hidden": hidden,
                    "status": status,
                    "link": (
                        "https://sample:sample@social.example.invalid:8443/post?key=hidden#private"
                        if hidden
                        else "/post?reader=sample@example.invalid#private"
                    ),
                    "time": valid_time - timedelta(minutes=1) if hidden else valid_time,
                }
                for n, (tid, body, hidden, status) in enumerate(
                    [
                        (tenant, "yorum", False, "open"),
                        (tenant, "gizli", True, "open"),
                        (tenant, "silinmiş", False, "deleted"),
                        (tenant, "  ", False, "open"),
                        (foreign, "diğer", False, "open"),
                    ],
                    40,
                )
            ],
        )
    streams = ["conversation_day", "social_comment", "contacts"]
    before_grace = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        streams,
        {},
        backfill_days=5,
        end_at=END - timedelta(microseconds=1),
        max_rows=10,
        existing_records=ledger(),
    )
    assert [r.kind for r in before_grace.records] == ["social_comment"]
    async with sources.seed("messai") as db:
        await db.execute(
            text("""INSERT INTO messages
                (id, tenant_id, conversation_id, body, direction, source, created_at, sent_at)
                VALUES (:id, :tid, :cid, 'geç', 'in', 'customer', :created, :sent)"""),
            {
                "id": UUID(int=90),
                "tid": tenant,
                "cid": conversation,
                "created": END - timedelta(minutes=5),
                "sent": END - timedelta(hours=7),
            },
        )
    first = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        streams,
        before_grace.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=10,
        existing_records=ledger(),
    )
    rows = {record.external_id: record for record in first.records}
    conv_id, comment_id = f"conv:{conversation}:2024-05-01", f"sc:{UUID(int=40)}"
    assert rows.keys() == {conv_id, comment_id}
    assert (rows[conv_id].text, rows[conv_id].channel, rows[conv_id].customer_external_id) == (
        "ilk son geç",
        "WhatsApp",
        f"ms-{contact}",
    )
    assert rows[conv_id].occurred_at == END - timedelta(hours=7)
    comment = rows[comment_id]
    assert (comment.text, comment.channel, comment.star_rating, comment.url) == (
        "yorum",
        "Instagram Yorum",
        4,
        "/post",
    )
    assert [profile.external_id for profile in first.profiles] == [f"ms-{contact}"]
    assert first.profiles[0].name == f"Müşteri {str(contact)[:8]}"
    assert {"conversation_day", "social_comment"} <= first.cursors.keys()
    second = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        streams,
        first.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=10,
        existing_records=ledger(*first.records),
    )
    assert not second.records
    day_later = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        streams,
        first.cursors,
        backfill_days=5,
        end_at=END + timedelta(days=1),
        max_rows=10,
        existing_records=ledger(*first.records),
    )
    assert [(row.external_id, row.text) for row in day_later.records] == [
        (f"conv:{conversation}:2024-05-02", "henüz bitmedi")
    ]
    async with sources.seed("messai") as db:
        await db.execute(
            text("UPDATE social_comments SET is_hidden = false WHERE id = :id"),
            {"id": UUID(int=41)},
        )
    unhidden = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        ["social_comment"],
        first.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*first.records),
    )
    assert [r.external_id for r in unhidden.records] == [f"sc:{UUID(int=41)}"]
    assert unhidden.records[0].url == "https://social.example.invalid/post"
    assert unhidden.cursors["social_comment"] == first.cursors["social_comment"]


async def test_conversation_day_includes_visible_messages_at_cutoff(sources: SourceFixture) -> None:
    tenant, mixed, boundary_only = (UUID(int=i) for i in (10, 20, 30))
    tick = timedelta(microseconds=1)
    async with sources.seed("messai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (:tid)"), {"tid": tenant})
        await db.execute(
            text("INSERT INTO conversations (id, tenant_id) VALUES (:cid, :tid)"),
            [{"cid": mixed, "tid": tenant}, {"cid": boundary_only, "tid": tenant}],
        )
        await db.execute(
            text("""INSERT INTO messages
                (id, tenant_id, conversation_id, direction, source, body, created_at, sent_at)
                VALUES (:id, :tid, :cid, 'in', 'customer', :body, :created, :sent)"""),
            [
                {
                    "id": UUID(int=i),
                    "tid": tenant,
                    "cid": cid,
                    "body": body,
                    "created": created,
                    "sent": END - timedelta(hours=7) + i * tick,
                }
                for i, (cid, body, created) in enumerate(
                    [
                        (mixed, "ilk", END - tick),
                        (mixed, "eşit", END),
                        (mixed, "sonra", END + tick),
                        (boundary_only, "tek", END),
                    ],
                    1,
                )
            ],
        )

    async def read(at: datetime) -> dict[str, str]:
        result = await fetch_internal(
            "messai",
            sources.dsn,
            str(tenant),
            ["conversation_day"],
            {},
            backfill_days=2,
            end_at=at,
            max_rows=10,
            existing_records=ledger(),
        )
        return {r.external_id: r.text for r in result.records}

    first_id = f"conv:{mixed}:2024-05-01"
    second_id = f"conv:{boundary_only}:2024-05-01"
    assert await read(END - tick) == {}
    assert await read(END) == {first_id: "ilk eşit", second_id: "tek"}
    assert await read(END + tick) == {first_id: "ilk eşit sonra", second_id: "tek"}


async def test_review_product_mask_and_optional_rating(sources: SourceFixture) -> None:
    ratings = (None, -1, 0, 1, 3, 5, 6)
    async with sources.seed("asakai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (55)"))
        await db.execute(
            text("""INSERT INTO reviews (id, tenant_id, product_name, rating, body, synced_at)
                VALUES (:id, 55, :product, :rating, 'iyi', :stamp)"""),
            [
                {
                    "id": i,
                    "product": "Kupa\x01sample@example.invalid",
                    "rating": rating,
                    "stamp": END - timedelta(days=1),
                }
                for i, rating in enumerate(ratings, 1)
            ],
        )
    result = await fetch_internal(
        "asakai",
        sources.dsn,
        "55",
        ["review"],
        {},
        backfill_days=5,
        end_at=END,
        max_rows=10,
        existing_records=ledger(),
    )
    assert [r.external_id for r in result.records] == [f"rv:{i}" for i in range(1, 8)]
    assert {r.product for r in result.records} == {"Kupa [e-posta]"}
    assert [r.star_rating for r in result.records] == [None, None, None, 1, 3, 5, None]


async def test_asakai_streams_order_windows_and_equal_time_cursor(sources: SourceFixture) -> None:
    async with sources.seed("asakai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (101), (102)"))
        await db.execute(
            text("""INSERT INTO reviews
                (id, tenant_id, product_name, rating, body, is_approved, created_at_platform, synced_at)
                VALUES (:id, :tenant, 'Kupa', 5, :body, false, :time, :time)"""),
            [
                {"id": i, "tenant": tenant, "body": body, "time": END - timedelta(days=1)}
                for i, tenant, body in (
                    (1, 101, "iyi"),
                    (2, 101, "  "),
                    (3, 102, "diğer"),
                    (4, 101, "güzel"),
                )
            ],
        )
        await db.execute(
            text("""INSERT INTO tickets
                (id, tenant_id, subject, customer_name, messages, status_canonical, created_at_platform, synced_at)
                VALUES (:id, :tenant, 'Konu', 'fixture-buyer', CAST(:messages AS jsonb), :status, :time, :time)"""),
            [
                {
                    "id": i,
                    "tenant": tid,
                    "messages": '[{"sender":"fixture-buyer","body":"soruyorum"},'
                    '{"sender":"fixture-agent","body":"ajan yanıtı"}]',
                    "status": status,
                    "time": END - timedelta(days=2),
                }
                for i, tid, status in ((1, 101, "closed"), (2, 101, "open"), (3, 102, "closed"))
            ],
        )
        await db.execute(
            text("""INSERT INTO customers (tenant_id, platform_native_id)
                VALUES (:tenant, :id)"""),
            [
                {"tenant": tid, "id": key}
                for tid, key in [
                    (101, "123456"),
                    (101, str(UUID(int=999))),
                    (101, "100"),
                    (101, "200"),
                    (102, "300"),
                ]
            ],
        )
        await db.execute(
            text("""INSERT INTO orders (tenant_id, customer_native_id, ordered_at, status_canonical)
                VALUES (:tenant, :key, :time, :status)"""),
            [
                {"tenant": tid, "key": key, "time": END - timedelta(days=days), "status": status}
                for tid, key, days, status in [
                    (101, "123456", 5, "delivered"),
                    (101, "123456", 36, "delivered"),
                    (101, "123456", 1, "cancelled"),
                    (101, "123456", 64, "delivered"),
                    (102, "123456", 2, "delivered"),
                    (101, str(UUID(int=999)), 64, "delivered"),
                    (101, "100", 366, "delivered"),
                    (101, "200", 1, "canceled"),
                    (101, "300", 1, "delivered"),
                ]
            ],
        )
    first = await fetch_internal(
        "asakai",
        sources.dsn,
        "101",
        ["review", "ticket", "customers"],
        {},
        backfill_days=5,
        end_at=END,
        max_rows=10,
        existing_records=ledger(),
    )
    rows = {row.external_id: row for row in first.records}
    assert rows.keys() == {"rv:1", "rv:4", "tk:1"}
    assert all(row.customer_external_id is None for row in rows.values())
    assert (rows["rv:1"].star_rating, rows["rv:1"].channel, rows["rv:1"].product) == (
        5,
        "Mağaza Yorumu",
        "Kupa",
    )
    assert rows["tk:1"].text == "Konu soruyorum"
    assert rows["tk:1"].channel == "Destek Talebi"
    assert [
        (p.external_id, p.name, p.last_activity_on, p.orders_current_30d, p.orders_previous_30d)
        for p in first.profiles
    ] == [
        ("ak-123456", "Müşteri 123456", (END - timedelta(days=5)).date(), 1, 1),
        (f"ak-{UUID(int=999)}", "Müşteri 0003e7", (END - timedelta(days=64)).date(), 0, 0),
    ]
    one = await fetch_internal(
        "asakai",
        sources.dsn,
        "101",
        ["review"],
        {},
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(),
    )
    two = await fetch_internal(
        "asakai",
        sources.dsn,
        "101",
        ["review"],
        one.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*one.records),
    )
    assert [row.external_id for row in [*one.records, *two.records]] == ["rv:1", "rv:4"]
    assert one.has_more and one.cursors["review"] != two.cursors["review"]


@pytest.mark.parametrize(
    ("kind", "sql"),
    [
        ("messai", "SELECT author_name FROM social_comments"),
        ("asakai", "SELECT customer_name FROM reviews"),
        ("asakai", "SELECT email, phone, full_name FROM customers"),
        ("asakai", "SELECT last_order_at FROM customers"),
    ],
)
async def test_role_cannot_read_personal_columns(
    sources: SourceFixture, kind: str, sql: str
) -> None:
    async with source_session(kind, sources.dsn) as db:
        with pytest.raises(DBAPIError) as error:
            await db.execute(text(sql))
        assert getattr(error.value.orig, "sqlstate", None) == "42501"


async def test_source_session_rejects_even_granted_writes(sources: SourceFixture) -> None:
    with patch.object(asyncpg, "connect", wraps=asyncpg.connect) as connect:
        async with source_session("asakai", sources.dsn) as probe:
            assert await probe.scalar(text("SELECT 1")) == 1
        assert connect.call_args.kwargs["command_timeout"] == 60
    async with source_session("asakai", sources.dsn) as db:
        assert await db.scalar(text("SHOW default_transaction_read_only")) == "on"
        assert await db.scalar(text("SHOW transaction_read_only")) == "on"
        assert (
            await db.scalar(text("SELECT setting FROM pg_settings WHERE name='statement_timeout'"))
            == "30000"
        )
        with pytest.raises(DBAPIError) as error:
            await db.execute(text("INSERT INTO write_probe VALUES (1)"))
        assert getattr(error.value.orig, "sqlstate", None) == "25006"


async def test_source_errors_are_sanitized(
    sources: SourceFixture, caplog: pytest.LogCaptureFixture
) -> None:
    for dsn, code in [
        (None, "source_not_configured"),
        (sources.dsn, "source_tenant_not_found"),
        (SecretStr(sources.password_marker), "source_unavailable"),
    ]:
        with pytest.raises(InternalSourceError) as error:
            await fetch_internal(
                "asakai",
                dsn,
                "101",
                ["review"],
                {},
                backfill_days=5,
                end_at=END,
                max_rows=10,
                existing_records=ledger(),
            )
        assert error.value.code == code
        assert sources.password_marker not in str(error.value) + caplog.text


async def test_profile_source_returns_newest_5000(sources: SourceFixture) -> None:
    async with sources.seed("asakai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (101)"))
        await db.execute(
            text("""INSERT INTO customers (tenant_id, platform_native_id)
            SELECT 101, n::text FROM generate_series(1, 5001) n"""),
        )
        await db.execute(
            text("""INSERT INTO orders (tenant_id, customer_native_id, status_canonical, ordered_at)
            SELECT 101, n::text, 'delivered', CAST(:time AS timestamptz) - n * interval '1 minute'
            FROM generate_series(1, 5001) n"""),
            {"time": END},
        )
    previous = {"customers": {"ts": (END + timedelta(days=1)).isoformat(), "id": ""}}
    result = await fetch_internal(
        "asakai",
        sources.dsn,
        "101",
        ["customers"],
        previous,
        backfill_days=5,
        end_at=END,
        max_rows=10,
        existing_records=ledger(),
    )
    assert {p.external_id for p in result.profiles} == {f"ak-{n}" for n in range(1, 5001)}
    assert {p.observed_on for p in result.profiles} == {END.date()}
    assert result.cursors == previous


async def test_overlap_recovers_late_commits_without_spending_budget_on_known_rows(
    sources: SourceFixture,
) -> None:
    high = END - timedelta(hours=1)
    floor = high - timedelta(days=2)
    async with sources.seed("asakai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (11)"))
        await db.execute(
            text("""INSERT INTO reviews (id, tenant_id, body, synced_at)
                SELECT n, 11, 'örnek', CAST(:stamp AS timestamptz)
                FROM generate_series(1, 501) n"""),
            {"stamp": high},
        )
    async with sources.seed("asakai") as writer:
        await writer.execute(
            text(
                "INSERT INTO reviews (id, tenant_id, body, synced_at) VALUES (:id, 11, 'geç', :ts)"
            ),
            [
                {"id": 502, "ts": floor},
                {"id": 503, "ts": floor - timedelta(microseconds=1)},
                {"id": 504, "ts": high + timedelta(minutes=1)},
                {"id": 505, "ts": floor - timedelta(microseconds=1)},
            ],
        )
        first = await fetch_internal(
            "asakai",
            sources.dsn,
            "11",
            ["review"],
            {},
            backfill_days=5,
            end_at=END,
            max_rows=510,
            existing_records=ledger(),
        )
    assert len(first.records) == 501
    second = await fetch_internal(
        "asakai",
        sources.dsn,
        "11",
        ["review"],
        first.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*first.records),
    )
    assert [r.external_id for r in second.records] == ["rv:502"]
    assert second.cursors == first.cursors and second.has_more
    assert second.known_counts == {"review": 501}
    third = await fetch_internal(
        "asakai",
        sources.dsn,
        "11",
        ["review"],
        second.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*first.records, *second.records),
    )
    assert [r.external_id for r in third.records] == ["rv:504"]
    assert third.cursors["review"] == {"ts": (high + timedelta(minutes=1)).isoformat(), "id": "504"}
    assert not third.has_more
    retry = {
        "review": {
            "ts": (high + timedelta(minutes=1)).isoformat(),
            "id": "504",
            "retry_from": (floor - timedelta(days=1)).isoformat(),
            "retry_token": "retry-1",
        }
    }
    retried = await fetch_internal(
        "asakai",
        sources.dsn,
        "11",
        ["review"],
        retry,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*first.records, *second.records, *third.records),
    )
    assert [r.external_id for r in retried.records] == ["rv:503"]
    assert retried.has_more and retried.cursors == retry
    completed = await fetch_internal(
        "asakai",
        sources.dsn,
        "11",
        ["review"],
        retried.cursors,
        backfill_days=5,
        end_at=END,
        max_rows=1,
        existing_records=ledger(*first.records, *second.records, *third.records, *retried.records),
    )
    assert [r.external_id for r in completed.records] == ["rv:505"]
    assert not completed.has_more and completed.cursors == third.cursors


async def test_long_conversation_and_personal_patterns_are_safe_before_batch(
    sources: SourceFixture,
) -> None:
    tenant, conversation = UUID(int=10), UUID(int=11)
    stamp = END - timedelta(days=2)
    digits = [1] * 9
    digits.append((7 * sum(digits[::2]) - sum(digits[1::2])) % 10)
    identity = "".join(map(str, [*digits, sum(digits) % 10]))
    short = f"Örnek\x01metin: demo@example.invalid, +1 202 555 0100; {identity}; TR00{'0' * 22}"
    prefix = "x" * (MAX_TEXT - 5) + " "
    async with sources.seed("messai") as db:
        await db.execute(text("INSERT INTO tenants (id) VALUES (:tid)"), {"tid": tenant})
        await db.execute(
            text("INSERT INTO conversations (id, tenant_id) VALUES (:cid, :tid)"),
            {"cid": conversation, "tid": tenant},
        )
        await db.execute(
            text("""INSERT INTO messages (id, conversation_id, tenant_id, direction, source, body, created_at)
                SELECT CAST(md5(CAST(n AS text)) AS uuid), :cid, :tid, 'in', 'customer',
                    CASE WHEN n = 1 THEN CAST(:intro AS text) ELSE repeat('x', 5000) END,
                    CAST(:stamp AS timestamptz) + n * interval '1 second'
                FROM generate_series(1, 27) n"""),
            {
                "cid": conversation,
                "tid": tenant,
                "stamp": stamp,
                "intro": prefix + "demo@example.invalid",
            },
        )
        await db.execute(
            text("""INSERT INTO social_comments (id, tenant_id, text, created_at, is_hidden, status)
                VALUES (:id, :tid, :body, :stamp, false, 'open')"""),
            {"id": UUID(int=12), "tid": tenant, "body": short, "stamp": stamp},
        )
    result = await fetch_internal(
        "messai",
        sources.dsn,
        str(tenant),
        ["conversation_day", "social_comment"],
        {},
        backfill_days=5,
        end_at=END,
        max_rows=2,
        existing_records=ledger(),
    )
    assert {r.kind: r.text for r in result.records} == {
        "conversation_day": prefix,
        "social_comment": "Örnek metin: [e-posta], [telefon]; [kimlik no]; [iban]",
    }
