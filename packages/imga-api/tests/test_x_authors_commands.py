"""X author argument and dispatch contracts, without database or broker access."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.cli import x_authors as cli
from imga_api.services import x_authors
from imga_api.workers import x_backfill

_TARGET = ["--tenant-slug", "tenant-01"]
_AUTHOR = [*_TARGET, "--handle", "@Test_01"]
_ACTOR = ["--actor-email", "operator@example.invalid"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["status"],
        ["list", *_TARGET],
        ["list", *_TARGET, "--handle", "bad-handle"],
        ["list", *_TARGET, "--handle", "a" * 65],
        ["hide", *_AUTHOR, *_ACTOR],
        ["hide", *_AUTHOR, *_ACTOR, "--expected-count", "-1"],
        ["hide", *_AUTHOR, "--expected-count", "0"],
        ["restore", *_AUTHOR],
        ["restore", *_AUTHOR, *_ACTOR, "--expected-count", "1"],
        ["dedupe", *_TARGET],
        ["dedupe", *_TARGET, "--apply"],
        ["dedupe", *_AUTHOR, *_ACTOR],
        ["dedupe", *_TARGET, *_ACTOR, "--apply", "do-not-echo"],
        ["repair-text", *_TARGET],
        ["repair-text", *_TARGET, "--apply"],
        ["repair-text", *_AUTHOR, *_ACTOR],
        ["repair-text", *_TARGET, *_ACTOR, "--apply", "do-not-echo"],
        ["backfill", *_TARGET, "--token", "do-not-echo"],
    ],
)
def test_usage_errors_do_not_open_a_session_or_echo_values(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    apply = AsyncMock()
    monkeypatch.setattr(cli, "_apply", apply)
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert "do-not-echo" not in capsys.readouterr().err
    apply.assert_not_called()


@pytest.mark.parametrize("result", [1, 3])
def test_exit_code_propagates(result: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_apply", AsyncMock(return_value=result))
    with pytest.raises(SystemExit) as exc:
        cli.main(["hide", *_AUTHOR, *_ACTOR, "--expected-count", "0"])
    assert exc.value.code == result


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Mock:
    db = Mock(spec=AsyncSession)
    db.scalar.return_value = uuid4()
    db.begin.return_value = AsyncMock()
    monkeypatch.setattr(x_authors, "lock_x_reviews", AsyncMock())
    monkeypatch.setattr(x_authors, "record_run", AsyncMock())
    monkeypatch.setattr(x_authors, "latest_run", AsyncMock(return_value=None))
    return db


async def test_queued_backfill_and_wait(
    session: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = AsyncMock()
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr(cli.asyncio, "sleep", AsyncMock())
    job_id = uuid4()
    monkeypatch.setattr(x_authors, "uuid4", lambda: job_id)
    tenant_id = session.scalar.return_value
    run = x_backfill.BackfillRun(
        job_id=job_id, status="running", checked=1, resolved=1, updated_at=datetime.now(UTC)
    )
    done = run.model_copy(update={"status": "completed", "checked": 2, "unavailable": 1})
    progress = AsyncMock(side_effect=[run, done])
    monkeypatch.setattr(x_backfill, "latest_run", progress)
    args = cli.build_parser().parse_args(["backfill", *_TARGET, "--retry-unresolved", "--wait"])
    assert await cli.execute(session, args) == 0
    pool.enqueue_job.assert_awaited_once_with(
        "process_x_backfill_task",
        str(job_id),
        str(tenant_id),
        None,
        True,
        _job_id=f"x-backfill:{job_id}",
        _queue_name="imga-batch",
    )
    pool.aclose.assert_awaited_once()
    assert progress.await_args_list == [call(session, tenant_id, job_id=job_id)] * 2
    output = capsys.readouterr().out.splitlines()
    assert output[0] == f"job_id={job_id}"
    assert "status=running checked=1" in output[1]
    assert "status=completed checked=2" in output[2] and "unavailable=1" in output[2]


async def test_active_run_is_reused(
    session: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pool = AsyncMock()
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=pool))
    run = x_backfill.BackfillRun(job_id=uuid4(), status="running", updated_at=datetime.now(UTC))
    monkeypatch.setattr(x_authors, "latest_run", AsyncMock(return_value=run))
    args = cli.build_parser().parse_args(["backfill", *_TARGET])
    assert await cli.execute(session, args) == 0
    assert f"job_id={run.job_id}" in capsys.readouterr().out
    pool.enqueue_job.assert_not_awaited()


async def test_fallback_finishes_without_wait(
    session: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=None))
    local = AsyncMock()
    monkeypatch.setattr(cli, "_run_local", local)
    args = cli.build_parser().parse_args(["backfill", *_TARGET])
    assert await cli.execute(session, args) == 0
    local.assert_awaited_once()
    job_id, tenant_id, retry = local.await_args.args
    assert tenant_id == session.scalar.return_value and retry is False
    assert f"job_id={job_id}" in capsys.readouterr().out


async def test_worker_accepts_shell_dispatch_without_impersonating_a_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = AsyncMock()
    monkeypatch.setattr(x_backfill, "process_x_backfill", worker)
    job_id, tenant_id, context = uuid4(), uuid4(), object()
    await x_backfill.process_x_backfill_task(
        {"worker_context": context}, str(job_id), str(tenant_id), None, True
    )
    worker.assert_awaited_once_with(job_id, tenant_id, None, True, context)
