import asyncio
import json
import os
import stat
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from imga_audit_runner import jobs
from imga_audit_runner.agent import JobSpec
from imga_audit_runner.config import Config
from imga_audit_runner.jobs import JobManager

TESTS = Path(__file__).parent.resolve()


def manager_for(tmp_path: Path, scenario: str = "ok") -> JobManager:
    config = Config(
        runner_token="control-fixture",
        llm_api_key="gateway-fixture",
        skill_dir=TESTS / "fake_skill",
        state_dir=tmp_path / "state",
        agent_user="",
        agent_home=tmp_path / "home",
        output_dir=tmp_path / "outputs",
        # Windows virtual environments start Python through a separate launcher process.
        agent_bin=getattr(sys, "_base_executable", sys.executable),
        agent_extra_args=(
            str(TESTS / "fake_claude.py"),
            "--scenario",
            scenario,
            "--output",
            str(tmp_path / "outputs"),
        ),
    )
    manager = JobManager(config)
    manager.recover()
    return manager


def spec_for(manager: JobManager) -> JobSpec:
    return JobSpec(
        str(uuid4()),
        "https://example.com",
        (),
        "",
        "full",
        "en",
        manager.config.allowed_models[0],
        5,
        5,
    )


async def finish(manager: JobManager, job: JobSpec) -> dict:
    async with asyncio.timeout(15):
        while manager.busy:
            await asyncio.sleep(0.02)
    state = manager.get(job.job_id)
    assert state is not None
    return state


async def test_complete_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRIVATE_FIXTURE_SENTINEL", "secret-sentinel-fixture")
    monkeypatch.setenv("AUDIT_RUNNER_TOKEN", "control-fixture")
    monkeypatch.setenv("AUDIT_LLM_API_KEY", "gateway-fixture")
    manager = manager_for(tmp_path)
    config = manager.config
    config.output_dir.mkdir()
    (config.output_dir / "stale.html").write_text("stale" * 200)
    config.agent_home.mkdir()
    (config.agent_home / ".previous").touch()
    job = spec_for(manager)
    assert await manager.start(job) == (202, {"job_id": job.job_id, "state": "running"})
    access = manager.current_access
    assert access is not None
    state = await finish(manager, job)
    assert state["state"] == "succeeded", state["error_message"]
    assert len(state["activity"]) == 40
    assert state["activity"][-2]["text"] == "WebSearch: example market"
    assert state["activity"][-1]["kind"] == "text"
    assert state["phase"] == "Doğrulama"
    assert state["summary"] == "A final summary."
    assert state["usage"] == dict(
        input_tokens=12,
        output_tokens=9,
        cache_read_tokens=5,
        cache_write_tokens=7,
        cost_usd=0.125,
        turns=3,
    )
    assert [(a["name"], a["kind"]) for a in state["artifacts"]] == [
        ("deck.html", "deck"),
        ("evidence.md", "evidence"),
        ("brief.md", "brief"),
    ]
    assert state["artifacts"][0]["filename"] == "Audit_Deck.html"
    evidence = manager.artifact(job.job_id, "evidence.md")
    assert evidence is not None
    env = json.loads(evidence.read_bytes())
    assert {"PRIVATE_FIXTURE_SENTINEL", "AUDIT_LLM_API_KEY", "AUDIT_RUNNER_TOKEN"}.isdisjoint(env)
    assert "gateway-fixture" not in env.values()
    assert env["ANTHROPIC_API_KEY"] == ""
    assert env["HOME"] == str(config.agent_home)
    assert manager.current_access is None
    assert not list(config.output_dir.iterdir())
    assert not list(config.agent_home.iterdir())
    directory = config.state_dir / "jobs" / job.job_id
    raw = (directory / "state.json").read_text(encoding="utf-8")
    assert json.loads(raw) == state and access[0] not in raw
    assert await manager.delete(job.job_id)
    assert manager.get(job.job_id) is None and not directory.exists()


@pytest.mark.parametrize(
    ("scenario", "code", "has_deck"),
    [
        ("empty", "no_output", False),
        ("exit", "agent_failed", True),
        ("hold", "timeout", True),
        ("budget", "budget_exceeded", True),
        ("link", "no_output", False),
        ("big", "no_output", False),
    ],
)
async def test_failed_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str, code: str, has_deck: bool
) -> None:
    if scenario == "link":
        try:
            (tmp_path / "probe").symlink_to(tmp_path / "nonexistent")
        except OSError as exc:
            pytest.skip(f"Symlink unavailable on this test host ({exc.errno})")
    if scenario == "hold":
        monkeypatch.setattr(jobs, "SECONDS_PER_MINUTE", 0.4)
    manager = manager_for(tmp_path, scenario)
    job = spec_for(manager)
    await manager.start(job)
    state = await finish(manager, job)
    assert (state["state"], state["error_code"]) == ("failed", code), state["error_message"]
    assert (manager.artifact(job.job_id, "deck.html") is not None) == has_deck
    if scenario == "exit":
        assert len(state["error_message"]) <= 500
        assert state["error_message"].endswith("fixture failure [redacted]")
    assert manager.current_access is None


async def test_cancel_and_delete_running(tmp_path: Path) -> None:
    manager = manager_for(tmp_path, "hold")
    job = spec_for(manager)
    await manager.start(job)
    try:
        async with asyncio.timeout(10):
            while not (manager.get(job.job_id) or {}).get("activity"):
                await asyncio.sleep(0.02)
        assert await manager.cancel(job.job_id)
        assert manager.current_access is None
        state = await finish(manager, job)
        assert (state["state"], state["error_code"]) == ("cancelled", "cancelled")
        assert state["usage"]["input_tokens"] == 2
        second = spec_for(manager)
        await manager.start(second)
        assert await manager.delete(second.job_id)
        assert manager.get(second.job_id) is None
    finally:
        await manager.close()


async def test_fallback_and_recovery(tmp_path: Path) -> None:
    manager = manager_for(tmp_path, "fallback")
    job = spec_for(manager)
    await manager.start(job)
    state = await finish(manager, job)
    deck = manager.artifact(job.job_id, "deck.html")
    assert deck and deck.read_text(encoding="utf-8") == "candidate"
    state.update(state="running", finished_at=None)
    path = manager.config.state_dir / "jobs" / job.job_id / "state.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    recovered = manager_for(tmp_path).get(job.job_id)
    assert (
        recovered
        and recovered["state"] == "failed"
        and recovered["error_code"] == "runner_restarted"
    )
    assert json.loads(path.read_bytes()) == recovered


def test_terminal_retention(tmp_path: Path) -> None:
    manager = manager_for(tmp_path)
    ids = []
    for i in range(24):
        job_id = str(uuid4())
        ids.append(job_id)
        directory = manager.config.state_dir / "jobs" / job_id
        directory.mkdir()
        (directory / "state.json").write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "state": "succeeded",
                    "finished_at": f"2026-01-{1 + i:02d}T00:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )
    manager.recover()
    assert all(manager.get(job_id) is None for job_id in ids[:4])
    assert all(manager.get(job_id) is not None for job_id in ids[4:])
    assert len(list((manager.config.state_dir / "jobs").iterdir())) == 20


def test_scratch_restores_permissions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = replace(manager_for(tmp_path).config, agent_user="claude")
    config.agent_home.mkdir()
    (config.agent_home / ".stale").touch()
    config.agent_home.chmod(0)
    ownership = []
    monkeypatch.setattr(
        jobs.shutil, "chown", lambda path, user, group: ownership.append((path, user, group))
    )
    monkeypatch.setattr(os, "walk", lambda *args, **kwargs: [])
    jobs._wipe(config, 10002)
    assert ownership == [(config.agent_home, 10002, "claude"), (config.output_dir, 10002, "claude")]
    for directory in (config.agent_home, config.output_dir):
        assert list(directory.iterdir()) == []
        if os.name == "posix":
            assert stat.S_IMODE(directory.stat().st_mode) == 0o700


async def test_incomplete_initial_state_can_retry(tmp_path: Path) -> None:
    manager = manager_for(tmp_path)
    job = spec_for(manager)
    root = manager.config.state_dir / "jobs"
    interrupted = root / job.job_id
    interrupted.mkdir()
    (interrupted / "state.tmp").write_bytes(b'{"state"')
    manager = manager_for(tmp_path)
    (preserved,) = root.iterdir()
    assert preserved.name.startswith(".incomplete-")
    assert (preserved / "state.tmp").read_bytes() == b'{"state"'
    assert (await manager.start(job))[0] == 202
    assert (await finish(manager, job))["state"] == "succeeded"


async def test_failed_wipe_blocks_agent_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = manager_for(tmp_path)
    real_wipe = jobs._wipe
    count = 0

    def fail_after_launch(config: Config, uid: int | None) -> None:
        nonlocal count
        count += 1
        if count > 1:
            raise PermissionError("Scratch unavailable")
        real_wipe(config, uid)

    monkeypatch.setattr(jobs, "_wipe", fail_after_launch)
    first = spec_for(manager)
    await manager.start(first)
    assert (await finish(manager, first))["error_code"] == "agent_failed"
    assert (manager.config.output_dir / "Audit Deck.html").exists()
    second = spec_for(manager)
    await manager.start(second)
    state = await finish(manager, second)
    assert (
        state["error_code"] == "agent_failed" and not state["activity"] and not state["artifacts"]
    )
    monkeypatch.setattr(jobs, "_wipe", real_wipe)
    third = spec_for(manager)
    await manager.start(third)
    assert (await finish(manager, third))["state"] == "succeeded"


@pytest.mark.skipif(os.name != "posix", reason="Unix process-group supervision")
async def test_cancel_terminates_descendants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "TERMINATION_GRACE", 0.3)
    manager = manager_for(tmp_path, "child")
    job = spec_for(manager)
    await manager.start(job)
    try:
        async with asyncio.timeout(8):
            while not (tmp_path / "child-ready").exists():
                await asyncio.sleep(0.02)
        assert await manager.cancel(job.job_id)
        assert (await finish(manager, job))["state"] == "cancelled"
        (tmp_path / "release-child").touch()
        await asyncio.sleep(0.3)
        assert not (tmp_path / "survived-cancel").exists()
    finally:
        await manager.close()
