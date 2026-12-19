"""Store X author handles and import accounting."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0058"
down_revision: str | Sequence[str] | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("analyze_batch_jobs", sa.Column("import_meta", JSONB(), nullable=True))
    op.add_column("reviews", sa.Column("author_handle", sa.String(64), nullable=True))
    op.create_index(
        "ix_reviews_tenant_author_handle",
        "reviews",
        ["tenant_id", sa.text("lower(author_handle)")],
        postgresql_where=sa.text("author_handle IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_reviews_tenant_author_handle", table_name="reviews")
    op.drop_column("reviews", "author_handle")
    op.drop_column("analyze_batch_jobs", "import_meta")
