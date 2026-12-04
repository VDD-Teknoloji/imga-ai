import argparse
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from imga_db import create_engine, create_session_factory
from imga_db.models import DataSyncRun, Tenant
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.services.audit_service import AuditService
from imga_api.services.internal_connections import (
    SourceAccountConflictError,
    SourceConnectionInput,
    ensure_connection,
    queue_manual_sync,
)
from imga_api.services.tenant_service import (
    TenantNotFoundError,
    TenantService,
    TenantSlugTakenError,
)


class PlanTenant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
    name: str = Field(min_length=1, max_length=255)
    industry: str | None = Field(default=None, max_length=64)
    business_description: str | None = Field(default=None, max_length=500)
    connections: list[SourceConnectionInput]


class ProvisionPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenants: list[PlanTenant]


@dataclass
class ProvisionResult:
    tenants_created: int = 0
    connections_created: int = 0
    runs_queued: int = 0


async def _ensure_tenant(
    db: AsyncSession, service: TenantService, item: PlanTenant
) -> tuple[Tenant, bool]:
    tenant = await service.get_by_slug(item.slug)
    if tenant is None:
        try:
            async with db.begin_nested():
                tenant = await service.create(
                    slug=item.slug,
                    name=item.name,
                    industry=item.industry,
                    business_description=item.business_description,
                )
            return tenant, True
        except TenantSlugTakenError:
            tenant = await service.get_by_slug(item.slug)
            if tenant is None:
                raise
    if tenant.deleted_at is not None:
        raise ValueError("tenant_deleted")
    return tenant, False


async def provision_plan(
    db: AsyncSession, plan: ProvisionPlan, *, sync: bool = False
) -> ProvisionResult:
    result = ProvisionResult()
    tenants = TenantService(db, AuditService(db))
    for item in sorted(plan.tenants, key=lambda t: t.slug):
        tenant, created = await _ensure_tenant(db, tenants, item)
        result.tenants_created += int(created)
        for body in sorted(item.connections, key=lambda c: (c.kind, c.external_account_id)):
            connection, created = await ensure_connection(db, tenant.id, body)
            result.connections_created += int(created)
            if not sync or connection.status == "paused":
                continue
            history = await db.scalar(
                select(DataSyncRun.id)
                .where(
                    DataSyncRun.tenant_id == tenant.id, DataSyncRun.connection_id == connection.id
                )
                .limit(1)
            )
            if history is None:
                await queue_manual_sync(db, connection, None)
                # The tick claims committed queued runs with no outstanding dispatch lease.
                connection.lease_until = None
                result.runs_queued += 1
    return result


async def _apply(plan: ProvisionPlan, *, sync: bool) -> ProvisionResult:
    engine = create_engine("admin")
    try:
        async with create_session_factory(engine)() as db, db.begin():
            return await provision_plan(db, plan, sync=sync)
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Provision tenant source connections.")
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--sync", action="store_true")
    args = parser.parse_args(argv)
    try:
        plan = ProvisionPlan.model_validate_json(args.plan.read_bytes())
    except (OSError, ValidationError):
        parser.exit(2, "invalid_plan\n")
    try:
        result = asyncio.run(_apply(plan, sync=args.sync))
    except SourceAccountConflictError as exc:
        parser.exit(1, f"{exc.code}\n")
    except (SQLAlchemyError, OSError, ValueError, TenantNotFoundError):
        parser.exit(1, "provision_failed\n")
    print(
        f"tenants_created={result.tenants_created} connections_created={result.connections_created} "
        f"runs_queued={result.runs_queued}"
    )


if __name__ == "__main__":
    main()
