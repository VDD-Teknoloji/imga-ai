"""Category totals and their most frequent questions in the filtered archive."""

from dataclasses import dataclass, field
from uuid import UUID

from imga_db.models import Category, CategoryTaxonomy, Review
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from imga_api.services.review_scope import category_label_scope


@dataclass(frozen=True, slots=True)
class TopQuestion:
    text: str
    count: int
    subcategory_label: str | None


@dataclass(frozen=True, slots=True)
class QuestionGroup:
    category_code: str
    category_label: str
    count: int
    questions: list[TopQuestion] = field(default_factory=list)


async def grouped_questions(
    session: AsyncSession, tenant_id: UUID, where_clause: ColumnElement[bool]
) -> list[QuestionGroup]:
    # Rank hashes within each category before limiting. The window sum still
    # includes questions outside its three displayed examples.
    category = Review.primary_category
    buckets = (
        select(
            category.label("code"),
            func.min(Review.text).label("example"),
            func.mode().within_group(Review.company_perspective_code).label("subcategory"),
            func.count().label("frequency"),
            func.sum(func.count()).over(partition_by=category).label("total"),
            func.row_number()
            .over(
                partition_by=category,
                order_by=(
                    func.count().desc(),
                    func.max(Review.review_date).desc(),
                    Review.text_hash,
                ),
            )
            .label("position"),
        )
        .where(where_clause, Review.tenant_id == tenant_id, Review.content_type == "question")
        .group_by(category, Review.text_hash)
        .subquery()
    )
    ranked = (
        select(
            buckets,
            func.dense_rank()
            .over(order_by=(buckets.c.total.desc(), buckets.c.code))
            .label("category_rank"),
        )
        .where(buckets.c.position <= 3)
        .subquery()
    )
    label = (
        select(Category.label_tr)
        .where(
            Category.code == ranked.c.code,
            category_label_scope(tenant_id),
        )
        .order_by(Category.tenant_id.is_(None))
        .limit(1)
        .scalar_subquery()
    )
    stmt = (
        select(ranked, label.label("category_label"), CategoryTaxonomy.label_tr)
        .outerjoin(
            CategoryTaxonomy,
            and_(
                CategoryTaxonomy.tenant_id == tenant_id,
                CategoryTaxonomy.code == ranked.c.subcategory,
                CategoryTaxonomy.primary_category_code == ranked.c.code,
            ),
        )
        .where(ranked.c.category_rank <= 5)
        .order_by(ranked.c.category_rank, ranked.c.position)
    )
    groups: dict[str, QuestionGroup] = {}
    for row in await session.execute(stmt):
        group = groups.setdefault(
            row.code, QuestionGroup(row.code, row.category_label or row.code, int(row.total))
        )
        group.questions.append(TopQuestion(row.example, row.frequency, row.label_tr))
    return list(groups.values())
