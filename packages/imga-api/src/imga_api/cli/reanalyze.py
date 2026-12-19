"""Operate on one Kurum's re-analysis jobs from a server shell."""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from collections.abc import Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, NoReturn
from uuid import UUID

from arq import create_pool
from arq.connections import ArqRedis
from imga_db import create_engine, create_session_factory, set_current_tenant
from imga_db.models import BatchJobStatus, User, UserTenantLink, UserTenantRole
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.cache.redis_client import close_redis_client

if TYPE_CHECKING:
    from imga_api.services import reanalysis_service


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # Never echo unknown arguments or values into shell logs.
        self.print_usage(sys.stderr)
        self.exit(2, "invalid_arguments\n")


def _required(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("empty_value")
    return value.strip()


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("start", "status", "summary"):
        command = commands.add_parser(name, allow_abbrev=False)
        command.add_argument("--tenant-slug", type=_required, required=True)
        if name == "start":
            command.add_argument("--actor-email", type=_required, required=True)
            command.add_argument("--wait", action="store_true")
    return parser


async def _actor(db: AsyncSession, tenant_id: UUID, email: str) -> UUID | None:
    membership = (
        select(UserTenantLink.user_id)
        .where(
            UserTenantLink.user_id == User.id,
            UserTenantLink.tenant_id == tenant_id,
            UserTenantLink.role == UserTenantRole.TENANT_ADMIN,
        )
        .with_for_update(read=True)
        .exists()
    )
    actor: UUID | None = await db.scalar(
        select(User.id)
        .where(
            func.lower(User.email) == email.lower(),
            User.deleted_at.is_(None),
            User.is_active.is_(True),
            or_(User.is_super_admin.is_(True), membership),
        )
        .with_for_update(read=True)
    )
    return actor


def _summary(counts: reanalysis_service.ReviewCounts) -> None:
    for code, count in counts.categories.items():
        # Historical category codes can predate the settings validator.
        safe = code if re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", code) else "invalid_code"
        print(f"category={safe} count={count}")
    print(f"employee={counts.employee}")
    print(f"question={counts.question}")
    print(f"musteri_hizmetleri.general_other={counts.general_other}")


def _progress(run: reanalysis_service.RunProgress) -> None:
    print(
        f"job_id={run.job_id} status={run.status} processed={run.processed} "
        f"total={run.total} failed={run.failed}",
        flush=True,
    )


async def _wait(db: AsyncSession, tenant_id: UUID, job_id: UUID, *, report: bool) -> int:
    from imga_api.services import reanalysis_service

    previous = None
    while True:
        async with db.begin():
            await set_current_tenant(db, tenant_id)
            run = await reanalysis_service.latest_run(db, tenant_id, job_id=job_id)
        if run is None:
            print("run_not_found", file=sys.stderr)
            return 1
        if not report:
            # The local task has exited. There is no worker left to poll.
            return int(run.status != BatchJobStatus.COMPLETED)
        if run != previous:
            _progress(run)
            previous = run
        if run.status == BatchJobStatus.COMPLETED:
            return 0
        if run.status in (BatchJobStatus.FAILED, BatchJobStatus.CANCELLED):
            return 1
        await asyncio.sleep(2)


async def _run_local(job_id: UUID) -> None:
    from cachetools import TTLCache

    from imga_api.dependencies import build_pipeline
    from imga_api.settings import Settings
    from imga_api.workers.batch_analyzer import build_worker_context
    from imga_api.workers.reanalyzer import process_reanalysis_job

    settings = Settings.from_env()
    context = await build_worker_context(
        pipeline=build_pipeline(settings),
        tenant_config_cache=TTLCache(maxsize=1000, ttl=300),
        settings=settings.batch,
    )
    try:
        await process_reanalysis_job(job_id, context)
    finally:
        await context.dispose()


async def _pool() -> ArqRedis | None:
    try:
        from imga_api.workers.arq_worker import _redis_settings

        return await create_pool(_redis_settings())
    except Exception:
        return None


async def _dispatch(db: AsyncSession, tenant_id: UUID, job_id: UUID, *, wait: bool) -> int:
    from imga_api.services import reanalysis_service

    pool = await _pool()
    local: asyncio.Task[None] | None = None
    try:
        # Without a long-lived scheduler the shell must finish local work
        # even when the operator did not request progress output.
        async with asyncio.TaskGroup() as group:

            def schedule(run_id: UUID) -> None:
                nonlocal local
                local = group.create_task(_run_local(run_id))

            await reanalysis_service.dispatch(db, tenant_id, job_id, pool, schedule)
            print(f"job_id={job_id}", flush=True)
            if wait:
                return await _wait(db, tenant_id, job_id, report=True)
        if local is not None:
            # The worker records failures in the job and can return normally.
            return await _wait(db, tenant_id, job_id, report=False)
        return 0
    except ExceptionGroup:
        if local is not None and not local.cancelled() and local.exception() is not None:
            await reanalysis_service.fail_dispatch(db, tenant_id, job_id)
        raise
    finally:
        if pool is not None:
            with suppress(Exception):
                await pool.aclose()


async def execute(db: AsyncSession, args: argparse.Namespace) -> int:
    from imga_api.services import reanalysis_service, x_authors
    from imga_api.workers.reanalyzer import NoReanalysisCandidatesError

    async with db.begin():
        tenant_id = await x_authors.resolve_tenant(db, args.tenant_slug)
        if tenant_id is None:
            print("tenant_not_found", file=sys.stderr)
            return 1
        await set_current_tenant(db, tenant_id)
        if args.command == "summary":
            _summary(await reanalysis_service.summary(db, tenant_id))
            return 0
        if args.command == "status":
            run = await reanalysis_service.latest_run(db, tenant_id)
            if run is None:
                print("status=none")
                return 0
            _progress(run)
            return int(run.status in (BatchJobStatus.FAILED, BatchJobStatus.CANCELLED))

        actor = await _actor(db, tenant_id, args.actor_email)
        if actor is None:
            print("admin_required", file=sys.stderr)
            return 1
        try:
            job_id = await reanalysis_service.create_run(db, tenant_id, actor)
        except reanalysis_service.ReanalysisActiveError:
            print("already_running", file=sys.stderr)
            return 3
        except NoReanalysisCandidatesError:
            print("no_candidates", file=sys.stderr)
            return 1

    return await _dispatch(db, tenant_id, job_id, wait=args.wait)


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
    # Broker retries and the in-process worker may log exception details.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        code = asyncio.run(_apply(args))
    except Exception:
        parser.exit(1, "reanalyze_failed\n")
    finally:
        logging.disable(previous)
    if code:
        parser.exit(code)


if __name__ == "__main__":
    main()
