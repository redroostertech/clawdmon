"""AI project profiling — the reasoning pass of `clawdmon init`.

Given the deterministic detection plus a compact view of the repo (file tree +
key manifests), ask the configured LLM backend (Claude Code / Codex / …) to
return a strict-JSON project profile: run command, entry points, how errors
surface, and the recommended capture mode. The deterministic hints seed it; the
AI fills gaps and corrects. Degrades gracefully to the hints-only profile if no
LLM is available or it returns nothing useful.
"""
from __future__ import annotations

import os
from typing import List, Optional

from .config import Config
from .diagnose import _parse_json
from .llm import LLMError, get_backend
from .plugins.base import Detection, ProjectProfile

PROFILE_SYSTEM = (
    "You are configuring an error-monitoring tool for a code repository. "
    "Given a file listing and key manifest contents, respond with a STRICT "
    "JSON object and nothing else, with keys:\n"
    '  "language": primary language,\n'
    '  "framework": web/app framework or null,\n'
    '  "run_command": the exact shell command to start the app locally '
    '(or null if it is a compiled app not launched from a shell),\n'
    '  "entry_points": array of main entry files,\n'
    '  "capture_mode": one of "watch" (a process we can launch and whose logs '
    'we tail), "sdk" (a compiled app that must embed a capture SDK), or '
    '"ingest" (errors arrive from an external pipeline),\n'
    '  "notes": array of short strings.\n'
    "No prose or backticks outside the JSON."
)

_MANIFESTS = [
    "package.json", "pyproject.toml", "requirements.txt", "setup.py", "Pipfile",
    "manage.py", "go.mod", "Cargo.toml", "Gemfile", "pom.xml", "build.gradle",
    "project.yml", "Package.swift", "Procfile", "Makefile", "Dockerfile",
]


def profile_project(repo: str, detection: Optional[Detection], cfg: Config,
                    use_ai: bool = True) -> ProjectProfile:
    """Build a ProjectProfile, seeding from detection hints and (optionally) AI."""
    hints = detection.hints if detection else {}
    base = ProjectProfile(
        language=(detection.language if detection else ""),
        framework=hints.get("framework"),
        run_command=hints.get("run_command"),
        capture_mode=(_plugin_default_mode(detection)),
    )
    if not use_ai or cfg.llm_backend == "mock":
        return base
    try:
        backend = get_backend(cfg)
        raw = backend.complete(PROFILE_SYSTEM, build_profile_prompt(repo, detection))
    except LLMError:
        return base  # no LLM available -> deterministic profile
    parsed = _parse_json(raw)
    if not parsed:
        return base
    # AI fills gaps; deterministic values win only where AI is silent.
    return ProjectProfile(
        language=str(parsed.get("language") or base.language),
        framework=parsed.get("framework") or base.framework,
        run_command=base.run_command or _opt_str(parsed.get("run_command")),
        entry_points=[str(e) for e in (parsed.get("entry_points") or [])],
        capture_mode=_opt_str(parsed.get("capture_mode")) or base.capture_mode,
        notes=[str(n) for n in (parsed.get("notes") or [])],
    )


def build_profile_prompt(repo: str, detection: Optional[Detection]) -> str:
    lines = ["Repository file tree (truncated):", file_tree(repo), ""]
    manifests = read_manifests(repo)
    if manifests:
        lines.append("Key manifests:")
        for name, content in manifests:
            lines.append(f"--- {name} ---")
            lines.append(content)
        lines.append("")
    if detection:
        lines.append(f"Heuristic guess: language={detection.language}, "
                     f"plugin={detection.plugin}, "
                     f"run_command={detection.hints.get('run_command')!r}")
    lines.append("Return the JSON profile now.")
    return "\n".join(lines)


def file_tree(repo: str, max_entries: int = 200, max_depth: int = 3) -> str:
    repo = os.path.abspath(repo)
    out: List[str] = []
    skip = {".git", "node_modules", ".build", "Pods", "DerivedData",
            "__pycache__", ".venv", "venv", "dist", "build", ".swiftpm"}
    for root, dirs, files in os.walk(repo):
        depth = root[len(repo):].count(os.sep)
        if depth >= max_depth:
            dirs[:] = []
        dirs[:] = [d for d in dirs if d not in skip and not d.startswith(".")]
        rel = os.path.relpath(root, repo)
        prefix = "" if rel == "." else rel + "/"
        for f in sorted(files):
            out.append(prefix + f)
            if len(out) >= max_entries:
                out.append("... (truncated)")
                return "\n".join(out)
    return "\n".join(out)


def read_manifests(repo: str, max_bytes: int = 4000) -> List[tuple]:
    found: List[tuple] = []
    for name in _MANIFESTS:
        p = os.path.join(repo, name)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as fh:
                    found.append((name, fh.read(max_bytes)))
            except OSError:
                pass
    return found


def _plugin_default_mode(detection: Optional[Detection]) -> Optional[str]:
    from .plugins import get_plugin

    if detection is None:
        return None
    plugin = get_plugin(detection.plugin)
    return plugin.capture_mode if plugin else None


def _opt_str(v) -> Optional[str]:
    if v is None:
        return None
    s = str(v).strip()
    return s or None
