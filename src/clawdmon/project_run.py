"""`clawdmon run` — hands-free capture driven by clawdmon.json.

WATCH  -> wrap the project's run_command and capture errors from its output.
SDK    -> the app embeds ClawdmonKit; just run the ingest server.
INGEST -> external pipeline posts reports; run the ingest server.
"""
from __future__ import annotations

import logging
import os
import shlex
import sys
from typing import Optional

from .config import Config
from .engine import Engine
from .project_config import INGEST, RUN_COMMAND_UNSET, SDK, WATCH, ProjectConfig

log = logging.getLogger("clawdmon.run")


def _engine_config(pc: ProjectConfig, repo: str) -> Config:
    data_dir = os.path.join(repo, ".clawdmon")
    return Config(
        llm_backend=pc.llm_backend,
        repo_path=repo,
        host=pc.server.host,
        port=pc.server.port,
        data_dir=data_dir,
        reports_dir=os.path.join(data_dir, "reports"),
    )


def run_project(repo: str = ".") -> int:
    pc = ProjectConfig.load(repo)
    pc.validate()
    eng_cfg = _engine_config(pc, repo)

    if pc.capture_mode == WATCH:
        return _run_watch(pc, eng_cfg)
    if pc.capture_mode in (SDK, INGEST):
        return _run_server(pc, eng_cfg)
    print(f"unknown capture_mode: {pc.capture_mode}", file=sys.stderr)
    return 2


def _run_watch(pc: ProjectConfig, eng_cfg: Config) -> int:
    from .watch import run_watch

    if not pc.run_command or pc.run_command == RUN_COMMAND_UNSET:
        print("clawdmon.json has no run_command — Clawdmon couldn't infer how to "
              "start this project.\nEdit clawdmon.json and set \"run_command\" to "
              "the command that launches your app, then re-run.", file=sys.stderr)
        return 2
    try:
        cmd = shlex.split(pc.run_command)
    except ValueError as exc:
        print(f"invalid run_command {pc.run_command!r}: {exc}", file=sys.stderr)
        return 2
    if not cmd:
        print("empty run_command", file=sys.stderr)
        return 2

    engine = Engine(eng_cfg)

    def on_event(event):
        if pc.language and not event.language:
            event.language = pc.language
        try:
            result = engine.process(event)
            tag = "NEW" if result.is_new else ("suppressed" if result.suppressed
                                               else "seen")
            print(f"\n[clawdmon] {tag} {result.fingerprint} {result.title}",
                  file=sys.stderr)
            if result.report_path:
                print(f"[clawdmon] report: {result.report_path}", file=sys.stderr)
        except Exception as exc:  # never crash the watched app
            print(f"[clawdmon] error handling event: {exc}", file=sys.stderr)

    print(f"[clawdmon] watching ({pc.language or '?'}): {pc.run_command}",
          file=sys.stderr)
    return run_watch(cmd, on_event, language=pc.language)


def _run_server(pc: ProjectConfig, eng_cfg: Config) -> int:
    from .server import serve

    print(f"[clawdmon] {pc.capture_mode} mode — ingest server on "
          f"http://{pc.server.host}:{pc.server.port}", file=sys.stderr)
    if pc.capture_mode == SDK:
        print("[clawdmon] build & run your app (Xcode / device); embedded "
              "ClawdmonKit will report here.", file=sys.stderr)
    serve(eng_cfg)
    return 0
