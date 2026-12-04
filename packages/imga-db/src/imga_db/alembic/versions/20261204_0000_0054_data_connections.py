"""Tenant data connections, sync ledger and connector batch provenance."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0054"
down_revision: str | Sequence[str] | None = "0053"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_INDEXES = (
    (
        "uq_reviews_connection_external",
        "reviews (tenant_id, connection_id, external_id) WHERE external_id IS NOT NULL",
    ),
    ("ix_reviews_connection_id", "reviews (connection_id) WHERE connection_id IS NOT NULL"),
    (
        "ix_batch_connection_id",
        "analyze_batch_jobs (connection_id) WHERE connection_id IS NOT NULL",
    ),
    ("uq_batch_connection_id", "analyze_batch_jobs (tenant_id, connection_id, id)"),
)
_VALIDATIONS = (
    ("reviews", "fk_review_connection"),
    ("reviews", "fk_review_connection_scope"),
    ("reviews", "ck_reviews_star_rating"),
    ("analyze_batch_jobs", "fk_batch_connection"),
    ("analyze_batch_jobs", "fk_batch_connection_scope"),
)


def _schema_created() -> bool:
    return bool(
        op.get_bind().scalar(sa.text("SELECT to_regclass('data_source_records') IS NOT NULL"))
    )


def upgrade() -> None:
    if op.get_context().as_sql or not _schema_created():
        op.execute(
            "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS external_id VARCHAR(160), "
            "ADD COLUMN IF NOT EXISTS star_rating SMALLINT, ADD COLUMN IF NOT EXISTS connection_id UUID"
        )
        op.execute(
            "ALTER TABLE analyze_batch_jobs ADD COLUMN IF NOT EXISTS import_profile VARCHAR(32), "
            "ADD COLUMN IF NOT EXISTS connection_id UUID"
        )
        with op.get_context().autocommit_block():
            for name, expression in _INDEXES:
                # An interrupted concurrent build leaves an invalid index with the requested name.
                if not op.get_context().as_sql and op.get_bind().scalar(
                    sa.text(
                        "SELECT NOT indisvalid FROM pg_index WHERE indexrelid = to_regclass(:name)"
                    ),
                    {"name": name},
                ):
                    op.execute(f"DROP INDEX CONCURRENTLY {name}")
                unique = "UNIQUE " if name.startswith("uq_") else ""
                op.execute(
                    f"CREATE {unique}INDEX CONCURRENTLY IF NOT EXISTS {name} ON {expression}"
                )
        _create_schema()
    with op.get_context().autocommit_block():
        for table, constraint in _VALIDATIONS:
            op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {constraint}")


def _create_schema() -> None:
    op.create_table(
        "data_connections",
        sa.Column("id", UUID(), primary_key=True),
        sa.Column(
            "tenant_id", UUID(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("display_name", sa.String(256), nullable=False),
        sa.Column("external_account_id", sa.String(160), nullable=False),
        sa.Column("config", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("secret_encrypted", sa.LargeBinary()),
        sa.Column("credential_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("sync_interval_minutes", sa.Integer()),
        sa.Column("next_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("cursor", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("created_by_user_id", UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_data_connections_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "kind", "external_account_id", name="uq_data_connections_account"
        ),
        sa.CheckConstraint(
            "kind IN ('trendyol','messai','asakai','adgents')", name="ck_connection_kind"
        ),
        sa.CheckConstraint("status IN ('active','paused','error')", name="ck_connection_status"),
        sa.CheckConstraint(
            "sync_interval_minutes BETWEEN 60 AND 10080", name="ck_connection_interval"
        ),
    )
    op.create_index(
        "ix_data_connections_due",
        "data_connections",
        ["next_sync_at"],
        postgresql_where=sa.text(
            "status = 'active' AND next_sync_at IS NOT NULL AND sync_interval_minutes IS NOT NULL"
        ),
    )
    for table, prefix in (("analyze_batch_jobs", "batch"), ("reviews", "review")):
        op.create_foreign_key(
            f"fk_{prefix}_connection",
            table,
            "data_connections",
            ["connection_id"],
            ["id"],
            ondelete="SET NULL",
            postgresql_not_valid=True,
        )
        # The scoped FK checks tenant ownership after the single-column FK clears the reference.
        op.create_foreign_key(
            f"fk_{prefix}_connection_scope",
            table,
            "data_connections",
            ["tenant_id", "connection_id"],
            ["tenant_id", "id"],
            deferrable=True,
            initially="DEFERRED",
            postgresql_not_valid=True,
        )
    op.execute(
        "ALTER TABLE analyze_batch_jobs ADD CONSTRAINT uq_batch_connection_id "
        "UNIQUE USING INDEX uq_batch_connection_id"
    )
    op.create_check_constraint(
        "ck_reviews_star_rating",
        "reviews",
        "star_rating BETWEEN 1 AND 5",
        postgresql_not_valid=True,
    )
    op.create_table(
        "data_sync_runs",
        sa.Column("id", UUID(), primary_key=True),
        sa.Column("tenant_id", UUID(), nullable=False),
        sa.Column("connection_id", UUID(), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False),
        sa.Column("triggered_by_user_id", UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("fetched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("new_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_existing_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "batch_job_id", UUID(), sa.ForeignKey("analyze_batch_jobs.id", ondelete="SET NULL")
        ),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_message", sa.Text()),
        sa.Column("stats", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["data_connections.tenant_id", "data_connections.id"],
            name="fk_data_sync_run_connection",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id", "batch_job_id"],
            [
                "analyze_batch_jobs.tenant_id",
                "analyze_batch_jobs.connection_id",
                "analyze_batch_jobs.id",
            ],
            name="fk_data_sync_run_batch_scope",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.UniqueConstraint(
            "tenant_id", "connection_id", "id", name="uq_data_sync_runs_connection_id"
        ),
        sa.CheckConstraint("trigger IN ('manual','schedule')", name="ck_sync_run_trigger"),
        sa.CheckConstraint(
            "status IN ('queued','fetching','delivering','done','empty','failed')",
            name="ck_sync_run_status",
        ),
    )
    op.create_index(
        "uq_data_sync_runs_active",
        "data_sync_runs",
        ["connection_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued','fetching','delivering')"),
    )
    op.create_index(
        "ix_data_sync_runs_history", "data_sync_runs", ["tenant_id", "connection_id", "started_at"]
    )
    op.create_table(
        "data_source_records",
        sa.Column("tenant_id", UUID(), primary_key=True),
        sa.Column("connection_id", UUID(), primary_key=True),
        sa.Column("record_kind", sa.String(32), primary_key=True),
        sa.Column("external_id", sa.String(160), primary_key=True),
        sa.Column(
            "first_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("run_id", UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "connection_id", "run_id"],
            ["data_sync_runs.tenant_id", "data_sync_runs.connection_id", "data_sync_runs.id"],
            name="fk_source_record_sync_run",
            ondelete="CASCADE",
        ),
    )
    for table in ("data_connections", "data_sync_runs", "data_source_records"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} FOR ALL "
            "USING (tenant_id = current_setting('app.current_tenant_id', true)::uuid) "
            "WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true)::uuid)"
        )
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO imga_app, imga_admin")


def downgrade() -> None:
    if op.get_context().as_sql or _schema_created():
        op.drop_table("data_source_records")
        op.drop_table("data_sync_runs")
        for table, name in _VALIDATIONS:
            op.drop_constraint(name, table)
        op.drop_constraint("uq_batch_connection_id", "analyze_batch_jobs", type_="unique")
        op.drop_table("data_connections")
    with op.get_context().autocommit_block():
        for name, _ in _INDEXES:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute(
        "ALTER TABLE reviews DROP COLUMN IF EXISTS external_id, DROP COLUMN IF EXISTS star_rating, "
        "DROP COLUMN IF EXISTS connection_id"
    )
    op.execute(
        "ALTER TABLE analyze_batch_jobs DROP COLUMN IF EXISTS import_profile, "
        "DROP COLUMN IF EXISTS connection_id"
    )
