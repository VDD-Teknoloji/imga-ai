"""Record reversible removal of an upload.

Revision ID: 0061
Revises: 0060
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0061"
down_revision: str | Sequence[str] | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "analyze_batch_jobs", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "analyze_batch_jobs",
        sa.Column(
            "deleted_by_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_batch_deleted_by_user", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_constraint("fk_batch_deleted_by_user", "analyze_batch_jobs", type_="foreignkey")
    op.drop_column("analyze_batch_jobs", "deleted_by_user_id")
    op.drop_column("analyze_batch_jobs", "deleted_at")
