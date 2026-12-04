from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

import asyncpg
from pydantic import SecretStr
from sqlalchemy import URL, RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from imga_api.services.connector_adapter import ConnectorResult
from imga_api.services.intelligence_schemas import CustomerProfile
from imga_api.services.internal_source_sql import STREAM_SQL, TENANT_SQL
from imga_api.services.source_record import SourceRecord
from imga_api.services.trendyol_mask import mask_text

RECORD_STREAMS = {"messai": ("conversation_day", "social_comment"), "asakai": ("review", "ticket")}
PROFILE_STREAM = {"messai": "contacts", "asakai": "customers"}
SOURCE_SCHEMAS = {"messai": "public", "asakai": "core"}
ExistingRecords = Callable[[str, list[str]], Awaitable[set[str]]]
_PAGE_SIZE = 500


class InternalSourceError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@asynccontextmanager
async def source_session(kind: str, dsn: SecretStr | None) -> AsyncIterator[AsyncConnection]:
    if dsn is None or not dsn.get_secret_value().strip():
        raise InternalSourceError("source_not_configured")
    schema = SOURCE_SCHEMAS[kind]
    if not re.fullmatch(r"[a-z_][a-z_0-9]*", schema):
        raise ValueError("invalid source schema")
    uri = dsn.get_secret_value()
    if uri.startswith("postgresql+asyncpg://"):
        uri = "postgresql://" + uri.removeprefix("postgresql+asyncpg://")

    async def connect() -> asyncpg.Connection:
        return await asyncpg.connect(
            dsn=uri,
            timeout=30,
            command_timeout=60,
            server_settings={
                "default_transaction_read_only": "on",
                "default_transaction_isolation": "repeatable read",
                "statement_timeout": "30s",
                "TimeZone": "UTC",
                "search_path": f'pg_catalog, "{schema}", pg_temp',
            },
        )

    engine = create_async_engine(
        URL.create("postgresql+asyncpg"),
        async_creator=connect,
        poolclass=NullPool,
        hide_parameters=True,
    )
    try:
        async with engine.connect() as db, db.begin():
            yield db
    except InternalSourceError:
        raise
    except Exception:
        raise InternalSourceError("source_unavailable") from None
    finally:
        await engine.dispose()


def _watermark(raw: object, start: datetime) -> tuple[datetime, str]:
    if raw is None:
        return start, ""
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), str):
        raise ValueError("invalid source watermark")
    stamp = datetime.fromisoformat(str(raw["ts"]))
    if stamp.tzinfo is None:
        raise ValueError("invalid source watermark")
    return stamp, raw["id"]


def scan_floor(raw: object, initial: datetime) -> datetime:
    if raw is None:
        return initial
    high_ts, _ = _watermark(raw, initial)
    floor = high_ts - timedelta(days=2)
    if isinstance(raw, dict) and raw.get("retry_from") is not None:
        floor = min(floor, datetime.fromisoformat(str(raw["retry_from"])))
    return floor


def _later_id(stream: str, candidate: str, current: str) -> bool:
    if not current:
        return True
    if stream in ("review", "ticket"):
        return int(candidate) > int(current)
    return candidate > current


def _permalink(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme not in ("", "https", "http"):
        return None
    if not host and (parts.scheme or parts.netloc or value.lstrip().startswith("//")):
        return None
    if ":" in host:
        host = f"[{host}]"
    link = urlunsplit((parts.scheme, host, parts.path, "", ""))
    if not link or not link.isprintable() or "\\" in link or any(ch.isspace() for ch in link):
        return None
    return link


async def _unseen_rows(
    db: AsyncConnection,
    stream: str,
    params: dict[str, object],
    prior: object,
    initial: datetime,
    existing_records: ExistingRecords,
    result: ConnectorResult,
) -> AsyncIterator[RowMapping]:
    high_ts, high_id = _watermark(prior, initial)
    position = dict(prior) if isinstance(prior, dict) else {"ts": high_ts.isoformat(), "id": ""}
    result.cursors[stream] = position
    scan_ts, scan_id = scan_floor(prior, initial), ""
    while True:
        rows = (
            (
                await db.execute(
                    text(STREAM_SQL[stream]),
                    {**params, "cursor_ts": scan_ts, "cursor_id": scan_id, "row_limit": _PAGE_SIZE},
                )
            )
            .mappings()
            .all()
        )
        if rows:
            known = await existing_records(stream, [row["external_id"] for row in rows])
            for row in rows:
                if row["external_id"] in known:
                    result.known_counts[stream] = result.known_counts.get(stream, 0) + 1
                else:
                    yield row
                scan_ts, scan_id = row["cursor_ts"], str(row["cursor_id"])
                if scan_ts > high_ts or (
                    scan_ts == high_ts and _later_id(stream, scan_id, high_id)
                ):
                    high_ts, high_id = scan_ts, scan_id
                    position.update(ts=high_ts.isoformat(), id=high_id)
        if len(rows) < _PAGE_SIZE:
            position.pop("retry_from", None)
            position.pop("retry_token", None)
            return


async def fetch_internal(
    kind: str,
    dsn: SecretStr | None,
    external_account_id: str,
    streams: list[str],
    cursor: Mapping[str, object],
    *,
    backfill_days: int,
    end_at: datetime,
    max_rows: int,
    existing_records: ExistingRecords,
) -> ConnectorResult:
    if kind not in RECORD_STREAMS or not 1 <= backfill_days <= 365 or max_rows < 1:
        raise ValueError("invalid source request")
    profile_stream = PROFILE_STREAM[kind]
    if not streams or set(streams).difference((*RECORD_STREAMS[kind], profile_stream)):
        raise ValueError("invalid source streams")
    end_at = end_at.astimezone(UTC)
    try:
        tenant_id = UUID(external_account_id) if kind == "messai" else int(external_account_id)
    except ValueError:
        raise InternalSourceError("source_tenant_not_found") from None
    result = ConnectorResult()
    async with source_session(kind, dsn) as db:
        if await db.scalar(text(TENANT_SQL), {"tenant_id": tenant_id}) is None:
            raise InternalSourceError("source_tenant_not_found")
        params: dict[str, object] = {"tenant_id": tenant_id, "end_at": end_at}
        initial = end_at - timedelta(days=backfill_days)
        pages: dict[str, AsyncIterator[RowMapping]] = {}
        heads: dict[str, RowMapping] = {}
        for stream in dict.fromkeys(streams):
            if stream == profile_stream:
                profiles = (await db.execute(text(STREAM_SQL[stream]), params)).mappings()
                result.profiles = [
                    CustomerProfile.model_validate(
                        {**profile, "source": kind, "observed_on": end_at.date()}
                    )
                    for profile in profiles
                ]
                previous_ts, _ = _watermark(cursor.get(stream), end_at)
                result.cursors[stream] = {"ts": max(previous_ts, end_at).isoformat(), "id": ""}
                continue
            pages[stream] = _unseen_rows(
                db, stream, params, cursor.get(stream), initial, existing_records, result
            )
            head = await anext(pages[stream], None)
            if head is not None:
                heads[stream] = head
        while heads and len(result.records) < max_rows:
            stream = min(heads, key=lambda name: heads[name]["cursor_ts"])
            row = heads.pop(stream)
            body = mask_text(row["text"], ())
            if body:
                result.records.append(
                    SourceRecord(
                        kind=stream,
                        external_id=row["external_id"],
                        text=body,
                        occurred_at=row["occurred_at"],
                        channel=row["channel"],
                        product=mask_text(row["product"], ()) if row.get("product") else None,
                        url=_permalink(row.get("url")),
                        customer_external_id=row.get("customer_external_id"),
                        star_rating=row.get("star_rating"),
                    )
                )
            else:
                result.skipped_invalid += 1
            head = await anext(pages[stream], None)
            if head is not None:
                heads[stream] = head
        result.has_more = bool(heads)
    return result
