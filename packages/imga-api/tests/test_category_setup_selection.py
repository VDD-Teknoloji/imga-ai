"""First-analysis category selection, visibility and migration 0059."""

from collections.abc import AsyncIterator
from contextlib import nullcontext
from importlib import import_module
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from imga_db import create_engine, set_current_tenant
from imga_db.models import User
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.main import app
from imga_api.workers.batch_analyzer import _load_taxonomy_payload, _load_tenant_category_snapshot
from tests.batch_helpers import (
    cleanup_tenant,
    login_token,
    seed_tenant_with_admin,
    upload_csv,
    write_csv,
)

pytestmark = pytest.mark.asyncio
_GATE = "/tenants/me/onboarding/category-setup"
_DECIDE = f"{_GATE}/decide"
_CONFIG = "/tenants/me/config"
_TENANT = tuple[User, UUID, str]


@pytest_asyncio.fixture
async def pending_pair(
    _e2e_env: None, admin_session: AsyncSession
) -> AsyncIterator[tuple[_TENANT, _TENANT]]:
    first = await seed_tenant_with_admin(admin_session, category_setup=None)
    second = await seed_tenant_with_admin(admin_session, category_setup=None)
    yield first, second
    for user, tid, _ in (first, second):
        await cleanup_tenant(admin_session, user.id, tid)


def _headers(client: TestClient, tenant: _TENANT) -> dict[str, str]:
    user, tid, password = tenant
    return {"Authorization": f"Bearer {login_token(client, user.email, password, tid)}"}


async def test_atomic_selection_reaches_settings_and_worker_once(
    batch_client: TestClient,
    pending_pair: tuple[_TENANT, _TENANT],
    admin_session: AsyncSession,
    tmp_path: Path,
) -> None:
    first, second = pending_pair
    client = batch_client
    headers = _headers(client, first)
    other = _headers(client, second)
    before = client.get(_GATE, headers=other).json()
    assert before["status"] == "pending"
    assert any(t["code"] == "genel_yorum" and t["is_active"] for t in before["subcategories"])
    assert any(c["code"] == "diger" and c["is_enabled"] for c in before["categories"])
    original = client.get(_CONFIG, headers=headers).json()
    fixed = next(c for c in original["categories"] if c["code"] == "diger")
    refused = client.patch(
        f"/tenants/me/categories/{fixed['id']}", headers=headers, json={"is_enabled": False}
    )
    assert refused.status_code == 400
    upload = upload_csv(
        client,
        token=headers["Authorization"].split()[1],
        path=write_csv(tmp_path / "sample.csv", ["text"], [["Burs sonucum ne zaman açıklanır?"]]),
    )
    assert upload.status_code == 201, upload.text
    assert upload.json()["awaiting_category_setup"] is True
    selection = {
        "enabled_category_codes": ["faturalama", "diger"],
        "active_subcategory_codes": ["genel_yorum", "invoice_request"],
        "top_categories": [{"code": "burs", "label_tr": "Burs", "description": "Burs başvuruları"}],
        "subcategories": [
            {"code": "sonuc", "label_tr": "Sonuç", "primary_category_code": "burs"},
            {"code": "gorus", "label_tr": "Görüş", "primary_category_code": "diger"},
        ],
    }
    body = {"outcome": "applied", "selection": selection}
    queued = len(app.state.batch_scheduler.added)
    result = client.post(_DECIDE, headers=headers, json=body)
    assert result.status_code == 200, result.text
    assert result.json()["released_batches"] == [upload.json()["job_id"]]
    # RecordingScheduler never starts the worker. The upload is still queued.
    retry = client.post(_DECIDE, headers=headers, json=body)
    assert retry.json() == result.json()
    assert len(app.state.batch_scheduler.added) == queued + 2
    stale = client.post(_DECIDE, headers=headers, json={"outcome": "skipped"})
    assert stale.status_code == 409

    saved = client.get(_CONFIG, headers=headers).json()["categories"]
    assert {c["code"] for c in saved if c["is_enabled"]} == {"faturalama", "diger", "burs"}
    rows = client.get("/tenants/me/taxonomies?include_inactive=true", headers=headers).json()
    assert {t["code"] for t in rows if t["is_active"]} == {
        "genel_yorum",
        "invoice_request",
        "sonuc",
        "gorus",
    }
    assert any(t["code"] == "baska_marka_konu_disi" and not t["is_active"] for t in rows)
    async with admin_session.begin():
        await set_current_tenant(admin_session, first[1])
        snapshot = await _load_tenant_category_snapshot(admin_session, first[1])
        taxonomy = await _load_taxonomy_payload(admin_session, first[1])
    assert set(snapshot.codes) == {"faturalama", "burs", "diger", "belirsiz"}
    assert snapshot.descriptions["burs"] == "Burs başvuruları"
    assert {
        key: {c for c, _ in values} for key, values in taxonomy.perspective_options.items()
    } == {"diger": {"genel_yorum", "gorus"}, "faturalama": {"invoice_request"}, "burs": {"sonuc"}}
    additional = {"code": "belge", "label_tr": "Belge", "primary_category_code": "burs"}
    created = client.post("/tenants/me/taxonomies", headers=headers, json=additional)
    assert created.status_code == 201, created.text
    assert created.json()["primary_category_code"] == "burs"
    refused = client.post("/tenants/me/taxonomies", headers=other, json=additional)
    assert refused.status_code == 422
    assert client.get(_GATE, headers=other).json() == before
    for field, codes in (
        ("enabled_category_codes", ["burs"]),
        ("active_subcategory_codes", ["sonuc"]),
    ):
        foreign = {
            "enabled_category_codes": ["kargo"],
            "active_subcategory_codes": [],
            field: codes,
        }
        reject = client.post(
            _DECIDE, headers=other, json={"outcome": "applied", "selection": foreign}
        )
        assert reject.status_code == 400
    assert client.get(_GATE, headers=other).json() == before


async def test_repeat_after_dispatch_failure_releases_only_own_upload(
    batch_client: TestClient, pending_pair: tuple[_TENANT, _TENANT], tmp_path: Path
) -> None:
    headers = [_headers(batch_client, tenant) for tenant in pending_pair]
    jobs = []
    for i, auth in enumerate(headers):
        upload = upload_csv(
            batch_client,
            token=auth["Authorization"].split()[1],
            path=write_csv(tmp_path / f"retry{i}.csv", ["text"], [["Siparişim ne zaman gelir?"]]),
        )
        assert upload.status_code == 201, upload.text
        jobs.append(upload.json()["job_id"])
    body = {"outcome": "skipped"}
    with patch(
        "imga_api.routes.tenant_onboarding.enqueue_batch_job", side_effect=RuntimeError("offline")
    ) as dispatch:
        first = batch_client.post(_DECIDE, headers=headers[0], json=body)
        dispatch.assert_awaited_once()
    assert first.json() == {"status": "skipped", "released_batches": []}
    assert batch_client.get(_GATE, headers=headers[0]).json()["status"] == "skipped"
    queued = len(app.state.batch_scheduler.added)
    conflict = batch_client.post(_DECIDE, headers=headers[0], json={"outcome": "applied"})
    assert conflict.status_code == 409
    assert len(app.state.batch_scheduler.added) == queued
    retry = batch_client.post(_DECIDE, headers=headers[0], json=body)
    assert retry.json() == {"status": "skipped", "released_batches": [jobs[0]]}
    assert len(app.state.batch_scheduler.added) == queued + 1
    other = batch_client.get(_GATE, headers=headers[1]).json()
    assert other["status"] == "pending"
    assert [b["job_id"] for b in other["pending_batches"]] == [jobs[1]]


async def test_invalid_selection_rolls_back_catalog_and_marker(
    batch_client: TestClient, pending_pair: tuple[_TENANT, _TENANT]
) -> None:
    headers = _headers(batch_client, pending_pair[0])
    before = batch_client.get(_GATE, headers=headers).json()
    valid = {"enabled_category_codes": ["kargo"], "active_subcategory_codes": []}
    child = {"label_tr": "Alt", "code": "alt", "primary_category_code": "kargo"}
    main = {"code": "burs", "label_tr": "Burs"}
    for change, expected in (
        ({"enabled_category_codes": ["kargo"] * 51}, 422),
        ({"active_subcategory_codes": ["genel_yorum"] * 201}, 422),
        ({"top_categories": [main] * 51}, 422),
        ({"subcategories": [child] * 201}, 422),
        ({"enabled_category_codes": ["diger"]}, 400),
        ({"active_subcategory_codes": ["invoice_request"]}, 400),
        ({"subcategories": [{**child, "primary_category_code": "iade"}]}, 400),
        ({"top_categories": [{**main, "label_tr": "  "}]}, 422),
        ({"top_categories": [{**main, "label_tr": "x" * 256}]}, 422),
        ({"subcategories": [{**child, "label_tr": "x" * 129}]}, 422),
        ({"subcategories": [{**child, "code": "x y"}]}, 422),
        # Conflict after the new category and first child were flushed.
        ({"top_categories": [main], "subcategories": [child, child]}, 400),
    ):
        response = batch_client.post(
            _DECIDE, headers=headers, json={"outcome": "applied", "selection": {**valid, **change}}
        )
        assert response.status_code == expected, response.text
        assert batch_client.get(_GATE, headers=headers).json() == before


async def test_0059_releases_ddl_lock_before_validation() -> None:
    migration = import_module("imga_db.alembic.versions.20261219_0001_0059_other_and_employee")
    for action in (migration.upgrade, migration.downgrade):
        output = StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql",
            opts={"as_sql": True, "output_buffer": output, "literal_binds": True},
        )
        with Operations.context(context), context.begin_transaction():
            action()
        sql = output.getvalue()
        assert (
            sql.index("ADD CONSTRAINT ck_reviews_quality_flag")
            < sql.index("NOT VALID")
            < sql.index("COMMIT;")
            < sql.index("ALTER TABLE reviews VALIDATE CONSTRAINT ck_reviews_quality_flag")
        )


async def test_0059_backfills_only_eligible_rows(_e2e_env: None) -> None:
    migration = import_module("imga_db.alembic.versions.20261219_0001_0059_other_and_employee")
    assert migration.down_revision == "0058"
    schema = "test_categories_" + uuid4().hex

    def exercise(connection: Connection) -> None:
        sql = connection.exec_driver_sql
        sql(f"CREATE SCHEMA {schema}")
        sql(f"SET LOCAL search_path TO {schema}")
        for table in ("categories", "tenant_categories", "category_taxonomies"):
            sql(f"CREATE TABLE {table} (LIKE public.{table} INCLUDING ALL)")
        sql("CREATE TABLE tenants (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text)")
        sql("CREATE TABLE tickets (category_id uuid)")
        sql("CREATE TABLE ticket_routing_rules (category_code text)")
        sql("CREATE TABLE root_cause_analyses (primary_category_code text)")
        sql("""
            CREATE TABLE reviews (
              primary_category text, tenant_id uuid, company_perspective_code text,
              quality_flag varchar(16) CONSTRAINT ck_reviews_quality_flag
              CHECK (quality_flag IN ('duplicate','empty','informational','meaningless'))
            )
        """)
        sql("INSERT INTO tenants (name) VALUES ('seed'), ('renamed'), ('custom'), ('legacy')")
        sql("INSERT INTO categories (code,label_tr) VALUES ('kargo','Kargo')")
        sql("""
            INSERT INTO tenant_categories (tenant_id, category_id, is_enabled)
            SELECT t.id, c.id, false FROM tenants t CROSS JOIN categories c WHERE t.name = 'seed'
        """)
        sql("""
            INSERT INTO category_taxonomies
              (tenant_id, code, label_tr, primary_category_code, is_default_seed)
            SELECT id, 'general_other',
                   CASE WHEN name = 'renamed' THEN 'Yeni ad' ELSE 'Genel ve Diğer Sorunlar' END,
                   'musteri_hizmetleri', name <> 'custom'
            FROM tenants WHERE name <> 'legacy'
        """)
        sql("""
            INSERT INTO category_taxonomies (tenant_id, code, label_tr, primary_category_code)
            SELECT id, 'genel_yorum', 'Özel ad', 'kargo' FROM tenants WHERE name = 'custom'
        """)
        # Keep SET LOCAL search_path and all scratch tables in the rollback-only transaction.
        context = MigrationContext.configure(connection)
        with patch.object(context, "autocommit_block", nullcontext), Operations.context(context):
            migration.upgrade()
            validated = (
                "SELECT convalidated FROM pg_constraint WHERE conrelid = 'reviews'::regclass "
                "AND conname = 'ck_reviews_quality_flag'"
            )
            assert sql(validated).scalar_one()
            assert (
                sql("""
                SELECT count(*) FROM tenant_categories tc JOIN categories c ON c.id = tc.category_id
                WHERE c.code = 'diger' AND c.label_tr = 'Diğer' AND c.label_en = 'Other'
                  AND tc.is_enabled
            """).scalar_one()
                == 4
            )
            assert set(
                sql("""
                SELECT name, is_enabled FROM tenant_categories tc
                JOIN tenants t ON t.id = tc.tenant_id JOIN categories c ON c.id = tc.category_id
                WHERE c.code = 'kargo'
            """).all()
            ) == {("seed", False), ("legacy", True), ("renamed", True), ("custom", True)}
            assert set(
                sql("""
                SELECT name, is_active FROM category_taxonomies ct
                JOIN tenants t ON t.id = ct.tenant_id WHERE ct.code = 'general_other'
            """).all()
            ) == {("seed", False), ("renamed", True), ("custom", True)}
            assert set(
                sql("""
                SELECT name, code FROM category_taxonomies ct JOIN tenants t ON t.id = ct.tenant_id
                WHERE primary_category_code = 'diger' AND is_active AND is_default_seed
            """).all()
            ) == {
                ("seed", "genel_yorum"),
                ("seed", "baska_marka_konu_disi"),
                ("renamed", "genel_yorum"),
                ("renamed", "baska_marka_konu_disi"),
                ("custom", "baska_marka_konu_disi"),
            }
            assert (
                sql(
                    "SELECT count(*) FROM category_taxonomies WHERE label_tr = 'Özel ad'"
                ).scalar_one()
                == 1
            )
            sql(
                "INSERT INTO reviews (quality_flag, employee_voice) VALUES ('employee',true),('duplicate',true)"
            )
            migration.downgrade()
            assert sql("SELECT count(*) FROM reviews WHERE employee_voice").scalar_one() == 2
            migration.upgrade()
            sql("DELETE FROM reviews")
            migration.downgrade()
            assert sql(validated).scalar_one()
            assert sql("SELECT count(*) FROM categories WHERE code = 'diger'").scalar_one() == 0
            assert (
                sql("""
                SELECT count(*) FROM pg_attribute
                WHERE attrelid = 'reviews'::regclass AND attname = 'employee_voice'
            """).scalar_one()
                == 0
            )

    engine = create_engine("owner")
    try:
        async with engine.connect() as connection:
            await connection.run_sync(exercise)
            await connection.rollback()
    finally:
        await engine.dispose()
