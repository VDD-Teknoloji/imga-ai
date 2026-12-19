"""Add global Diğer and preserve employee voice even on higher-priority flags."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0059"
down_revision: str | Sequence[str] | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_UNKNOWN = (
    "YALNIZCA anlamlı konu taşımayan metin (boşa yakın, bağlamsız, "
    "anlaşılamayan). Konusu olan mesaj belirsiz OLAMAZ; emin değilsen "
    "en yakın kategoriyi düşük cc ile seç."
)
_UNKNOWN = "Yalnızca konusu anlaşılamayacak kadar kısa veya anlaşılmaz mesaj."


def _replace_unknown(previous: str, replacement: str) -> None:
    # 0041's seeded description overrides the built-in prompt definition.
    op.execute(
        sa.text(
            "UPDATE categories SET description = :replacement "
            "WHERE tenant_id IS NULL AND code = 'belirsiz' AND description = :previous"
        ).bindparams(previous=previous, replacement=replacement)
    )


def _validate_quality_flag() -> None:
    # Release ALTER TABLE's ACCESS EXCLUSIVE lock before scanning reviews (as in 0054).
    with op.get_context().autocommit_block():
        op.execute("ALTER TABLE reviews VALIDATE CONSTRAINT ck_reviews_quality_flag")


def upgrade() -> None:
    # As in 0040 and 0041, backfill as imga_owner across all Kurums.
    op.execute("""
        INSERT INTO categories (tenant_id, code, label_tr, label_en, description)
        VALUES (NULL, 'diger', 'Diğer', 'Other',
            'Başka bir etkin kategoriye uymayan konu, başka bir marka hakkındaki mesaj veya genel yorum.')
        ON CONFLICT (code) WHERE tenant_id IS NULL DO NOTHING
    """)
    _replace_unknown(_OLD_UNKNOWN, _UNKNOWN)
    # With no links the classifier used all defaults. A single new link
    # would otherwise leave these legacy Kurums with only the fallback codes.
    op.execute("""
        INSERT INTO tenant_categories (tenant_id, category_id, is_enabled)
        SELECT t.id, c.id, true FROM tenants t CROSS JOIN categories c
        WHERE c.tenant_id IS NULL AND c.deleted_at IS NULL AND c.is_active
          AND (c.code = 'diger' OR NOT EXISTS (
              SELECT 1 FROM tenant_categories tc WHERE tc.tenant_id = t.id
          ))
        ON CONFLICT (tenant_id, category_id) DO UPDATE SET is_enabled = true
    """)
    op.execute("""
        INSERT INTO category_taxonomies
            (tenant_id, code, label_tr, priority, is_default_seed, primary_category_code)
        SELECT t.tenant_id, s.code, s.label_tr, s.priority, true, 'diger'
        FROM (SELECT DISTINCT tenant_id FROM category_taxonomies) t
        CROSS JOIN (VALUES
            ('genel_yorum', 'Genel yorum', 23),
            ('baska_marka_konu_disi', 'Başka marka ya da konu dışı', 24)
        ) AS s(code, label_tr, priority)
        ON CONFLICT (tenant_id, code) DO NOTHING
    """)
    op.execute("""
        UPDATE category_taxonomies SET is_active = false, updated_at = now()
        WHERE code = 'general_other' AND primary_category_code = 'musteri_hizmetleri'
          AND label_tr = 'Genel ve Diğer Sorunlar' AND is_default_seed AND is_active
    """)
    op.execute(
        "ALTER TABLE reviews ADD COLUMN IF NOT EXISTS employee_voice boolean NOT NULL DEFAULT false"
    )
    op.drop_constraint("ck_reviews_quality_flag", "reviews", type_="check")
    op.create_check_constraint(
        "ck_reviews_quality_flag",
        "reviews",
        "(quality_flag IS NULL OR quality_flag IN "
        "('duplicate', 'empty', 'informational', 'meaningless', 'employee')) "
        "AND (NOT employee_voice OR (quality_flag IS NOT NULL "
        "AND quality_flag IN ('duplicate', 'empty', 'employee')))",
        postgresql_not_valid=True,
    )
    _validate_quality_flag()


def downgrade() -> None:
    _replace_unknown(_UNKNOWN, _OLD_UNKNOWN)
    # Previously disabled general_other rows cannot be distinguished reliably
    # from the rows retired here. Never re-enable an operator's retired option.
    op.execute("""
        DELETE FROM category_taxonomies t
        WHERE t.primary_category_code = 'diger' AND t.is_default_seed
          AND t.created_at = t.updated_at
          AND (t.code, t.label_tr) IN (('genel_yorum', 'Genel yorum'),
              ('baska_marka_konu_disi', 'Başka marka ya da konu dışı'))
          AND NOT EXISTS (SELECT 1 FROM reviews r WHERE r.tenant_id = t.tenant_id
                          AND r.company_perspective_code = t.code)
          AND NOT EXISTS (SELECT 1 FROM category_taxonomies child
                          WHERE child.tenant_id = t.tenant_id AND child.parent_code = t.code)
    """)
    # Keep the category and its links if any historical or configured use remains.
    # Otherwise the link rows cascade with the category (0005). Legacy default
    # links are indistinguishable from deliberate enables and stay in place.
    op.execute("""
        DELETE FROM categories c WHERE c.tenant_id IS NULL AND c.code = 'diger'
          AND NOT EXISTS (SELECT 1 FROM tickets WHERE category_id = c.id)
          AND NOT EXISTS (SELECT 1 FROM reviews WHERE primary_category = c.code)
          AND NOT EXISTS (SELECT 1 FROM category_taxonomies WHERE primary_category_code = c.code)
          AND NOT EXISTS (SELECT 1 FROM ticket_routing_rules WHERE category_code = c.code)
          AND NOT EXISTS (SELECT 1 FROM root_cause_analyses WHERE primary_category_code = c.code)
    """)
    # Keep the marker on employee feedback, including duplicate and empty rows.
    # After an interrupted validation the column may already have been dropped.
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_attribute
                WHERE attrelid = 'reviews'::regclass AND attname = 'employee_voice'
            ) THEN
                RETURN;
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM reviews WHERE employee_voice OR quality_flag = 'employee'
            ) THEN
                ALTER TABLE reviews DROP CONSTRAINT ck_reviews_quality_flag;
                ALTER TABLE reviews DROP COLUMN employee_voice;
                ALTER TABLE reviews ADD CONSTRAINT ck_reviews_quality_flag
                    CHECK (quality_flag IS NULL OR quality_flag IN
                           ('duplicate', 'empty', 'informational', 'meaningless')) NOT VALID;
            END IF;
        END $$;
    """)
    _validate_quality_flag()
