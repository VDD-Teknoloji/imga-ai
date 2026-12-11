import asyncio
import secrets
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from aiohttp.test_utils import TestClient, TestServer
from yarl import URL

from imga_audit_runner.app import create_control_app
from imga_audit_runner.config import Config
from imga_audit_runner.jobs import JobManager

HERE = Path(__file__).parent.resolve()


@asynccontextmanager
async def running(tmp_path, scenario="ok", **overrides):
    config = Config(
        runner_token=secrets.token_urlsafe(),
        llm_api_key=overrides.pop("llm_api_key", "test"),
        skill_dir=overrides.pop("skill_dir", HERE / "fake_skill"),
        state_dir=tmp_path / "state",
        agent_home=tmp_path / "home",
        output_dir=tmp_path / "outputs",
        agent_user="",
        agent_bin=getattr(sys, "_base_executable", sys.executable)
        if sys.platform == "win32"
        else sys.executable,
        agent_extra_args=(
            str(HERE / "fake_claude.py"),
            "--scenario",
            scenario,
            "--output",
            str(tmp_path / "outputs"),
        ),
        **overrides,
    )
    config.agent_home.mkdir()
    config.output_dir.mkdir()
    jobs = JobManager(config)
    jobs.recover()
    async with TestClient(TestServer(create_control_app(config, jobs))) as client:
        try:
            yield client, {"Authorization": f"Bearer {config.runner_token}"}
        finally:
            await jobs.close()


def payload():
    return {
        "job_id": str(uuid4()),
        "url": "https://example.org",
        "competitors": [],
        "notes": "",
        "mode": "full",
        "language": "tr",
        "model": "anthropic/claude-sonnet-5.5",
        "max_budget_usd": 1.5,
        "max_minutes": 5,
    }


async def test_auth_and_health(tmp_path):
    async with running(tmp_path) as (client, auth):
        assert await (await client.get("/healthz")).json() == {
            "status": "ok",
            "busy": False,
            "skill": True,
            "llm_key": True,
        }
        for route, method in [
            ("/jobs", "POST"),
            ("/jobs/x", "GET"),
            ("/jobs/x/cancel", "POST"),
            ("/jobs/x", "DELETE"),
            ("/jobs/x/artifacts/deck.html", "GET"),
            ("/unknown", "GET"),
            ("/healthz", "HEAD"),
        ]:
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                assert (await client.request(method, route, headers=headers)).status == 401
        missing = "/jobs/" + str(uuid4())
        for route, method in [
            (missing, "GET"),
            (missing, "DELETE"),
            (missing + "/cancel", "POST"),
            (missing + "/artifacts/deck.html", "GET"),
            ("/jobs/invalid", "GET"),
        ]:
            response = await client.request(method, route, headers=auth)
            assert response.status == 404
            assert await response.json() == {"error": "not_found"}


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("job_id", "../x"),
        ("url", "http://10.0.0.1"),
        ("competitors", ["http://localhost"]),
        ("competitors", ["https://example.com"] * 5),
        ("competitors", {}),
        ("notes", "x" * 2001),
        ("mode", ["quick"]),
        ("language", "de"),
        ("model", "unknown"),
        ("max_budget_usd", True),
        ("max_budget_usd", 0),
        ("max_budget_usd", 26),
        ("max_budget_usd", "3"),
        ("max_minutes", 4),
        ("max_minutes", 121),
        ("max_minutes", 5.5),
        ("max_minutes", True),
    ],
)
async def test_invalid(tmp_path, key, bad):
    async with running(tmp_path) as (client, auth):
        response = await client.post("/jobs", json=payload() | {key: bad}, headers=auth)
        assert response.status == 400
        assert (await response.json())["error"] == "invalid"


@pytest.mark.parametrize("content", [b"[]", b"{}", b"bad", b"[" * 1000 + b"]" * 1000])
async def test_invalid_json(tmp_path, content):
    async with running(tmp_path) as (client, auth):
        assert (await client.post("/jobs", data=content, headers=auth)).status == 400


@pytest.mark.parametrize("missing", ["skill", "llm_key"])
async def test_readiness(tmp_path, missing):
    overrides = {"skill_dir": tmp_path / "absent"} if missing == "skill" else {"llm_api_key": ""}
    async with running(tmp_path, **overrides) as (client, auth):
        assert not (await (await client.get("/healthz")).json())[missing]
        response = await client.post("/jobs", json=payload(), headers=auth)
        assert response.status == 503
        assert await response.json() == {"error": missing + "_missing"}


async def test_single_slot_and_delete_running(tmp_path):
    job = payload()
    route = "/jobs/" + job["job_id"]
    async with running(tmp_path, "hold") as (client, auth):
        starts = await asyncio.gather(
            *(client.post("/jobs", json=job, headers=auth) for _ in range(2))
        )
        assert sorted(r.status for r in starts) == [200, 202]
        started = next(r for r in starts if r.status == 202)
        assert await started.json() == {"job_id": job["job_id"], "state": "running"}
        assert (await (await client.get("/healthz")).json())["busy"]
        busy = await client.post("/jobs", json=payload(), headers=auth)
        assert busy.status == 409 and await busy.json() == {"error": "busy"}
        assert (await client.delete(route, headers=auth)).status == 204
        assert (await client.get(route, headers=auth)).status == 404
        assert not (tmp_path / "state/jobs" / job["job_id"]).exists()


async def test_download_uses_manifest_and_retry_returns_state(tmp_path):
    job = payload()
    route = "/jobs/" + job["job_id"]
    async with running(tmp_path) as (client, auth):
        assert (await client.post("/jobs", json=job, headers=auth)).status == 202
        async with asyncio.timeout(15):
            while True:
                state = await (await client.get(route, headers=auth)).json()
                if state["state"] != "running":
                    break
                await asyncio.sleep(0.025)
        assert state["state"] == "succeeded", state
        retry = await client.post("/jobs", json={"job_id": job["job_id"]}, headers=auth)
        assert retry.status == 200 and await retry.json() == state
        for artifact in state["artifacts"]:
            download = await client.get(route + "/artifacts/" + artifact["name"], headers=auth)
            assert download.status == 200 and download.content_type == "application/octet-stream"
            assert len(await download.read()) == artifact["size"]
        for path in ["state.json", "%2e%2e%2fstate.json", "deck.html%2f..%2fstate.json"]:
            assert (
                await client.get(URL(route + "/artifacts/" + path, encoded=True), headers=auth)
            ).status == 404
        assert (await client.post(route + "/cancel", headers=auth)).status == 202
        assert (await client.delete(route, headers=auth)).status == 204
