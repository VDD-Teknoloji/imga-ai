"""Review visibility shared by analytics and the customer archive."""

from uuid import UUID

from imga_db.models import Category, Review
from sqlalchemy import and_, or_
from sqlalchemy.sql.elements import ColumnElement

CUSTOMER_VOICE_OVERRIDE = "customer_voice_override"


def customer_reviews(
    *, include_flagged: bool = False, model: type[Review] = Review
) -> ColumnElement[bool]:
    # Duplicate takes precedence over employee in quality_flag. Keep both
    # representations out even when a caller explicitly includes duplicates.
    if include_flagged:
        return and_(
            model.quality_flag.is_distinct_from("employee"),
            model.employee_voice.is_(False),
        )
    return model.quality_flag.is_(None)


def is_employee(review: Review) -> bool:
    return review.quality_flag == "employee" or review.employee_voice


def category_label_scope(tenant_id: UUID) -> ColumnElement[bool]:
    # A custom "diger" may predate the global category. Joining both by
    # code would count the same review twice.
    # Archived custom codes remain unique per tenant and still label past reviews.
    return or_(
        and_(Category.tenant_id.is_(None), Category.deleted_at.is_(None)),
        and_(Category.tenant_id == tenant_id, Category.code.not_in(("diger", "belirsiz"))),
    )
