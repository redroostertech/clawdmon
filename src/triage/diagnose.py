"""Diagnosis engine: event + source context -> structured Diagnosis.

Builds a prompt from the normalized event and gathered code context, calls the
configured LLM backend, and parses the JSON response into a Diagnosis. Robust to
models that wrap JSON in prose or markdown fences.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import List, Optional

from .config import Config
from .context import CodeContext, gather
from .fingerprint import fingerprint, short_title
from .llm import LLMBackend, LLMError, get_backend
from .schema import ErrorEvent

SYSTEM_PROMPT = (
    "You are a senior software engineer doing root-cause analysis on a "
    "production error. You are given an exception, its stack trace, and the "
    "source code at the crash site. Respond with a STRICT JSON object and "
    "nothing else, using these keys:\n"
    '  "summary": one sentence describing the failure,\n'
    '  "root_cause": 2-4 sentences on why it happens,\n'
    '  "fix_strategies": array of 2-5 concrete, ordered fix options,\n'
    '  "suggested_patch": a unified diff that fixes it, or "" if unsure,\n'
    '  "confidence": one of "low", "medium", "high".\n'
    "Do not include backticks or commentary outside the JSON."
)


@dataclass
class Diagnosis:
    fingerprint: str
    title: str
    summary: str = ""
    root_cause: str = ""
    fix_strategies: List[str] = field(default_factory=list)
    suggested_patch: str = ""
    confidence: str = "low"
    backend: str = ""
    error: Optional[str] = None  # set if the LLM call failed

    def ok(self) -> bool:
        return self.error is None


def build_prompt(event: ErrorEvent, ctx: CodeContext) -> str:
    lines = [
        f"Exception type: {event.exception_type}",
        f"Message: {event.message}",
        f"Language/runtime: {event.language or '?'} / {event.runtime or '?'}",
        f"Environment: {event.environment}",
        f"Release/commit: {event.release or '?'} / {event.commit or '?'}",
        "",
        "Stack trace (outermost first):",
    ]
    for fr in event.frames:
        flag = "" if fr.in_app else "  [lib]"
        lines.append(f"  {fr.location()} in {fr.function or '?'}{flag}")

    if event.breadcrumbs:
        lines.append("")
        lines.append("Recent breadcrumbs (oldest first):")
        for bc in event.breadcrumbs[-10:]:
            lines.append(f"  [{bc.level}] {bc.category or ''} {bc.message}".rstrip())

    for i, fc in enumerate(ctx.frames):
        if not fc.lines:
            continue
        loc = fc.resolved_path or fc.frame.location()
        lines.append("")
        lines.append(f"Source context #{i + 1} ({loc}):")
        lines.append(fc.render())

    lines.append("")
    lines.append("Return the JSON diagnosis now.")
    return "\n".join(lines)


def diagnose(
    event: ErrorEvent,
    cfg: Config,
    backend: Optional[LLMBackend] = None,
) -> Diagnosis:
    fp = fingerprint(event)
    title = short_title(event)
    ctx = gather(event, repo_path=cfg.repo_path)
    prompt = build_prompt(event, ctx)
    backend = backend or get_backend(cfg)

    try:
        raw = backend.complete(SYSTEM_PROMPT, prompt)
    except LLMError as exc:
        return Diagnosis(
            fingerprint=fp,
            title=title,
            backend=cfg.llm_backend,
            error=str(exc),
        )

    parsed = _parse_json(raw)
    if parsed is None:
        # Model returned prose, not JSON. Preserve it as the root cause rather
        # than failing the whole diagnosis.
        return Diagnosis(
            fingerprint=fp,
            title=title,
            summary=title,
            root_cause=raw.strip()[:4000],
            backend=cfg.llm_backend,
            confidence="low",
        )

    return Diagnosis(
        fingerprint=fp,
        title=title,
        summary=str(parsed.get("summary", "")),
        root_cause=str(parsed.get("root_cause", "")),
        fix_strategies=[str(s) for s in (parsed.get("fix_strategies") or [])],
        suggested_patch=str(parsed.get("suggested_patch", "") or ""),
        confidence=str(parsed.get("confidence", "low")),
        backend=cfg.llm_backend,
    )


_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _parse_json(raw: str) -> Optional[dict]:
    if not raw:
        return None
    raw = raw.strip()
    # Direct parse.
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else None
    except json.JSONDecodeError:
        pass
    # Fenced code block.
    m = _FENCE.search(raw)
    if m:
        try:
            v = json.loads(m.group(1))
            return v if isinstance(v, dict) else None
        except json.JSONDecodeError:
            pass
    # First balanced {...} span.
    start = raw.find("{")
    if start >= 0:
        depth = 0
        for i in range(start, len(raw)):
            if raw[i] == "{":
                depth += 1
            elif raw[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        v = json.loads(raw[start : i + 1])
                        return v if isinstance(v, dict) else None
                    except json.JSONDecodeError:
                        return None
    return None
