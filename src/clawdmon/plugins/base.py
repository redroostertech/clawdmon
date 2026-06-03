"""Plugin base types."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..project_config import ProjectConfig


@dataclass
class Detection:
    """Result of a plugin sniffing a repo."""
    plugin: str
    language: str
    confidence: float                      # 0.0 .. 1.0
    signals: List[str] = field(default_factory=list)   # files that matched
    hints: Dict[str, Any] = field(default_factory=dict)  # run_command, framework…


@dataclass
class ProjectProfile:
    """Merged understanding of a project (deterministic hints + AI enrichment)."""
    language: str = ""
    framework: Optional[str] = None
    run_command: Optional[str] = None
    entry_points: List[str] = field(default_factory=list)
    capture_mode: Optional[str] = None
    notes: List[str] = field(default_factory=list)

    def merged_run_command(self, fallback: Optional[str]) -> Optional[str]:
        return self.run_command or fallback


@dataclass
class ConfigureResult:
    config: ProjectConfig
    actions: List[str] = field(default_factory=list)   # human-readable steps taken
    manual_steps: List[str] = field(default_factory=list)  # steps the user must do
    files_changed: List[str] = field(default_factory=list)


class Plugin:
    """Base class. Subclasses set ``name`` and implement detect/configure."""
    name: str = "base"
    capture_mode: str = "watch"

    def detect(self, repo: str) -> Optional[Detection]:
        raise NotImplementedError

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        raise NotImplementedError


# --- shared helpers for plugins --------------------------------------------

def exists(repo: str, *names: str) -> List[str]:
    """Return which of ``names`` exist at the repo root."""
    found = []
    for n in names:
        if os.path.exists(os.path.join(repo, n)):
            found.append(n)
    return found


def glob_any(repo: str, pattern: str, max_depth: int = 2) -> List[str]:
    """Shallow glob (depth-limited) for a filename pattern; returns rel paths."""
    import fnmatch

    out: List[str] = []
    repo = os.path.abspath(repo)
    for root, dirs, files in os.walk(repo):
        depth = root[len(repo):].count(os.sep)
        if depth >= max_depth:
            dirs[:] = []
        # Skip noise.
        dirs[:] = [d for d in dirs if d not in (
            ".git", "node_modules", ".build", "Pods", "DerivedData",
            "__pycache__", ".venv", "venv", "dist", "build",
        )]
        for f in files:
            if fnmatch.fnmatch(f, pattern):
                out.append(os.path.relpath(os.path.join(root, f), repo))
    return out
