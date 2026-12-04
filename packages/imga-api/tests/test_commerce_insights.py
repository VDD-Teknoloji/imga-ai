from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from importlib import import_module
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from imga_core import review_text_hash
from imga_core.llm.errors import LLMTokenLimitError
from imga_db import create_engine
from imga_db.models import (
    CommerceInsight,
    DataConnection,
    DataSourceRecord,
    DataSyncRun,
    LlmCallAudit,
    Review,
    ReviewDecision,
)
from sqlalchemy import Connection, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.llm.prompts.commerce_insight_v1 import COMMERCE_INSIGHT_RESPONSE_SCHEMA
from imga_api.services import AuditService, UserService
from tests.batch_helpers import login_token
from tests.conftest import E2ESeed, SeededUser
from tests.e2e_helpers import auth_header, switch_tenant

_URL = "/tenants/me/insights/commerce"
_RETURNS = {"lens": "returns", "days": 90}
_MAIL = "ornek@example.invalid"
_PHONE = "+1 202 555 0143"
_NAME = "Deniz Örnek"


def _headers(client: TestClient, user: SeededUser, tenant: UUID) -> dict[str, str]:
    return {"Authorization": f"Bearer {login_token(client, user.email, user.password, tenant)}"}


def _review(tenant: UUID, body: str = "Paketin değişimi istendi.", **fields: object) -> Review:
    now = datetime.now(UTC)
    values: dict[str, object] = {
        "id": uuid4(),
        "tenant_id": tenant,
        "text": body,
        "text_hash": review_text_hash(body),
        "sentiment_label": "NÖTR",
        "sentiment_score": 0.0,
        "primary_category": "iade",
        "primary_confidence": 0.8,
        "automation_mode": "semi_auto",
        "decision": ReviewDecision.SKIPPED_THRESHOLD,
        "review_date": now - timedelta(days=1),
        "analyzed_at": now,
        "channel": "mesaj",
    }
    return Review(**(values | fields))


def _finding(*refs: int) -> dict[str, Any]:
    return {
        "title": "Ambalaj",
        "description": "Modelin açıklaması",
        "products": [],
        "suggested_action": "Ambalajı gözden geçirin.",
        "effect": "returns",
        "priority": "medium",
        "evidence": list(refs),
    }


def _result(*findings: dict[str, Any], summary: str = "Paketler incelenmeli.") -> dict[str, Any]:
    return {"summary": summary, "findings": list(findings)}


def test_provider_schema_uses_only_supported_keywords() -> None:
    def check_node(node: dict[str, Any]) -> None:
        assert node.keys() <= {"type", "properties", "required", "items", "enum"}
        if "enum" in node:
            assert node["type"] == "string"
        for child in node.get("properties", {}).values():
            check_node(child)
        if "items" in node:
            check_node(node["items"])

    schema = COMMERCE_INSIGHT_RESPONSE_SCHEMA
    check_node(schema)
    assert set(schema["required"]) == {"summary", "findings"}
    finding = schema["properties"]["findings"]["items"]
    assert finding["properties"]["title"] == {"type": "string"}
    assert set(finding["required"]) == set(_finding(1))


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setenv("IMGA_PLATFORM_LLM_KEY", uuid4().hex)
    monkeypatch.setenv("IMGA_PLATFORM_LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("IMGA_PLATFORM_LLM_MODEL", "test-model")
    generate = AsyncMock(return_value=(_result(_finding(1)), None))
    provider = Mock(generate_root_cause=generate)
    monkeypatch.setattr(
        "imga_api.services.commerce_insight_service.build_structured_provider",
        Mock(return_value=provider),
    )
    return generate


async def _count_reports(session: AsyncSession, tenant: UUID) -> int:
    async with session.begin():
        return (
            await session.execute(
                select(func.count())
                .select_from(CommerceInsight)
                .where(CommerceInsight.tenant_id == tenant)
            )
        ).scalar_one()


async def test_candidate_rules_and_sql_breakdowns(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession
) -> None:
    tenant = e2e_seed.acme_tenant_id
    now = datetime.now(UTC)
    connection = DataConnection(
        id=uuid4(),
        tenant_id=tenant,
        kind="trendyol",
        display_name="Test",
        external_account_id=uuid4().hex,
    )
    run = DataSyncRun(
        id=uuid4(), tenant_id=tenant, connection_id=connection.id, trigger="manual", status="done"
    )
    async with admin_session.begin():
        admin_session.add(connection)
        await admin_session.flush()
        admin_session.add(run)
        await admin_session.flush()
        for external, kind, category in [
            ("a", "claims", "diger"),
            ("b", "questions", "diger"),
            ("c", "questions", "iade"),
        ]:
            admin_session.add(
                DataSourceRecord(
                    tenant_id=tenant,
                    connection_id=connection.id,
                    run_id=run.id,
                    external_id=external,
                    record_kind=kind,
                )
            )
            admin_session.add(
                _review(
                    tenant,
                    external_id=external,
                    connection_id=connection.id,
                    primary_category=category,
                )
            )
        for category, product in [
            ("urun_kalitesi", " Kutu "),
            ("kargo", "Kutu"),
            ("siparis_sureci", "kutu"),
        ]:
            admin_session.add(
                _review(
                    tenant,
                    primary_category=category,
                    sentiment_label="NEGATIF",
                    product_line=product,
                )
            )
        admin_session.add_all(
            [
                _review(tenant, primary_category="diger", journey_stage=stage)
                for stage in ("kesif", "degerlendirme", "satin_alma")
            ]
        )
        admin_session.add_all(
            [
                _review(tenant, primary_category="belirsiz", content_type="question"),
                _review(tenant, product_line=" "),
                _review(tenant, primary_category="kargo", sentiment_label="POZITIF"),
                _review(tenant, primary_category="diger", journey_stage="destek"),
                _review(tenant, quality_flag="duplicate"),
                _review(tenant, deleted_at=now),
                _review(tenant, review_date=now - timedelta(days=45)),
                _review(tenant, review_date=now - timedelta(days=61)),
                _review(tenant, review_date=now + timedelta(days=1)),
            ]
        )
    headers = _headers(e2e_client, e2e_seed.alice, tenant)
    returns = e2e_client.get(_URL, params={"lens": "returns", "days": 30}, headers=headers)
    assert returns.status_code == 200, returns.text
    assert returns.json()["report"] is None
    stats = returns.json()["stats"]
    assert (stats["total"], stats["negative"], stats["previous_total"], stats["with_product"]) == (
        6,
        3,
        1,
        3,
    )
    assert {r["kind"]: r["count"] for r in stats["by_kind"]} == {
        "claims": 1,
        "questions": 1,
        "other": 4,
    }
    assert {r["code"]: (r["count"], r["negative"]) for r in stats["by_category"]} == {
        "diger": (1, 0),
        "iade": (2, 0),
        "urun_kalitesi": (1, 1),
        "kargo": (1, 1),
        "siparis_sureci": (1, 1),
    }
    assert stats["by_channel"] == [{"channel": "mesaj", "count": 6}]
    assert stats["by_product"] == [{"product": "Kutu", "count": 3, "negative": 3}]
    sales = e2e_client.get(_URL, params={"lens": "sales"}, headers=headers)
    assert sales.status_code == 200, sales.text
    assert sales.json()["days"] == 90
    stats = sales.json()["stats"]
    assert (stats["total"], stats["negative"], stats["previous_total"], stats["with_product"]) == (
        5,
        0,
        0,
        0,
    )
    assert {r["kind"]: r["count"] for r in stats["by_kind"]} == {"questions": 1, "other": 4}
    assert stats["by_product"] == []


async def test_generation_isolated_masked_and_resolved_on_read(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession, model: AsyncMock
) -> None:
    tenant, other = e2e_seed.acme_tenant_id, e2e_seed.beta_tenant_id
    body = f"Kapak   kırık.\nAdım {_NAME}. {_MAIL} {_PHONE} " + "ambalaj " * 70
    anchor = _review(tenant, body, sentiment_label="NEGATIF", product_line="Örnek kutu")
    foreign = _review(other, "Diğer kümenin bağımsız tanığı.", sentiment_label="NEGATIF")
    async with admin_session.begin():
        admin_session.add_all([anchor, foreign, *(_review(tenant) for _ in range(9))])
    admin = _headers(e2e_client, e2e_seed.alice, tenant)
    analyst = _headers(e2e_client, e2e_seed.bob, tenant)
    viewer = _headers(e2e_client, e2e_seed.bob, other)
    baseline = e2e_client.get(_URL, params={"lens": "returns"}, headers=admin)
    assert baseline.status_code == 200, baseline.text
    stats = baseline.json()["stats"]
    assert stats["total"] == 10
    unrelated = e2e_client.get(_URL, params={"lens": "returns"}, headers=viewer)
    assert unrelated.status_code == 200, unrelated.text
    assert unrelated.json()["stats"]["total"] == 1
    assert unrelated.json()["report"] is None
    assert e2e_client.post(_URL, json=_RETURNS, headers=viewer).status_code == 403
    model.assert_not_awaited()

    finding = _finding(1, 999)
    for field in ("title", "description", "suggested_action"):
        finding[field] += " " + _MAIL
    finding["products"] = ["Örnek kutu", "Hayali ürün"]
    finding["quote"] = "Modelin uydurduğu alıntı."
    draft = _result(finding, _finding(777), summary=f"999 kayıt. {_PHONE}")
    draft["stats"] = {"total": 999}
    model.return_value = (draft, None)
    response = e2e_client.post(_URL, json=_RETURNS, headers=admin)
    assert response.status_code == 201, response.text
    first = response.json()
    assert set(first) == {"lens", "days", "period", "stats", "report"}
    assert first["stats"] == stats
    report = first["report"]
    assert set(report) == {
        "id",
        "generated_at",
        "period",
        "review_count",
        "sample_count",
        "model_label",
        "summary",
        "findings",
    }
    assert set(report["period"]) == {"start", "end"}
    assert report["review_count"] == 10 and report["model_label"] == "test-model"
    assert report["sample_count"] == 10
    assert len(report["findings"]) == 1
    displayed = report["findings"][0]
    assert displayed["products"] == ["Örnek kutu"]
    assert len(displayed["evidence"]) == 1
    evidence = displayed["evidence"][0]
    assert set(evidence) == {"review_id", "date", "channel", "quote"}
    assert evidence["review_id"] == str(anchor.id) and evidence["channel"] == "mesaj"
    assert evidence["date"].startswith(anchor.review_date.date().isoformat())
    assert evidence["quote"].startswith("Kapak kırık. Adım [ad]. [e-posta] [telefon] ambalaj")
    assert len(evidence["quote"]) <= 240
    kwargs = model.await_args_list[0].kwargs
    prompt = kwargs["system_prompt"] + "\n" + kwargs["user_prompt"]
    for private in (_MAIL, _PHONE, _NAME, foreign.text, str(foreign.id), finding["quote"]):
        assert private not in prompt and private not in response.text
    entries = [line for line in kwargs["user_prompt"].splitlines() if re.match(r"^\[\d+\] ", line)]
    assert len(entries) == 10
    excerpt = entries[0].split(" | ")[-1]
    assert excerpt.startswith("Kapak kırık. Adım [ad]. [e-posta] [telefon] ambalaj")
    assert len(excerpt) <= 400
    async with admin_session.begin():
        stored = (
            await admin_session.scalars(
                select(CommerceInsight).where(CommerceInsight.tenant_id == tenant)
            )
        ).one()
        assert stored.stats == stats and stored.payload["findings"][0]["evidence"] == [
            str(anchor.id)
        ]
        raw = json.dumps(stored.payload, ensure_ascii=False)
        assert all(
            s not in raw for s in (_MAIL, _PHONE, "Kapak kırık", foreign.text, finding["quote"])
        )

    model.return_value = (_result(_finding(1), summary="Yeni değerlendirme"), None)
    second = e2e_client.post(_URL, json=_RETURNS, headers=analyst)
    assert second.status_code == 201, second.text
    assert second.json()["stats"] == stats
    latest = second.json()["report"]
    assert latest["id"] != report["id"]
    for params, reader in [
        ({"lens": "sales"}, admin),
        ({"lens": "returns", "days": "30"}, admin),
        ({"lens": "returns"}, viewer),
    ]:
        read = e2e_client.get(_URL, params=params, headers=reader)
        assert read.status_code == 200 and read.json()["report"] is None

    async with admin_session.begin():
        row = await admin_session.get(CommerceInsight, UUID(latest["id"]))
        assert row is not None
        row.payload = {
            **row.payload,
            "findings": [
                {**row.payload["findings"][0], "evidence": [str(anchor.id), str(foreign.id)]}
            ],
        }
        await admin_session.execute(
            update(Review).where(Review.id == anchor.id).values(text=f"Güncel metin {_MAIL}")
        )
    read = e2e_client.get(_URL, params={"lens": "returns"}, headers=analyst)
    assert read.status_code == 200, read.text
    assert read.json()["report"]["id"] == latest["id"]
    current_evidence = read.json()["report"]["findings"][0]["evidence"]
    assert [e["review_id"] for e in current_evidence] == [str(anchor.id)]
    assert current_evidence[0]["quote"] == "Güncel metin [e-posta]"
    async with admin_session.begin():
        await admin_session.execute(
            update(Review).where(Review.id == anchor.id).values(deleted_at=datetime.now(UTC))
        )
    read = e2e_client.get(_URL, params={"lens": "returns"}, headers=analyst)
    assert read.status_code == 200, read.text
    assert read.json()["stats"]["total"] == 9 and read.json()["report"]["review_count"] == 10
    assert read.json()["report"]["findings"][0]["evidence"] == []
    assert await _count_reports(admin_session, tenant) == 2
    assert model.await_count == 2


async def test_invalid_input_and_insufficient_data(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession, model: AsyncMock
) -> None:
    tenant = e2e_seed.acme_tenant_id
    headers = _headers(e2e_client, e2e_seed.alice, tenant)
    async with admin_session.begin():
        admin_session.add_all([_review(tenant) for _ in range(9)])
    for query in [{"lens": "wrong", "days": "90"}, {"lens": "sales", "days": "7"}]:
        assert e2e_client.get(_URL, params=query, headers=headers).status_code == 422
        assert (
            e2e_client.post(
                _URL, json={**query, "days": int(query["days"])}, headers=headers
            ).status_code
            == 422
        )
    response = e2e_client.post(_URL, json=_RETURNS, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json() == {"detail": {"code": "insufficient_data"}}
    model.assert_not_awaited()
    assert await _count_reports(admin_session, tenant) == 0


async def test_missing_key_and_invalid_evidence(
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    model: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    headers = _headers(e2e_client, e2e_seed.alice, tenant)
    async with admin_session.begin():
        admin_session.add_all([_review(tenant) for _ in range(10)])
    with monkeypatch.context() as env:
        env.delenv("IMGA_PLATFORM_LLM_KEY")
        missing = e2e_client.post(_URL, json=_RETURNS, headers=headers)
        assert missing.status_code == 412 and missing.json() == {
            "detail": {"code": "llm_key_missing"}
        }
    model.assert_not_awaited()
    model.return_value = (_result(_finding(11, 99)), None)
    invalid = e2e_client.post(_URL, json=_RETURNS, headers=headers)
    assert invalid.status_code == 502, invalid.text
    assert invalid.json() == {"detail": {"code": "insight_invalid"}}
    assert await _count_reports(admin_session, tenant) == 0


@pytest.mark.parametrize(
    ("findings", "expected"),
    [
        pytest.param(
            [_finding(1) | {"title": "A" * 90 + "son"}],
            [("A" * 90, [1])],
            id="long-title",
        ),
        pytest.param(
            [_finding(2) | {"priority": "urgent", "title": "Geçersiz"}, _finding(1)],
            [("Ambalaj", [1])],
            id="invalid-priority-with-valid-sibling",
        ),
        pytest.param(
            [_finding(n) | {"title": f"Bulgu {n}"} for n in range(1, 8)],
            [(f"Bulgu {n}", [n]) for n in range(1, 7)],
            id="first-six-findings",
        ),
        pytest.param(
            [_finding(5, 3, 1, 4, 2)],
            [("Ambalaj", [5, 3, 1, 4])],
            id="first-four-references",
        ),
        pytest.param(
            [_finding() | {"evidence": ["2", "[3]", True, 1.0, "0", "x", 4]}],
            [("Ambalaj", [2, 3, 4])],
            id="textual-references",
        ),
        pytest.param(
            [_finding(1) | {"title": "Amba\x00laj\ud800"}],
            [("Ambalaj", [1])],
            id="unstorable-characters",
        ),
    ],
)
async def test_generation_stores_normalised_findings(
    findings: list[dict[str, Any]],
    expected: list[tuple[str, list[int]]],
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    model: AsyncMock,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    now = datetime.now(UTC)
    reviews = [_review(tenant, review_date=now - timedelta(hours=n)) for n in range(1, 11)]
    async with admin_session.begin():
        admin_session.add_all(reviews)
    model.return_value = (_result(*findings), None)
    response = e2e_client.post(
        _URL, json=_RETURNS, headers=_headers(e2e_client, e2e_seed.alice, tenant)
    )
    assert response.status_code == 201, response.text
    report = response.json()["report"]
    assert (report["review_count"], report["sample_count"]) == (10, 10)
    expected_pairs = [
        (title, [str(reviews[ref - 1].id) for ref in refs]) for title, refs in expected
    ]
    assert [
        (item["title"], [entry["review_id"] for entry in item["evidence"]])
        for item in report["findings"]
    ] == expected_pairs
    async with admin_session.begin():
        stored = await admin_session.get(CommerceInsight, UUID(report["id"]))
        assert stored is not None
        assert [
            (item["title"], item["evidence"]) for item in stored.payload["findings"]
        ] == expected_pairs


@pytest.mark.parametrize("truncated_twice", [False, True])
async def test_truncation_retried_once_and_audited(
    truncated_twice: bool,
    e2e_client: TestClient,
    e2e_seed: E2ESeed,
    admin_session: AsyncSession,
    model: AsyncMock,
) -> None:
    tenant = e2e_seed.acme_tenant_id
    headers = _headers(e2e_client, e2e_seed.alice, tenant)
    async with admin_session.begin():
        admin_session.add_all([_review(tenant) for _ in range(10)])
    model.side_effect = [
        LLMTokenLimitError("first cap"),
        LLMTokenLimitError("second cap") if truncated_twice else (_result(_finding(1)), None),
    ]
    response = e2e_client.post(_URL, json=_RETURNS, headers=headers)
    assert [call.kwargs["max_output_tokens"] for call in model.await_args_list] == [16384, 32768]
    if truncated_twice:
        assert response.status_code == 503, response.text
        assert response.json() == {"detail": {"code": "llm_unavailable"}}
    else:
        assert response.status_code == 201, response.text
    assert await _count_reports(admin_session, tenant) == int(not truncated_twice)
    async with admin_session.begin():
        audits = (
            await admin_session.scalars(
                select(LlmCallAudit)
                .where(
                    LlmCallAudit.tenant_id == tenant,
                    LlmCallAudit.prompt_template_key == "commerce_insight",
                )
                .order_by(LlmCallAudit.model_max_tokens)
            )
        ).all()
        assert [(a.model_max_tokens, a.success) for a in audits] == [
            (16384, False),
            (32768, not truncated_twice),
        ]
        assert all(
            a.call_type == "strategic_report" and a.prompt_template_version == "v1" for a in audits
        )


async def test_evidence_sample_cap_and_order(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession, model: AsyncMock
) -> None:
    tenant = e2e_seed.acme_tenant_id
    now = datetime.now(UTC) - timedelta(minutes=1)
    async with admin_session.begin():
        admin_session.add_all(
            [
                _review(
                    tenant,
                    f"Negatif sıra {i}.",
                    sentiment_label="NEGATIF",
                    review_date=now - timedelta(hours=1, minutes=i),
                )
                for i in range(159)
            ]
        )
        admin_session.add(_review(tenant, "En yeni nötr.", review_date=now))
        admin_session.add(_review(tenant, "Eski nötr.", review_date=now - timedelta(minutes=1)))
    response = e2e_client.post(
        _URL, json=_RETURNS, headers=_headers(e2e_client, e2e_seed.alice, tenant)
    )
    assert response.status_code == 201, response.text
    assert response.json()["stats"]["total"] == 161
    report = response.json()["report"]
    assert (report["review_count"], report["sample_count"]) == (161, 160)
    prompt = model.await_args_list[0].kwargs["user_prompt"]
    entries = [line for line in prompt.splitlines() if re.match(r"^\[\d+\] ", line)]
    assert len(entries) == 160
    assert entries[0].startswith("[1] ") and entries[0].endswith("Negatif sıra 0.")
    assert entries[158].startswith("[159] ") and entries[158].endswith("Negatif sıra 158.")
    assert entries[159].startswith("[160] ") and entries[159].endswith("En yeni nötr.")
    assert "Eski nötr." not in prompt


async def test_super_admin_without_membership_generates(
    e2e_client: TestClient, e2e_seed: E2ESeed, admin_session: AsyncSession, model: AsyncMock
) -> None:
    tenant = e2e_seed.beta_tenant_id
    password = "Root-Password-123!"
    async with admin_session.begin():
        root = await UserService(admin_session, AuditService(admin_session)).create(
            email=f"root-{uuid4().hex[:8]}@example.com",
            password=password,
            full_name="Root User",
            is_super_admin=True,
        )
        root_id, email = root.id, root.email
        admin_session.add_all([_review(tenant) for _ in range(10)])
    try:
        login = e2e_client.post("/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        tokens = switch_tenant(e2e_client, login.json(), tenant)
        response = e2e_client.post(_URL, json=_RETURNS, headers=auth_header(tokens))
        assert response.status_code == 201, response.text
        assert response.json()["report"]["sample_count"] == 10
    finally:
        async with admin_session.begin():
            await admin_session.execute(
                text("DELETE FROM users WHERE id = :id"), {"id": str(root_id)}
            )


async def test_migration_upgrade_and_downgrade(_e2e_env: None) -> None:
    migration = import_module("imga_db.alembic.versions.20261204_0200_0056_commerce_insights")
    schema = "test_commerce_" + uuid4().hex

    def round_trip(connection: Connection) -> None:
        connection.exec_driver_sql(f"CREATE SCHEMA {schema}")
        connection.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
        for table in ("tenants", "users"):
            connection.exec_driver_sql(f"CREATE TABLE {table} (id UUID PRIMARY KEY)")
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()
            table_id = connection.exec_driver_sql(
                "SELECT 'commerce_insights'::regclass::oid"
            ).scalar_one()
            flags = connection.execute(
                text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = :oid"),
                {"oid": table_id},
            ).one()
            assert tuple(flags) == (True, True)
            policy = connection.execute(
                text(
                    "SELECT pg_get_expr(polqual, polrelid), pg_get_expr(polwithcheck, polrelid) "
                    "FROM pg_policy WHERE polrelid = :oid"
                ),
                {"oid": table_id},
            ).one()
            assert "app.current_tenant_id" in policy[0]
            assert "app.current_tenant_id" in (policy[1] or policy[0])
            checks = (
                connection.execute(
                    text(
                        "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                        "WHERE conrelid = :oid AND contype = 'c'"
                    ),
                    {"oid": table_id},
                )
                .scalars()
                .all()
            )
            assert any(all(val in c for val in ("lens", "'returns'", "'sales'")) for c in checks)
            assert any(all(val in c for val in ("days", "30", "90", "180", "365")) for c in checks)
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                assert connection.execute(
                    text("SELECT has_table_privilege('imga_app', 'commerce_insights', :privilege)"),
                    {"privilege": privilege},
                ).scalar_one()
            migration.downgrade()
            assert (
                connection.exec_driver_sql("SELECT to_regclass('commerce_insights')").scalar_one()
                is None
            )

    engine = create_engine("owner")
    try:
        async with engine.connect() as connection:
            await connection.run_sync(round_trip)
    finally:
        await engine.dispose()
