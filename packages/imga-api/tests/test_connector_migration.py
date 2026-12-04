from importlib import import_module
from io import StringIO

from alembic.migration import MigrationContext
from alembic.operations import Operations
from imga_db.models import Review
from sqlalchemy import Index, text
from sqlalchemy.ext.asyncio import AsyncSession


def test_connector_ddl_validates_after_short_transaction_and_builds_concurrently() -> None:
    sql = StringIO()
    ctx = MigrationContext.configure(
        dialect_name="postgresql", opts={"as_sql": True, "output_buffer": sql}
    )
    migration = import_module("imga_db.alembic.versions.20261204_0000_0054_data_connections")
    with Operations.context(ctx), ctx.begin_transaction():
        migration.upgrade()
    ddl = sql.getvalue()
    columns, create_phase, validations, _ = ddl.split("COMMIT;")
    assert "connector_attempt_id" not in ddl and "connector_lease_until" not in ddl
    indexes, constraints = create_phase.split("BEGIN;", maxsplit=1)
    assert "ADD COLUMN IF NOT EXISTS connection_id" in columns
    assert "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_batch_connection_id" in indexes
    assert "UNIQUE USING INDEX uq_batch_connection_id" in constraints
    for name in ("fk_review_connection", "fk_review_connection_scope", "ck_reviews_star_rating"):
        assert any(
            f"ADD CONSTRAINT {name} " in line and "NOT VALID" in line
            for line in constraints.splitlines()
        )
        assert f"VALIDATE CONSTRAINT {name}" in validations
    for name in (
        "ix_reviews_connection_id",
        "ix_batch_connection_id",
    ):
        assert f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name}" in indexes
    assert (
        "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS uq_reviews_connection_external "
        "ON reviews (tenant_id, connection_id, external_id) WHERE external_id IS NOT NULL"
    ) in indexes
    assert "ix_reviews_connection_external" not in indexes
    sql.seek(0)
    sql.truncate()
    with Operations.context(ctx), ctx.begin_transaction():
        migration.downgrade()
    downgrade = sql.getvalue()
    assert "DROP INDEX CONCURRENTLY IF EXISTS ix_reviews_connection_id" in downgrade
    assert "DROP INDEX CONCURRENTLY IF EXISTS uq_reviews_connection_external" in downgrade
    assert "DROP COLUMN IF EXISTS import_profile" in downgrade
    assert "DROP COLUMN IF EXISTS connection_id" in downgrade
    assert "connector_attempt_id" not in downgrade and "connector_lease_until" not in downgrade


async def test_connector_constraints_and_connection_first_indexes_installed(
    _e2e_env: None,
    admin_session: AsyncSession,
) -> None:
    columns = set(
        await admin_session.scalars(
            text("""
            SELECT attname FROM pg_attribute WHERE attrelid = 'analyze_batch_jobs'::regclass
            AND attnum > 0 AND NOT attisdropped
            """)
        )
    )
    assert {"connection_id", "import_profile"} <= columns
    assert columns.isdisjoint({"connector_attempt_id", "connector_lease_until"})
    result = await admin_session.execute(
        text("""
        SELECT conname FROM pg_constraint WHERE conrelid = 'reviews'::regclass AND convalidated
    """)
    )
    assert {"fk_review_connection", "fk_review_connection_scope", "ck_reviews_star_rating"} <= set(
        result.scalars()
    )
    for table in ("reviews", "analyze_batch_jobs"):
        result = await admin_session.execute(
            text("""
            SELECT pg_get_indexdef(indexrelid, 1, true) FROM pg_index
            WHERE indrelid = to_regclass(:table) AND indisvalid
        """),
            {"table": table},
        )
        assert "connection_id" in result.scalars()


async def test_review_external_key_has_one_valid_partial_unique_index(
    _e2e_env: None, admin_session: AsyncSession
) -> None:
    result = await admin_session.execute(
        text("""
            SELECT indisunique, indisvalid, indisready,
                   pg_get_expr(indpred, indrelid),
                   pg_get_indexdef(indexrelid, 1, true), pg_get_indexdef(indexrelid, 2, true),
                   pg_get_indexdef(indexrelid, 3, true), indnkeyatts
            FROM pg_index WHERE indrelid = 'reviews'::regclass
              AND indexrelid IN (to_regclass('uq_reviews_connection_external'),
                                 to_regclass('ix_reviews_connection_external'))
        """)
    )
    assert tuple(result.one()) == (
        True,
        True,
        True,
        "(external_id IS NOT NULL)",
        "tenant_id",
        "connection_id",
        "external_id",
        3,
    )
    model_index = next(
        index
        for index in Review.__table_args__
        if isinstance(index, Index) and index.name == "uq_reviews_connection_external"
    )
    assert model_index.unique
    assert list(model_index.columns.keys()) == ["tenant_id", "connection_id", "external_id"]
    assert str(model_index.dialect_options["postgresql"]["where"]) == "external_id IS NOT NULL"
