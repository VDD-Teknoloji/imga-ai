"""Migration 0062 in a rollback-only Postgres schema."""

from contextlib import nullcontext
from importlib import import_module
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from imga_db import create_engine
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError

_MIGRATION = "imga_db.alembic.versions.20261221_0000_0062_other_and_off_topic"


def test_0062_releases_ddl_lock_before_validation() -> None:
    migration = import_module(_MIGRATION)
    for action in (migration.upgrade, migration.downgrade):
        output = StringIO()
        context = MigrationContext.configure(
            dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output}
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


@pytest.mark.asyncio
async def test_0062_backfill_and_quality_constraint(_e2e_env: None) -> None:
    migration = import_module(_MIGRATION)
    assert migration.down_revision == "0061"
    schema = "test_off_topic_" + uuid4().hex

    def exercise(connection: Connection) -> None:
        sql = connection.exec_driver_sql
        sql(f"CREATE SCHEMA {schema}")
        sql(f"SET LOCAL search_path TO {schema}")
        sql("CREATE TABLE category_taxonomies (LIKE public.category_taxonomies INCLUDING ALL)")
        sql("CREATE TABLE tenants (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name text)")
        sql("INSERT INTO tenants (name) VALUES ('existing'), ('custom'), ('empty')")
        sql("""
            INSERT INTO category_taxonomies
                (tenant_id, code, label_tr, primary_category_code, is_active)
            SELECT id, 'genel_yorum', 'Genel yorum', 'diger', true
            FROM tenants WHERE name = 'existing'
            UNION ALL
            SELECT id, 'marka_itibari', 'Özel ad', 'kargo', false
            FROM tenants WHERE name = 'custom'
        """)
        sql("""
            CREATE TABLE reviews (
                tenant_id uuid, company_perspective_code text,
                employee_voice boolean NOT NULL DEFAULT false,
                quality_flag varchar(16) CONSTRAINT ck_reviews_quality_flag
                CHECK (quality_flag IN ('duplicate','empty','informational','meaningless','employee'))
            )
        """)
        sql("INSERT INTO reviews (quality_flag, employee_voice) VALUES ('duplicate',true)")
        context = MigrationContext.configure(connection)
        # Keep SET LOCAL search_path and all fixture tables inside the test transaction.
        with patch.object(context, "autocommit_block", nullcontext), Operations.context(context):
            migration.upgrade()
            migration.upgrade()
            validated = (
                "SELECT convalidated FROM pg_constraint WHERE conrelid = 'reviews'::regclass "
                "AND conname = 'ck_reviews_quality_flag'"
            )
            assert sql(validated).scalar_one()
            assert set(
                sql("""
                SELECT name, code, label_tr, priority FROM category_taxonomies ct
                JOIN tenants t ON t.id = ct.tenant_id
                WHERE primary_category_code = 'diger' AND is_active AND is_default_seed
            """).all()
            ) == {
                ("existing", "marka_itibari", "Marka itibarı ve güven", 25),
                ("existing", "fiyat_karsilastirma", "Fiyat ve rakip karşılaştırması", 26),
                ("existing", "sektor_geneli", "Sektör geneli eleştiri", 27),
                ("custom", "fiyat_karsilastirma", "Fiyat ve rakip karşılaştırması", 26),
                ("custom", "sektor_geneli", "Sektör geneli eleştiri", 27),
            }
            assert sql(
                "SELECT primary_category_code, is_active FROM category_taxonomies "
                "WHERE code = 'marka_itibari' AND label_tr = 'Özel ad'"
            ).one() == ("kargo", False)
            sql("INSERT INTO reviews (quality_flag) VALUES ('off_topic')")
            for invalid in ("('off_topic',true)", "('unknown',false)", "(NULL,true)"):
                with (
                    pytest.raises(IntegrityError, match="ck_reviews_quality_flag"),
                    connection.begin_nested(),
                ):
                    sql(f"INSERT INTO reviews (quality_flag, employee_voice) VALUES {invalid}")
            migration.downgrade()
            assert sql(validated).scalar_one()
            assert sql("SELECT count(*) FROM category_taxonomies").scalar_one() == 2
            assert set(sql("SELECT quality_flag FROM reviews").scalars()) == {None, "duplicate"}
            with pytest.raises(IntegrityError, match="ck_reviews_quality_flag"):
                sql("INSERT INTO reviews (quality_flag) VALUES ('off_topic')")

    engine = create_engine("owner")
    try:
        async with engine.connect() as connection:
            await connection.run_sync(exercise)
            await connection.rollback()
    finally:
        await engine.dispose()
