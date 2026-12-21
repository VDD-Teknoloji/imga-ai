"""Shared validation for tenant maintenance commands."""

from __future__ import annotations

import argparse
import sys
from typing import NoReturn
from uuid import UUID

from imga_db.models import User
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


class OperatorParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # Never echo unknown arguments or values into shell logs.
        self.print_usage(sys.stderr)
        self.exit(2, "invalid_arguments\n")


def required(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("empty_value")
    return value.strip()


async def resolve_actor(db: AsyncSession, email: str) -> UUID | None:
    actor: UUID | None = await db.scalar(
        select(User.id)
        .where(
            func.lower(User.email) == email.lower(),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            User.is_super_admin.is_(True),
        )
        .with_for_update(read=True)
    )
    return actor
