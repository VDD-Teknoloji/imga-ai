import asyncio
import hmac
import math
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from aiohttp import web

from .agent import JobSpec
from .config import Config
from .jobs import JobManager
from .urlcheck import is_public_url


def _job_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("job_id must be a UUID")
    try:
        return str(UUID(value))
    except ValueError:
        raise ValueError("job_id must be a UUID") from None


def _job_spec(body: dict[str, Any], job_id: str, config: Config) -> JobSpec:
    url = body.get("url")
    if not isinstance(url, str) or not is_public_url(url):
        raise ValueError("url must be a public HTTP(S) URL")
    competitors = body.get("competitors", [])
    if (
        not isinstance(competitors, list)
        or len(competitors) > 4
        or any(not is_public_url(item) for item in competitors)
    ):
        raise ValueError("competitors must contain up to four public HTTP(S) URLs")
    notes = body.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 2000:
        raise ValueError("notes must be a string of up to 2000 characters")
    mode, language, model = body.get("mode"), body.get("language"), body.get("model")
    if not isinstance(mode, str) or mode not in ("full", "quick"):
        raise ValueError("mode must be full or quick")
    if not isinstance(language, str) or language not in ("tr", "en"):
        raise ValueError("language must be tr or en")
    if not isinstance(model, str) or model not in config.allowed_models:
        raise ValueError("model is not allowed")
    budget, minutes = body.get("max_budget_usd"), body.get("max_minutes")
    if (
        not isinstance(budget, (int, float))
        or isinstance(budget, bool)
        or not 0 < budget <= config.max_budget_usd_cap
        or not math.isfinite(budget)
    ):
        raise ValueError("max_budget_usd must be positive and within the configured cap")
    if type(minutes) is not int or not 5 <= minutes <= config.max_minutes_cap:
        raise ValueError("max_minutes must be between 5 and the configured cap")
    return JobSpec(
        job_id, url, tuple(competitors), notes, mode, language, model, float(budget), minutes
    )


def _missing() -> web.Response:
    return web.json_response({"error": "not_found"}, status=404)


def create_control_app(config: Config, manager: JobManager) -> web.Application:
    expected = f"Bearer {config.runner_token}".encode()

    @web.middleware
    async def authorize(
        request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
    ) -> web.StreamResponse:
        if (request.method, request.path) != ("GET", "/healthz"):
            sent = request.headers.getall("Authorization", [])
            if len(sent) != 1 or not hmac.compare_digest(
                sent[0].encode(errors="surrogatepass"), expected
            ):
                return web.json_response({"error": "unauthorized"}, status=401)
        try:
            return await handler(request)
        except web.HTTPNotFound:
            return _missing()
        except web.HTTPMethodNotAllowed as exc:
            return web.json_response(
                {"error": "method_not_allowed"}, status=405, headers={"Allow": exc.headers["Allow"]}
            )

    async def health(_: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "busy": manager.busy,
                "skill": (config.skill_dir / "SKILL.md").is_file(),
                "llm_key": bool(config.llm_api_key),
            }
        )

    async def start(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, LookupError, RecursionError, web.HTTPRequestEntityTooLarge):
            return web.json_response(
                {"error": "invalid", "detail": "Expected a JSON object within the size limit"},
                status=400,
            )
        try:
            job_id = _job_id(body.get("job_id"))
            known = manager.get(job_id)
            if known is not None:
                return web.json_response(known)
            spec = _job_spec(body, job_id, config)
        except ValueError as exc:
            return web.json_response({"error": "invalid", "detail": str(exc)}, status=400)
        status, payload = await manager.start(spec)
        return web.json_response(payload, status=status)

    def resource_id(request: web.Request) -> str:
        try:
            return _job_id(request.match_info["job_id"])
        except ValueError:
            raise web.HTTPNotFound from None

    async def lookup(request: web.Request) -> web.Response:
        state = manager.get(resource_id(request))
        return _missing() if state is None else web.json_response(state)

    async def cancel(request: web.Request) -> web.Response:
        return (
            web.json_response({}, status=202)
            if await manager.cancel(resource_id(request))
            else _missing()
        )

    async def delete(request: web.Request) -> web.Response:
        return (
            web.Response(status=204) if await manager.delete(resource_id(request)) else _missing()
        )

    async def download(request: web.Request) -> web.StreamResponse:
        path = manager.artifact(resource_id(request), request.match_info["name"])
        if path is None:
            return _missing()
        try:
            stream = path.open("rb")
        except FileNotFoundError:
            return _missing()
        # Open while the manifest is current. On Linux a concurrent DELETE can unlink an open file.
        with stream:
            response = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
            await response.prepare(request)
            while chunk := await asyncio.to_thread(stream.read, 64 * 1024):
                await response.write(chunk)
            await response.write_eof()
        return response

    app = web.Application(middlewares=[authorize], client_max_size=64 * 1024)
    app.router.add_get("/healthz", health, allow_head=False)
    app.router.add_post("/jobs", start)
    app.router.add_get("/jobs/{job_id}", lookup, allow_head=False)
    app.router.add_get("/jobs/{job_id}/artifacts/{name}", download, allow_head=False)
    app.router.add_post("/jobs/{job_id}/cancel", cancel)
    app.router.add_delete("/jobs/{job_id}", delete)
    return app
