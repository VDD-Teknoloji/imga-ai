import json
from dataclasses import replace

from imga_audit_runner.agent import JobSpec, StreamParser, build_command, build_env, build_prompt
from imga_audit_runner.config import Config


def test_agent_invocation_and_prompt() -> None:
    config = Config(runner_token="control-fixture")
    spec = JobSpec(
        "example-id",
        "https://example.com",
        (),
        "A\x00\r\n\u202e" + "b" * 2200,
        "quick",
        "en",
        "model",
        2.0,
        15,
    )
    prompt = build_prompt(config, spec)
    assert "Ek bağlam: A" + "b" * 1999 + "\n" in prompt
    assert "Kapsam: hızlı/özet" in prompt
    assert "Dil: English" in prompt
    assert "audit-example-com/" in prompt
    assert "Rakipler: verilmedi;" in prompt
    command = build_command(config, spec)
    assert command[:5] == ["/usr/bin/setpriv", "--reuid", "claude", "--regid", "claude"]
    assert command[-3:] == ["--disallowedTools", "Agent", "Workflow"]
    assert build_env(config, spec, "job-fixture")["ANTHROPIC_API_KEY"] == ""
    command = build_command(
        replace(
            config,
            agent_bin="fake",
            agent_user="",
            agent_disallowed_tools=(),
            agent_extra_args=("--fake",),
        ),
        spec,
    )
    assert command[:3] == ["fake", "--fake", "-p"]
    assert "--disallowedTools" not in command


def test_events_tolerate_malformed_and_unknown_data() -> None:
    parser = StreamParser("job-fixture")
    for line in (b"???", b"\xff", b"123", b'{"type":"other"}', b'{"type":"assistant","message":4}'):
        assert parser.feed(line) == []
    first = {
        "type": "assistant",
        "message": {
            "id": "m1",
            "usage": {"input_tokens": 17, "output_tokens": None},
            "content": [
                {
                    "type": "tool_use",
                    "name": "Bash",
                    "input": {"command": "python evidence.py lint job-fixture " + "x" * 200},
                },
            ],
        },
    }
    assert parser.feed(json.dumps(first).encode()) == [
        ("tool", "Bash: " + ("python evidence.py lint [redacted] " + "x" * 200)[:160])
    ]
    assert parser.phase == "Doğrulama"
    parser.feed(json.dumps(first).encode())
    assert parser.usage["input_tokens"] == 17
    assert parser.feed(
        b'{"type":"assistant","message":{"content":[{"type":"text","text":"FAZ 2     FAZ 8  job-fixture"},{"type":"tool_use","name":"Read","input":{"file_path":"deck.html"}}]}}'
    ) == [("text", "FAZ 2 FAZ 8 [redacted]"), ("tool", "Read: deck.html")]
    assert parser.phase == "Sunum ve yayın kapısı"
    result = {
        "type": "result",
        "is_error": False,
        "subtype": "success",
        "total_cost_usd": 2.5,
        "usage": {
            "input_tokens": 10,
            "output_tokens": 55,
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": 4,
        },
        "num_turns": 2,
        "result": "done job-fixture",
    }
    parser.feed(json.dumps(result).encode())
    assert parser.usage == {
        "input_tokens": 10,
        "output_tokens": 55,
        "cache_read_tokens": 3,
        "cache_write_tokens": 4,
        "turns": 2,
        "cost_usd": 2.5,
    }
    assert parser.summary == "done [redacted]"
    assert parser.subtype == "success" and not parser.is_error
    errors = parser.feed(
        b'{"type":"result","is_error":true,"subtype":"error_max_budget_usd","errors":["failed job-fixture"]}'
    )
    assert parser.is_error and parser.subtype == "error_max_budget_usd"
    assert errors == [("error", "failed [redacted]")]
