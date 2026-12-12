from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable

import aiohttp
from aiohttp import web

from .config import Config

_LOG = logging.getLogger(__name__)
_SESSION = web.AppKey("upstream", aiohttp.ClientSession)
_PATHS = {"/v1/messages", "/v1/messages/count_tokens"}
_REQUEST_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "accept", "user-agent")
_CONTEXT_SUFFIX = re.compile(r"\[\d+[km]\]$", re.IGNORECASE)
CurrentJob = Callable[[], tuple[str, str] | None]


def _error(status: int, error_type: str, message: str) -> web.Response:
    return web.json_response(
        {"type": "error", "error": {"type": error_type, "message": message}}, status=status
    )


def _authorized(request: web.Request, job: tuple[str, str] | None) -> bool:
    if job is None or not job[0]:
        return False
    expected = job[0].encode()
    scheme, _, bearer = request.headers.get("Authorization", "").partition(" ")
    return (
        scheme.lower() == "bearer"
        and hmac.compare_digest(bearer.encode(errors="surrogateescape"), expected)
    ) or hmac.compare_digest(
        request.headers.get("x-api-key", "").encode(errors="surrogateescape"), expected
    )


async def _forward(
    request: web.Request, config: Config, body: dict[str, object]
) -> web.StreamResponse:
    hop_headers = {
        name.strip().lower()
        for value in request.headers.getall("Connection", [])
        for name in value.split(",")
    }
    headers = {
        name: request.headers[name]
        for name in _REQUEST_HEADERS
        if name in request.headers and name not in hop_headers
    }
    if config.llm_auth == "x-api-key":
        headers["x-api-key"] = config.llm_api_key
    else:
        headers["Authorization"] = f"Bearer {config.llm_api_key}"
    url = config.llm_base_url.rstrip("/") + request.raw_path
    response = web.StreamResponse()
    try:
        async with request.app[_SESSION].post(
            url, headers=headers, json=body, allow_redirects=False
        ) as upstream:
            first = await upstream.content.readany()
            response = web.StreamResponse(
                status=upstream.status,
                headers={
                    key: upstream.headers[key]
                    for key in ("Content-Type", "Content-Encoding")
                    if key in upstream.headers
                },
            )
            await response.prepare(request)
            if first:
                await response.write(first)
            async for chunk in upstream.content.iter_any():
                await response.write(chunk)
            await response.write_eof()
            return response
    except (aiohttp.ClientError, OSError, TimeoutError):
        if response.prepared:
            # HTTP cannot change status once the first SSE bytes have been sent.
            if request.transport is not None:
                request.transport.abort()
            return response
        return _error(502, "api_error", "The LLM gateway is unavailable")


def create_proxy_app(config: Config, current_job: CurrentJob) -> web.Application:
    app = web.Application(client_max_size=config.proxy_max_body_mb * 1024 * 1024)
    slot = asyncio.Lock()

    async def session(application: web.Application) -> AsyncIterator[None]:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=900, sock_connect=30),
            auto_decompress=False,
            skip_auto_headers={"Accept-Encoding"},
            cookie_jar=aiohttp.DummyCookieJar(),
        ) as client:
            application[_SESSION] = client
            yield

    async def dispatch(request: web.Request, path: str) -> tuple[str, web.StreamResponse]:
        if (
            request.method != "POST"
            or path not in _PATHS
            or request.raw_path not in (path, path + "?beta=true")
        ):
            return "-", _error(404, "not_found_error", "Route not found")
        unauthorized = _error(401, "authentication_error", "Invalid job credentials")
        if not _authorized(request, current_job()):
            return "-", unauthorized
        # One in-flight call per runner also covers direct calls from the agent shell.
        async with slot:
            if not _authorized(request, current_job()):
                return "-", unauthorized
            try:
                body = json.loads(await request.read())
            except (ValueError, RecursionError):
                return "-", _error(400, "invalid_request_error", "Invalid JSON body")
            except web.HTTPRequestEntityTooLarge:
                return "-", _error(413, "request_too_large", "Request body is too large")
            job = current_job()
            if job is None or not _authorized(request, job):
                return "-", unauthorized
            if not isinstance(body, dict) or not isinstance(body.get("model"), str):
                return "-", _error(400, "invalid_request_error", "A model is required")
            model = _CONTEXT_SUFFIX.sub("", body["model"])
            if model not in {_CONTEXT_SUFFIX.sub("", m) for m in (job[1], config.small_model)}:
                return "-", _error(400, "invalid_request_error", "Model is not allowed")
            if "max_tokens" in body:
                limit = body["max_tokens"]
                if type(limit) is not int or limit <= 0:
                    return model, _error(400, "invalid_request_error", "Invalid max_tokens")
                body["max_tokens"] = min(config.max_output_tokens, limit)
            return model, await _forward(request, config, body)

    async def handle(request: web.Request) -> web.StreamResponse:
        started = time.monotonic()
        path = request.raw_path.partition("?")[0]
        model = "-"
        status = 499
        try:
            model, response = await dispatch(request, path)
            status = response.status
            return response
        finally:
            method = (
                request.method
                if request.method in {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
                else "<other>"
            )
            _LOG.info(
                "%s %s model=%s status=%d duration=%.3fs",
                method,
                path if path in _PATHS else "<unmatched>",
                model,
                status,
                time.monotonic() - started,
            )

    app.cleanup_ctx.append(session)
    app.router.add_route("*", "/{path:.*}", handle)
    return app
