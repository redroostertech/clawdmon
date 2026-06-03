"""iOS / Apple project plugin — SDK mode (special case).

A compiled app can't be "wrapped" like a process, so this plugin configures
embedded-SDK capture: it sets capture_mode=sdk (Clawdmon just runs the ingest
server) and emits precise, build-system-specific wiring steps for ClawdmonKit —
the same steps used to instrument Verna by hand, codified.

It does not silently rewrite your app's source; instrumenting an app entry point
and a build manifest is invasive, so those are emitted as reviewable steps.
"""
from __future__ import annotations

import os
from typing import List, Optional

from ..project_config import SDK, ProjectConfig, ServerConfig
from .base import ConfigureResult, Detection, Plugin, ProjectProfile, exists, glob_any

CLAWDMONKIT_URL = "https://github.com/redroostertech/ClawdmonKit.git"
CLAWDMONKIT_VERSION = "1.0.0"


class IOSPlugin(Plugin):
    name = "ios"
    capture_mode = SDK

    def detect(self, repo: str) -> Optional[Detection]:
        xcodeproj = glob_any(repo, "*.xcodeproj", max_depth=2)
        xcworkspace = glob_any(repo, "*.xcworkspace", max_depth=2)
        project_yml = exists(repo, "project.yml")
        pkg_swift = exists(repo, "Package.swift")
        swift_files = glob_any(repo, "*.swift", max_depth=3)
        if not (xcodeproj or xcworkspace or project_yml or (pkg_swift and swift_files)):
            return None
        signals = xcodeproj + xcworkspace + project_yml + pkg_swift
        return Detection(
            plugin=self.name, language="swift", confidence=0.95,
            signals=signals,
            hints={"build_system": self._build_system(
                repo, bool(project_yml), bool(pkg_swift),
                xcodeproj or xcworkspace)},
        )

    def configure(self, repo: str, profile: ProjectProfile,
                  llm_backend: str) -> ConfigureResult:
        build_system = self._build_system(
            repo, exists(repo, "project.yml"), exists(repo, "Package.swift"),
            glob_any(repo, "*.xcodeproj", max_depth=2)
            or glob_any(repo, "*.xcworkspace", max_depth=2))
        cfg = ProjectConfig(
            name=os.path.basename(os.path.abspath(repo)),
            language="swift",
            framework=profile.framework or "ios",
            plugin=self.name,
            capture_mode=SDK,
            run_command=None,
            server=ServerConfig(),
            llm_backend=llm_backend,
            repo_path=".",
            notes=[
                "iOS apps can't be process-wrapped — capture is via the embedded "
                "ClawdmonKit SDK. `clawdmon run` starts the ingest server; build "
                "and run the app from Xcode.",
                f"Detected build system: {build_system}.",
            ],
        )
        return ConfigureResult(
            config=cfg,
            actions=["capture mode: sdk (ClawdmonKit)",
                     f"ingest server: http://{cfg.server.host}:{cfg.server.port}"],
            manual_steps=self._wiring_steps(build_system, cfg),
        )

    def _build_system(self, repo, has_project_yml, has_pkg_swift, xcodeproj) -> str:
        if has_project_yml:
            return "xcodegen"
        if xcodeproj:
            return "xcodeproj"
        if has_pkg_swift:
            return "swiftpm"
        return "unknown"

    def _wiring_steps(self, build_system: str, cfg: ProjectConfig) -> List[str]:
        steps: List[str] = ["Add the ClawdmonKit Swift package:"]
        if build_system == "xcodegen":
            steps.append(
                "  • In project.yml `packages:` add —\n"
                "      ClawdmonKit:\n"
                f"        url: {CLAWDMONKIT_URL}\n"
                f"        exactVersion: {CLAWDMONKIT_VERSION}\n"
                "    and under your app target `dependencies:` add —\n"
                "      - package: ClawdmonKit\n"
                "        product: ClawdmonKit\n"
                "    then `xcodegen generate`.")
        elif build_system == "swiftpm":
            steps.append(
                f'  • In Package.swift dependencies add —\n'
                f'      .package(url: "{CLAWDMONKIT_URL}", from: "{CLAWDMONKIT_VERSION}")\n'
                '    and add product "ClawdmonKit" to your target.')
        else:
            steps.append(
                "  • Xcode → File → Add Package Dependencies → "
                f"{CLAWDMONKIT_URL} (Up to Next Major from {CLAWDMONKIT_VERSION}).")
        steps.append(
            "In your App entry point, start capture early:\n"
            "      import ClawdmonKit\n"
            "      // in App.init() / didFinishLaunching:\n"
            f'      Clawdmon.start(dsn: "http://localhost:{cfg.server.port}", '
            'release: "MyApp@1.0.0", commit: "<git-sha>")')
        steps.append(
            "For a physical device: set the dsn to your Mac's LAN IP "
            f"(http://<mac-ip>:{cfg.server.port}), add NSAllowsLocalNetworking to "
            "Info.plist, and run the server with CLAWDMON_HOST=0.0.0.0.")
        steps.append(
            "For crashes from un-instrumented builds, ingest the .ips: "
            "`clawdmon diagnose <crash>.ips --source ios`.")
        return steps
