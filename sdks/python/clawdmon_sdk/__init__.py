"""clawdmon_sdk — drop-in error capture for Python apps.

Two lines to instrument an app:

    import clawdmon_sdk
    clawdmon_sdk.init(dsn="http://localhost:5305", release="myapp@1.2.3")

After init(), uncaught exceptions (main thread and worker threads) are captured
with full structured frames — file, line, function, in_app flag, and a few
lines of surrounding source — and shipped to the clawdmon ingest endpoint. You can
also capture handled exceptions explicitly with capture_exception().

Pure stdlib, no third-party deps. Capture failures never raise into your app.
"""
from __future__ import annotations

import json
import linecache
import os
import platform
import sys
import threading
import time
import traceback
import urllib.request
from types import TracebackType
from typing import List, Optional

__version__ = "1.0.0"

_CONTEXT_LINES = 5
_client: Optional["_Client"] = None
_breadcrumbs: "List[dict]" = []
_MAX_BREADCRUMBS = 50


class _Client:
    def __init__(self, dsn: str, release: Optional[str], environment: str,
                 commit: Optional[str], repo: Optional[str],
                 timeout: float, in_app_paths: Optional[List[str]]):
        self.endpoint = dsn.rstrip("/") + "/events?source=native"
        self.release = release
        self.environment = environment
        self.commit = commit or os.environ.get("CLAWDMON_COMMIT")
        self.repo = repo
        self.timeout = timeout
        # Frames under cwd are "in app" by default; refine with in_app_paths.
        self.in_app_paths = [os.path.realpath(p) for p in
                             (in_app_paths or [os.getcwd()])]

    def send(self, event: dict) -> None:
        data = json.dumps(event).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint, data=data, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            urllib.request.urlopen(req, timeout=self.timeout).close()
        except Exception:
            # Telemetry must never break the host app. Swallow transport errors.
            pass

    def is_in_app(self, abs_path: str) -> bool:
        rp = os.path.realpath(abs_path)
        if "site-packages" in rp or "lib/python" in rp:
            return False
        return any(rp.startswith(p) for p in self.in_app_paths)


def init(dsn: str, release: Optional[str] = None, environment: str = "production",
         commit: Optional[str] = None, repo: Optional[str] = None,
         timeout: float = 5.0, in_app_paths: Optional[List[str]] = None,
         install_excepthook: bool = True) -> None:
    global _client
    _client = _Client(dsn, release, environment, commit, repo, timeout, in_app_paths)
    if install_excepthook:
        _install_hooks()


def add_breadcrumb(message: str, category: str = "", level: str = "info",
                   data: Optional[dict] = None) -> None:
    _breadcrumbs.append({
        "timestamp": _now(), "message": message, "category": category,
        "level": level, "data": data or {},
    })
    if len(_breadcrumbs) > _MAX_BREADCRUMBS:
        del _breadcrumbs[0]


def capture_exception(exc: Optional[BaseException] = None) -> None:
    if _client is None:
        return
    if exc is None:
        _, exc, _ = sys.exc_info()
    if exc is None:
        return
    event = _build_event(type(exc), exc, exc.__traceback__)
    _client.send(event)


def _install_hooks() -> None:
    prev = sys.excepthook

    def hook(exc_type, exc_value, tb):
        try:
            capture_exception(exc_value)
        finally:
            prev(exc_type, exc_value, tb)

    sys.excepthook = hook

    # Thread exceptions (Python 3.8+).
    if hasattr(threading, "excepthook"):
        prev_t = threading.excepthook

        def thook(args):
            try:
                if args.exc_value is not None:
                    capture_exception(args.exc_value)
            finally:
                prev_t(args)

        threading.excepthook = thook


def _build_event(exc_type, exc_value, tb: Optional[TracebackType]) -> dict:
    assert _client is not None
    frames = _extract_frames(tb)
    return {
        "exception_type": getattr(exc_type, "__name__", str(exc_type)),
        "message": str(exc_value),
        "frames": frames,
        "release": _client.release,
        "commit": _client.commit,
        "repo": _client.repo,
        "language": "python",
        "runtime": "CPython " + platform.python_version(),
        "environment": _client.environment,
        "server_name": platform.node(),
        "timestamp": _now(),
        "breadcrumbs": list(_breadcrumbs),
        "sdk_name": "clawdmon-python",
        "sdk_version": __version__,
        "source": "native",
    }


def _extract_frames(tb: Optional[TracebackType]) -> List[dict]:
    frames: List[dict] = []
    for frame, lineno in traceback.walk_tb(tb):
        code = frame.f_code
        filename = code.co_filename
        pre, ctx, post = _source_context(filename, lineno)
        frames.append({
            "function": code.co_name,
            "filename": filename,
            "abs_path": os.path.realpath(filename) if os.path.exists(filename)
            else filename,
            "lineno": lineno,
            "module": frame.f_globals.get("__name__"),
            "in_app": _client.is_in_app(filename) if _client else True,
            "pre_context": pre,
            "context_line": ctx,
            "post_context": post,
        })
    return frames  # outermost -> innermost, matching schema convention


def _source_context(filename: str, lineno: int):
    pre, ctx, post = [], None, []
    try:
        for i in range(lineno - _CONTEXT_LINES, lineno):
            line = linecache.getline(filename, i)
            if line:
                pre.append(line.rstrip("\n"))
        ctx_line = linecache.getline(filename, lineno)
        ctx = ctx_line.rstrip("\n") if ctx_line else None
        for i in range(lineno + 1, lineno + 1 + _CONTEXT_LINES):
            line = linecache.getline(filename, i)
            if line:
                post.append(line.rstrip("\n"))
    except Exception:
        pass
    return pre, ctx, post


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


__all__ = ["init", "capture_exception", "add_breadcrumb", "__version__"]
