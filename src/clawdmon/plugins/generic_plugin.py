"""Generic process plugin — fallback watch mode for runnable projects.

Covers languages without a dedicated plugin (Go, Rust, Ruby, Java/Gradle, a
Makefile target, or a Dockerfile/Procfile). Low confidence by design so a
dedicated plugin always wins; relies on a known run command (from a manifest or
the AI profile).
"""
from __future__ import annotations

import os
from typing import Optional, Tuple

from ..project_config import RUN_COMMAND_UNSET, WATCH, ProjectConfig, ServerConfig
from .base import ConfigureResult, Detection, Plugin, ProjectProfile, exists

# (signal file, language, run command)
_KNOWN: list = [
    ("go.mod", "go", "go run ."),
    ("Cargo.toml", "rust", "cargo run"),
    ("Gemfile", "ruby", "ruby main.rb"),
    ("pom.xml", "java", "mvn exec:java"),
    ("build.gradle", "java", "./gradlew run"),
    ("Procfile", "procfile", None),
    ("Makefile", "make", None),
]


class GenericProcessPlugin(Plugin):
    name = "generic-process"
    capture_mode = WATCH

    def detect(self, repo: str) -> Optional[Detection]:
        lang, run_command, signal = self._match(repo)
        if signal is None:
            return None
        return Detection(
            plugin=self.name, language=lang, confidence=0.4,
            signals=[signal],
            hints={"run_command": run_command},
        )

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        lang, run_command, _ = self._match(repo)
        run_command = profile.merged_run_command(run_command)
        notes = ["Generic watch mode: wraps the command and captures error/stack "
                 "lines from its output."]
        manual: list = []
        if not run_command:
            manual.append("Couldn't infer how to start this project. Set "
                          "\"run_command\" in clawdmon.json to your launch "
                          "command, then `clawdmon run`.")
        cfg = ProjectConfig(
            name=os.path.basename(os.path.abspath(repo)),
            language=lang or "unknown",
            framework=profile.framework,
            plugin=self.name,
            capture_mode=WATCH,
            # Sentinel keeps the file valid for editing; `clawdmon run` refuses
            # to execute it (so it can't silently "succeed" running a no-op).
            run_command=run_command or RUN_COMMAND_UNSET,
            server=ServerConfig(),
            llm_backend=llm_backend,
            repo_path=".",
            notes=notes,
        )
        actions = [f"capture mode: watch", f"run command: {cfg.run_command}"]
        return ConfigureResult(config=cfg, actions=actions, manual_steps=manual)

    def _match(self, repo: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
        for signal, lang, run_command in _KNOWN:
            if exists(repo, signal):
                return lang, run_command, signal
        return None, None, None
