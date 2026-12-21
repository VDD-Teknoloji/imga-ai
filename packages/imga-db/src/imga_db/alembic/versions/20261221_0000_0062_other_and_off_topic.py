"""Extend Diğer and allow the off-topic review quality flag."""

from collections.abc import Sequence

from alembic import op

revision: str = "0062"
down_revision: str | Sequence[str] | None = "0061"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_FLAGS = "'duplicate', 'empty', 'informational', 'meaningless', 'employee'"


def _set_quality_flags(flags: str) -> None:
    op.drop_constraint("ck_reviews_quality_flag", "reviews", type_="check")
    op.create_check_constraint(
        "ck_reviews_quality_flag",
        "reviews",
        f"(quality_flag IS NULL OR quality_flag IN ({flags})) "
        "AND (NOT employee_voice OR (quality_flag IS NOT NULL "
        "AND quality_flag IN ('duplicate', 'empty', 'employee')))",
        postgresql_not_valid=True,
    )
    # Release the ACCESS EXCLUSIVE lock before scanning reviews, as in 0059.
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE reviews VALIDATE CONSTRAINT ck_reviews_quality_flag")


def upgrade() -> None:
    op.execute("""
        INSERT INTO category_taxonomies
            (tenant_id, code, label_tr, priority, is_default_seed, is_active, primary_category_code)
        SELECT t.tenant_id, s.code, s.label_tr, s.priority, true, true, 'diger'
        FROM (SELECT DISTINCT tenant_id FROM category_taxonomies) t
        CROSS JOIN (VALUES
            ('marka_itibari', 'Marka itibarı ve güven', 25),
            ('fiyat_karsilastirma', 'Fiyat ve rakip karşılaştırması', 26),
            ('sektor_geneli', 'Sektör geneli eleştiri', 27)
        ) AS s(code, label_tr, priority)
        ON CONFLICT (tenant_id, code) DO NOTHING
    """)
    _set_quality_flags(_OLD_FLAGS + ", 'off_topic'")


def downgrade() -> None:
    op.execute("""
        DELETE FROM category_taxonomies t
        WHERE t.primary_category_code = 'diger' AND t.is_default_seed AND t.is_active
          AND t.created_at = t.updated_at
          AND (t.code, t.label_tr, t.priority) IN (
              ('marka_itibari', 'Marka itibarı ve güven', 25),
              ('fiyat_karsilastirma', 'Fiyat ve rakip karşılaştırması', 26),
              ('sektor_geneli', 'Sektör geneli eleştiri', 27))
          AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.tenant_id = t.tenant_id
                          AND r.company_perspective_code = t.code)
          AND NOT EXISTS (SELECT 1 FROM category_taxonomies child
                          WHERE child.tenant_id = t.tenant_id AND child.parent_code = t.code)
    """)
    op.execute("UPDATE reviews SET quality_flag = NULL WHERE quality_flag = 'off_topic'")
    _set_quality_flags(_OLD_FLAGS)
