from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

import pytest
import pytest_asyncio
from imga_db import create_engine
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

# isort: split
from imga_api.services.internal_connector import SOURCE_SCHEMAS

MESSAI = {
    "tenants": ("id uuid", "name text"),
    "channel_connections": ("id uuid, tenant_id uuid, channel text", "credentials_encrypted bytea"),
    "conversations": (
        "id uuid, tenant_id uuid, contact_id uuid, channel_connection_id uuid, "
        "deleted_at timestamptz, spam_at timestamptz",
        "spam_reason text",
    ),
    "messages": (
        "id uuid, conversation_id uuid, tenant_id uuid, direction text, source text, body text, "
        "created_at timestamptz, sent_at timestamptz",
        "meta jsonb",
    ),
    "social_comments": (
        "id uuid, tenant_id uuid, platform text, text text, permalink text, "
        "created_time timestamptz, created_at timestamptz, is_hidden boolean, status text, "
        "rating smallint",
        "author_name text, author_id text, kind text",
    ),
}
ASAKAI = {
    "tenants": ("id bigint", "name text"),
    "reviews": (
        "id bigint, tenant_id bigint, product_name text, rating smallint, body text, "
        "created_at_platform timestamptz, synced_at timestamptz",
        "customer_name text, sku text, is_approved boolean",
    ),
    "tickets": (
        "id bigint, tenant_id bigint, subject text, customer_name text, messages jsonb, "
        "status_canonical text, created_at_platform timestamptz, synced_at timestamptz",
        "raw jsonb",
    ),
    "customers": (
        "tenant_id bigint, platform_native_id text",
        "last_order_at timestamptz, email text, phone text, full_name text",
    ),
    "orders": (
        "tenant_id bigint, customer_native_id text, ordered_at timestamptz, status_canonical text",
        "customer_name text",
    ),
}


@dataclass(frozen=True)
class SourceFixture:
    owner: AsyncEngine
    dsn: SecretStr
    password_marker: str
    schemas: dict[str, str]

    @asynccontextmanager
    async def seed(self, kind: str) -> AsyncIterator[AsyncConnection]:
        async with self.owner.begin() as db:
            await db.execute(text(f'SET LOCAL search_path TO "{self.schemas[kind]}"'))
            yield db


@pytest_asyncio.fixture
async def sources(_e2e_env: None, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SourceFixture]:
    engine = create_engine("owner")
    unique = uuid4().hex
    role, password = f"reader_{unique}", uuid4().hex
    schemas = {kind: f"{kind}_{unique}" for kind in ("messai", "asakai")}
    try:
        async with engine.begin() as db:
            await db.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD '{password}'"))
            for kind, tables in (("messai", MESSAI), ("asakai", ASAKAI)):
                schema = schemas[kind]
                await db.execute(text(f"CREATE SCHEMA {schema}"))
                await db.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
                for table, (allowed, forbidden) in tables.items():
                    name = f"{schema}.{table}"
                    await db.execute(text(f"CREATE TABLE {name} ({allowed}, {forbidden})"))
                    columns = ", ".join(col.strip().split()[0] for col in allowed.split(","))
                    await db.execute(text(f"GRANT SELECT ({columns}) ON {name} TO {role}"))
                monkeypatch.setitem(SOURCE_SCHEMAS, kind, schema)
            probe = f"{schemas['asakai']}.write_probe"
            await db.execute(text(f"CREATE TABLE {probe} (value integer)"))
            await db.execute(text(f"GRANT INSERT ON {probe} TO {role}"))
        url = engine.url.set(username=role, password=password)
        dsn = SecretStr(url.render_as_string(hide_password=False))
        for kind in schemas:
            monkeypatch.setenv(f"IMGA_SOURCE_{kind.upper()}_DSN", dsn.get_secret_value())
        yield SourceFixture(engine, dsn, password, schemas)
    finally:
        try:
            async with engine.begin() as db:
                for schema in schemas.values():
                    await db.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
                await db.execute(text(f"DROP ROLE IF EXISTS {role}"))
        finally:
            await engine.dispose()
