"""Redis-backed X fetch ownership and UTC daily read budgets."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from redis.exceptions import WatchError

from imga_api.cache.redis_client import get_redis_client

MIN_PAGE_SIZE = 10
_COUNTER_TTL = 48 * 3600
_FETCH_TTL = 4 * 3600  # Same as the batch worker timeout and queued job TTL.
_log = logging.getLogger(__name__)


class BudgetError(Exception):
    def __init__(self, code: str = "budget_unavailable", reset_at: datetime | None = None):
        super().__init__(code)
        self.code = code
        self.reset_at = reset_at


@asynccontextmanager
async def _redis_errors() -> AsyncIterator[None]:
    try:
        yield
    except BudgetError:
        raise
    except Exception as exc:
        raise BudgetError() from exc


@dataclass(frozen=True, slots=True)
class Balance:
    remaining: int
    reset_at: datetime


def _window(scope: str) -> tuple[str, datetime]:
    now = datetime.now(UTC)
    reset = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return f"x:reads:{scope}:{now.date().isoformat()}", reset


def _active(tenant_id: UUID) -> str:
    return f"x:active:{tenant_id}"


async def claim_fetch(tenant_id: UUID, job_id: UUID) -> None:
    async with _redis_errors():
        claimed = await get_redis_client().set(
            _active(tenant_id), str(job_id), ex=_FETCH_TTL, nx=True
        )
        if not claimed:
            raise BudgetError("fetch_active")


async def release_fetch(tenant_id: UUID, job_id: UUID) -> None:
    key = _active(tenant_id)
    try:
        async with get_redis_client().pipeline() as pipe:
            await pipe.watch(key)
            if await pipe.get(key) not in (str(job_id), str(job_id).encode()):
                return
            pipe.multi()
            pipe.delete(key)
            await pipe.execute()
    except WatchError:
        # An expired lease may already belong to another job.
        return
    except Exception:
        _log.warning("Could not release X fetch lease for %s, will expire", tenant_id)


@dataclass(frozen=True, slots=True)
class Reservation:
    key: str
    size: int
    limit: int
    reset_at: datetime

    async def settle(self, actual: int) -> int:
        """Return unused reads to the exact day reserved, even across midnight."""
        async with _redis_errors():
            if not 0 <= actual <= self.size:
                raise BudgetError()
            async with get_redis_client().pipeline() as pipe:
                pipe.decrby(self.key, self.size - actual)
                pipe.expire(self.key, _COUNTER_TTL)
                used, _ = await pipe.execute()
                if used < actual:
                    raise BudgetError()
                return max(0, self.limit - int(used))


@dataclass(frozen=True, slots=True)
class ReadBudget:
    limit: int
    tenant_id: UUID | None = None
    job_id: UUID | None = None

    def _day(self) -> tuple[str, datetime]:
        return _window(str(self.tenant_id) if self.tenant_id else "trial")

    async def balance(self) -> Balance:
        key, reset = self._day()
        async with _redis_errors():
            used = int(await get_redis_client().get(key) or 0)
            if used < 0:
                raise BudgetError()
            return Balance(max(0, self.limit - used), reset)

    async def require_available(self) -> Balance:
        balance = await self.balance()
        if balance.remaining < MIN_PAGE_SIZE:
            raise BudgetError("daily_limit_reached", balance.reset_at)
        return balance

    async def reserve(self, requested: int) -> Reservation:
        # Reserve before HTTP. Concurrent trials cannot both spend the same balance.
        async with _redis_errors():
            client = get_redis_client()
            for _ in range(10):
                key, reset = self._day()
                owner = _active(self.tenant_id) if self.tenant_id else None
                async with client.pipeline() as pipe:
                    try:
                        await pipe.watch(key)
                        if owner:
                            await pipe.watch(owner)
                            job = str(self.job_id)
                            if not self.job_id or await pipe.get(owner) not in (job, job.encode()):
                                raise BudgetError()
                        used = int(await pipe.get(key) or 0)
                        if used < 0:
                            raise BudgetError()
                        size = min(requested, self.limit - used)
                        if size < MIN_PAGE_SIZE:
                            raise BudgetError("daily_limit_reached", reset)
                        pipe.multi()
                        if owner:
                            pipe.expire(owner, _FETCH_TTL)
                        pipe.incrby(key, size)
                        pipe.expire(key, _COUNTER_TTL)
                        await pipe.execute()
                        return Reservation(key, size, self.limit, reset)
                    except WatchError:
                        continue
        raise BudgetError()
