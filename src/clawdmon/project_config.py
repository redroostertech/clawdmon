"""Per-project Clawdmon config (`clawdmon.json`).

Written by `clawdmon init`, read by `clawdmon run`. This is what makes a repo
hands-free: it records how to capture this project (watch a process, run an
ingest server for an embedded SDK, or accept ingested reports) and how to
diagnose.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

CONFIG_FILENAME = "clawdmon.json"

# Written when a watch-mode run command can't be inferred. The file stays valid
# so the user can edit it, but `clawdmon run` refuses to execute the sentinel
# (it would otherwise silently "succeed" by running a placeholder).
RUN_COMMAND_UNSET = "<edit clawdmon.json: set run_command>"

# capture modes
WATCH = "watch"     # wrap a process, parse its logs (nodemon-style)
SDK = "sdk"         # app embeds a capture SDK; we just run the ingest server
INGEST = "ingest"   # external pipeline (Sentry/OTel/.ips) posts to the server


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 5305


@dataclass
class ProjectConfig:
    version: str = "1"
    name: str = ""
    language: str = ""
    framework: Optional[str] = None
    plugin: str = ""
    capture_mode: str = WATCH
    run_command: Optional[str] = None        # for WATCH mode
    server: ServerConfig = field(default_factory=ServerConfig)
    llm_backend: str = "claude_code"          # diagnosis backend for this repo
    repo_path: str = "."
    notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        return d

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "ProjectConfig":
        if not isinstance(d, dict):
            raise ValueError("clawdmon.json must contain a JSON object")
        srv = d.get("server") or {}
        cfg = ProjectConfig(
            version=str(d.get("version", "1")),
            name=str(d.get("name", "")),
            language=str(d.get("language", "")),
            framework=d.get("framework"),
            plugin=str(d.get("plugin", "")),
            capture_mode=str(d.get("capture_mode", WATCH)),
            run_command=d.get("run_command"),
            server=ServerConfig(host=str(srv.get("host", "127.0.0.1")),
                                port=int(srv.get("port", 5305))),
            llm_backend=str(d.get("llm_backend", "claude_code")),
            repo_path=str(d.get("repo_path", ".")),
            notes=list(d.get("notes") or []),
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.capture_mode not in (WATCH, SDK, INGEST):
            raise ValueError(f"unknown capture_mode {self.capture_mode!r}")
        if self.capture_mode == WATCH and not self.run_command:
            raise ValueError("watch mode requires a run_command")
        if not (0 < self.server.port < 65536):
            raise ValueError(f"server.port out of range: {self.server.port}")

    def save(self, repo_path: Optional[str] = None) -> str:
        path = os.path.join(repo_path or self.repo_path, CONFIG_FILENAME)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2, sort_keys=True)
            fh.write("\n")
        return path

    @staticmethod
    def load(repo_path: str = ".") -> "ProjectConfig":
        path = repo_path
        if os.path.isdir(repo_path):
            path = os.path.join(repo_path, CONFIG_FILENAME)
        if not os.path.isfile(path):
            raise FileNotFoundError(
                f"no {CONFIG_FILENAME} found at {path} — run `clawdmon init` first"
            )
        with open(path, "r", encoding="utf-8") as fh:
            return ProjectConfig.from_dict(json.load(fh))


def config_exists(repo_path: str = ".") -> bool:
    return os.path.isfile(os.path.join(repo_path, CONFIG_FILENAME))
