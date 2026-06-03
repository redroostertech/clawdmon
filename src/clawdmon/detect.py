"""Deterministic project detection — runs every plugin's sniffer and ranks them.

This is the zero-token first pass. The highest-confidence detection picks the
plugin; the AI profiler (profile.py) only enriches from there.
"""
from __future__ import annotations

from typing import List, Optional

from .plugins import all_plugins
from .plugins.base import Detection


def detect_all(repo: str = ".") -> List[Detection]:
    results: List[Detection] = []
    for plugin in all_plugins():
        try:
            d = plugin.detect(repo)
        except Exception:
            d = None  # a broken detector must never crash init
        if d is not None:
            results.append(d)
    results.sort(key=lambda d: d.confidence, reverse=True)
    return results


def best_detection(repo: str = ".") -> Optional[Detection]:
    results = detect_all(repo)
    return results[0] if results else None
