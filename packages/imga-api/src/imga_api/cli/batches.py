"""List, remove or restore one Kurum's uploads from a server shell."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from collections.abc import Sequence
from contextlib import suppress
from datetime import datetime
from uuid import UUID

from imga_db import create_engine, create_session_factory
from imga_db.models import AnalyzeBatchJob
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.cache.redis_client import close_redis_client
from imga_api.cli._operator import OperatorParser, required, resolve_actor


def _prefix(value: str) -> str:
    value = value.lower()
    digits = value.replace("-", "")
    if not re.fullmatch("[a-f0-9]{8,32}", digits) or (
        "-" in value and not str(UUID(hex=digits.ljust(32, "0"))).startswith(value)
    ):
        raise argparse.ArgumentTypeError("invalid_batch")
    return digits


def build_parser() -> argparse.ArgumentParser:
    parser = OperatorParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("list", "remove", "restore"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--tenant-slug", type=required, required=True)
        if name != "list":
            command.add_argument("--batch", type=_prefix, required=True)
            command.add_argument("--actor-email", type=required, required=True)
        if name == "remove":
            command.add_argument("--move-from", type=datetime.fromisoformat, metavar="ISO")
            command.add_argument("--move-into", type=_prefix)
    return parser


async def _resolve(db: AsyncSession, tenant_id: UUID, prefix: str) -> UUID | None:
    # UUID order follows the hex representation; use the native column for both bounds.
    ids = (
        await db.scalars(
            select(AnalyzeBatchJob.id)
            .where(
                AnalyzeBatchJob.tenant_id == tenant_id,
                AnalyzeBatchJob.id.between(
                    UUID(hex=prefix.ljust(32, "0")), UUID(hex=prefix.ljust(32, "f"))
                ),
            )
            .limit(2)
        )
    ).all()
    if len(ids) != 1:
        print("ambiguous_batch" if ids else "batch_not_found", file=sys.stderr)
        return None
    return ids[0]


async def execute(db: AsyncSession, args: argparse.Namespace) -> int:
    from imga_api.services import batches, x_authors
    from imga_api.services.batch_service import BatchJobNotFoundError

    tenant_id = await x_authors.resolve_tenant(db, args.tenant_slug)
    if tenant_id is None:
        print("tenant_not_found", file=sys.stderr)
        return 1
    if args.command == "list":
        for row in await batches.list_batches(db, tenant_id):
            name = "".join(c if c.isprintable() else " " for c in row.file_name)
            state = "removed" if row.deleted_at else "visible"
            print(
                f"{row.id} {row.created_at.date()} {row.status} {state} rows={row.total_rows} {name}"
            )
        return 0

    actor = await resolve_actor(db, args.actor_email)
    if actor is None:
        print("super_admin_required", file=sys.stderr)
        return 1
    batch = await _resolve(db, tenant_id, args.batch)
    if batch is None:
        return 1
    try:
        if args.command == "restore":
            result = await batches.restore_batch(db, tenant_id, batch, actor)
            print(f"restored={result.restored} moved_rows_stay_moved=true")
        else:
            target = None
            if args.move_into:
                target = await _resolve(db, tenant_id, args.move_into)
                if target is None:
                    return 1
            result = await batches.remove_batch(
                db, tenant_id, batch, actor, move_from=args.move_from, move_into=target
            )
            print(f"removed={result.removed} moved={result.moved} target={result.target or '-'}")
    except BatchJobNotFoundError:
        print("batch_not_found", file=sys.stderr)
        return 1
    except batches.BatchConflictError:
        print("batch_conflict", file=sys.stderr)
        return 3
    return 0


async def _apply(args: argparse.Namespace) -> int:
    engine = create_engine("admin")
    try:
        async with create_session_factory(engine)() as db:
            return await execute(db, args)
    finally:
        with suppress(Exception):
            await close_redis_client()
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "remove" and (args.move_from is None) != (args.move_into is None):
        parser.error("incomplete_move")
    try:
        code = asyncio.run(_apply(args))
    except Exception:
        parser.exit(1, "batches_failed\n")
    if code:
        parser.exit(code)


if __name__ == "__main__":
    main()
