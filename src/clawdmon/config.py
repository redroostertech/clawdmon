"""Configuration and tier model.

Config resolves from (lowest -> highest precedence): built-in defaults, a JSON
config file, then environment variables (CLAWDMON_*). No third-party deps.

Tiers:
  free  -> capture + dedup + diagnosis + markdown report (observability only)
  pro   -> everything in free + the autonomous fix pipeline (ticket/worktree/PR)
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

TIER_FREE = "free"
TIER_PRO = "pro"
_TIERS = (TIER_FREE, TIER_PRO)


@dataclass
class Config:
    tier: str = TIER_FREE

    # Storage
    data_dir: str = ".clawdmon"
    reports_dir: str = ".clawdmon/reports"

    # Dedup
    cooldown_seconds: float = 3600.0

    # LLM
    # mock | openai | anthropic | claude_code | codex | cli
    llm_backend: str = "mock"
    llm_model: str = ""
    llm_base_url: str = ""     # e.g. lana-proxy at http://localhost:5304/v1
    llm_api_key: str = ""
    llm_timeout: float = 60.0
    llm_cli_command: str = ""  # command template for the `cli` backend

    # Server
    host: str = "127.0.0.1"
    port: int = 5305

    # Pro pipeline
    repo_path: str = "."
    auto_fix: bool = False           # if False, pipeline stops at "diagnosed ticket"
    auto_open_pr: bool = False       # open a PR (never auto-merge regardless)
    test_command: str = ""           # e.g. "pytest -q" / "npm test"
    jira_backend: str = "file"       # file | jira
    jira_base_url: str = ""
    jira_project: str = ""
    jira_token: str = ""

    extra: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if self.tier not in _TIERS:
            raise ValueError(f"tier must be one of {_TIERS}, got {self.tier!r}")
        if self.llm_backend not in (
            "mock", "openai", "anthropic", "claude_code", "claude-code",
            "codex", "cli",
        ):
            raise ValueError(f"unknown llm_backend {self.llm_backend!r}")
        if self.llm_backend == "cli" and not self.llm_cli_command:
            raise ValueError("llm_backend='cli' requires llm_cli_command")
        if not (0 < self.port < 65536):
            raise ValueError(f"port out of range: {self.port}")
        if self.cooldown_seconds < 0:
            raise ValueError("cooldown_seconds must be >= 0")

    def is_pro(self) -> bool:
        return self.tier == TIER_PRO

    @staticmethod
    def load(path: Optional[str] = None, env: Optional[Dict[str, str]] = None) -> "Config":
        env = os.environ if env is None else env
        cfg = Config()

        path = path or env.get("CLAWDMON_CONFIG")
        if path and os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                file_data = json.load(fh)
            if not isinstance(file_data, dict):
                raise ValueError("config file must contain a JSON object")
            _apply(cfg, file_data)

        _apply(cfg, _from_env(env))
        cfg.validate()
        return cfg


def _from_env(env: Dict[str, str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    mapping = {
        "CLAWDMON_TIER": "tier",
        "CLAWDMON_DATA_DIR": "data_dir",
        "CLAWDMON_REPORTS_DIR": "reports_dir",
        "CLAWDMON_COOLDOWN_SECONDS": ("cooldown_seconds", float),
        "CLAWDMON_LLM_BACKEND": "llm_backend",
        "CLAWDMON_LLM_MODEL": "llm_model",
        "CLAWDMON_LLM_BASE_URL": "llm_base_url",
        "CLAWDMON_LLM_API_KEY": "llm_api_key",
        "CLAWDMON_LLM_TIMEOUT": ("llm_timeout", float),
        "CLAWDMON_LLM_CLI_COMMAND": "llm_cli_command",
        "CLAWDMON_HOST": "host",
        "CLAWDMON_PORT": ("port", int),
        "CLAWDMON_REPO_PATH": "repo_path",
        "CLAWDMON_AUTO_FIX": ("auto_fix", _as_bool),
        "CLAWDMON_AUTO_OPEN_PR": ("auto_open_pr", _as_bool),
        "CLAWDMON_TEST_COMMAND": "test_command",
        "CLAWDMON_JIRA_BACKEND": "jira_backend",
        "CLAWDMON_JIRA_BASE_URL": "jira_base_url",
        "CLAWDMON_JIRA_PROJECT": "jira_project",
        "CLAWDMON_JIRA_TOKEN": "jira_token",
    }
    for envk, target in mapping.items():
        if envk not in env or env[envk] == "":
            continue
        raw = env[envk]
        if isinstance(target, tuple):
            key, conv = target
            out[key] = conv(raw)
        else:
            out[target] = raw
    return out


def _apply(cfg: Config, data: Dict[str, Any]) -> None:
    for k, v in data.items():
        if hasattr(cfg, k) and k != "extra":
            setattr(cfg, k, v)
        else:
            cfg.extra[k] = v


def _as_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")
