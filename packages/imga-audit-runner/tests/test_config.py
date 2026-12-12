from dataclasses import FrozenInstanceError

import pytest

from imga_audit_runner.config import Config


@pytest.fixture
def env(tmp_path):
    return {
        "AUDIT_RUNNER_TOKEN": "control-fixture",
        "AUDIT_LLM_API_KEY": "gateway-fixture",
        "AUDIT_AGENT_HOME": str(tmp_path / "home"),
        "AUDIT_OUTPUT_DIR": str(tmp_path / "outputs"),
        "AUDIT_STATE_DIR": str(tmp_path / "state"),
        "AUDIT_SKILL_DIR": str(tmp_path / "skill"),
    }


def test_env_defaults_and_overrides(env):
    config = Config.from_env(env)
    assert (config.control_port, config.proxy_port) == (8700, 8701)
    assert config.agent_disallowed_tools == ("Agent", "Workflow")
    assert env["AUDIT_LLM_API_KEY"] not in repr(config) and env["AUDIT_RUNNER_TOKEN"] not in repr(
        config
    )
    with pytest.raises(FrozenInstanceError):
        config.control_port = 1
    changed = Config.from_env(
        env
        | {
            "AUDIT_AGENT_USER": "",
            "AUDIT_AGENT_EXTRA_ARGS": '["with spaces", "--fake"]',
            "AUDIT_ALLOWED_MODELS": "one, two",
            "AUDIT_AGENT_DISALLOWED_TOOLS": "",
        }
    )
    assert changed.agent_user == "" and changed.agent_extra_args == ("with spaces", "--fake")
    assert changed.allowed_models == ("one", "two") and changed.agent_disallowed_tools == ()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("AUDIT_RUNNER_TOKEN", ""),
        ("AUDIT_AGENT_EXTRA_ARGS", '"not-an-array"'),
        ("AUDIT_MAX_MINUTES_CAP", "4"),
        ("AUDIT_MAX_BUDGET_USD_CAP", "inf"),
        ("AUDIT_PROXY_PORT", "8700"),
        ("AUDIT_MAX_OUTPUT_TOKENS", "0"),
        ("AUDIT_LLM_AUTH", "basic"),
    ],
)
def test_invalid_configuration(env, key, value):
    with pytest.raises(ValueError):
        Config.from_env(env | {key: value})


def test_scratch_cannot_overlap_state(env):
    with pytest.raises(ValueError, match="separate"):
        Config.from_env(env | {"AUDIT_STATE_DIR": env["AUDIT_OUTPUT_DIR"]})
