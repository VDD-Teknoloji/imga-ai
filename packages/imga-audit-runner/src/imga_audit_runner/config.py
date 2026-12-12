import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODELS = "anthropic/claude-sonnet-5.5,anthropic/claude-opus-5.5"


@dataclass(frozen=True, slots=True)
class Config:
    runner_token: str = field(repr=False)
    llm_api_key: str = field(default="", repr=False)
    llm_base_url: str = "https://openrouter.ai/api"
    llm_auth: str = "bearer"
    allowed_models: tuple[str, ...] = tuple(DEFAULT_MODELS.split(","))
    small_model: str = "anthropic/claude-haiku-5.5"
    max_output_tokens: int = 32000
    max_minutes_cap: int = 120
    max_budget_usd_cap: float = 25.0
    proxy_max_body_mb: int = 40
    skill_dir: Path = Path("/opt/audit-skill")
    state_dir: Path = Path("/var/lib/audit-runner")
    agent_bin: str = "claude"
    agent_extra_args: tuple[str, ...] = ()
    agent_user: str = "claude"
    agent_home: Path = Path("/home/claude")
    output_dir: Path = Path("/mnt/user-data/outputs")
    agent_disallowed_tools: tuple[str, ...] = ("Agent", "Workflow")
    control_port: int = 8700
    proxy_port: int = 8701

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if environ is None else environ
        token = env.get("AUDIT_RUNNER_TOKEN", "")
        if not token.strip():
            raise ValueError("AUDIT_RUNNER_TOKEN is required")
        extra_args = json.loads(env.get("AUDIT_AGENT_EXTRA_ARGS", "[]"))
        if not isinstance(extra_args, list) or not all(isinstance(a, str) for a in extra_args):
            raise ValueError("AUDIT_AGENT_EXTRA_ARGS must be a JSON array of strings")

        def items(key: str, default: str) -> tuple[str, ...]:
            return tuple(s.strip() for s in env.get(key, default).split(",") if s.strip())

        def directory(key: str, default: str) -> Path:
            path = Path(env.get(key, default))
            if not path.is_absolute() or path == Path(path.anchor):
                raise ValueError(f"{key} must be an absolute subdirectory")
            return path

        config = cls(
            runner_token=token,
            llm_api_key=env.get("AUDIT_LLM_API_KEY", ""),
            llm_base_url=env.get("AUDIT_LLM_BASE_URL", "https://openrouter.ai/api").rstrip("/"),
            llm_auth=env.get("AUDIT_LLM_AUTH", "bearer").strip().lower(),
            allowed_models=items("AUDIT_ALLOWED_MODELS", DEFAULT_MODELS),
            small_model=env.get("AUDIT_SMALL_MODEL", "anthropic/claude-haiku-5.5"),
            max_output_tokens=int(env.get("AUDIT_MAX_OUTPUT_TOKENS", "32000")),
            max_minutes_cap=int(env.get("AUDIT_MAX_MINUTES_CAP", "120")),
            max_budget_usd_cap=float(env.get("AUDIT_MAX_BUDGET_USD_CAP", "25")),
            proxy_max_body_mb=int(env.get("AUDIT_PROXY_MAX_BODY_MB", "40")),
            skill_dir=directory("AUDIT_SKILL_DIR", "/opt/audit-skill"),
            state_dir=directory("AUDIT_STATE_DIR", "/var/lib/audit-runner"),
            agent_bin=env.get("AUDIT_AGENT_BIN", "claude"),
            agent_extra_args=tuple(extra_args),
            agent_user=env.get("AUDIT_AGENT_USER", "claude"),
            agent_home=directory("AUDIT_AGENT_HOME", "/home/claude"),
            output_dir=directory("AUDIT_OUTPUT_DIR", "/mnt/user-data/outputs"),
            agent_disallowed_tools=items("AUDIT_AGENT_DISALLOWED_TOOLS", "Agent,Workflow"),
            control_port=int(env.get("AUDIT_CONTROL_PORT", "8700")),
            proxy_port=int(env.get("AUDIT_PROXY_PORT", "8701")),
        )
        if (
            config.max_minutes_cap < 5
            or min(config.max_output_tokens, config.proxy_max_body_mb) < 1
        ):
            raise ValueError("Invalid time, output token, or proxy body limit")
        if config.llm_auth not in {"bearer", "x-api-key"}:
            raise ValueError("AUDIT_LLM_AUTH must be bearer or x-api-key")
        if not math.isfinite(config.max_budget_usd_cap) or config.max_budget_usd_cap <= 0:
            raise ValueError("AUDIT_MAX_BUDGET_USD_CAP must be positive and finite")
        if (
            config.proxy_port == config.control_port
            or not 0 < config.proxy_port <= 65535
            or not 0 < config.control_port <= 65535
        ):
            raise ValueError("Invalid or overlapping listener ports")
        paths = [
            p.resolve()
            for p in (config.agent_home, config.output_dir, config.state_dir, config.skill_dir)
        ]
        if any(
            a == b or a in b.parents or b in a.parents
            for i, a in enumerate(paths)
            for b in paths[i + 1 :]
        ):
            raise ValueError("Scratch, state and skill directories must be separate")
        return config
