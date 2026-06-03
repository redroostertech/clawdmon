"""Normalized error-event schema — the language-agnostic core of clawdmon.

Aligned with OpenTelemetry exception semantic conventions
(https://opentelemetry.io/docs/specs/semconv/exceptions/) so that events
produced by native SDKs, Sentry webhooks, and OTel pipelines all collapse
into one canonical shape. Everything downstream (dedup, diagnosis, reports,
the fix pipeline) operates only on this shape and is therefore language
agnostic.

Pure stdlib. Python 3.9 compatible.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = "1.0"

# Hard caps applied at parse time so an oversized payload cannot exhaust memory
# or balloon downstream prompts. Frames keep the outermost head + innermost tail
# (the crash site is innermost) so the cap never hides the relevant frames.
MAX_FRAMES = 250
_FRAME_HEAD = 30
MAX_BREADCRUMBS = 100


class SchemaError(ValueError):
    """Raised when an incoming payload cannot be coerced into an ErrorEvent."""


@dataclass
class Frame:
    """A single stack frame.

    ``in_app`` marks frames that belong to the customer's code (as opposed to
    framework/stdlib frames). The diagnosis engine prefers in-app frames when
    deciding which source to read, because those are the ones a fix can touch.
    """

    function: Optional[str] = None
    filename: Optional[str] = None
    lineno: Optional[int] = None
    colno: Optional[int] = None
    module: Optional[str] = None
    abs_path: Optional[str] = None
    in_app: bool = True
    # Optional captured source lines for richer diagnosis without repo access.
    pre_context: List[str] = field(default_factory=list)
    context_line: Optional[str] = None
    post_context: List[str] = field(default_factory=list)

    def location(self) -> str:
        loc = self.filename or self.abs_path or self.module or "<unknown>"
        if self.lineno is not None:
            loc = f"{loc}:{self.lineno}"
        return loc

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Frame":
        if not isinstance(d, dict):
            raise SchemaError(f"frame must be an object, got {type(d).__name__}")
        lineno = _opt_int(d.get("lineno"), "lineno")
        colno = _opt_int(d.get("colno"), "colno")
        return Frame(
            function=_opt_str(d.get("function")),
            filename=_opt_str(d.get("filename")),
            lineno=lineno,
            colno=colno,
            module=_opt_str(d.get("module")),
            abs_path=_opt_str(d.get("abs_path")),
            in_app=bool(d.get("in_app", True)),
            pre_context=_str_list(d.get("pre_context")),
            context_line=_opt_str(d.get("context_line")),
            post_context=_str_list(d.get("post_context")),
        )


@dataclass
class Breadcrumb:
    """A timestamped event leading up to the error (logs, http calls, state).

    Breadcrumbs are the repro fuel for the Pro pipeline: they describe what the
    program was doing right before it failed.
    """

    timestamp: Optional[str] = None
    category: Optional[str] = None
    level: str = "info"
    message: str = ""
    data: Dict[str, Any] = field(default_factory=dict)

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "Breadcrumb":
        if not isinstance(d, dict):
            raise SchemaError("breadcrumb must be an object")
        data = d.get("data") or {}
        if not isinstance(data, dict):
            data = {"value": data}
        return Breadcrumb(
            timestamp=_opt_str(d.get("timestamp")),
            category=_opt_str(d.get("category")),
            level=_opt_str(d.get("level")) or "info",
            message=_opt_str(d.get("message")) or "",
            data=data,
        )


@dataclass
class ErrorEvent:
    """The canonical, normalized error event.

    The two fields that make autonomous fixing possible are ``release`` and
    ``commit``: they tie a production error to the exact source revision it came
    from, so the fix pipeline checks out the right code rather than guessing
    against a drifted default branch.
    """

    # Identity / classification
    exception_type: str = "Error"
    message: str = ""
    # Stack frames ordered outermost -> innermost (crash site last), matching
    # OTel/Python convention. report/context use frames[-1] as the crash site.
    frames: List[Frame] = field(default_factory=list)

    # Source linkage (critical for the fix pipeline)
    release: Optional[str] = None
    commit: Optional[str] = None
    repo: Optional[str] = None

    # Runtime context
    language: Optional[str] = None
    runtime: Optional[str] = None
    environment: str = "production"
    server_name: Optional[str] = None

    # Telemetry
    timestamp: Optional[str] = None
    breadcrumbs: List[Breadcrumb] = field(default_factory=list)
    tags: Dict[str, str] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)

    # Provenance
    sdk_name: Optional[str] = None
    sdk_version: Optional[str] = None
    source: str = "native"  # native | sentry | otel
    schema_version: str = SCHEMA_VERSION

    def crash_frame(self) -> Optional[Frame]:
        """Best frame to anchor diagnosis on: innermost in-app frame, else innermost."""
        for fr in reversed(self.frames):
            if fr.in_app and (fr.filename or fr.abs_path):
                return fr
        return self.frames[-1] if self.frames else None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def to_json(self, indent: Optional[int] = None) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True, default=str)

    @staticmethod
    def from_dict(d: Dict[str, Any]) -> "ErrorEvent":
        if not isinstance(d, dict):
            raise SchemaError("event must be a JSON object")
        exc_type = _opt_str(d.get("exception_type")) or _opt_str(d.get("type"))
        if not exc_type:
            raise SchemaError("event requires 'exception_type'")
        raw_frames = d.get("frames") or []
        if len(raw_frames) > MAX_FRAMES:
            raw_frames = raw_frames[:_FRAME_HEAD] + raw_frames[-(MAX_FRAMES - _FRAME_HEAD):]
        frames = [Frame.from_dict(f) for f in raw_frames]
        raw_crumbs = d.get("breadcrumbs") or []
        if len(raw_crumbs) > MAX_BREADCRUMBS:
            raw_crumbs = raw_crumbs[-MAX_BREADCRUMBS:]  # most recent are most useful
        breadcrumbs = [Breadcrumb.from_dict(b) for b in raw_crumbs]
        tags = d.get("tags") or {}
        if not isinstance(tags, dict):
            raise SchemaError("'tags' must be an object")
        ev = ErrorEvent(
            exception_type=exc_type,
            message=_opt_str(d.get("message")) or "",
            frames=frames,
            release=_opt_str(d.get("release")),
            commit=_opt_str(d.get("commit")),
            repo=_opt_str(d.get("repo")),
            language=_opt_str(d.get("language")),
            runtime=_opt_str(d.get("runtime")),
            environment=_opt_str(d.get("environment")) or "production",
            server_name=_opt_str(d.get("server_name")),
            timestamp=_opt_str(d.get("timestamp")),
            breadcrumbs=breadcrumbs,
            tags={str(k): str(v) for k, v in tags.items()},
            extra=d.get("extra") or {},
            sdk_name=_opt_str(d.get("sdk_name")),
            sdk_version=_opt_str(d.get("sdk_version")),
            source=_opt_str(d.get("source")) or "native",
            schema_version=_opt_str(d.get("schema_version")) or SCHEMA_VERSION,
        )
        return ev

    @staticmethod
    def from_json(raw: str) -> "ErrorEvent":
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"invalid JSON: {exc}") from exc
        return ErrorEvent.from_dict(data)


# --- coercion helpers -------------------------------------------------------

def _opt_str(v: Any) -> Optional[str]:
    if v is None:
        return None
    if isinstance(v, str):
        return v
    return str(v)


def _opt_int(v: Any, field_name: str) -> Optional[int]:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError) as exc:
        raise SchemaError(f"'{field_name}' must be an integer, got {v!r}") from exc


def _str_list(v: Any) -> List[str]:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [s if isinstance(s, str) else str(s) for s in v]
    return [str(v)]
