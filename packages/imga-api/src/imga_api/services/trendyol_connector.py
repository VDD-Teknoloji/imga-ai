from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import threading
import time
import unicodedata
import warnings
import zlib
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from datetime import time as clock_time
from decimal import ROUND_HALF_UP, Decimal
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
from zipfile import ZipFile

import httpx
from openpyxl import load_workbook
from openpyxl.cell.read_only import EmptyCell, ReadOnlyCell
from pydantic import SecretStr

from imga_api.services.source_record import SourcePageStore, SourceRecord
from imga_api.services.trendyol_mask import CONTROL_CHARS, MAX_TEXT
from imga_api.services.trendyol_mask import clean_text as _clean
from imga_api.services.trendyol_mask import mask_text as _private_text

MAX_REVIEW_FILE_BYTES = 5 * 1024 * 1024
_MAX_PAGE_BYTES = 5 * 1024 * 1024
_PACE_TIMEOUT = 10.0
_MAX_RETRY_WAIT = 15
_DAY_MS = 86_400_000
_TR_TIME = timezone(timedelta(hours=3))
_UNAVAILABLE = "trendyol_unavailable"
_BAD_FILE = "trendyol_bad_file"
AUTH_ERRORS = frozenset({"trendyol_auth_failed", "trendyol_forbidden"})
_STOP_WINDOW_ERRORS = AUTH_ERRORS | {"trendyol_rate_limited"}
_ERROR_PRIORITY = {"trendyol_rate_limited": 1, "trendyol_forbidden": 2, "trendyol_auth_failed": 3}
_REQUEST_LOCK = threading.Lock()
_INTERACTIVE_SLOTS = threading.BoundedSemaphore(4)
# Python 3.11/3.12 share warning filters between concurrent XLSX reader threads.
_XLSX_WARNING_LOCK = threading.Lock()
_next_request = 0.0


class TrendyolError(Exception):
    def __init__(
        self, code: str, errors: dict[str, str] | None = None, *, skipped_invalid: int = 0
    ) -> None:
        self.code = code
        self.errors = errors or {}
        self.skipped_invalid = skipped_invalid
        super().__init__(code)


def preferred_error(codes: Iterable[str]) -> str:
    return max(codes, key=lambda code: _ERROR_PRIORITY.get(code, 0))


@dataclass(frozen=True, slots=True)
class TrendyolCredentials:
    seller_id: str
    api_key: SecretStr
    api_secret: SecretStr


@dataclass(slots=True)
class TrendyolResult:
    records: list[SourceRecord] = field(default_factory=list)
    partial: bool = False
    truncated: bool = False
    errors: dict[str, str] = field(default_factory=dict)
    skipped_invalid: int = 0

    @property
    def counts(self) -> dict[str, int]:
        counts = {"questions": 0, "claims": 0}
        for record in self.records:
            counts[record.kind] += 1
        return counts


async def _pace() -> None:
    global _next_request
    deadline = time.monotonic() + _PACE_TIMEOUT
    while True:
        with _REQUEST_LOCK:
            now = time.monotonic()
            delay = _next_request - now
            if now >= deadline or delay >= deadline - now:
                raise TrendyolError("trendyol_rate_limited")
            if delay <= 0:
                _next_request = now + 0.5
                return
        await asyncio.sleep(delay)


@contextmanager
def interactive_slot() -> Iterator[None]:
    if not _INTERACTIVE_SLOTS.acquire(blocking=False):
        raise TrendyolError("trendyol_rate_limited")
    try:
        yield
    finally:
        _INTERACTIVE_SLOTS.release()


def _client(
    creds: TrendyolCredentials, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    if not re.fullmatch(r"[0-9]+", creds.seller_id):
        raise TrendyolError("trendyol_auth_failed")
    return httpx.AsyncClient(
        base_url="https://apigw.trendyol.com",
        headers={
            "User-Agent": f"{creds.seller_id} - SelfIntegration",
            "storeFrontCode": "TR",
            "Accept-Encoding": "gzip, identity",
        },
        auth=(creds.api_key.get_secret_value(), creds.api_secret.get_secret_value()),
        timeout=30,
        transport=transport,
    )


def _object(value: object) -> dict[str, object]:
    if isinstance(value, dict):
        return value
    raise TrendyolError(_UNAVAILABLE)


def _retry_wait(response: httpx.Response, attempt: int) -> float:
    delay = float(2**attempt)
    header = response.headers.get("Retry-After", "")
    if response.status_code == 429 and header:
        if header.isascii() and header.isdecimal():
            seconds = header.lstrip("0")
            if len(seconds) > 2:
                raise TrendyolError("trendyol_rate_limited")
            delay = max(delay, float(seconds or "0"))
        else:
            try:
                retry_at = parsedate_to_datetime(header)
                if retry_at.tzinfo:
                    delay = max(delay, (retry_at - datetime.now(UTC)).total_seconds())
            except (ValueError, OverflowError, TypeError):
                pass
        if delay > _MAX_RETRY_WAIT:
            raise TrendyolError("trendyol_rate_limited")
    return delay


async def _page_json(response: httpx.Response) -> dict[str, object]:
    body = bytearray()
    if response.is_stream_consumed:
        if len(response.content) > _MAX_PAGE_BYTES:
            raise TrendyolError(_UNAVAILABLE)
        body.extend(response.content)
    else:
        encoding = response.headers.get("Content-Encoding", "identity").lower().strip()
        if encoding not in {"gzip", "identity"}:
            raise TrendyolError(_UNAVAILABLE)
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        wire_bytes = 0
        chunks = response.aiter_raw()
        try:
            async for chunk in chunks:
                wire_bytes += len(chunk)
                if wire_bytes > _MAX_PAGE_BYTES:
                    raise TrendyolError(_UNAVAILABLE)
                room = _MAX_PAGE_BYTES - len(body)
                payload = decoder.decompress(chunk, room + 1) if decoder else chunk
                if len(payload) > room:
                    raise TrendyolError(_UNAVAILABLE)
                body.extend(payload)
        except zlib.error:
            raise TrendyolError(_UNAVAILABLE) from None
        finally:
            if isinstance(chunks, AsyncGenerator):
                await chunks.aclose()
        if decoder and (not decoder.eof or decoder.unused_data):
            raise TrendyolError(_UNAVAILABLE)
    try:
        return _object(json.loads(body))
    except (ValueError, RecursionError):
        raise TrendyolError(_UNAVAILABLE) from None


async def _page(
    client: httpx.AsyncClient,
    seller: str,
    kind: str,
    params: dict[str, int | str],
    ensure_current: Callable[[], Awaitable[None]] | None = None,
) -> tuple[list[object], bool]:
    path = (
        f"/integration/qna/sellers/{seller}/questions/filter"
        if kind == "questions"
        else f"/integration/order/sellers/{seller}/claims"
    )
    for attempt in range(3):
        await _pace()
        if ensure_current is not None:
            await ensure_current()
        try:
            async with client.stream("GET", path, params=params) as response:
                status = response.status_code
                if response.is_success:
                    body = await _page_json(response)
                    break
                if (status == 429 or 500 <= status < 600) and attempt < 2:
                    wait = _retry_wait(response, attempt)
                else:
                    raise TrendyolError(
                        {
                            401: "trendyol_auth_failed",
                            403: "trendyol_forbidden",
                            429: "trendyol_rate_limited",
                        }.get(status, _UNAVAILABLE)
                    )
        except httpx.RequestError:
            raise TrendyolError(_UNAVAILABLE) from None
        await asyncio.sleep(wait)
    else:
        raise TrendyolError(_UNAVAILABLE)
    content = body.get("content")
    page = int(params["page"])
    if not isinstance(content, list) or body.get("page", page) != page:
        raise TrendyolError(_UNAVAILABLE)
    total = body.get("totalPages")
    if total is None and len(content) < int(params["size"]):
        return content, False
    if not isinstance(total, int) or total < 0:
        raise TrendyolError(_UNAVAILABLE)
    return content, page + 1 < total


async def verify_connection(
    credentials: TrendyolCredentials,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    with interactive_slot():
        async with _client(credentials, transport) as client:
            await _page(client, credentials.seller_id, "questions", {"page": 0, "size": 1})


def _string(value: object) -> str:
    return (
        str(value).strip() if isinstance(value, str | int) and not isinstance(value, bool) else ""
    )


def _date_from_ms(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(_string(value)) / 1000, tz=UTC)
    except (OSError, OverflowError, ValueError):
        return None


_PRIVATE_FIELDS = (
    "userName",
    "username",
    "customerId",
    "customerName",
    "customerFirstName",
    "customerLastName",
    "customerSurname",
    "customer",
    "orderNumber",
    "orderId",
    "packageNumber",
    "packageId",
    "orderPackageNumber",
    "orderPackageId",
    "orderShipmentPackageId",
    "claimShipmentPackageId",
    "shipmentPackageNumber",
    "shipmentPackageId",
    "originalShipmentPackageId",
    "customerEmail",
    "customerPhone",
)


def _private_values(*sources: Mapping[str, object]) -> set[str]:
    values = {_string(fields.get(name)) for fields in sources for name in _PRIVATE_FIELDS}
    for source in sources:
        customer = source.get("customer")
        if isinstance(customer, dict):
            values.update(
                _string(customer.get(key))
                for key in ("id", "name", "firstName", "lastName", "surname", "userName")
            )
    return values


def _url(value: object, private: Iterable[str]) -> str | None:
    try:
        raw = _string(value)
        if len(raw) > MAX_TEXT or CONTROL_CHARS.search(raw):
            return None
        parts = urlsplit(raw)
        if (
            parts.scheme not in {"http", "https"}
            or parts.username is not None
            or not parts.hostname
        ):
            return None
        product_params = [
            (key, value)
            for key, value in parse_qsl(parts.query)
            if key in {"boutiqueId", "merchantId", "itemNumber", "contentId"} and value.isdecimal()
        ]
        public_url = parts._replace(query=urlencode(product_params), fragment="").geturl()
        decoded = unquote(public_url)
        if CONTROL_CHARS.search(decoded):
            return None
        decoded = _clean(decoded)
        return public_url if _private_text(decoded, private) == decoded else None
    except ValueError:
        return None


def _identifier(value: object) -> str:
    identifier = _string(value)
    return identifier if len(identifier) <= 158 and not CONTROL_CHARS.search(identifier) else ""


def _records(kind: str, value: object) -> Iterator[SourceRecord | None]:
    if not isinstance(value, dict):
        yield None
        return
    item = value
    if kind == "questions":
        identifier = _identifier(item.get("id"))
        private = _private_values(item)
        text = _private_text(_string(item.get("text")), private)
        if not identifier or not text:
            yield None
            return
        yield SourceRecord(
            kind,
            f"q:{identifier}",
            text,
            _date_from_ms(item.get("creationDate")),
            "Trendyol Soru",
            _private_text(_string(item.get("productName")), private) or None,
            _url(item.get("webUrl"), private),
        )
        return

    occurred_at = _date_from_ms(item.get("claimDate"))
    lines = item.get("items")
    if not isinstance(lines, list):
        yield None
        return
    for line in lines:
        if not isinstance(line, dict) or not isinstance(claims := line.get("claimItems"), list):
            yield None
            continue
        order_line = line.get("orderLine")
        product_info = order_line if isinstance(order_line, dict) else line
        for claim in claims:
            if not isinstance(claim, dict):
                yield None
                continue
            identifier = _identifier(claim.get("claimItemId") or claim.get("id"))
            info = claim.get("customerClaimItemReason")
            reason = _clean(_string(info.get("name"))) if isinstance(info, dict) else ""
            if not identifier or not reason:
                yield None
                continue
            note = _string(claim.get("customerNote"))
            text = f"{reason}. Müşteri notu: {note}" if note else reason
            private = _private_values(item, line, product_info, claim)
            private.add(_string(item.get("id")))
            product = _string(product_info.get("productName")) or _string(
                product_info.get("barcode")
            )
            yield SourceRecord(
                kind,
                f"c:{identifier}",
                _private_text(text, private),
                occurred_at,
                "Trendyol İade",
                _private_text(product, private) or None,
            )


async def fetch_trendyol(
    credentials: TrendyolCredentials,
    kinds: Sequence[str],
    lookback_days: int = 90,
    *,
    max_items: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    ensure_current: Callable[[], Awaitable[None]] | None = None,
    end_at: datetime | None = None,
    require_date: bool = False,
    page_store: SourcePageStore | None = None,
) -> TrendyolResult:
    if not 1 <= lookback_days <= 365 or not kinds or set(kinds) - {"questions", "claims"}:
        raise ValueError("invalid fetch window or kinds")
    if max_items is not None and not 1 <= max_items <= 100:
        raise ValueError("invalid item limit")
    if max_items is not None and page_store is not None:
        raise ValueError("page store requires an uncapped fetch")
    end = int((end_at or datetime.now(UTC)).timestamp() * 1000)
    first = end - lookback_days * _DAY_MS + 1
    result = TrendyolResult()
    seen: set[tuple[str, str]] = set()
    has_records = False
    async with _client(credentials, transport) as client:
        for kind in dict.fromkeys(kinds):
            last = end
            while last >= first:
                start = max(first, last - 14 * _DAY_MS + 1)
                params: dict[str, int | str] = {
                    "startDate": start,
                    "endDate": last,
                    "size": 50 if kind == "questions" else 100,
                }
                if kind == "questions":
                    params.update(orderByField="CreatedDate", orderByDirection="DESC")
                page = 0
                window_error: str | None = None
                while True:
                    cached = (
                        await page_store.get_page(kind, start, last, page)
                        if page_store is not None
                        else None
                    )
                    if cached is not None:
                        if ensure_current is not None:
                            await ensure_current()
                        more, count, skipped = cached
                        result.skipped_invalid += skipped
                        has_records = has_records or count > 0
                        if not more:
                            break
                        page += 1
                        continue
                    params["page"] = page
                    try:
                        content, more = await _page(
                            client, credentials.seller_id, kind, params, ensure_current
                        )
                    except TrendyolError as exc:
                        window_error = exc.code
                        result.errors[kind] = window_error
                        result.partial = True
                        break
                    page_records: list[SourceRecord] = []
                    skipped = 0
                    for item in content:
                        for record in _records(kind, item):
                            if record is None or (require_date and record.occurred_at is None):
                                skipped += 1
                                continue
                            has_records = True
                            if page_store is not None:
                                page_records.append(record)
                                continue
                            key = (kind, record.external_id)
                            if key in seen:
                                continue
                            if max_items is not None and len(result.records) == max_items:
                                result.skipped_invalid += skipped
                                result.truncated = True
                                return result
                            seen.add(key)
                            result.records.append(record)
                    result.skipped_invalid += skipped
                    if page_store is not None:
                        await page_store.save_page(
                            kind, start, last, page, page_records, more, skipped
                        )
                    if not more:
                        break
                    page += 1
                if window_error in _STOP_WINDOW_ERRORS:
                    break
                last = start - 1
    if result.errors and not has_records:
        raise TrendyolError(
            preferred_error(result.errors.values()),
            result.errors,
            skipped_invalid=result.skipped_invalid,
        )
    return result


def _header(value: str) -> str:
    words = re.sub(r"(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])", " ", value)
    normalized = unicodedata.normalize("NFKD", words.casefold().replace("ı", "i"))
    letters = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.sub(r"[\W_]+", " ", letters).strip()


_COLUMNS = {
    "product": ("ürün adı", "ürün", "ürün ismi", "product name", "product", "title"),
    "barcode": ("barkod", "ürün barkodu", "barkod no", "barcode", "EAN", "GTIN"),
    "rating": (
        "puan",
        "ürün puanı",
        "yorum puanı",
        "değerlendirme puanı",
        "yıldız",
        "rating",
        "stars",
        "score",
    ),
    "text": (
        "yorum",
        "yorum metni",
        "ürün yorumu",
        "yorum içeriği",
        "müşteri yorumu",
        "değerlendirme",
        "değerlendirme metni",
        "review",
        "review text",
        "comment",
        "text",
    ),
    "date": (
        "tarih",
        "yorum tarihi",
        "oluşturulma tarihi",
        "değerlendirme tarihi",
        "date",
        "review date",
        "created at",
    ),
}
_HEADERS = {
    _header(alias).replace(" ", ""): name for name, aliases in _COLUMNS.items() for alias in aliases
}
_TRADE_HEADER = re.compile(
    r"(?:(?:urun(?:un)?|product|ana|alt|main|sub) )?"
    r"(?:urun|product|barkod(?:u)?|barcode|ean|gtin|stok kodu?|stock code|sku|model(?:i)?"
    r"|marka(?:si)?|brand|kategori(?:si)?|category|renk|rengi|colou?r|beden(?:i)?|size"
    r"|varyant(?:i)?|variant)"
    r"(?: (?:adi|ismi|name|kod(?:u)?|code|no|numarasi|number|id|sku|degeri|value|bilgisi"
    r"|basligi|title|aciklamasi|description|turu|type))*"
    r"|(?:satici(?:nin)?|magaza(?:nin)?|satici magaza|seller|store|shop) (?:adi|ismi|name)"
)
_REVIEW_ATTRIBUTE = re.compile(
    r"(?:(?:urun|product|yorum|review|degerlendirme|yayinlanma|olusturulma|submission|creation) )*"
    r"(?:tarih(?:i)?|date|puan(?:i)?|yildiz|stars?|rating|score|yorum metni|review text)"
)


def _review_date(value: str) -> datetime:
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        for fmt in ("%d.%m.%Y", "%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S"):
            try:
                return (
                    datetime.strptime(value.replace("/", "."), fmt)
                    .replace(tzinfo=_TR_TIME)
                    .astimezone(UTC)
                )
            except ValueError:
                continue
        raise TrendyolError(_BAD_FILE) from None
    return (date if date.tzinfo else date.replace(tzinfo=_TR_TIME)).astimezone(UTC)


@dataclass(slots=True)
class ReviewExport:
    records: list[SourceRecord] = field(default_factory=list)
    skipped_invalid: int = 0


_EXCEL_DATE_TOKENS = re.compile(r'AM/PM|y+|m+|d+|h+|s+|"[^"]*"|\\.|[-./: ,]', re.I)
_EXCEL_MONTH_NAMES = (
    (
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ),
    (
        "Ocak",
        "Şubat",
        "Mart",
        "Nisan",
        "Mayıs",
        "Haziran",
        "Temmuz",
        "Ağustos",
        "Eylül",
        "Ekim",
        "Kasım",
        "Aralık",
    ),
)
_DATE_DIRECTIVES = {
    "yyyy": "%Y",
    "yy": "%y",
    "d": "%d",
    "dd": "%d",
    "m": "%m",
    "mm": "%m",
    "s": "%S",
    "ss": "%S",
}


def _excel_datetime_display(
    value: date | clock_time, number_format: str, months: Sequence[str]
) -> str | None:
    tokens = _EXCEL_DATE_TOKENS.findall(number_format)
    if "".join(tokens) != number_format:
        return None
    fields = ["", *(token.lower() for token in tokens if token[0].isalpha()), ""]
    twelve_hour = "am/pm" in fields
    parts: list[str] = []
    index = 0
    for token in tokens:
        if not token[0].isalpha():
            literal = token.strip('"') if token.startswith('"') else token.removeprefix("\\")
            parts.append(literal)
            continue
        index += 1
        field = fields[index]
        if field in {"mmm", "mmmm"} and isinstance(value, date):
            name = months[value.month - 1]
            parts.append(name[:3] if field == "mmm" else name)
            continue
        if field == "am/pm" and isinstance(value, datetime | clock_time):
            parts.append("AM" if value.hour < 12 else "PM")
            continue
        if field in {"h", "hh"}:
            directive = "%I" if twelve_hour else "%H"
        elif field in {"m", "mm"} and (
            fields[index - 1].startswith("h") or fields[index + 1].startswith("s")
        ):
            directive = "%M"
        else:
            directive = _DATE_DIRECTIVES.get(field, "")
        if not directive or (
            isinstance(value, clock_time) and directive in {"%Y", "%y", "%m", "%d"}
        ):
            return None
        digits = value.strftime(directive)
        parts.append(str(int(digits)) if len(field) == 1 else digits)
    return "".join(parts) if index else None


def _cell_text(cell: object) -> str:
    value = cell.value if isinstance(cell, ReadOnlyCell | EmptyCell) else cell
    return str(value).strip() if value is not None else ""


def _xlsx_separator(match: re.Match[str]) -> str:
    char = chr(int(match[1], 16))
    return " " if char.isspace() or unicodedata.category(char) in {"Cc", "Cf"} else match[0]


def _xlsx_mask_spelling(value: str) -> str:
    if "_x" not in value.lower():
        return value
    return re.sub(r"_x([\da-f]{4})_", _xlsx_separator, value, flags=re.I | re.ASCII)


def _xlsx_spellings(cell: object, *, private: bool) -> Iterator[str]:
    if not isinstance(cell, ReadOnlyCell):
        return
    value = cell.value
    if isinstance(value, str):
        separated = _xlsx_mask_spelling(value)
        if separated != value:
            yield separated
        return
    fmt = cell.number_format
    if isinstance(value, int | float) and not isinstance(value, bool) and re.fullmatch("0+", fmt):
        rounded = int(Decimal(str(value)).to_integral_value(rounding=ROUND_HALF_UP))
        yield ("-" if rounded < 0 else "") + str(abs(rounded)).zfill(len(fmt))
    if private and isinstance(value, date):
        yield value.strftime("%d.%m.%Y")
        yield f"{value.day}.{value.month}.{value.year:04d}"
        yield value.strftime("%d/%m/%Y")
        yield value.isoformat()[:10]
    if isinstance(value, date | clock_time):
        prefix = re.match(r"^\[\$-(en-(?:US|GB)|tr-TR|0?(?:409|809|41F))\]", fmt, re.I)
        locales: Sequence[Sequence[str]] = _EXCEL_MONTH_NAMES[:1]
        if prefix:
            fmt = fmt[prefix.end() :]
            turkish = prefix[1].lower() in {"tr-tr", "41f", "041f"}
            locales = (_EXCEL_MONTH_NAMES[int(turkish)],)
        elif "mmm" in fmt.lower():
            locales = _EXCEL_MONTH_NAMES
        displays = {
            display
            for months in locales
            if (display := _excel_datetime_display(value, fmt, months))
        }
        if private or len(displays) == 1:
            yield from displays


def _column_spellings(
    cells: Sequence[object], row: list[str], indices: list[int], *, private: bool
) -> list[str]:
    values: list[str] = []
    for index in indices:
        if index < len(row):
            values.append(row[index])
            values.extend(_xlsx_spellings(cells[index], private=private))
    return values


def _read_reviews(
    rows: Iterable[Sequence[object]], max_rows: int, *, mask_spelling: Callable[[str], str] = str
) -> ReviewExport:
    def bounded_rows() -> Iterator[tuple[Sequence[object], list[str]]]:
        for index, row in enumerate(rows):
            if index > max_rows or len(row) > 256:
                raise TrendyolError(_BAD_FILE)
            yield row, [_cell_text(cell) for cell in row]

    bounded = bounded_rows()
    header = next((row for _, row in bounded if any(row)), [])
    indices: dict[str, int] = {}
    trade_indices: list[int] = []
    private_indices: list[int] = []
    for index, name in enumerate(header):
        normalized = _header(name)
        key = _HEADERS.get(normalized.replace(" ", ""))
        if key is not None:
            indices.setdefault(key, index)
        if key in {"product", "barcode"} or _TRADE_HEADER.fullmatch(normalized):
            trade_indices.append(index)
        elif key is None and not _REVIEW_ATTRIBUTE.fullmatch(normalized):
            private_indices.append(index)
    if (
        not {"text", "rating", "date"} <= indices.keys()
        or not {"product", "barcode"} & indices.keys()
    ):
        raise TrendyolError(_BAD_FILE)
    result = ReviewExport()
    for cells, row in bounded:
        if not any(row):
            continue
        fields = {key: row[i] if i < len(row) else "" for key, i in indices.items()}
        private = _column_spellings(cells, row, private_indices, private=True)
        trade = _column_spellings(cells, row, trade_indices, private=False)
        product = fields.get("product") or fields.get("barcode", "")
        text, rating = fields["text"], fields["rating"]
        safe_text = _private_text(mask_spelling(text), private, trade)
        if not safe_text:
            result.skipped_invalid += 1
            continue
        if not product or rating not in {"1", "2", "3", "4", "5"}:
            raise TrendyolError(_BAD_FILE)
        if any(row[len(header) :]):
            raise TrendyolError(_BAD_FILE)
        date = _review_date(fields["date"])
        parts = (date.isoformat(), product, text)
        key_material = (
            json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
            if "|" in product or "|" in text
            else "|".join(parts)
        )
        identifier = hashlib.sha256(
            unicodedata.normalize("NFC", key_material).encode()
        ).hexdigest()[:32]
        result.records.append(
            SourceRecord(
                "reviews",
                f"r:{identifier}",
                safe_text,
                date,
                "Trendyol Yorum",
                _private_text(mask_spelling(product), private, trade),
                star_rating=int(rating),
            )
        )
    return result


def parse_reviews_export(data: bytes, filename: str, *, max_rows: int = 25_000) -> ReviewExport:
    extension = Path(filename).suffix.lower()
    if not data or len(data) > MAX_REVIEW_FILE_BYTES or extension not in {".csv", ".xlsx"}:
        raise TrendyolError(_BAD_FILE)
    try:
        if extension == ".csv":
            try:
                text = data.decode(
                    "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
                )
            except UnicodeDecodeError:
                text = data.decode("cp1254")
            sample = next((line for line in io.StringIO(text) if line.strip()), "")
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
            return _read_reviews(
                csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True),
                max_rows,
            )
        with _XLSX_WARNING_LOCK, warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with ZipFile(io.BytesIO(data)) as archive:
                if sum(entry.file_size for entry in archive.infolist()) > 32 * 1024 * 1024:
                    raise TrendyolError(_BAD_FILE)
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
            try:
                sheet = book.worksheets[0]
                if (sheet.max_column or 0) > 256:
                    raise TrendyolError(_BAD_FILE)
                sheet.reset_dimensions()
                return _read_reviews(sheet.iter_rows(), max_rows, mask_spelling=_xlsx_mask_spelling)
            finally:
                book.close()
    except Exception:
        # Parser exceptions can include the user's cell contents.
        raise TrendyolError(_BAD_FILE) from None


def parse_reviews_file(data: bytes, filename: str, *, max_rows: int = 25_000) -> list[SourceRecord]:
    return parse_reviews_export(data, filename, max_rows=max_rows).records
