from collections.abc import Sequence

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from imga_db.models import DigitalAudit


async def test_table_privileges(
    admin_session_factory: async_sessionmaker[AsyncSession],
    app_session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with admin_session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(DigitalAudit)) is not None
    async with app_session_factory() as session:
        # Includes non-DML privileges such as TRUNCATE and REFERENCES.
        rights: Sequence[str] = (
            "SELECT",
            "INSERT",
            "UPDATE",
            "DELETE",
            "TRUNCATE",
            "REFERENCES",
            "TRIGGER",
        )
        for privilege in rights:
            assert not await session.scalar(
                text("SELECT has_table_privilege(current_user, 'digital_audits', :privilege)"),
                {"privilege": privilege},
            )
        with pytest.raises(ProgrammingError, match="permission denied"):
            await session.execute(select(DigitalAudit.id).limit(1))


async def test_one_running_audit(admin_session_factory: async_sessionmaker[AsyncSession]) -> None:
    async with admin_session_factory() as session:
        values = {
            "target_url": "https://example.com",
            "target_host": "example.com",
            "mode": "quick",
            "quality": "standard",
            "model": "example",
        }
        first = DigitalAudit(**values, status="running")
        session.add(first)
        await session.flush()
        other = DigitalAudit(**values)
        session.add(other)
        await session.flush()
        assert other.status == "queued" and other.id != first.id
        other.status = "running"
        with pytest.raises(IntegrityError, match="uq_digital_audits_running"):
            await session.flush()
