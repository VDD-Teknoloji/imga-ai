"""Store platform-level digital audits and their runner results."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0057"
down_revision: str | Sequence[str] | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "digital_audits",
        sa.Column("id", UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("created_by_user_id", UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("target_url", sa.Text(), nullable=False),
        sa.Column("target_host", sa.Text(), nullable=False),
        sa.Column("competitors", JSONB(), nullable=False, server_default="[]"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.Column("quality", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("language", sa.Text(), nullable=False, server_default="tr"),
        sa.Column("status", sa.Text(), nullable=False, server_default="queued"),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("phase", sa.Text()),
        sa.Column("activity", JSONB(), nullable=False, server_default="[]"),
        sa.Column("usage", JSONB(), nullable=False, server_default="{}"),
        sa.Column("summary", sa.Text()),
        sa.Column("error_code", sa.Text()),
        sa.Column("error_message", sa.Text()),
        sa.Column("artifacts", JSONB(), nullable=False, server_default="[]"),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("mode IN ('full','quick')", name="ck_digital_audits_mode"),
        sa.CheckConstraint("quality IN ('standard','high')", name="ck_digital_audits_quality"),
        sa.CheckConstraint("language IN ('tr','en')", name="ck_digital_audits_language"),
        sa.CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="ck_digital_audits_status",
        ),
    )
    op.create_index("ix_digital_audits_created_at", "digital_audits", [sa.text("created_at DESC")])
    op.create_index(
        "uq_digital_audits_running",
        "digital_audits",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON digital_audits TO imga_admin")
    op.execute("REVOKE ALL ON digital_audits FROM PUBLIC, imga_app")


def downgrade() -> None:
    op.drop_table("digital_audits")
