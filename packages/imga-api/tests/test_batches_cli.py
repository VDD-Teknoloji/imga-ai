"""Batch argument validation without a database or a broker."""

from unittest.mock import AsyncMock

import pytest

from imga_api.cli import batches as cli

_SCOPE = ["--tenant-slug", "private-tenant"]
_ACTOR = ["--actor-email", "operator@example.invalid"]
_CHANGE = [*_SCOPE, *_ACTOR, "--batch", "abcdef00"]


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["list"],
        ["list", "--tenant-slug", " "],
        ["remove", *_SCOPE, "--batch", "abcdef00"],
        ["remove", *_CHANGE, "--move-from", "2026-01-01"],
        ["remove", *_CHANGE, "--move-into", "12345678"],
        ["remove", *_CHANGE, "--move-from", "not-a-date", "--move-into", "12345678"],
        ["remove", *_CHANGE, "--move-from", "2026-01-01", "--move-into", "1234567"],
        ["restore", *_SCOPE, *_ACTOR, "--batch", "abcdefff%"],
        ["restore", *_SCOPE, *_ACTOR, "--batch", "1234567"],
        ["restore", *_SCOPE, *_ACTOR, "--batch", "1234-5678"],
        ["restore", *_CHANGE, "--move-from", "2026-01-01"],
        ["list", *_SCOPE, "--token", "not-for-logs"],
    ],
)
def test_invalid_arguments(
    argv: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    apply = AsyncMock()
    monkeypatch.setattr(cli, "_apply", apply)
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    output = capsys.readouterr()
    assert not output.out and "invalid_arguments" in output.err
    for value in argv[1:]:
        if value.strip() and not value.startswith("--"):
            assert value not in output.err
    apply.assert_not_called()


def test_sanitized_failure_and_conflict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_apply", AsyncMock(side_effect=RuntimeError("private details")))
    with pytest.raises(SystemExit) as exc:
        cli.main(["list", *_SCOPE])
    assert exc.value.code == 1 and capsys.readouterr().err == "batches_failed\n"
    monkeypatch.setattr(cli, "_apply", AsyncMock(return_value=3))
    with pytest.raises(SystemExit) as exc:
        cli.main(["remove", *_CHANGE])
    assert exc.value.code == 3
