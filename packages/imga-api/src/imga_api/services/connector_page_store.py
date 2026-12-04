from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from imga_api.services.source_record import SourceRecord


class ConnectorPageStore:
    def __init__(self, path: Path) -> None:
        self.path = path

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS pages (
                    kind TEXT, start_ms INTEGER, end_ms INTEGER, page INTEGER,
                    more INTEGER, valid_count INTEGER, skipped INTEGER,
                    PRIMARY KEY (kind, start_ms, end_ms, page)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS records (
                    kind TEXT, external_id TEXT, text TEXT, occurred_at TEXT, channel TEXT,
                    product TEXT, url TEXT, customer_external_id TEXT, star_rating INTEGER,
                    PRIMARY KEY (kind, external_id)
                ) WITHOUT ROWID;
                CREATE INDEX IF NOT EXISTS records_by_date ON records(occurred_at, kind, external_id);
            """)

    def discard(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning("Connector page file pending scheduled cleanup")

    async def get_page(
        self, kind: str, start_ms: int, end_ms: int, page: int
    ) -> tuple[bool, int, int] | None:
        def read() -> tuple[bool, int, int] | None:
            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute(
                    "SELECT more, valid_count, skipped FROM pages "
                    "WHERE kind=? AND start_ms=? AND end_ms=? AND page=?",
                    (kind, start_ms, end_ms, page),
                ).fetchone()
                return (bool(row[0]), int(row[1]), int(row[2])) if row is not None else None

        return await asyncio.to_thread(read)

    async def save_page(
        self,
        kind: str,
        start_ms: int,
        end_ms: int,
        page: int,
        records: list[SourceRecord],
        more: bool,
        skipped: int,
    ) -> None:
        def write() -> None:
            with closing(sqlite3.connect(self.path)) as db, db:
                saved = db.execute(
                    "INSERT OR IGNORE INTO pages VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (kind, start_ms, end_ms, page, more, len(records), skipped),
                )
                if saved.rowcount:
                    db.executemany(
                        "INSERT OR IGNORE INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            (
                                r.kind,
                                r.external_id,
                                r.text,
                                r.occurred_at.astimezone(UTC).isoformat()
                                if r.occurred_at
                                else None,
                                r.channel,
                                r.product,
                                r.url,
                                r.customer_external_id,
                                r.star_rating,
                            )
                            for r in records
                        ),
                    )

        await asyncio.to_thread(write)

    def ordered_records(self) -> Iterator[SourceRecord]:
        with closing(sqlite3.connect(self.path)) as db:
            for kind, key, text, date, channel, product, url, customer, stars in db.execute(
                "SELECT kind, external_id, text, occurred_at, channel, product, url, "
                "customer_external_id, star_rating FROM records ORDER BY occurred_at, kind, external_id"
            ):
                yield SourceRecord(
                    kind,
                    key,
                    text,
                    datetime.fromisoformat(date) if date else None,
                    channel,
                    product,
                    url,
                    customer,
                    stars,
                )
