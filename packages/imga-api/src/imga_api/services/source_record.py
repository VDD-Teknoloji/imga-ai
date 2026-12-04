from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, TextIO

CONNECTOR_COLUMNS = (
    "yorum",
    "tarih",
    "kaynak",
    "bağlantı",
    "kanal",
    "ürün",
    "müşteri_id",
    "dış_kimlik",
    "yıldız",
)


@dataclass(frozen=True, slots=True)
class SourceRecord:
    kind: str
    external_id: str
    text: str
    occurred_at: datetime | None
    channel: str
    product: str | None = None
    url: str | None = None
    customer_external_id: str | None = None
    star_rating: int | None = None


class SourcePageStore(Protocol):
    async def get_page(
        self,
        kind: str,
        start_ms: int,
        end_ms: int,
        page: int,
    ) -> tuple[bool, int, int] | None: ...

    async def save_page(
        self,
        kind: str,
        start_ms: int,
        end_ms: int,
        page: int,
        records: list[SourceRecord],
        more: bool,
        skipped: int,
    ) -> None: ...


def write_canonical_csv(
    output: TextIO,
    records: Iterable[SourceRecord],
    *,
    source: str,
    header: bool = True,
) -> None:
    writer = csv.writer(output)
    if header:
        writer.writerow(CONNECTOR_COLUMNS)
    for row in records:
        writer.writerow(
            (
                row.text,
                row.occurred_at.isoformat() if row.occurred_at is not None else None,
                source,
                row.url,
                row.channel,
                row.product,
                row.customer_external_id,
                row.external_id,
                row.star_rating,
            )
        )


def canonical_csv(records: Iterable[SourceRecord], *, source: str) -> bytes:
    output = io.StringIO(newline="")
    write_canonical_csv(output, records, source=source)
    return output.getvalue().encode("utf-8")
