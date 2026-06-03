"""Python project plugin — watch mode (nodemon-style)."""
from __future__ import annotations

import os
from typing import Optional

from ..project_config import RUN_COMMAND_UNSET, WATCH, ProjectConfig, ServerConfig
from .base import ConfigureResult, Detection, Plugin, ProjectProfile, exists, glob_any


class PythonPlugin(Plugin):
    name = "python"
    capture_mode = WATCH

    def detect(self, repo: str) -> Optional[Detection]:
        signals = exists(repo, "pyproject.toml", "requirements.txt", "setup.py",
                         "Pipfile", "manage.py", "setup.cfg")
        py_files = glob_any(repo, "*.py")
        if not signals and not py_files:
            return None
        if signals:
            confidence = 0.9
        elif len(py_files) >= 3:
            confidence = 0.7   # several .py files but no manifest
        else:
            confidence = 0.5
        return Detection(
            plugin=self.name, language="python", confidence=confidence,
            signals=signals or ["*.py"],
            hints={"run_command": self._guess_run_command(repo),
                   "framework": self._guess_framework(repo)},
        )

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        run_command = profile.merged_run_command(self._guess_run_command(repo)) \
            or RUN_COMMAND_UNSET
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
        # Prefer a concrete entry file — directly runnable on a fresh checkout.
        # (We intentionally do NOT use [project.scripts] console-script names:
        # those require the package to be installed, so `python <name>` fails.)
        for cand in ("app.py", "main.py", "run.py", "server.py", "wsgi.py",
                     "asgi.py", "__main__.py"):
            if exists(repo, cand):
                return f"python {cand}"
        # A package with a __main__.py is runnable via `python -m <pkg>`.
        for d in self._top_dirs(repo):
            if os.path.isfile(os.path.join(repo, d, "__main__.py")):
                return f"python -m {d}"
        return None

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
