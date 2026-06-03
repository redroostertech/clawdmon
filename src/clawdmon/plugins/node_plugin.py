"""Node.js project plugin — watch mode."""
from __future__ import annotations

import json
import os
from typing import Optional

from ..project_config import WATCH, ProjectConfig, ServerConfig
from .base import ConfigureResult, Detection, Plugin, ProjectProfile, exists


class NodePlugin(Plugin):
    name = "node"
    capture_mode = WATCH

    def detect(self, repo: str) -> Optional[Detection]:
        if not exists(repo, "package.json"):
            return None
        pkg = self._read_pkg(repo)
        # High confidence only when it looks like a runnable Node app; a bare
        # package.json (e.g. frontend tooling in a Python repo) scores lower so
        # a dedicated language plugin can win.
        looks_runnable = bool(
            (isinstance(pkg.get("scripts"), dict)
             and ({"start", "dev"} & set(pkg["scripts"])))
            or pkg.get("main") or pkg.get("dependencies"))
        return Detection(
            plugin=self.name, language="javascript",
            confidence=0.9 if looks_runnable else 0.6,
            signals=["package.json"],
            hints={"run_command": self._guess_run_command(repo, pkg),
                   "framework": self._guess_framework(pkg)},
        )

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        pkg = self._read_pkg(repo)
        run_command = profile.merged_run_command(
            self._guess_run_command(repo, pkg)) or "node index.js"
        cfg = ProjectConfig(
            name=(pkg.get("name") if isinstance(pkg, dict) else None)
            or os.path.basename(os.path.abspath(repo)),
            language="javascript",
            framework=profile.framework or self._guess_framework(pkg),
            plugin=self.name,
            capture_mode=WATCH,
            run_command=run_command,
            server=ServerConfig(),
            llm_backend=llm_backend,
            repo_path=".",
            notes=["Watch mode wraps the command and captures unhandled errors / "
                   "stack traces from its output. For richer structured capture, "
                   "add the Node SDK (sdks/node/clawdmon.js) and Clawdmon.init()."],
        )
        return ConfigureResult(
            config=cfg,
            actions=[f"capture mode: watch", f"run command: {run_command}"],
        )

    def _read_pkg(self, repo: str) -> dict:
        p = os.path.join(repo, "package.json")
        try:
            with open(p, "r", encoding="utf-8") as fh:
                d = json.load(fh)
                return d if isinstance(d, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _guess_run_command(self, repo: str, pkg: dict) -> Optional[str]:
        scripts = pkg.get("scripts") or {}
        if isinstance(scripts, dict):
            # Prefer the dev script for local runs — `npm start` often expects a
            # prior production build (Next/Vite/Nuxt).
            if "dev" in scripts:
                return "npm run dev"
            if "start" in scripts:
                return "npm start"
        main = pkg.get("main")
        if isinstance(main, str) and main:
            return f"node {main}"
        for cand in ("index.js", "server.js", "app.js", "src/index.js"):
            if exists(repo, cand):
                return f"node {cand}"
        return None

    def _guess_framework(self, pkg: dict) -> Optional[str]:
        deps = {}
        for key in ("dependencies", "devDependencies"):
            d = pkg.get(key)
            if isinstance(d, dict):
                deps.update(d)
        for fw in ("next", "express", "fastify", "koa", "nest", "@nestjs/core"):
            if fw in deps:
                return fw.replace("@nestjs/core", "nest")
        return None
