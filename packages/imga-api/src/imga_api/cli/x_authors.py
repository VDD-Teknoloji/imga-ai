"""Operate on one Kurum's X authors from a server shell."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from arq import create_pool
from arq.connections import ArqRedis
from imga_db import create_engine, create_session_factory
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from imga_api.cache.redis_client import close_redis_client
from imga_api.cli._operator import OperatorParser, required, resolve_actor
from imga_api.schemas import XAuthorHandle

if TYPE_CHECKING:
    from imga_api.services import x_authors
    from imga_api.workers import x_backfill


def _handle(value: str) -> str:
    try:
        return TypeAdapter(XAuthorHandle).validate_python(value)
    except ValidationError as exc:
        raise argparse.ArgumentTypeError("invalid_handle") from exc


def _count(value: str) -> int:
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("invalid_expected_count")
    return count


def build_parser() -> argparse.ArgumentParser:
    parser = OperatorParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backfill", "status", "list", "hide", "restore", "dedupe", "repair-text"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--tenant-slug", type=required, required=True)
        if name == "backfill":
            command.add_argument("--retry-unresolved", action="store_true")
            command.add_argument("--wait", action="store_true")
        if name in ("list", "hide", "restore"):
            command.add_argument("--handle", type=_handle, required=True)
        if name in ("hide", "restore", "dedupe", "repair-text"):
            command.add_argument("--actor-email", type=required, required=True)
        if name in ("dedupe", "repair-text"):
            command.add_argument("--apply", action="store_true")
        if name == "hide":
            command.add_argument("--expected-count", type=_count, required=True)
    return parser


def _progress(run: x_backfill.BackfillRun) -> None:
    print(
        f"job_id={run.job_id} status={run.status} checked={run.checked} "
        f"resolved={run.resolved} not_found={run.not_found} "
        f"unavailable={run.unavailable} failed={run.failed}",
        flush=True,
    )


async def _wait(db: AsyncSession, tenant_id: UUID, job_id: UUID) -> int:
    from imga_api.workers import x_backfill

    while True:
        async with db.begin():
            run = await x_backfill.latest_run(db, tenant_id, job_id=job_id)
        if run is None:
            print("run_not_found", file=sys.stderr)
            return 1
        _progress(run)
        if run.status in ("completed", "failed"):
            return int(run.status == "failed")
        await asyncio.sleep(2)


@dataclass
class _LocalContext:
    app_session_factory: async_sessionmaker[AsyncSession]


async def _run_local(job_id: UUID, tenant_id: UUID, retry: bool) -> None:
    from imga_api.workers import x_backfill

    engine = create_engine("app")
    try:
        context = _LocalContext(create_session_factory(engine))
        await x_backfill.process_x_backfill(job_id, tenant_id, None, retry, context)
    finally:
        await engine.dispose()


async def _pool() -> ArqRedis | None:
    from imga_api.workers.arq_worker import _redis_settings

    try:
        return await create_pool(_redis_settings())
    except Exception:
        return None


async def _backfill(db: AsyncSession, tenant_id: UUID, args: argparse.Namespace) -> int:
    from imga_api.services import x_authors

    pool = await _pool()
    try:
        # The CLI has no long-lived scheduler. Keep the process alive for
        # in-process work even without --wait, or asyncio.run would cancel it.
        async with asyncio.TaskGroup() as group:

            def schedule(job_id: UUID) -> None:
                group.create_task(_run_local(job_id, tenant_id, args.retry_unresolved))

            run = await x_authors.start_backfill(
                db, tenant_id, None, args.retry_unresolved, pool, schedule
            )
            await db.commit()  # Release the lock if we joined an active run.
            print(f"job_id={run.job_id}", flush=True)
            if args.wait:
                return await _wait(db, tenant_id, run.job_id)
        return 0
    finally:
        if pool is not None:
            with suppress(Exception):
                await pool.aclose()


async def _change(db: AsyncSession, tenant_id: UUID, args: argparse.Namespace) -> int:
    from imga_api.services import x_authors

    actor = await resolve_actor(db, args.actor_email)
    if actor is None:
        print("super_admin_required", file=sys.stderr)
        return 1
    if args.command == "repair-text":
        count = await x_authors.repair_text(db, tenant_id, actor, apply=args.apply)
        label = "repaired" if args.apply else "would_repair"
        print(f"{label}={count}")
        return 0
    if args.command == "dedupe":
        clusters = await x_authors.dedupe(db, tenant_id, actor, apply=args.apply)
        label = "flagged" if args.apply else "would_flag"
        for group in clusters:
            print(f"kept={group.kept} size={group.size} {label}={group.eligible}")
        total = sum(group.eligible for group in clusters)
        print(f"clusters={len(clusters)} {label}={total}")
        return 0
    hide = args.command == "hide"
    try:
        result = await x_authors.change_visibility(
            db, tenant_id, actor, args.handle, expected_count=args.expected_count if hide else None
        )
    except x_authors.CountMismatchError as exc:
        print(f"current_count={exc.current_count}", file=sys.stderr)
        return 3
    action = "hidden" if hide else "restored"
    print(f"{action}={result.count} linked_tickets={result.linked_tickets}")
    return 0


def _list(preview: x_authors.Preview) -> None:
    hidden = sum(row.hidden for row in preview.items)
    print(f"count={preview.count} visible={preview.count - hidden} hidden={hidden}")
    for row in preview.items:
        state = "hidden" if row.hidden else "visible"
        # Untrusted review text must not inject terminal escapes or extra lines.
        text = "".join(c if c.isprintable() else " " for c in row.text[:80])
        print(f"{str(row.id)[:8]} {row.date.date()} {state} {text}")


async def execute(db: AsyncSession, args: argparse.Namespace) -> int:
    from imga_api.services import x_authors
    from imga_api.workers import x_backfill

    tenant_id = await x_authors.resolve_tenant(db, args.tenant_slug)
    if tenant_id is None:
        print("tenant_not_found", file=sys.stderr)
        return 1
    if args.command == "backfill":
        await db.commit()
        return await _backfill(db, tenant_id, args)
    if args.command == "status":
        run = await x_backfill.latest_run(db, tenant_id)
        if run is None:
            print("status=none")
        else:
            _progress(run)
        return 0
    if args.command == "list":
        _list(await x_authors.list_author(db, tenant_id, args.handle, include_hidden=True))
        return 0
    return await _change(db, tenant_id, args)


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
    try:
        code = asyncio.run(_apply(args))
    except Exception:
        # Database and broker errors can include connection details.
        parser.exit(1, "x_authors_failed\n")
    if code:
        parser.exit(code)


if __name__ == "__main__":
    main()
