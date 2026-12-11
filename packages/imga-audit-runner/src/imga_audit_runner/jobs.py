from __future__ import annotations

import asyncio
import errno
import json
import logging
import os
import re
import secrets
import shutil
import signal
import stat
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from .agent import JobSpec, StreamParser, build_command, build_env, build_prompt
from .config import Config

logger = logging.getLogger(__name__)
MAX_ARTIFACT_BYTES = 30 * 1024 * 1024
MAX_EVENT_BYTES = 8 * 1024 * 1024
SECONDS_PER_MINUTE = 60
TERMINATION_GRACE = 10
ARTIFACTS = {"deck.html": "deck", "evidence.md": "evidence", "brief.md": "brief"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _agent_uid(config: Config) -> int | None:
    if not config.agent_user:
        return None
    if sys.platform != "win32":
        import pwd

        uid = pwd.getpwnam(config.agent_user).pw_uid
        if uid == 0:
            raise ValueError("The agent user must be unprivileged")
        return uid
    else:
        raise RuntimeError("Agent user isolation requires Linux")


def _wipe(config: Config, uid: int | None) -> None:
    for directory in (config.agent_home, config.output_dir):
        if directory.is_symlink() or directory.resolve() == Path(directory.anchor):
            raise ValueError("Invalid scratch directory")
        directory.mkdir(parents=True, exist_ok=True)
        if uid is not None:
            shutil.chown(directory, user=uid, group=config.agent_user)
        directory.chmod(0o700)
        for entry in directory.iterdir():
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    # Test mode shares the operator's UID and must only touch its configured scratch.
    if uid is None:
        return
    for shared in (Path("/tmp"), Path("/dev/shm"), Path("/dev/mqueue")):
        for parent, dirs, files in os.walk(shared, topdown=False):
            for name in (*files, *dirs):
                entry = Path(parent, name)
                info = entry.lstat()
                if info.st_uid == uid:
                    if stat.S_ISDIR(info.st_mode):
                        entry.rmdir()
                    else:
                        entry.unlink()


def _uid_pids(uid: int) -> list[int]:
    pids = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            lines = (proc / "status").read_bytes().splitlines()
        except (FileNotFoundError, ProcessLookupError):
            continue
        fields = dict(line.split(b":", 1) for line in lines if b":" in line)
        if int(fields[b"Uid"].split()[0]) == uid and fields[b"State"].split()[0] != b"Z":
            pids.append(int(proc.name))
    return pids


async def _quiesce(proc: asyncio.subprocess.Process | None, uid: int | None) -> None:
    if sys.platform == "win32":
        if proc is not None and proc.returncode is None:
            proc.kill()
            await asyncio.wait_for(proc.wait(), 10)
        return

    def send(sig: int) -> bool:
        group_exists = False
        if proc is not None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
                group_exists = True
        if uid is None:
            return group_exists
        # A shell with setsid() can escape the original process group. The single
        # dedicated UID also covers such descendants before root inspects scratch.
        pids = _uid_pids(uid)
        for pid in pids:
            with suppress(ProcessLookupError):
                os.kill(pid, sig)
        return bool(pids) or (proc is not None and proc.returncode is None)

    if send(signal.SIGTERM):
        loop = asyncio.get_running_loop()
        end = loop.time() + TERMINATION_GRACE
        while loop.time() < end:
            await asyncio.sleep(0.05)
            if not send(0):
                return
        send(signal.SIGKILL)
        if uid is not None:
            for _ in range(100):
                await asyncio.sleep(0.05)
                if not send(signal.SIGKILL):
                    return
            raise RuntimeError("Agent processes survived termination")


def _files(directory: Path, recursive: bool) -> Iterator[Path]:
    if directory.is_symlink() or not directory.is_dir():
        return
    for root, dirs, files in os.walk(directory, followlinks=False):
        if not recursive:
            dirs.clear()
        for name in files:
            yield Path(root, name)


def _file_size(path: Path, uid: int | None) -> int | None:
    info = path.lstat()
    if (
        stat.S_ISREG(info.st_mode)
        and info.st_size <= MAX_ARTIFACT_BYTES
        and (uid is None or info.st_uid == uid)
    ):
        return info.st_size
    return None


@contextmanager
def _source(root: Path, path: Path) -> Iterator[BinaryIO]:
    parts = path.relative_to(root).parts
    if sys.platform == "win32":
        # Windows test hosts lack openat/O_NOFOLLOW. Reject all reparse points.
        for entry in [path, *path.parents]:
            if entry.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError("Reparse point in artifact path")
            if entry == root:
                break
        with path.open("rb") as stream:
            yield stream
        return
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    parent = os.open(root, flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            yield stream
    finally:
        os.close(parent)


def _copy(root: Path, path: Path, dest: Path, uid: int | None) -> int | None:
    try:
        with _source(root, path) as source:
            info = os.fstat(source.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size > MAX_ARTIFACT_BYTES
                or (uid is not None and info.st_uid != uid)
            ):
                return None
            size = 0
            with dest.open("xb") as out:
                while chunk := source.read(256 * 1024):
                    size += len(chunk)
                    if size > MAX_ARTIFACT_BYTES:
                        break
                    out.write(chunk)
            if size <= MAX_ARTIFACT_BYTES:
                return size
            dest.unlink()
    except ValueError:
        return None
    except OSError as exc:
        if exc.errno not in {errno.ENOENT, errno.ELOOP, errno.ENOTDIR}:
            raise
    return None


def _filename(name: str, token: str) -> str:
    normalized = unicodedata.normalize("NFKD", name.replace(token, "redacted"))
    ascii_name = "".join(c for c in normalized if not unicodedata.combining(c))
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_name)
    if len(safe) > 120:
        suffix = Path(safe).suffix[:16]
        safe = safe[: 120 - len(suffix)] + suffix
    return safe


def _collect(config: Config, directory: Path, uid: int | None, token: str) -> list[dict[str, Any]]:
    candidates: dict[str, tuple[tuple[int, int, str], Path, Path]] = {}
    homes = [p for p in config.agent_home.glob("audit-*") if p.is_dir() and not p.is_symlink()]
    for base in (config.output_dir, *homes):
        from_outputs = base == config.output_dir
        for path in _files(base, recursive=not from_outputs):
            if path.suffix.lower() == ".html":
                name = "deck.html"
            elif path.name in {"evidence.md", "gorusme_brifi.md"} and path.parent == base:
                name = "brief.md" if path.name == "gorusme_brifi.md" else "evidence.md"
            else:
                continue
            size = _file_size(path, uid)
            if size is None:
                continue
            priority = 0 if from_outputs else (2 if path.name.lower() == "build.html" else 1)
            rank = (priority, -size, str(path))
            if name not in candidates or rank < candidates[name][0]:
                candidates[name] = (
                    rank,
                    config.output_dir if from_outputs else config.agent_home,
                    path,
                )
    result = []
    for name, kind in ARTIFACTS.items():
        if name in candidates:
            _, root, path = candidates[name]
            copied = _copy(root, path, directory / name, uid)
            if copied is not None:
                result.append(
                    dict(name=name, kind=kind, filename=_filename(path.name, token), size=copied)
                )
    return result


@dataclass
class _Run:
    spec: JobSpec
    state: dict[str, Any]
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    reason: str | None = None
    access: bool = True
    task: asyncio.Task[None] | None = None

    def halt(self, reason: str) -> None:
        if self.reason is None:
            self.reason = reason
        self.access = False
        self.stop.set()


class JobManager:
    def __init__(self, config: Config) -> None:
        self.config = config
        self._dir = config.state_dir / "jobs"
        self._uid = _agent_uid(config)
        self._states: dict[str, dict[str, Any]] = {}
        self._active: _Run | None = None
        self._lock = asyncio.Lock()
        self._closing = False

    @property
    def busy(self) -> bool:
        return self._active is not None

    @property
    def current_access(self) -> tuple[str, str] | None:
        run = self._active
        return (run.token, run.spec.model) if run is not None and run.access else None

    def _persist(self, state: dict[str, Any]) -> None:
        path = self._dir / state["job_id"] / "state.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=True, allow_nan=False), encoding="utf-8")
        tmp.replace(path)

    def recover(self) -> None:
        if self.config.state_dir.is_symlink() or self._dir.is_symlink():
            raise ValueError("State and job directories must not be symlinks")
        if self.config.state_dir.resolve() == Path(self.config.state_dir.anchor):
            raise ValueError("State requires a private subdirectory")
        self.config.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.config.state_dir.chmod(0o700)
        self._dir.mkdir(mode=0o700, exist_ok=True)
        self._dir.chmod(0o700)
        for directory in self._dir.iterdir():
            if directory.is_symlink() or not directory.is_dir():
                continue
            try:
                if str(UUID(directory.name)) != directory.name:
                    continue
            except ValueError:
                continue
            directory.chmod(0o700)
            try:
                state = json.loads((directory / "state.json").read_bytes())
                if state["job_id"] != directory.name:
                    raise ValueError("Invalid job ID in state")
                if state["state"] not in {"succeeded", "failed", "cancelled", "running"}:
                    raise ValueError("Invalid state")
                if state["state"] != "running" and not isinstance(state["finished_at"], str):
                    raise ValueError("Missing finish time")
            except FileNotFoundError:
                # No job can launch before its initial state.json replacement succeeds.
                # Preserve interrupted writes for inspection while freeing the unused ID.
                self._archive_incomplete(directory)
                continue
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"Invalid persisted state for job {directory.name}") from exc
            if state["state"] == "running":
                state.update(
                    state="failed",
                    finished_at=_now(),
                    error_code="runner_restarted",
                    error_message="Runner restarted during the job",
                )
                self._persist(state)
            self._states[directory.name] = state
        self._prune()

    @staticmethod
    def _archive_incomplete(directory: Path) -> None:
        try:
            directory.rmdir()
        except OSError as exc:
            if exc.errno not in {errno.ENOTEMPTY, errno.EEXIST}:
                raise
            directory.rename(directory.with_name(f".incomplete-{directory.name}-{uuid4().hex}"))
            logger.warning("Preserved interrupted job initialization")

    def _prune(self) -> None:
        terminal = sorted(
            (s for s in self._states.values() if s["state"] != "running"),
            key=lambda s: (s["finished_at"], s["job_id"]),
            reverse=True,
        )
        for state in terminal[20:]:
            self._remove(state["job_id"])

    def _remove(self, job_id: str) -> None:
        shutil.rmtree(self._dir / job_id)
        del self._states[job_id]

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self._states.get(job_id)

    def artifact(self, job_id: str, name: str) -> Path | None:
        state = self.get(job_id)
        if state is None or not any(item["name"] == name for item in state["artifacts"]):
            return None
        for fixed in ARTIFACTS:
            if fixed == name:
                return self._dir / job_id / fixed
        return None

    async def start(self, spec: JobSpec) -> tuple[int, dict[str, Any]]:
        async with self._lock:
            if prior := self.get(spec.job_id):
                return 200, prior
            if self.busy or self._closing:
                return 409, {"error": "busy"}
            if not (self.config.skill_dir / "SKILL.md").is_file():
                return 503, {"error": "skill_missing"}
            if not self.config.llm_api_key:
                return 503, {"error": "llm_key_missing"}
            if str(UUID(spec.job_id)) != spec.job_id:
                raise ValueError("Expected canonical UUID")
            directory = self._dir / spec.job_id
            directory.mkdir(mode=0o700)
            state: dict[str, Any] = dict(
                job_id=spec.job_id,
                state="running",
                phase=None,
                activity=[],
                started_at=_now(),
                finished_at=None,
                usage=dict(
                    input_tokens=0,
                    output_tokens=0,
                    cache_read_tokens=0,
                    cache_write_tokens=0,
                    cost_usd=0.0,
                    turns=0,
                ),
                error_code=None,
                error_message=None,
                summary=None,
                artifacts=[],
            )
            try:
                self._persist(state)
            except OSError:
                self._archive_incomplete(directory)
                raise
            self._states[spec.job_id] = state
            run = _Run(spec, state)
            self._active = run
            run.task = asyncio.create_task(self._execute(run))
            return 202, {"job_id": spec.job_id, "state": "running"}

    async def cancel(self, job_id: str) -> bool:
        async with self._lock:
            if self._active and self._active.spec.job_id == job_id:
                self._active.halt("cancelled")
            return job_id in self._states

    async def delete(self, job_id: str) -> bool:
        async with self._lock:
            if job_id not in self._states:
                return False
            if self._active and self._active.spec.job_id == job_id:
                self._active.halt("cancelled")
                if self._active.task:
                    await asyncio.shield(self._active.task)
            self._remove(job_id)
            return True

    async def close(self) -> None:
        async with self._lock:
            self._closing = True
            if self._active:
                self._active.halt("runner_restarted")
                if self._active.task:
                    await asyncio.shield(self._active.task)

    def _event(self, run: _Run, parser: StreamParser, line: bytes) -> None:
        activity = parser.feed(line)
        state = run.state
        for kind, text in activity:
            state["activity"].append({"at": _now(), "kind": kind, "text": text})
        del state["activity"][:-40]
        changed = (
            activity
            or state["usage"] != parser.usage
            or state["phase"] != parser.phase
            or state["summary"] != parser.summary
        )
        state.update(usage=parser.usage.copy(), phase=parser.phase, summary=parser.summary)
        if (
            parser.usage.get("cost_usd", 0) > run.spec.max_budget_usd
            or parser.subtype == "error_max_budget_usd"
        ):
            run.halt("budget_exceeded")
        if changed:
            self._persist(state)

    async def _stdout(self, stream: asyncio.StreamReader, run: _Run, parser: StreamParser) -> None:
        pending = bytearray()
        skipping = False
        while block := await stream.read(65536):
            for index, fragment in enumerate(block.split(b"\n")):
                if index:
                    if pending and not skipping:
                        self._event(run, parser, bytes(pending))
                    pending.clear()
                    skipping = False
                if not skipping:
                    if len(pending) + len(fragment) > MAX_EVENT_BYTES:
                        pending.clear()
                        skipping = True
                    else:
                        pending.extend(fragment)
        if pending and not skipping:
            self._event(run, parser, bytes(pending))

    async def _execute(self, run: _Run) -> None:
        config, state = self.config, run.state
        proc: asyncio.subprocess.Process | None = None
        parser = StreamParser(run.token)
        tail = bytearray()
        io_tasks: list[asyncio.Task[None]] = []
        message: str | None = None
        deadline = asyncio.get_running_loop().time() + SECONDS_PER_MINUTE * min(
            max(run.spec.max_minutes, 5), config.max_minutes_cap
        )
        try:
            await _quiesce(None, self._uid)
            await asyncio.to_thread(_wipe, config, self._uid)
            if asyncio.get_running_loop().time() >= deadline:
                run.halt("timeout")
            if not run.stop.is_set():
                proc = await asyncio.create_subprocess_exec(
                    *build_command(config, run.spec),
                    cwd=config.agent_home,
                    env=build_env(config, run.spec, run.token),
                    start_new_session=os.name == "posix",
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                assert (
                    proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
                )
                io_tasks = [
                    asyncio.create_task(_stdin(proc.stdin, build_prompt(config, run.spec))),
                    asyncio.create_task(self._stdout(proc.stdout, run, parser)),
                    asyncio.create_task(_stderr(proc.stderr, tail)),
                ]
                # Process.wait() can wait for pipes inherited by a detached child.
                # Observe the main child's exit independently before draining pipes.
                while proc.returncode is None and not run.stop.is_set():
                    for task in io_tasks:
                        if task.done():
                            task.result()
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        run.halt("timeout")
                        break
                    try:
                        await asyncio.wait_for(run.stop.wait(), min(0.1, remaining))
                    except TimeoutError:
                        pass
        except Exception as exc:
            run.halt("agent_failed")
            message = f"Could not run agent ({type(exc).__name__})"
        finally:
            run.access = False
            try:
                await _quiesce(proc, self._uid)
                try:
                    if proc is not None:
                        await asyncio.wait_for(proc.wait(), 10)
                        await asyncio.wait_for(asyncio.gather(*io_tasks), 10)
                        state["artifacts"] = await asyncio.to_thread(
                            _collect, config, self._dir / run.spec.job_id, self._uid, run.token
                        )
                finally:
                    await asyncio.to_thread(_wipe, config, self._uid)
            except Exception as exc:
                run.halt("agent_failed")
                message = f"Could not finish agent cleanup ({type(exc).__name__})"
            finally:
                for task in io_tasks:
                    task.cancel()
                await asyncio.gather(*io_tasks, return_exceptions=True)
            reason = run.reason
            if reason is None:
                if proc is None or proc.returncode != 0 or parser.is_error:
                    reason = "agent_failed"
                elif not any(a["name"] == "deck.html" for a in state["artifacts"]):
                    reason = "no_output"
            if reason == "agent_failed" and not message:
                message = tail.decode("utf-8", "replace").replace(run.token, "[redacted]")[-500:]
                message = message.strip() or parser.summary or "Agent failed"
            elif reason and not message:
                message = {
                    "no_output": "No HTML deck was produced",
                    "timeout": "Wall time limit exceeded",
                    "budget_exceeded": "Job budget exceeded",
                    "cancelled": "Job cancelled",
                    "runner_restarted": "Runner stopped during the job",
                }.get(reason)
            state.update(
                state="cancelled"
                if reason == "cancelled"
                else ("failed" if reason else "succeeded"),
                error_code=reason,
                error_message=message[:500] if message else None,
                finished_at=_now(),
            )
            self._persist(state)
            self._active = None
            self._prune()


async def _stdin(stream: asyncio.StreamWriter, prompt: str) -> None:
    try:
        stream.write(prompt.encode("utf-8"))
        await stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        stream.close()


async def _stderr(stream: asyncio.StreamReader, tail: bytearray) -> None:
    while chunk := await stream.read(4096):
        tail.extend(chunk)
        del tail[:-4096]
