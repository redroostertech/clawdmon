"""Clawdmon project plugins.

A plugin knows how to (a) detect that a repo is "its kind" of project, and
(b) configure Clawdmon for it — choosing a capture mode and, for embedded-SDK
projects (iOS/Android), performing or proposing the wiring.

Built-in plugins: python, node, generic-process, ios. Register more by adding a
Plugin subclass to ``ALL`` below (or, later, via an entry-point).
"""
from __future__ import annotations

from typing import List, Optional

from .base import ConfigureResult, Detection, Plugin, ProjectProfile
from .generic_plugin import GenericProcessPlugin
from .ios_plugin import IOSPlugin
from .node_plugin import NodePlugin
from .python_plugin import PythonPlugin

# Order matters only as a tie-breaker; selection is by confidence.
ALL: List[Plugin] = [
    PythonPlugin(),
    NodePlugin(),
    IOSPlugin(),
    GenericProcessPlugin(),
]


def all_plugins() -> List[Plugin]:
    return list(ALL)


def get_plugin(name: str) -> Optional[Plugin]:
    for p in ALL:
        if p.name == name:
            return p
    return None


__all__ = [
    "ConfigureResult", "Detection", "Plugin", "ProjectProfile",
    "all_plugins", "get_plugin",
    "PythonPlugin", "NodePlugin", "IOSPlugin", "GenericProcessPlugin",
]
