"""Kategori açıklamasını ve çağrı denetimini sakla.

Revision ID: 0060
Revises: 0059
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0060"
down_revision: str | Sequence[str] | None = "0059"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_CALL_TYPES = (
    "'classification', 'briefing', 'strategic_report', 'action_extraction', 'okr', "
    "'root_cause', 'quality_report', 'onboarding_suggest', "
    "'twitter_keywords', 'twitter_relevance', 'assistant'"
)


def _set_call_types(types: str) -> None:
    op.execute("ALTER TABLE llm_call_audit DROP CONSTRAINT IF EXISTS ck_llm_call_audit_call_type")
    op.execute(
        "ALTER TABLE llm_call_audit ADD CONSTRAINT "
        f"ck_llm_call_audit_call_type CHECK (call_type IN ({types}))"
    )


def upgrade() -> None:
    op.add_column("reviews", sa.Column("category_explanation", JSONB(), nullable=True))
    _set_call_types(_OLD_CALL_TYPES + ", 'category_explanation'")


def downgrade() -> None:
    op.execute(
        "UPDATE llm_call_audit SET call_type = 'assistant' WHERE call_type = 'category_explanation'"
    )
    _set_call_types(_OLD_CALL_TYPES)
    op.drop_column("reviews", "category_explanation")
