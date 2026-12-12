import asyncio
import logging
from dataclasses import replace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from imga_audit_runner.config import Config
from imga_audit_runner.llm_proxy import create_proxy_app

_JOB = ("job-fixture", "primary")
_CONFIG = Config(
    runner_token="control-fixture",
    llm_api_key="upstream-fixture",
    small_model="small",
    max_output_tokens=30,
)
_AUTH = {"Authorization": "Bearer " + _JOB[0]}


async def test_stream_and_credential_replacement(caplog: pytest.LogCaptureFixture) -> None:
    release = asyncio.Event()
    seen = {}

    async def upstream(request: web.Request) -> web.StreamResponse:
        seen.update(
            headers=dict(request.headers), payload=await request.json(), path=request.raw_path
        )
        response = web.StreamResponse(status=201, headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write(b"data: first\n\n")
        await release.wait()
        await response.write(b"data: last\n\n")
        return response

    upstream_app = web.Application()
    upstream_app.router.add_post("/v1/messages", upstream)
    caplog.set_level(logging.INFO, logger="imga_audit_runner.llm_proxy")
    async with TestServer(upstream_app) as server:
        config = replace(_CONFIG, llm_base_url=str(server.make_url("/")))
        async with TestClient(TestServer(create_proxy_app(config, lambda: _JOB))) as client:
            try:
                async with asyncio.timeout(5):
                    response = await client.post(
                        "/v1/messages?beta=true",
                        json={
                            "model": "primary[1m]",
                            "max_tokens": 100,
                            "messages": ["body-fixture"],
                        },
                        headers={
                            **_AUTH,
                            "x-api-key": "client-fixture",
                            "anthropic-beta": "beta",
                            "anthropic-version": "version",
                            "User-Agent": "test",
                            "X-Leak": "cookie",
                            "Connection": "anthropic-beta",
                        },
                    )
                    assert response.status == 201
                    assert response.content_type == "text/event-stream"
                    assert await response.content.readexactly(13) == b"data: first\n\n"
                    release.set()
                    assert await response.read() == b"data: last\n\n"
            finally:
                release.set()
    headers = {k.lower(): v for k, v in seen["headers"].items()}
    assert headers["authorization"] == "Bearer upstream-fixture"
    assert not {"x-api-key", "x-leak", "anthropic-beta"} & headers.keys()
    assert headers["anthropic-version"] == "version" and headers["user-agent"] == "test"
    assert seen["payload"]["max_tokens"] == 30
    assert seen["path"] == "/v1/messages?beta=true"
    logs = [r.getMessage() for r in caplog.records if r.name == "imga_audit_runner.llm_proxy"]
    assert len(logs) == 1 and "status=201" in logs[0]
    assert all(value not in logs[0] for value in (_JOB[0], "upstream-fixture", "body-fixture"))


async def test_x_api_key_upstream_auth() -> None:
    seen = {}

    async def upstream(request: web.Request) -> web.Response:
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return web.json_response({})

    upstream_app = web.Application()
    upstream_app.router.add_post("/v1/messages", upstream)
    async with TestServer(upstream_app) as server:
        config = replace(_CONFIG, llm_base_url=str(server.make_url("/")), llm_auth="x-api-key")
        async with TestClient(TestServer(create_proxy_app(config, lambda: _JOB))) as client:
            response = await client.post(
                "/v1/messages", json={"model": "primary", "messages": []}, headers=_AUTH
            )
            assert response.status == 200
    assert seen["x-api-key"] == "upstream-fixture" and "authorization" not in seen


async def test_validation_auth_and_gateway_failure() -> None:
    async def count(request: web.Request) -> web.Response:
        return web.json_response({"input_tokens": 1})

    upstream = web.Application()
    upstream.router.add_post("/v1/messages/count_tokens", count)
    active: tuple[str, str] | None = _JOB
    async with TestServer(upstream) as server:
        config = replace(_CONFIG, llm_base_url=str(server.make_url("/")), proxy_max_body_mb=1)
        async with TestClient(TestServer(create_proxy_app(config, lambda: active))) as client:
            path = "/v1/messages/count_tokens"
            for headers in ({}, {"x-api-key": "wrong"}, {"Authorization": "Bearer wrong"}):
                assert (
                    await client.post(path, headers=headers, json={"model": "small"})
                ).status == 401
            assert (
                await client.post(path, headers={"x-api-key": _JOB[0]}, json={"model": "small"})
            ).status == 200
            for payload in (
                {"model": "other"},
                {"model": "small[hi]"},
                {"model": "small", "max_tokens": False},
                None,
                ["small"],
            ):
                response = await client.post(path, headers=_AUTH, json=payload)
                assert response.status == 400
                assert (await response.json())["error"]["type"] == "invalid_request_error"
            assert (await client.post(path, headers=_AUTH, data=b"x" * (1024**2 + 1))).status == 413
            for suffix in (
                "/v1/complete",
                "/v1/messages/extra",
                path + "?other=1",
                path + "?beta=true&beta=true",
            ):
                assert (await client.post(suffix, headers=_AUTH)).status == 404
            assert (await client.get(path, headers=_AUTH)).status == 404
            active = None
            assert (await client.post(path, headers=_AUTH, json={"model": "primary"})).status == 401
            active = ("new-job-fixture", "primary")
            assert (await client.post(path, headers=_AUTH, json={"model": "primary"})).status == 401
            active = _JOB
            await server.close()
            response = await client.post(path, headers=_AUTH, json={"model": "small"})
            assert (
                response.status == 502 and (await response.json())["error"]["type"] == "api_error"
            )
