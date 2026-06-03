"""Python project plugin — watch mode (nodemon-style)."""
from __future__ import annotations

import json
import os
import re
from typing import Optional

from ..project_config import WATCH, ProjectConfig, ServerConfig
from .base import ConfigureResult, Detection, Plugin, ProjectProfile, exists, glob_any


class PythonPlugin(Plugin):
    name = "python"
    capture_mode = WATCH

    def detect(self, repo: str) -> Optional[Detection]:
        signals = exists(repo, "pyproject.toml", "requirements.txt", "setup.py",
                         "Pipfile", "manage.py", "setup.cfg")
        has_py = bool(signals) or bool(glob_any(repo, "*.py"))
        if not has_py:
            return None
        confidence = 0.9 if signals else 0.5
        return Detection(
            plugin=self.name, language="python", confidence=confidence,
            signals=signals or ["*.py"],
            hints={"run_command": self._guess_run_command(repo),
                   "framework": self._guess_framework(repo)},
        )

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        run_command = profile.merged_run_command(self._guess_run_command(repo)) \
            or "python main.py"
        cfg = ProjectConfig(
            name=os.path.basename(os.path.abspath(repo)),
            language="python",
            framework=profile.framework or self._guess_framework(repo),
            plugin=self.name,
            capture_mode=WATCH,
            run_command=run_command,
            server=ServerConfig(),
            llm_backend=llm_backend,
            repo_path=".",
            notes=["Watch mode: `clawdmon run` wraps the command and captures "
                   "tracebacks from its output — no code changes needed."],
        )
        return ConfigureResult(
            config=cfg,
            actions=[f"capture mode: watch", f"run command: {run_command}"],
        )

    # --- heuristics ---
    def _guess_run_command(self, repo: str) -> Optional[str]:
        if exists(repo, "manage.py"):
            return "python manage.py runserver"
        # pyproject [project.scripts] -> first script
        py = os.path.join(repo, "pyproject.toml")
        if os.path.isfile(py):
            script = self._first_pyproject_script(py)
            if script:
                return script
        for cand in ("app.py", "main.py", "run.py", "server.py", "wsgi.py",
                     "asgi.py", "__main__.py"):
            if exists(repo, cand):
                return f"python {cand}"
        # package with __main__.py
        for d in self._top_dirs(repo):
            if os.path.isfile(os.path.join(repo, d, "__main__.py")):
                return f"python -m {d}"
        return None

    def _first_pyproject_script(self, path: str) -> Optional[str]:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except OSError:
            return None
        # Avoid a TOML dep; scan the [project.scripts] table textually.
        m = re.search(r"\[project\.scripts\]\s*(.*?)(?:\n\[|\Z)", text, re.DOTALL)
        if not m:
            return None
        first = re.search(r'^\s*([A-Za-z0-9_\-]+)\s*=', m.group(1), re.MULTILINE)
        return first.group(1) if first else None

    def _guess_framework(self, repo: str) -> Optional[str]:
        if exists(repo, "manage.py"):
            return "django"
        text = ""
        for f in ("requirements.txt", "pyproject.toml", "Pipfile"):
            p = os.path.join(repo, f)
            if os.path.isfile(p):
                try:
                    text += open(p, encoding="utf-8").read().lower()
                except OSError:
                    pass
        for fw in ("fastapi", "flask", "django", "tornado", "aiohttp"):
            if fw in text:
                return fw
        return None

    def _top_dirs(self, repo: str):
        try:
            return [d for d in os.listdir(repo)
                    if os.path.isdir(os.path.join(repo, d))
                    and not d.startswith(".")]
        except OSError:
            return []
