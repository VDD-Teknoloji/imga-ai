import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def event(kind: str, **fields: object) -> None:
    print(json.dumps({"type": kind, **fields}), flush=True)


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--child":
        directory = Path(sys.argv[2])
        (directory / "child-ready").touch()
        for _ in range(200):
            if (directory / "release-child").exists():
                (directory / "survived-cancel").touch()
                break
            time.sleep(0.05)
        return 0
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scenario", default="ok")
    args, _ = parser.parse_known_args()
    sys.stdin.buffer.read()
    outputs: Path = args.output
    scenario: str = args.scenario
    token = os.environ["ANTHROPIC_AUTH_TOKEN"]
    env = {k: ("[redacted]" if k == "ANTHROPIC_AUTH_TOKEN" else v) for k, v in os.environ.items()}
    (outputs / "evidence.md").write_text(json.dumps(env), encoding="utf-8")
    (outputs / "gorusme_brifi.md").write_text("Brief", encoding="utf-8")
    deck = outputs / "Audit Deck.html"
    if scenario == "link":
        deck.symlink_to(outputs / "evidence.md")
    elif scenario == "big":
        with deck.open("wb") as stream:
            stream.truncate(30 * 1024 * 1024 + 1)
    elif scenario == "fallback":
        home = Path.cwd() / "audit-example"
        (home / "final").mkdir(parents=True)
        (home / "final" / "deck.html").write_text("candidate", encoding="utf-8")
        (home / "build.html").write_text("ignore this longer build", encoding="utf-8")
    elif scenario != "empty":
        deck.write_text("<html><body>Audit fixture</body></html>", encoding="utf-8")
        (outputs / "smaller.html").write_text("short", encoding="utf-8")
    print("non-json line", flush=True)
    event("unknown")
    event(
        "assistant",
        message={
            "id": "fixture-message",
            "content": [
                *({"type": "text", "text": f"step {i}"} for i in range(45)),
                {"type": "tool_use", "name": "WebSearch", "input": {"query": "example market"}},
                {"type": "text", "text": f"FAZ 4.5   preparing\n audit {token}"},
            ],
            "usage": {"input_tokens": 2, "output_tokens": 1},
        },
    )
    if scenario == "exit":
        sys.stderr.write("x" * 5200 + f" fixture failure {token}")
        return 3
    if scenario == "child":
        subprocess.run(
            [sys.executable, __file__, "--child", str(outputs.parent)],
            check=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return 0
    if scenario != "hold":
        event(
            "result",
            subtype="success",
            result="A final summary.",
            total_cost_usd=6.0 if scenario == "budget" else 0.125,
            num_turns=3,
            usage={
                "input_tokens": 12,
                "output_tokens": 9,
                "cache_read_input_tokens": 5,
                "cache_creation_input_tokens": 7,
            },
            is_error=False,
        )
    if scenario in {"budget", "hold"}:
        time.sleep(20)
    return 0


if __name__ == "__main__":
    sys.exit(main())
