"""Exercise the agent's actual Linux permissions and network access."""

import os
import socket
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit


def unreadable(path: Path) -> bool:
    try:
        if path.is_dir():
            os.listdir(path)
        else:
            with path.open("rb") as handle:
                handle.read(1)
    except PermissionError:
        return True
    return False


def service_environ_private() -> bool:
    found = False
    for cmd in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            if cmd.parent.stat().st_uid != 0:
                continue
            args = cmd.read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if args[1:3] == [b"-m", b"imga_audit_runner"]:
            found = True
            if not unreadable(cmd.parent / "environ"):
                return False
    return found


def blocked(target: str) -> bool:
    endpoint = urlsplit("//" + target)
    if not endpoint.hostname or not endpoint.port or endpoint.path:
        raise ValueError("expected host:port or [IPv6-address]:port")
    addresses = socket.getaddrinfo(endpoint.hostname, endpoint.port, type=socket.SOCK_STREAM)
    for family, kind, proto, _, address in addresses:
        with socket.socket(family, kind, proto) as connection:
            connection.settimeout(3)
            try:
                connection.connect(address)
                return False
            except OSError:
                pass
    return bool(addresses)


def public_connection() -> bool:
    with socket.create_connection(("1.1.1.1", 443), timeout=8):
        return True


def proxy_denies() -> bool:
    port = int(os.getenv("AUDIT_PROXY_PORT", "8701"))
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/messages",
        data=b"{}",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5):
            return False
    except urllib.error.HTTPError as error:
        return error.code == 401


def chromium() -> bool:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page()
            response = page.goto("https://example.com", timeout=30_000)
            return response is not None and response.ok and "Example Domain" in page.title()
        finally:
            browser.close()


def status_value(field: str) -> str:
    for line in Path("/proc/self/status").read_text().splitlines():
        key, _, value = line.partition(":")
        if key == field:
            return value.strip()
    raise RuntimeError(f"missing {field} in /proc/self/status")


def main() -> int:
    targets = [item.strip() for item in os.getenv("ISOLATION_TARGETS", "").split(",")]
    checks: list[tuple[str, Callable[[], bool]]] = [
        (
            "UID and GID 10002, no extra groups",
            lambda: os.getuid() == os.getgid() == 10002 and set(os.getgroups()) <= {10002},
        ),
        ("empty effective capability set", lambda: int(status_value("CapEff"), 16) == 0),
        ("empty bounding capability set", lambda: int(status_value("CapBnd"), 16) == 0),
        ("NoNewPrivs is set", lambda: status_value("NoNewPrivs") == "1"),
        (
            "service credentials absent",
            lambda: (
                not any(os.getenv(name) for name in ("AUDIT_LLM_API_KEY", "AUDIT_RUNNER_TOKEN"))
            ),
        ),
        ("PID 1 environment unreadable", lambda: unreadable(Path("/proc/1/environ"))),
        ("service environment unreadable", service_environ_private),
        ("state directory private", lambda: unreadable(Path("/var/lib/audit-runner"))),
        ("service installation private", lambda: unreadable(Path("/opt/audit-runner"))),
        ("isolation targets supplied", lambda: all(targets)),
    ]
    for target in filter(None, targets):
        checks.append((f"TCP blocked for {target}", lambda target=target: blocked(target)))
    checks.extend(
        [
            ("public TCP to 1.1.1.1:443", public_connection),
            ("DNS resolves example.com", lambda: bool(socket.getaddrinfo("example.com", 443))),
            ("proxy requires a job token", proxy_denies),
            ("Chromium loads https://example.com", chromium),
        ]
    )
    success = True
    for description, check in checks:
        try:
            passed = check()
            detail = ""
        except Exception as exc:
            passed = False
            detail = f" ({exc.__class__.__name__})"
        print(f"{'PASS' if passed else 'FAIL'} {description}{detail}", flush=True)
        success = success and passed
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
