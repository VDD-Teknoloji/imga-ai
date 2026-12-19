"""Re-analysis shell contracts without a database, broker or model."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from uuid import UUID, uuid4

import pytest
from imga_db.models import AnalyzeBatchJob, AuditLog, BatchJobStatus, DecisionAuditLog
from sqlalchemy.ext.asyncio import AsyncSession

from imga_api.cli import reanalyze as cli

_TARGET = ["--tenant-slug", "tenant-01"]
_ACTOR = ["--actor-email", "operator@example.invalid"]
_START = ["start", *_TARGET, *_ACTOR]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["do-not-echo"],
        ["status"],
        ["summary", "--tenant-slug", " "],
        ["start", *_ACTOR],
        ["start", *_TARGET],
        ["start", *_TARGET, "--actor-email", " "],
        ["start", *_TARGET, "--actor", "do-not-echo"],
        ["summary", *_TARGET, *_ACTOR],
        ["status", *_TARGET, "--wait"],
        [*_START, "--token", "do-not-echo"],
        [*_START, "--wait=do-not-echo"],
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
    output = capsys.readouterr()
    assert not output.out and output.err.endswith("invalid_arguments\n")
    assert "do-not-echo" not in output.err and _ACTOR[1] not in output.err
    apply.assert_not_called()


@pytest.mark.parametrize("code", [1, 3])
def test_exit_code_propagates(code: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_apply", AsyncMock(return_value=code))
    with pytest.raises(SystemExit) as exc:
        cli.main(_START)
    assert exc.value.code == code


def test_operational_errors_are_sanitized(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_apply", AsyncMock(side_effect=RuntimeError("do-not-echo")))
    with pytest.raises(SystemExit) as exc:
        cli.main(_START)
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert not output.out and output.err == "reanalyze_failed\n"


@pytest.fixture
def session() -> Mock:
    db = Mock(spec=AsyncSession)
    db.begin.return_value = AsyncMock()
    db.in_transaction.return_value = True
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one.return_value = 5
    db.scalar.side_effect = [uuid4(), uuid4(), None]  # Kurum, actor, no active job.

    def assign_id(row: object) -> None:
        if isinstance(row, AnalyzeBatchJob):
            row.id = uuid4()

    db.add.side_effect = assign_id
    return db


@pytest.mark.parametrize(
    ("lookups", "code", "reason"),
    [
        ([None], 1, "tenant_not_found"),
        ([uuid4(), None], 1, "admin_required"),
        ([uuid4(), uuid4(), uuid4()], 3, "already_running"),
        ([uuid4(), uuid4(), None], 1, "no_candidates"),
    ],
)
async def test_rejections_do_not_write_or_dispatch(
    session: Mock,
    lookups: list[UUID | None],
    code: int,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    session.scalar.side_effect = lookups
    session.execute.return_value.scalar_one.return_value = 0
    pool = AsyncMock()
    monkeypatch.setattr(cli, "_pool", pool)
    assert await cli.execute(session, cli.build_parser().parse_args(_START)) == code
    session.add.assert_not_called()
    pool.assert_not_awaited()
    assert capsys.readouterr().err.strip() == reason


async def test_queue_and_wait_only_print_progress_changes(
    session: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from imga_api.services import reanalysis_service as service

    tenant, actor = uuid4(), uuid4()
    session.scalar.side_effect = [tenant, actor, None]
    pool = AsyncMock()
    pool.enqueue_job.return_value = SimpleNamespace(job_id="worker-id")
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=pool))
    monkeypatch.setattr("imga_api.cli.reanalyze.asyncio.sleep", AsyncMock())
    steps = iter([(0, 0), (0, 0), (2, 0), (2, 1), (5, 1)])

    async def progress(db: AsyncSession, tid: UUID, *, job_id: UUID) -> service.RunProgress:
        processed, failed = next(steps)
        state = BatchJobStatus.COMPLETED if processed == 5 else BatchJobStatus.PROCESSING
        return service.RunProgress(job_id, state, processed, 5, failed)

    latest = AsyncMock(side_effect=progress)
    monkeypatch.setattr(service, "latest_run", latest)
    args = cli.build_parser().parse_args([*_START, "--wait"])
    assert await cli.execute(session, args) == 0
    job, event, decision = [c.args[0] for c in session.add.call_args_list]
    assert isinstance(job, AnalyzeBatchJob)
    assert job.tenant_id == tenant and job.triggered_by_user_id == actor
    assert job.file_path == "reanalysis:all" and job.total_rows == 5
    assert isinstance(event, AuditLog) and event.action == "batch.created"
    assert isinstance(decision, DecisionAuditLog) and decision.payload == {
        "scope": "all",
        "row_count": 5,
    }
    assert decision.actor_user_id == event.actor_user_id == actor
    pool.enqueue_job.assert_awaited_once_with(
        "process_reanalysis_task",
        str(job.id),
        str(tenant),
        _job_id=f"reanalyze:{job.id}",
        _queue_name="imga-batch",
    )
    pool.aclose.assert_awaited_once()
    assert latest.await_args_list == [call(session, tenant, job_id=job.id)] * 5
    prefix = f"job_id={job.id}"
    assert capsys.readouterr().out.splitlines() == [
        prefix,
        f"{prefix} status=processing processed=0 total=5 failed=0",
        f"{prefix} status=processing processed=2 total=5 failed=0",
        f"{prefix} status=processing processed=2 total=5 failed=1",
        f"{prefix} status=completed processed=5 total=5 failed=1",
    ]


@pytest.mark.parametrize("failure", [None, "failed", "cancelled", "missing"])
async def test_wait_exit_code(
    session: Mock, failure: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from imga_api.services import reanalysis_service as service

    run = None
    if failure != "missing":
        run = service.RunProgress(uuid4(), BatchJobStatus(failure or "completed"), 1, 5, 0)
    monkeypatch.setattr(service, "latest_run", AsyncMock(return_value=run))
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=AsyncMock()))
    args = cli.build_parser().parse_args([*_START, "--wait"])
    assert await cli.execute(session, args) == int(failure is not None)


@pytest.mark.parametrize("broker_error", [True, False])
@pytest.mark.parametrize("failed", [True, False])
async def test_fallback_finishes_without_wait_and_checks_stored_outcome(
    session: Mock,
    broker_error: bool,
    failed: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from imga_api.services import reanalysis_service as service

    pool = AsyncMock() if broker_error else None
    if pool is not None:
        pool.enqueue_job.side_effect = RuntimeError("do-not-echo")
    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=pool))
    local = AsyncMock()
    monkeypatch.setattr(cli, "_run_local", local)
    state = BatchJobStatus.FAILED if failed else BatchJobStatus.COMPLETED
    latest = AsyncMock(return_value=service.RunProgress(uuid4(), state, 5, 5, 0))
    monkeypatch.setattr(service, "latest_run", latest)
    assert await cli.execute(session, cli.build_parser().parse_args(_START)) == int(failed)
    job = session.add.call_args_list[0].args[0]
    local.assert_awaited_once_with(job.id)
    latest.assert_awaited_once_with(session, job.tenant_id, job_id=job.id)
    output = capsys.readouterr()
    assert output.out == f"job_id={job.id}\n"
    assert "do-not-echo" not in output.err
    if pool is not None:
        pool.aclose.assert_awaited_once()


async def test_status_and_summary_only_print_codes_and_counters(
    session: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from imga_api.services import reanalysis_service as service

    pool = AsyncMock()
    monkeypatch.setattr(cli, "_pool", pool)
    tid, job_id = uuid4(), uuid4()
    session.scalar.side_effect = [tid] * 3
    status = cli.build_parser().parse_args(["status", *_TARGET])
    row = SimpleNamespace(
        id=job_id,
        status="failed",
        processed_rows=3,
        total_rows=5,
        failed_rows=1,
        last_error="do-not-echo",
    )
    session.execute.return_value.one_or_none.side_effect = [None, row]
    assert await cli.execute(session, status) == 0
    assert capsys.readouterr().out == "status=none\n"
    assert await cli.execute(session, status) == 1
    assert capsys.readouterr().out == (
        f"job_id={job_id} status=failed processed=3 total=5 failed=1\n"
    )
    counts = service.ReviewCounts({"kargo": 5, "bad\n\x1b[0mdo-not-echo": 1}, 1, 2, 0)
    monkeypatch.setattr(service, "summary", AsyncMock(return_value=counts))
    assert await cli.execute(session, cli.build_parser().parse_args(["summary", *_TARGET])) == 0
    assert capsys.readouterr().out.splitlines() == [
        "category=kargo count=5",
        "category=invalid_code count=1",
        "employee=1",
        "question=2",
        "musteri_hizmetleri.general_other=0",
    ]
    session.add.assert_not_called()
    pool.assert_not_awaited()


async def test_local_startup_failure_releases_the_run(
    session: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from imga_api.services import reanalysis_service as service

    monkeypatch.setattr(cli, "_pool", AsyncMock(return_value=None))
    monkeypatch.setattr(cli, "_run_local", AsyncMock(side_effect=RuntimeError("do-not-echo")))
    fail = AsyncMock()
    monkeypatch.setattr(service, "fail_dispatch", fail)
    with pytest.raises(ExceptionGroup):
        await cli.execute(session, cli.build_parser().parse_args(_START))
    job = session.add.call_args_list[0].args[0]
    fail.assert_awaited_once_with(session, job.tenant_id, job.id)
