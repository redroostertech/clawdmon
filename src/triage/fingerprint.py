"""Stable error fingerprinting.

A fingerprint is a content hash of the *structure* of an error, with all
run-varying noise (timestamps, memory addresses, object ids, line-varying
numbers in the message, temp paths) normalized away. Two occurrences of the
same bug must produce the same fingerprint so we diagnose it once and dedupe
the rest — this is what keeps a hot error loop from firing thousands of LLM
calls.
"""
from __future__ import annotations

import hashlib
import re
from typing import List

from .schema import ErrorEvent

# Patterns of run-varying noise scrubbed from messages before hashing.
_NOISE = [
    (re.compile(r"0x[0-9a-fA-F]+"), "0xADDR"),            # hex addresses
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "UUID"),  # uuids
    (re.compile(r"\bat 0x[0-9a-fA-F]+\b"), "at 0xADDR"),
    (re.compile(r"\b\d{10,}\b"), "NUM"),                  # long ints (ids/epochs)
    (re.compile(r"/tmp/[^\s'\"]+"), "/tmp/PATH"),         # temp paths
    (re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\S*"), "TS"),  # timestamps
]


# Project-root markers: everything up to and including the last one is a
# host-specific prefix; the path after it is the stable, project-relative path.
_ROOT_MARKERS = ("site-packages/", "node_modules/", "dist/", "build/",
                 "src/", "lib/", "app/")


def _normalize_path(raw: str) -> str:
    """Reduce a file path to a stable, host-independent signature segment.

    Keeps the path *after* the last project-root marker (so ``pkg_a/utils.py``
    and ``pkg_b/utils.py`` stay distinct), and falls back to the basename when
    no marker is present (so ``/Users/a/app/foo.py`` and ``/srv/app/foo.py``
    still collapse to one fingerprint).
    """
    p = raw.replace("\\", "/").rstrip("/")
    low = p.lower()
    best = None
    for m in _ROOT_MARKERS:
        idx = low.rfind("/" + m)
        if idx != -1:
            end = idx + 1 + len(m)  # position just past "marker/"
            if best is None or end > best:
                best = end
    if best is not None:
        tail = p[best:]
        if tail:
            return tail
    return p.rsplit("/", 1)[-1] or "?"


def normalize_message(message: str) -> str:
    msg = message or ""
    for pat, repl in _NOISE:
        msg = pat.sub(repl, msg)
    return msg.strip()


def _frame_signature(event: ErrorEvent) -> List[str]:
    """Signature lines from in-app frames (module/function/file), order-preserving.

    Two stability properties matter:

    * **Host independence.** The same bug on a laptop (``/Users/a/app/x.py``),
      in CI (``/build/x.py``) and in prod (``/srv/app/x.py``) must collapse to
      one fingerprint. We key on the dotted module when present, else the file
      *basename* — never the absolute path prefix, which varies per host.
    * **Depth independence.** Recursion (``RecursionError``) emits the same frame
      N times; we run-length collapse consecutive identical frames so depth does
      not spawn unbounded distinct fingerprints.

    File *line numbers* are intentionally excluded: the same bug shifts lines as
    surrounding code changes, but it is still the same bug.
    """
    in_app = [f for f in event.frames if f.in_app]
    frames = in_app or event.frames  # fall back to all frames if none marked in-app
    parts: List[str] = []
    for fr in frames:
        if fr.module:
            loc = fr.module  # dotted module is host-independent and precise
        else:
            loc = _normalize_path(fr.filename or fr.abs_path or "?")
        parts.append(f"{loc}#{fr.function or '?'}")
    # Run-length collapse consecutive duplicate frames (recursion).
    collapsed: List[str] = []
    for p in parts:
        if not collapsed or collapsed[-1] != p:
            collapsed.append(p)
    return collapsed


def fingerprint(event: ErrorEvent) -> str:
    """Return a stable 16-hex-char fingerprint for an error event."""
    h = hashlib.sha256()
    h.update(event.exception_type.encode("utf-8", "replace"))
    h.update(b"\x00")
    h.update(normalize_message(event.message).encode("utf-8", "replace"))
    h.update(b"\x00")
    for line in _frame_signature(event):
        h.update(line.encode("utf-8", "replace"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


def short_title(event: ErrorEvent) -> str:
    """Human-readable one-line title for filenames and tickets."""
    crash = event.crash_frame()
    where = ""
    if crash:
        where = f" @ {crash.function or crash.location()}"
    msg = normalize_message(event.message)
    if len(msg) > 80:
        msg = msg[:77] + "..."
    title = f"{event.exception_type}: {msg}{where}".strip().rstrip(":")
    return title
