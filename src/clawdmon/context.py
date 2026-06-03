"""Source-context gathering.

The single biggest lever on diagnosis quality is showing the model the *actual
code* at the crash site, not just the stack text. This module maps in-app
frames to source files in the customer's repo and extracts surrounding lines.

If frames already carry captured context lines (Sentry/native SDKs do this),
we use those and skip disk access entirely.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional

from .schema import ErrorEvent, Frame


@dataclass
class FrameContext:
    frame: Frame
    resolved_path: Optional[str] = None
    start_line: int = 0
    lines: List[str] = field(default_factory=list)  # raw source lines
    crash_offset: int = -1  # index into ``lines`` of the crash line, or -1

    def render(self) -> str:
        if not self.lines:
            return f"(no source available for {self.frame.location()})"
        out = []
        for i, text in enumerate(self.lines):
            lineno = self.start_line + i
            marker = ">" if i == self.crash_offset else " "
            out.append(f"{marker} {lineno:>5} | {text}")
        return "\n".join(out)


@dataclass
class CodeContext:
    frames: List[FrameContext] = field(default_factory=list)

    def primary(self) -> Optional[FrameContext]:
        return self.frames[0] if self.frames else None


def gather(
    event: ErrorEvent,
    repo_path: str = ".",
    window: int = 8,
    max_frames: int = 3,
) -> CodeContext:
    """Gather source context for the most relevant in-app frames."""
    contexts: List[FrameContext] = []
    # Innermost in-app frames first (crash site is most relevant).
    candidates = [f for f in reversed(event.frames) if f.in_app] or list(
        reversed(event.frames)
    )
    for fr in candidates[:max_frames]:
        contexts.append(_context_for_frame(fr, repo_path, window))
    return CodeContext(frames=contexts)


def _context_for_frame(frame: Frame, repo_path: str, window: int) -> FrameContext:
    # 1) Use SDK-captured context if present.
    if frame.context_line is not None or frame.pre_context or frame.post_context:
        pre = list(frame.pre_context or [])
        post = frame.post_context or []
        # If there are more pre-context lines than the file can hold above the
        # crash line, trim the excess so the rendered line numbers stay aligned
        # (start_line + crash_offset == lineno) and start_line stays >= 1.
        if frame.lineno is not None and len(pre) > frame.lineno - 1:
            pre = pre[len(pre) - (frame.lineno - 1):]
        lines = list(pre)
        crash_offset = len(lines)
        lines.append(frame.context_line or "")
        lines.extend(post)
        start = (frame.lineno - len(pre)) if frame.lineno is not None else 1
        return FrameContext(
            frame=frame,
            resolved_path=frame.filename or frame.abs_path,
            start_line=max(start, 1),
            lines=lines,
            crash_offset=crash_offset,
        )

    # 2) Read from disk.
    path = _resolve_path(frame, repo_path)
    if not path or frame.lineno is None:
        return FrameContext(frame=frame, resolved_path=path)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            all_lines = fh.read().splitlines()
    except OSError:
        return FrameContext(frame=frame, resolved_path=path)

    idx = frame.lineno - 1
    if idx < 0 or idx >= len(all_lines):
        return FrameContext(frame=frame, resolved_path=path)
    start = max(0, idx - window)
    end = min(len(all_lines), idx + window + 1)
    return FrameContext(
        frame=frame,
        resolved_path=path,
        start_line=start + 1,
        lines=all_lines[start:end],
        crash_offset=idx - start,
    )


def _resolve_path(frame: Frame, repo_path: str) -> Optional[str]:
    """Resolve a frame's file to a readable path inside ``repo_path``.

    Refuses to escape ``repo_path`` (directory-traversal guard) so a malicious
    or malformed event cannot make us read arbitrary files on the host.
    """
    repo_abs = os.path.realpath(repo_path)
    candidates = []
    if frame.abs_path:
        candidates.append(frame.abs_path)
    if frame.filename:
        candidates.append(frame.filename)
        candidates.append(os.path.join(repo_path, frame.filename))
    for cand in candidates:
        if not cand:
            continue
        real = os.path.realpath(cand)
        if not os.path.isfile(real):
            continue
        # Containment check: real must be within repo_abs.
        if real == repo_abs or real.startswith(repo_abs + os.sep):
            return real
    return None
