from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def lock_trendyol_connection(db: AsyncSession, tenant_id: UUID) -> None:
    # A row lock cannot serialize a missing or concurrently replaced seller.
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"trendyol:{tenant_id}"},
    )
