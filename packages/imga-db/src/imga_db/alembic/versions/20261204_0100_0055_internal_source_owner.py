"""Bind an internal provider account to one destination tenant."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0055"
down_revision: str | Sequence[str] | None = "0054"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_CANONICAL = (
    "CASE kind WHEN 'messai' THEN external_account_id::uuid::text "
    "WHEN 'asakai' THEN external_account_id::bigint::text ELSE external_account_id END"
)


def upgrade() -> None:
    op.execute(
        f"UPDATE data_connections SET external_account_id = {_CANONICAL} "
        f"WHERE kind IN ('messai','asakai') AND external_account_id <> {_CANONICAL}"
    )
    op.create_check_constraint(
        "ck_internal_source_canonical",
        "data_connections",
        f"external_account_id = ({_CANONICAL})",
    )
    op.create_index(
        "uq_internal_source_account",
        "data_connections",
        ["kind", "external_account_id"],
        unique=True,
        postgresql_where=sa.text("kind IN ('messai','asakai')"),
    )
    op.create_index(
        "uq_internal_source_tenant_kind",
        "data_connections",
        ["tenant_id", "kind"],
        unique=True,
        postgresql_where=sa.text("kind IN ('messai','asakai')"),
    )


def downgrade() -> None:
    op.drop_index("uq_internal_source_tenant_kind", table_name="data_connections")
    op.drop_index("uq_internal_source_account", table_name="data_connections")
    op.drop_constraint("ck_internal_source_canonical", "data_connections", type_="check")
