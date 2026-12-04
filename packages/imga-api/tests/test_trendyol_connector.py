from __future__ import annotations

import asyncio
import base64
import csv
import gzip
import io
import json
import logging
import random
import re
import threading
import time
import warnings
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from datetime import time as clock_time
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openpyxl import Workbook
from pydantic import SecretStr

from imga_api.services import trendyol_connector as connector
from imga_api.services.pii_mask import mask_pii
from imga_api.services.source_record import CONNECTOR_COLUMNS, canonical_csv
from imga_api.services.trendyol_connector import (
    MAX_REVIEW_FILE_BYTES,
    TrendyolCredentials,
    TrendyolError,
    fetch_trendyol,
    parse_reviews_file,
    verify_connection,
)
from imga_api.services.trendyol_mask import mask_text


@pytest.fixture
def credentials() -> TrendyolCredentials:
    return TrendyolCredentials("1024", SecretStr("fixture-key"), SecretStr("fixture-secret"))


def _question(identifier: int) -> dict[str, object]:
    return {
        "id": identifier,
        "text": "Tekrar stok olacak mı?",
        "creationDate": 1760000000123,
        "productName": "Keten gömlek",
        "webUrl": "https://www.trendyol.com/test/gomlek-p-1",
    }


async def test_rate_limit_across_clients(
    monkeypatch: pytest.MonkeyPatch,
    credentials: TrendyolCredentials,
) -> None:
    now = 0.0
    requests: list[float] = []

    async def wait(delay: float) -> None:
        nonlocal now
        now += delay

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(now)
        return httpx.Response(200, json={"content": [], "totalPages": 0})

    monkeypatch.setattr(connector, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(connector, "_next_request", 0.0)
    monkeypatch.setattr(asyncio, "sleep", wait)
    for _ in range(6):
        await verify_connection(credentials, transport=httpx.MockTransport(handler))
    assert requests == pytest.approx([0, 0.5, 1, 1.5, 2, 2.5])


async def test_pages_windows_and_private_fields(credentials: TrendyolCredentials) -> None:
    calls: list[httpx.QueryParams] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/integration/qna/sellers/1024/questions/filter"
        assert request.headers["storeFrontCode"] == "TR"
        assert request.headers["User-Agent"] == "1024 - SelfIntegration"
        assert request.headers["Authorization"] == (
            "Basic " + base64.b64encode(b"fixture-key:fixture-secret").decode()
        )
        calls.append(request.url.params)
        page = int(calls[-1]["page"])
        question = _question(len(calls))
        if len(calls) == 2:
            question["webUrl"] = "https://:fixture-secret@www.trendyol.com/test/gomlek-p-1"
        if len(calls) == 3:
            question["webUrl"] = "https://www.trendyol.com/Test%20Ki%C5%9Fi/gomlek-p-1"
        if len(calls) == 4:
            question["webUrl"] = "https://www.trendyol.com/Te%00st/gomlek-p-1"
        question.update(
            text=(
                "Test Kişi benim, 6789, @testuser veya test@example.invalid, 0555 123 45 67. "
                "Adım Örnek İsim, sipariş no: ABC-1234"
            ),
            userName="Test Kişi",
            customerId=6789,
        )
        return httpx.Response(200, json={"page": page, "totalPages": 2, "content": [question]})

    result = await fetch_trendyol(
        credentials, ["questions"], 15, transport=httpx.MockTransport(handler)
    )
    assert result.counts == {"questions": 4, "claims": 0}
    assert not result.partial and not result.truncated
    assert [params["page"] for params in calls] == ["0", "1", "0", "1"]
    assert {params["size"] for params in calls} == {"50"}
    windows = [(int(p["startDate"]), int(p["endDate"])) for p in calls]
    assert windows[0] == windows[1] and windows[2] == windows[3]
    assert windows[0][1] - windows[0][0] + 1 == 14 * 86_400_000
    assert windows[2][1] == windows[0][0] - 1
    assert windows[2][1] - windows[2][0] + 1 == 86_400_000
    first = result.records[0]
    assert first.external_id == "q:1"
    assert first.channel == "Trendyol Soru" and first.product == "Keten gömlek"
    assert first.url is None
    assert result.records[1].url is None
    assert result.records[2].url is None
    assert result.records[3].url is None
    assert first.occurred_at == datetime.fromtimestamp(1760000000.123, tz=UTC)
    assert first.customer_external_id is None
    for private in (
        "Test Kişi",
        "testuser",
        "test@example.invalid",
        "0555",
        "6789",
        "Örnek İsim",
        "ABC-1234",
    ):
        assert private not in repr(first)


async def test_one_record_per_claim_item(credentials: TrendyolCredentials) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/integration/order/sellers/1024/claims"
        assert request.url.params["size"] == "100"
        assert int(request.url.params["endDate"]) - int(request.url.params["startDate"]) == (
            86_400_000 - 1
        )
        return httpx.Response(
            200,
            json={
                "totalPages": 1,
                "content": [
                    {
                        "id": "package-ignored",
                        "claimDate": 1760000000123,
                        "orderNumber": "701234567",
                        "customerFirstName": "Test",
                        "customerLastName": "Kişi",
                        "items": [
                            {
                                "orderLine": {"productName": "Şapka", "barcode": "987654"},
                                "claimItems": [
                                    {
                                        "id": "line1",
                                        "customerClaimItemReason": {"name": "Bedeni uymadı"},
                                        "customerName": "Deneme Adı",
                                        "customerNote": "701234567 için Deneme Adı aranmalı",
                                    },
                                    {"id": "line2", "customerClaimItemReason": {"name": "Hasarlı"}},
                                ],
                            }
                        ],
                    }
                ],
            },
        )

    result = await fetch_trendyol(
        credentials, ["claims"], 1, transport=httpx.MockTransport(handler)
    )
    assert result.counts == {"questions": 0, "claims": 2}
    assert [(r.external_id, r.text) for r in result.records] == [
        ("c:line1", "Bedeni uymadı. Müşteri notu: [gizli] için [gizli] aranmalı"),
        ("c:line2", "Hasarlı"),
    ]
    assert all(r.product == "Şapka" and r.channel == "Trendyol İade" for r in result.records)
    assert "package-ignored" not in repr(result)


@pytest.mark.parametrize(
    ("status", "error", "attempts"),
    [
        (401, "trendyol_auth_failed", 1),
        (403, "trendyol_forbidden", 1),
        (429, "trendyol_rate_limited", 3),
        (503, "trendyol_unavailable", 3),
    ],
)
async def test_validation_error_and_retries(
    status: int,
    error: str,
    attempts: int,
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    calls = 0
    waits: list[float] = []

    async def no_pace() -> None:
        pass

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.params["size"] == "1"
        return httpx.Response(status, json={"message": "fixture-secret fixture-key"})

    monkeypatch.setattr(connector, "_pace", no_pace)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(TrendyolError) as caught:
        await verify_connection(credentials, transport=httpx.MockTransport(handler))
    assert caught.value.code == error
    assert calls == attempts
    assert waits == ([1, 2] if attempts == 3 else [])
    for private in ("fixture-secret", "fixture-key"):
        assert private not in caplog.text + str(caught.value) + repr(credentials)


@pytest.mark.parametrize("bad_page", [0, 1])
async def test_page_failure(
    bad_page: int,
    credentials: TrendyolCredentials,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["page"] == str(bad_page):
            return httpx.Response(403)
        return httpx.Response(200, json={"totalPages": 2, "content": [_question(11)]})

    fetch = fetch_trendyol(credentials, ["questions"], 1, transport=httpx.MockTransport(handler))
    if bad_page == 0:
        with pytest.raises(TrendyolError, match="trendyol_forbidden"):
            await fetch
    else:
        result = await fetch
        assert result.partial and [r.external_id for r in result.records] == ["q:11"]


@pytest.mark.parametrize(("size", "truncated"), [(2, False), (3, True)])
async def test_demo_limit(size: int, truncated: bool, credentials: TrendyolCredentials) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"totalPages": 1, "content": [_question(i) for i in range(size)]}
        )

    result = await fetch_trendyol(
        credentials, ["questions"], 1, max_items=2, transport=httpx.MockTransport(handler)
    )
    assert result.counts == {"questions": 2, "claims": 0}
    assert result.truncated is truncated


def test_export_aliases_csv_xlsx_and_fingerprint() -> None:
    header = [
        "Oluşturulma Tarihi",
        "Müşteri yorumu",
        "Değerlendirme puanı",
        "Ürün barkodu",
        "Ad soyad",
    ]
    row = ["04.12.2026 14:30", "İyi ürün,\nöneririm!", "5", "987654321", "Test Kişi"]
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(header)
    worksheet.append(row)
    binary = io.BytesIO()
    workbook.save(binary)
    workbook.close()
    csv_file = io.StringIO(newline="")
    csv.writer(csv_file, delimiter=";").writerows([header, row])
    records = parse_reviews_file(csv_file.getvalue().encode("cp1254"), "yorum.CSV")
    assert records == parse_reviews_file(binary.getvalue(), "yorum.xlsx")
    date = datetime(2026, 12, 4, 11, 30, tzinfo=UTC)
    identifier = "r:" + sha256(f"{date.isoformat()}|{row[3]}|{row[1]}".encode()).hexdigest()[:32]
    record = records[0]
    assert record.external_id == identifier and record.star_rating == 5
    assert record.occurred_at == date
    assert record.text == "İyi ürün, öneririm!"
    csv_data = canonical_csv(records, source="trendyol").decode()
    assert "Test Kişi" not in csv_data
    assert list(csv.reader(io.StringIO(csv_data))) == [
        list(CONNECTOR_COLUMNS),
        [
            record.text,
            date.isoformat(),
            "trendyol",
            "",
            "Trendyol Yorum",
            row[3],
            "",
            identifier,
            "5",
        ],
    ]


@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"x" * (MAX_REVIEW_FILE_BYTES + 1), "file.csv"),
        (b"not-an-archive", "file.xlsx"),
        (b"content", "file.xls"),
        (b"text,date\nhello,2026-12-04", "file.csv"),
        (b"text,date,product,rating\nhello,2026-12-04,product,6", "file.csv"),
        (b"text,date,product,rating\nhello,invalid,product,5", "file.csv"),
    ],
    ids=["size", "xlsx", "extension", "columns", "rating", "date"],
)
def test_bad_file(data: bytes, name: str) -> None:
    with pytest.raises(TrendyolError, match=r"^trendyol_bad_file$"):
        parse_reviews_file(data, name)


def _review_export(rows: list[list[str]], ext: str = "csv") -> bytes:
    if ext == "csv":
        stream = io.StringIO(newline="")
        csv.writer(stream, delimiter=";").writerows(rows)
        return stream.getvalue().encode()
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    stream_bytes = io.BytesIO()
    book.save(stream_bytes)
    book.close()
    return stream_bytes.getvalue()


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_every_private_column_masks_review(ext: str, caplog: pytest.LogCaptureFixture) -> None:
    private_headers = [
        "Müşteri Adı",
        "Kullanıcı adı",
        "Kullanıcı adı",
        "E-posta adresi",
        "Müşteri Telefon Numarası",
        "Sipariş numarası",
        "Order Number",
        "Alıcı ismi",
        "Müşteri Numarası",
    ]
    private = [
        "Deneme Kişi",
        "fixture_user",
        "dummy_handle",
        "deneme @ example . invalid",
        "telefon-fixture",
        "order-fixture",
        "numara-fixture",
        "Örnek Alıcı",
        "müşteri-fixture",
    ]
    repeated = ", ".join(private)
    rows = [
        ["yorum", "tarih", "puan", "ürün adı", *private_headers],
        [f"Hızlı geldi {repeated}", "04.12.2026", "4", "Kupa", *private],
    ]
    caplog.set_level(logging.DEBUG)
    records = parse_reviews_file(_review_export(rows, ext), "test." + ext)
    encoded = canonical_csv(records, source="trendyol").decode()
    assert len(records) == 1
    assert "Hızlı geldi" in encoded and "Kupa" in encoded
    rows[1][2] = "6"
    with pytest.raises(TrendyolError, match=r"^trendyol_bad_file$") as exc:
        parse_reviews_file(_review_export(rows, ext), "test." + ext)
    output = repr(records) + encoded + caplog.text + str(exc.value)
    assert all(value not in output for value in private)


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_overlapping_email_phone_and_known_spans_in_canonical_export(ext: str) -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Müşteri Adı", "Kullanıcı Adı", "Sipariş No", "Alıcı"],
        [
            "deneme.kullanici@demir.example ve 0555 123 45 67. Demir, başka, 0555."
            " Temsilci: deneme@ornek.example",
            "04.12.2026",
            "5",
            "Kupa",
            "Demir",
            "başka",
            "0555",
            "Temsilci: deneme@ornek.example",
        ],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert records[0].text == "[e-posta] ve [telefon]. [gizli], [gizli], [gizli]. [gizli]"
    assert records[0].product == "Kupa"
    assert "deneme.kullanici" not in canonical_csv(records, source="trendyol").decode()


@pytest.mark.parametrize(("ext", "product_header"), [("csv", "Ürün Adı"), ("xlsx", "Product Name")])
def test_non_allowlisted_headers_are_private_including_unknown_headers(
    ext: str, product_header: str
) -> None:
    headers = [
        "Alıcı Soyismi",
        "Adı",
        "Teslim Alanın Adları",
        "tercihEdilenAdım",
        "Teslim Alanın İsmi",
        "Soyadı",
        "Soy İsim",
        "Müşterinin Kodu",
        "Kullanıcı Etiketi",
        "Üye ID",
        "İletişim Maili",
        "TEL.",
        "contactTel2",
        "GSM-2",
        "Cep Numarası",
        "Sipariş Numarası",
        "Teslimat Adresi",
        "T.C.",
        "Kimlik Belgesi",
        "Buyer Memo",
        "Customer Reference",
        "User Tag",
        "Surname",
        "Billing Address",
        "Work Phone",
        "Email (Billing)",
        "Order Reference",
        "Hesap Kimliği",
        "Sipariş Referans Numarası",
        "Uydurma Sütun",
        "Product Owner Email",
        "Satıcı Telefonu",
        "Paket Adedi",
        "Üye Doğum Tarihi",
        "Confidential Note Review Text",
    ]
    private = [f"GizliAlan{i:02}" for i in range(len(headers))]
    rows = [
        ["Müşteri Yorumu", "tarih", "puan", product_header, *headers],
        ["Kupa " + " ".join(private), "04.12.2026", "5", "Kupa", *private],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert records[0].text == "Kupa " + " ".join(["[gizli]"] * len(private))
    assert records[0].product == "Kupa"
    assert "GizliAlan" not in canonical_csv(records, source="trendyol").decode()


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
@pytest.mark.parametrize("name", ["Ayşe Yılmaz", "Ayşe Nur Yılmaz Kaya"])
def test_review_name_spans_cover_partial_pattern_and_turkish_case(ext: str, name: str) -> None:
    surname = "yılmaz" if name == "Ayşe Yılmaz" else "NUR YILMAZ kaya"
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Müşteri Adı", "Takma Ad"],
        [
            f"Adım Ayşe {surname}. YILMAZ, AYŞE! Ali: Kaliteli, Alişan.",
            "04.12.2026",
            "5",
            "Kupa",
            name,
            "Ali",
        ],
    ]
    (record,) = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert re.fullmatch(
        r"Adım \[(?:ad|gizli)\]\. \[gizli\], \[gizli\]! \[gizli\]: Kaliteli, Alişan\.", record.text
    )
    assert surname not in canonical_csv([record], source="trendyol").decode()


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_private_cell_separators_keep_name_tokens(ext: str) -> None:
    separators = [" ", "\r", "\n", "\r\n", "\t", "\xa0", "\u200b", "\u2060", "\x85"]
    if ext == "csv":
        separators += ["\v", "\f", "\x00", "\x1f"]
    rows = [["yorum", "tarih", "puan", "ürün", "Özel Alan"]]
    for separator in separators:
        private = f"Ayşe{separator}Yılmaz"
        rows.append([f"Ayşe ve YILMAZ. {private}.", "04.12.2026", "5", "Kupa", private])
    rows.append(["Ayşe\rYılmaz@ornek.example", "04.12.2026", "5", "Kupa", "Ayşe\rYılmaz"])
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert [r.text for r in records] == ["[gizli] ve [gizli]. [gizli]."] * len(separators) + [
        "[gizli]"
    ]


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_private_value_edges_follow_its_own_punctuation(ext: str) -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Üye Referansı", "İmza", "Etiket"],
        [
            "Üye#4729, İmza Ada.Onay. Üye#47290, Kanada.Onay. X_etiket, _etiket.",
            "04.12.2026",
            "5",
            "Kupa",
            "#4729",
            "Ada.",
            "_etiket",
        ],
    ]
    (record,) = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert record.text == "Üye[gizli], İmza [gizli]Onay. Üye#47290, Kanada.Onay. X_etiket, [gizli]."


_CONTACT_TEXT = (
    "Hesap\rTR61 0000 1000 0000 0000 0000 01, sıra 3\r0555 123 45 67, "
    "Posta\rtest@example.invalid.\t\xa0\u200b  Son."
)
_MASKED_CONTACT_TEXT = "Hesap [iban], sıra 3 [telefon], Posta [e-posta]. Son."


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_contact_patterns_after_cr_in_review_export(ext: str) -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün"],
        [_CONTACT_TEXT, "2026-12-04", "5", "Kupa"],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert [record.text for record in records] == [_MASKED_CONTACT_TEXT]
    _, row = csv.reader(io.StringIO(canonical_csv(records, source="trendyol").decode()))
    assert row[0] == _MASKED_CONTACT_TEXT


@pytest.mark.parametrize("kind", ["questions", "claims"])
def test_contact_patterns_after_cr_in_api_records(kind: str) -> None:
    claim = {"id": 2, "customerClaimItemReason": {"name": "Hasarlı"}, "customerNote": _CONTACT_TEXT}
    item = {"id": 1, "text": _CONTACT_TEXT, "items": [{"claimItems": [claim]}]}
    (record,) = connector._records(kind, item)
    assert record is not None
    prefix = "Hasarlı. Müşteri notu: " if kind == "claims" else ""
    assert record.text == prefix + _MASKED_CONTACT_TEXT


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_trade_token_exemptions_are_row_local_and_apply_only_to_known_values(ext: str) -> None:
    attributes = [
        "Ürün Barkodu",
        "Barcode",
        "Stok Kodu",
        "SKU",
        "Model",
        "Ürün Markası",
        "Brand",
        "Kategori",
        "Category",
        "Renk",
        "Color",
        "Beden",
        "Size",
        "Varyant",
        "Variant",
        "Satıcı Adı",
        "Mağaza Adı",
        "Store Name",
    ]
    values = [f"Nitelik{i:02}" for i in range(len(attributes))]
    customer = "Yılmaz İpek"
    other = " ".join(values)
    rows = [
        ["yorum", "tarih", "puan", "Product Name", "Hesap", "Uydurma", *attributes],
        [f"YILMAZ İPEK {other}", "04.12.2026", "5", "YILMAZ Kupa", customer, other, *values],
        ["YILMAZ ve Nitelik00", "04.12.2026", "5", "Fincan", customer, other],
        [
            "iletişim: ornek@deneme.invalid",
            "04.12.2026",
            "5",
            "Kupa ornek@deneme.invalid",
            "ornek@deneme.invalid",
            "",
        ],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert records[0].text == f"YILMAZ [gizli] {other}"
    assert records[0].product == "YILMAZ Kupa"
    assert records[1].text == "[gizli] ve [gizli]"
    assert records[2].text == "iletişim: [e-posta]"
    assert records[2].product == "Kupa [e-posta]"


def test_review_hash_separates_delimited_values_without_rekeying_plain_rows() -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün"],
        ["Kulp sağlam", "2026-12-04", "5", "Set|Mavi"],
        ["Mavi|Kulp sağlam", "2026-12-04", "5", "Set"],
        ["Kulp sağlam", "2026-12-04", "5", "Set"],
    ]
    records = parse_reviews_file(_review_export(rows), "export.csv")
    assert len({r.external_id for r in records}) == 3
    expected = sha256("2026-12-03T21:00:00+00:00|Set|Kulp sağlam".encode()).hexdigest()[:32]
    assert records[2].external_id == "r:" + expected


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_short_product_size_is_exempt_inside_full_private_value(ext: str) -> None:
    rows = [
        ["Yorum", "Tarih", "Puan", "Ürün", "Beden", "Hesap"],
        ["Deniz XL. XL kalıp", "04.12.2026", "5", "Gömlek", "XL", "Deniz XL"],
        ["AB M CD. AB ve CD.", "04.12.2026", "5", "Gömlek", "M", "AB M CD"],
        ["Deniz XL. XL kalıp", "04.12.2026", "5", "Gömlek", "M", "Deniz XL"],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    assert [row.text for row in records] == [
        "[gizli] XL. XL kalıp",
        "[gizli] M [gizli]. AB ve CD.",
        "[gizli]. XL kalıp",
    ]


def test_order_mask_has_bounded_cost_on_large_fields() -> None:
    description = "Sipariş no: Örnek paket. Kahve ve bardak. " * 3200
    start = time.perf_counter()
    assert len(mask_text(description, [])) <= 5000
    assert len(mask_text("kapasite" * 16000 + " iletişim: test@example.invalid", [])) == 5000
    assert mask_text("Sipariş no: AB-12345 teslim", []) == "Sipariş no: [gizli] teslim"
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("start", [4990, 4996, 5000, 5001])
@pytest.mark.parametrize(
    ("value", "known", "mask"),
    [
        ("Örnek Deniz", "Örnek Deniz", "[gizli]"),
        ("deneme@example.invalid", "", "[e-posta]"),
        ("0555 123 45 67", "", "[telefon]"),
    ],
)
def test_review_masks_through_output_boundary(
    start: int, value: str, known: str, mask: str
) -> None:
    prefix = "x" * (start - 1) + " "
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Müşteri Adı"],
        [prefix + value + " son", "2026-12-04", "5", "Kupa", known],
    ]
    (row,) = parse_reviews_file(_review_export(rows), "yorum.csv")
    expected = prefix[:5000] if start + len(mask) > 5000 else (prefix + mask + " son")[:5000]
    assert row.text == expected


def test_known_values_use_whole_words_and_skip_short_names_and_ids() -> None:
    private = ["Ali", "1", "12", "123", "Deniz", "6789"]
    text = "Ali kaliteli ürün, 1, 12, 123 yıl. DENİZ, Denizli ve Akdeniz. 6789 ve 67890."
    assert mask_text(text, private) == (
        "[gizli] kaliteli ürün, 1, 12, 123 yıl. [gizli], Denizli ve Akdeniz. [gizli] ve 67890."
    )
    assert (
        mask_text("Örnek Deniz " * 500 + "Bitti.", ["Örnek Deniz"]) == "[gizli] " * 500 + "Bitti."
    )


def test_known_values_and_structured_spans_share_original_offsets() -> None:
    raw = "Adım Ayşe yılmaz, AYŞE ve YILMAZ. Işıl İpek, ışıl, İPEK; sir ile sır."
    private = ["Ayşe Yılmaz", "Işıl İpek", "Sır"]
    expected = "Adım [gizli], [gizli] ve [gizli]. [gizli], [gizli], [gizli]; sir ile [gizli]."
    assert mask_text(raw, private) == expected
    assert mask_text(raw, reversed(private)) == expected
    assert mask_text("Ada-Ayşe-Mavi", ["Ada-Ayşe", "Ayşe-Mavi"]) == "[gizli]"
    assert mask_text("Örnek!«Deneme", ["Örnek!", "«Deneme"]) == "[gizli]"
    assert mask_text("Sıra 4321/99.", ["4321/99"]) == "Sıra [gizli]."
    assert mask_text("12-3456, 123 456 ve 12-3.", ["12-3456", "123 456", "12-3"]) == (
        "[gizli], [gizli] ve 12-3."
    )
    assert mask_text("gizli, özel@alan.example ve posta", ["gizli", "posta"]) == ("[…], […] ve […]")


def test_generated_private_words_never_remain_in_output() -> None:
    rng = random.Random(4891)
    alphabet = "abcçdefgğhıijklmnoöprsştuüvyzß"
    upper_table = str.maketrans({"i": "İ", "ı": "I"})
    lower_table = str.maketrans({"İ": "i", "I": "ı"})
    for _ in range(250):
        words = [
            "".join(rng.choices(alphabet, k=rng.randint(4, 14))),
            "".join(rng.choices(alphabet, k=rng.randint(4, 14))),
            str(rng.randint(1000, 999999)),
            rng.choice(["gizli", "posta", "telefon", "iban", "kimlik", "kullanıcı"]),
        ]
        written = [
            word.translate(upper_table).upper() if rng.getrandbits(1) else word for word in words
        ]
        raw = f"Adım {' '.join(written[:2])}, {', '.join(reversed(written))}. x@ornek.example"
        masked = mask_text(raw, [" ".join(words[:2]), *words[2:]])
        folded = masked.translate(lower_table).casefold()
        for word in words:
            assert not re.search(rf"(?<!\w){re.escape(word.casefold())}(?!\w)", folded)
    assert mask_text("ΐşaret", ["ΐşaret"]) == "[gizli]"


def test_truncation_cannot_create_a_private_word_from_a_longer_word() -> None:
    prefix = "x" * 4993 + " "
    assert mask_text(prefix + "Yılmazlar", ["YILMAZ"]) == prefix
    assert mask_text(prefix + "Yılmazlar", ["Deniz"]) == prefix + "Yılmaz"
    assert mask_text(prefix + "Yılmazlar", ["YILMAZ"], ["Yılmaz"]) == prefix + "Yılmaz"


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_truncation_remasks_private_value_crossing_a_placeholder(ext: str) -> None:
    prefix = "Kargo. " * 712 + "xxxx "
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Özel ad", "Özel referans"],
        [prefix + "Ada.63070", "2026-12-04", "5", "Kupa", "Ada.", "]6307"],
    ]
    records = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    (row,) = records
    assert row.text == prefix + "[gizli]"
    assert mask_text(row.text, ["Ada.", "]6307"]) == row.text
    (exported,) = csv.DictReader(io.StringIO(canonical_csv(records, source="trendyol").decode()))
    assert exported["yorum"] == row.text


@pytest.mark.parametrize("kind", ["questions", "claims"])
def test_api_masks_name_fragments_and_order_and_package_numbers(kind: str) -> None:
    customer = {
        "id": 54321,
        "firstName": "Ayşe Nur",
        "lastName": "Yılmaz Kaya",
        "userName": "deneme_user",
    }
    text = "Adım AYŞE yılmaz, NUR ve KAYA. 54321, deneme_user, ORD-9913, PKT-8891."
    item: dict[str, object] = {
        "id": 789,
        "customer": customer,
        "orderNumber": "ORD-9913",
        "shipmentPackageId": "PKT-8891",
    }
    if kind == "questions":
        item["text"] = text
    else:
        item["items"] = [
            {
                "claimItems": [
                    {
                        "id": 7891,
                        "customerClaimItemReason": {"name": "Hasarlı"},
                        "customerNote": text,
                    }
                ]
            }
        ]
    (record,) = connector._records(kind, item)
    assert record is not None
    assert not re.search(
        "ayşe|yılmaz|nur|kaya|54321|deneme_user|ORD-9913|PKT-8891", record.text, re.I
    )


def test_email_mask_preserves_unicode_and_adjacent_matches() -> None:
    old = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
    for left in ("", "x@", "a@b.c", "İzmir.ürün", "前置き ", "-ö+e."):
        for right in ("@@a.b!", "Örnek@alan.örnek", "+b@c.d", "_@", ".x", " @deneme"):
            text = left + right
            assert mask_pii(text) == old.sub("[e-posta]", text)


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_file_parser_rejects_above_row_limit(ext: str) -> None:
    header = ["yorum", "tarih", "puan", "ürün"]
    row = ["İyi.", "2026-12-04", "4", "Kupa"]
    with pytest.raises(TrendyolError, match="trendyol_bad_file"):
        parse_reviews_file(_review_export([header, row, row], ext), "export." + ext, max_rows=1)
    with pytest.raises(TrendyolError, match="trendyol_bad_file"):
        parse_reviews_file(_review_export([[], [], header, row], ext), "export." + ext, max_rows=1)
    assert (
        len(parse_reviews_file(_review_export([header, row], ext), "export." + ext, max_rows=1))
        == 1
    )


def test_review_controls_are_cleaned_and_empty_text_is_counted() -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün"],
        ["\x00\x1c", "2026-12-04", "3", "Kupa"],
        ["Yeni\x00\nürün\tsevildi.", "2026-12-04", "5", "Kup\x08a"],
    ]
    result = connector.parse_reviews_export(_review_export(rows), "export.csv")
    assert result.skipped_invalid == 1
    assert [(r.text, r.product) for r in result.records] == [("Yeni ürün sevildi.", "Kup a")]


async def test_distinct_across_pages_and_windows_before_demo_limit(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        page = int(request.url.params["page"])
        ids = ([7], [7, 8], [7, 9])[calls - 1]
        return httpx.Response(
            200,
            json={
                "page": page,
                "totalPages": 2 if calls < 3 else 1,
                "content": [_question(i) for i in ids],
            },
        )

    result = await fetch_trendyol(
        credentials, ["questions"], 15, max_items=2, transport=httpx.MockTransport(handler)
    )
    assert result.truncated and result.counts == {"questions": 2, "claims": 0}
    assert [row.external_id for row in result.records] == ["q:7", "q:8"] and calls == 3


async def test_type_error_keeps_independent_older_windows(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    anchor = datetime(2026, 12, 4, tzinfo=UTC)
    ends: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("claims"):
            return httpx.Response(403)
        ends.append(int(request.url.params["endDate"]))
        return httpx.Response(200, json={"content": [_question(len(ends))], "totalPages": 1})

    result = await fetch_trendyol(
        credentials,
        ["claims", "questions"],
        30,
        end_at=anchor,
        transport=httpx.MockTransport(handler),
    )
    assert result.errors == {"claims": "trendyol_forbidden"} and result.partial
    end = int(anchor.timestamp() * 1000)
    assert ends == [end, end - 14 * 86_400_000, end - 28 * 86_400_000]
    assert len(result.records) == 3


@pytest.mark.parametrize("empty_questions", [False, True])
async def test_errors_without_usable_records_keep_per_kind_codes(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
    empty_questions: bool,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("claims"):
            return httpx.Response(403)
        return (
            httpx.Response(200, json={"content": [None]})
            if empty_questions
            else httpx.Response(401)
        )

    with pytest.raises(TrendyolError) as caught:
        await fetch_trendyol(
            credentials, ["questions", "claims"], 1, transport=httpx.MockTransport(handler)
        )
    errors = {"claims": "trendyol_forbidden"}
    if not empty_questions:
        errors["questions"] = "trendyol_auth_failed"
    assert caught.value.errors == errors
    assert caught.value.skipped_invalid == int(empty_questions)


async def test_later_auth_error_replaces_temporary_error_and_stops_windows(
    credentials: TrendyolCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    windows: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        windows.append(request.url.params["startDate"])
        return httpx.Response(503 if windows[-1] == windows[0] else 401)

    with pytest.raises(TrendyolError) as caught:
        await fetch_trendyol(credentials, ["questions"], 56, transport=httpx.MockTransport(handler))
    assert caught.value.code == "trendyol_auth_failed"
    assert caught.value.errors == {"questions": "trendyol_auth_failed"}
    assert len(windows) == 4 and windows.count(windows[0]) == 3


@pytest.mark.parametrize("kinds", [["claims", "questions"], ["questions", "claims"]])
async def test_summary_error_prioritizes_auth_across_kinds(
    kinds: list[str], credentials: TrendyolCredentials, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403 if request.url.path.endswith("claims") else 503)

    with pytest.raises(TrendyolError) as caught:
        await fetch_trendyol(credentials, kinds, 1, transport=httpx.MockTransport(handler))
    assert caught.value.errors == {
        "claims": "trendyol_forbidden",
        "questions": "trendyol_unavailable",
    }
    assert caught.value.code == "trendyol_forbidden"


async def test_poison_record_missing_date_and_malformed_claim_do_not_drop_siblings(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("claims"):
            content = [
                {
                    "claimDate": 1760000000123,
                    "items": [
                        {
                            "claimItems": [
                                {"id": "invalid", "customerClaimItemReason": None},
                                {"id": "valid", "customerClaimItemReason": {"name": "Hatalı"}},
                            ]
                        }
                    ],
                }
            ]
        else:
            content = [
                {**_question(1), "text": "Stok\x00ta\nvar\tmı?" + " x" * 3200},
                {**_question(2), "text": "\x00\x0e"},
                {**_question(3), "creationDate": None},
            ]
        return httpx.Response(200, json={"content": content})

    result = await fetch_trendyol(
        credentials,
        ["questions", "claims"],
        1,
        require_date=True,
        transport=httpx.MockTransport(handler),
    )
    assert result.skipped_invalid == 3 and not result.partial
    assert [r.external_id for r in result.records] == ["q:1", "c:valid"]
    assert result.records[0].text.startswith("Stok ta var mı?")
    assert len(result.records[0].text) <= 5000
    demo = await fetch_trendyol(
        credentials, ["questions"], 1, transport=httpx.MockTransport(handler)
    )
    assert demo.records[-1].occurred_at is None


@pytest.mark.parametrize("encoded", [True, False])
async def test_stream_limit_rejects_large_decoded_page_and_closes_response(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
    encoded: bool,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    closed = False
    payload = json.dumps({"content": [{**_question(1), "text": "Ürün örneği. " * 100}]}).encode()
    compressed = gzip.compress(payload)
    limit = len(compressed) + 1
    assert limit < len(payload)
    monkeypatch.setattr(connector, "_MAX_PAGE_BYTES", limit)

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            data = compressed if encoded else payload
            for index in range(0, len(data), 16):
                yield data[index : index + 16]

        async def aclose(self) -> None:
            nonlocal closed
            closed = True

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Encoding": "gzip" if encoded else "identity"}, stream=Stream()
        )

    with pytest.raises(TrendyolError, match="trendyol_unavailable"):
        await verify_connection(credentials, transport=httpx.MockTransport(handler))
    assert closed
    await asyncio.get_running_loop().shutdown_asyncgens()


async def test_retry_after_and_guard_before_every_request(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    guard = AsyncMock(side_effect=[None, PermissionError()])
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "10"})

    with pytest.raises(PermissionError):
        await fetch_trendyol(
            credentials,
            ["questions"],
            1,
            ensure_current=guard,
            transport=httpx.MockTransport(handler),
        )
    sleep.assert_awaited_once_with(10)
    assert guard.await_count == 2 and calls == 1


async def test_probe_slots_and_pacing_timeout_report_rate_limit(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_INTERACTIVE_SLOTS", threading.BoundedSemaphore(1))
    transport = httpx.MockTransport(lambda request: pytest.fail("provider was called"))
    with connector.interactive_slot(), pytest.raises(TrendyolError, match="trendyol_rate_limited"):
        await verify_connection(credentials, transport=transport)
    monkeypatch.setattr(connector, "_next_request", time.monotonic() + connector._PACE_TIMEOUT + 1)
    with pytest.raises(TrendyolError, match="trendyol_rate_limited"):
        await verify_connection(credentials, transport=transport)


async def test_page_store_resumes_after_saved_page_without_collecting_records(
    credentials: TrendyolCredentials,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(connector, "_pace", AsyncMock())
    store = AsyncMock()
    store.get_page.side_effect = [(True, 1, 2), None, None]
    pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("claims"):
            return httpx.Response(403)
        pages.append(request.url.params["page"])
        return httpx.Response(200, json={"content": [None, _question(13)], "totalPages": 2})

    result = await fetch_trendyol(
        credentials,
        ["questions", "claims"],
        1,
        page_store=store,
        end_at=datetime(2026, 12, 4, tzinfo=UTC),
        transport=httpx.MockTransport(handler),
    )
    assert pages == ["1"] and result.records == [] and result.skipped_invalid == 3
    assert result.errors == {"claims": "trendyol_forbidden"}
    store.save_page.assert_awaited_once()
    assert store.save_page.await_args.args[4][0].external_id == "q:13"
    assert store.save_page.await_args.args[5:] == (False, 1)


def test_csv_private_cells_mask_the_written_number_and_date() -> None:
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Hesap Kimliği", "Doğum Tarihi", "Randevu", "SKU"],
        [
            "Kayıt 00006307, gün 07.05.1990, saat 6:04 PM. Model 6307.",
            "04.12.2026",
            "4",
            "Kupa",
            "00006307",
            "07.05.1990",
            "6:04 PM",
        ],
        ["Ürün kodu 00006307.", "04.12.2026", "4", "Kupa", "00006307", "", "", "00006307"],
    ]
    record, shared = parse_reviews_file(_review_export(rows), "yorum.csv")
    assert record.text == "Kayıt [gizli], gün [gizli], saat [gizli]. Model 6307."
    assert shared.text == "Ürün kodu 00006307."
    encoded = canonical_csv([record], source="trendyol").decode()
    assert all(value not in encoded for value in ("00006307", "07.05.1990", "6:04 PM"))


def test_xlsx_private_cells_mask_raw_and_displayed_numbers_dates_and_times() -> None:
    book = Workbook()
    sheet = book.active
    sheet.append(
        [
            "yorum",
            "tarih",
            "puan",
            "ürün",
            "Hesap Kimliği",
            "Doğum Tarihi",
            "Randevu",
            "Özel gün",
            "SKU",
            "Model",
        ]
    )
    sheet.append(
        [
            "Kayıt 6307 ve 00006307. Gün 07.05.1990, 7.5.1990, 07/05/1990, 1990-05-07. "
            "Zaman 5/7/90 6:04 PM veya 1990-05-07 18:04:05. Saat 6.09.14. "
            "Özel gün 12-Nov-04 veya 12-Kas-04.",
            "04.12.2026",
            4,
            "Kupa",
            6307,
            datetime.fromisoformat("1990-05-07T18:04:05"),
            clock_time(6, 9, 14),
            datetime.fromisoformat("2004-11-12"),
        ]
    )
    sheet["E2"].number_format = "00000000"
    sheet["F2"].number_format = "m/d/yy h:mm AM/PM"
    sheet["G2"].number_format = "h.mm.ss"
    sheet["H2"].number_format = "d-mmm-yy"
    birthdate = datetime.fromisoformat("1990-05-07")
    sheet.append(
        [
            "Ürün kodu 00006307. Tarih 07.05.1990.",
            "04.12.2026",
            4,
            "Kupa",
            6307,
            birthdate,
            None,
            None,
            6307,
            birthdate,
        ]
    )
    sheet["E3"].number_format = sheet["I3"].number_format = "00000000"
    sheet["F3"].number_format = "dd.mm.yyyy"
    sheet["J3"].number_format = "yyyy/mm/dd"
    stream = io.BytesIO()
    book.save(stream)
    book.close()
    record, shared = parse_reviews_file(stream.getvalue(), "yorum.xlsx")
    assert shared.text == "Ürün kodu 00006307. Tarih [gizli]."
    assert record.text == (
        "Kayıt [gizli] ve [gizli]. Gün [gizli], [gizli], [gizli], [gizli]. "
        "Zaman [gizli] veya [gizli]. Saat [gizli]. Özel gün [gizli] veya [gizli]."
    )
    encoded = canonical_csv([record], source="trendyol").decode()
    assert all(value not in encoded for value in ("6307", "1990", "6.09.14", "12-Nov", "12-Kas"))


@pytest.mark.parametrize("ext", ["csv", "xlsx"])
def test_xlsx_private_control_escapes_also_mask_separated_words(ext: str) -> None:
    cell = "Deneme_x000B_Kişi_x000C_Örnek_x0000_Test"
    names = "Deneme, Kişi, Örnek, Test. Tam Deneme Kişi Örnek Test."
    different_breaks = "Deneme_x000D_ve_x000B_Kişi."
    text = f"{names} Yazım {cell}. {different_breaks}"
    product = "Kupa_x000C_Mavi"
    rows = [
        ["yorum", "tarih", "puan", "ürün", "Özel değer"],
        [text, "04.12.2026", "4", product, cell],
    ]
    (record,) = parse_reviews_file(_review_export(rows, ext), f"yorum.{ext}")
    raw_key = f"2026-12-03T21:00:00+00:00|{product}|{text}".encode()
    assert record.external_id == f"r:{sha256(raw_key).hexdigest()[:32]}"
    if ext == "xlsx":
        names = "[gizli], [gizli], [gizli], [gizli]. Tam [gizli]."
        different_breaks = "[gizli] ve [gizli]."
        product = "Kupa Mavi"
    assert record.text == f"{names} Yazım [gizli]. {different_breaks}"
    assert record.product == product
    assert cell not in canonical_csv([record], source="trendyol").decode()


def test_xlsx_private_date_warning_is_silent(
    capfd: pytest.CaptureFixture[str],
    recwarn: pytest.WarningsRecorder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private_serial = 54987261403
    book = Workbook()
    sheet = book.active
    sheet.append(["yorum", "tarih", "puan", "ürün", "Özel Müşteri No"])
    sheet.append(["Ürün elime ulaştı.", "04.12.2026", 5, "Kupa", private_serial])
    sheet["E2"].number_format = "dd.mm.yyyy"
    stream = io.BytesIO()
    book.save(stream)
    book.close()

    previous_filters = list(warnings.filters)
    with caplog.at_level(logging.DEBUG):
        (record,) = parse_reviews_file(stream.getvalue(), "yorum.xlsx")
    assert warnings.filters == previous_filters
    assert record.text == "Ürün elime ulaştı."
    assert str(private_serial) not in canonical_csv([record], source="trendyol").decode()
    out, err = capfd.readouterr()
    assert out == err == ""
    assert len(recwarn) == 0
    assert str(private_serial) not in caplog.text


@pytest.mark.parametrize("error", [ValueError, TrendyolError])
def test_xlsx_loader_error_exposes_only_fixed_code(
    error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    recwarn: pytest.WarningsRecorder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    private = "synthetic-cell-value"

    def fail_load(*args: object, **kwargs: object) -> None:
        warnings.warn(private, UserWarning, stacklevel=1)
        raise error(private)

    data = _review_export([["yorum", "tarih", "puan", "ürün"]], "xlsx")
    monkeypatch.setattr(connector, "load_workbook", fail_load)
    with caplog.at_level(logging.DEBUG), pytest.raises(TrendyolError) as caught:
        parse_reviews_file(data, "yorum.xlsx")
    assert caught.value.code == str(caught.value) == "trendyol_bad_file"
    out, err = capfd.readouterr()
    assert out == err == "" and len(recwarn) == 0
    assert private not in caplog.text
