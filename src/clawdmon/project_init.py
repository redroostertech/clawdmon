"""`clawdmon init` — detect a project and write clawdmon.json hands-free.

Flow: deterministic detect -> resolve a diagnosis backend -> AI project profile
(reuse the LLM backend) -> plugin.configure -> write clawdmon.json.
"""
from __future__ import annotations

import copy
import shutil
from dataclasses import dataclass
from typing import Optional

from .config import Config
from .detect import best_detection, detect_all
from .plugins import get_plugin
from .plugins.base import ConfigureResult, Detection
from .profile import profile_project
from .project_config import config_exists


@dataclass
class InitResult:
    detection: Optional[Detection]
    configure: Optional[ConfigureResult]
    wrote_path: Optional[str]
    skipped_existing: bool = False
    resolved_backend: str = "mock"


def resolve_backend(cfg: Config, explicit: Optional[str] = None) -> str:
    """Pick the diagnosis backend for the project.

    If the user explicitly chose a backend (``explicit``, incl. "mock"), honor
    it. Otherwise prefer a local agentic CLI (Claude Code, then Codex) so init
    is genuinely hands-free, falling back to the offline mock when neither is
    installed. A non-default value already on ``cfg`` is also treated as chosen.
    """
    if explicit:
        return explicit
    if cfg.llm_backend and cfg.llm_backend != "mock":
        return cfg.llm_backend
    if shutil.which("claude"):
        return "claude_code"
    if shutil.which("codex"):
        return "codex"
    return "mock"


def init_project(repo: str, cfg: Config, use_ai: bool = True,
                 force: bool = False, write: bool = True,
                 explicit_backend: Optional[str] = None) -> InitResult:
    backend = resolve_backend(cfg, explicit=explicit_backend)

    detection = best_detection(repo)
    if detection is None:
        return InitResult(detection=None, configure=None, wrote_path=None,
                          resolved_backend=backend)

    if config_exists(repo) and not force and write:
        return InitResult(detection=detection, configure=None, wrote_path=None,
                          skipped_existing=True, resolved_backend=backend)

    # Profile with the resolved backend (not the possibly-mock global default).
    prof_cfg = copy.copy(cfg)
    prof_cfg.llm_backend = backend
    profile = profile_project(repo, detection, prof_cfg, use_ai=use_ai)

    plugin = get_plugin(detection.plugin)
    result = plugin.configure(repo, profile, llm_backend=backend)
    result.config.validate()

    wrote = result.config.save(repo) if write else None
    return InitResult(detection=detection, configure=result, wrote_path=wrote,
                      resolved_backend=backend)


def detection_summary(repo: str) -> str:
    """One-line-per-candidate summary for the CLI."""
    dets = detect_all(repo)
    if not dets:
        return "no known project type detected"
    return "\n".join(
        f"  {d.plugin:<16} {d.language:<12} confidence={d.confidence:.2f} "
        f"({', '.join(d.signals[:3])})"
        for d in dets
    )
