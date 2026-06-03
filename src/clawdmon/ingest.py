"""Ingest adapters: normalize external error formats into ErrorEvent.

This is what makes clawdmon language-agnostic on day one: rather than requiring a
native SDK for every language, customers already running Sentry or OpenTelemetry
can point their existing pipeline at us and we collapse their payloads into the
canonical schema.

Supported sources:
  - native : payloads already in (or close to) the clawdmon schema
             (this is what the Python/Node/Apple SDKs send)
  - sentry : Sentry "store"/event JSON (exception.values[].stacktrace.frames[])
  - otel   : OTel span with exception event attributes / log record
  - ios    : Apple .ips crash report (JSON header line + JSON body) for
             un-instrumented apps / DiagnosticReports
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from .schema import Breadcrumb, ErrorEvent, Frame, SchemaError


def normalize(payload: Dict[str, Any], source: str = "auto") -> ErrorEvent:
    """Normalize a payload from ``source`` into an ErrorEvent."""
    if source == "auto":
        source = detect_source(payload)
    if source == "sentry":
        return _from_sentry(payload)
    if source == "otel":
        return _from_otel(payload)
    if source in ("ios", "ips"):
        return _from_ios(payload)
    if source == "native":
        ev = ErrorEvent.from_dict(payload)
        ev.source = "native"
        return ev
    raise SchemaError(f"unknown ingest source: {source!r}")


def parse_ips_text(raw: str) -> Dict[str, Any]:
    """Parse an Apple ``.ips`` crash report (header JSON line + body JSON).

    Returns a single merged dict suitable for ``normalize(..., source='ios')``.
    Also tolerates a plain single-JSON-object input.
    """
    raw = raw.strip()
    if not raw:
        raise SchemaError("empty .ips input")
    first_nl = raw.find("\n")
    if first_nl == -1:
        # Single JSON object (no header line).
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SchemaError(f"invalid .ips JSON: {exc}") from exc
    header_str, body_str = raw[:first_nl], raw[first_nl + 1:]
    merged: Dict[str, Any] = {}
    try:
        header = json.loads(header_str)
        if isinstance(header, dict):
            merged.update(header)
    except json.JSONDecodeError:
        pass  # some .ips have no header line; treat whole thing as body
        body_str = raw
    try:
        body = json.loads(body_str)
    except json.JSONDecodeError as exc:
        raise SchemaError(f"invalid .ips body JSON: {exc}") from exc
    if isinstance(body, dict):
        merged.update(body)
    return merged


def detect_source(payload: Dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        raise SchemaError("payload must be a JSON object")
    # Sentry events carry an "exception" with "values", or a platform + event_id.
    if "exception" in payload and isinstance(payload.get("exception"), dict):
        if "values" in payload["exception"]:
            return "sentry"
    if "resourceSpans" in payload or "resource_spans" in payload:
        return "otel"
    if payload.get("source") in ("sentry", "otel", "native", "ios"):
        return payload["source"]
    # Apple .ips crash report: a "threads" array + "usedImages" image table.
    if isinstance(payload.get("threads"), list) and "usedImages" in payload:
        return "ios"
    # OTel exception event shape.
    attrs = payload.get("attributes")
    if isinstance(attrs, (dict, list)) and _otel_attr(attrs, "exception.type"):
        return "otel"
    return "native"


# --- Sentry -----------------------------------------------------------------

def _from_sentry(payload: Dict[str, Any]) -> ErrorEvent:
    exc = payload.get("exception") or {}
    values = exc.get("values") or []
    if not values:
        raise SchemaError("sentry payload has no exception.values")
    # Last value is the most specific exception (Sentry chains causes).
    primary = values[-1]
    frames_raw = ((primary.get("stacktrace") or {}).get("frames")) or []
    frames: List[Frame] = []
    for fr in frames_raw:
        frames.append(
            Frame(
                function=fr.get("function"),
                filename=fr.get("filename"),
                lineno=_int(fr.get("lineno")),
                colno=_int(fr.get("colno")),
                module=fr.get("module"),
                abs_path=fr.get("abs_path"),
                in_app=bool(fr.get("in_app", True)),
                pre_context=fr.get("pre_context") or [],
                context_line=fr.get("context_line"),
                post_context=fr.get("post_context") or [],
            )
        )
    # Sentry frames are oldest-first already (outermost -> crash). Keep order.

    crumbs_raw = (payload.get("breadcrumbs") or {})
    if isinstance(crumbs_raw, dict):
        crumbs_raw = crumbs_raw.get("values") or []
    breadcrumbs = [
        Breadcrumb(
            timestamp=str(c.get("timestamp")) if c.get("timestamp") else None,
            category=c.get("category"),
            level=c.get("level") or "info",
            message=c.get("message") or "",
            data=c.get("data") or {},
        )
        for c in crumbs_raw
        if isinstance(c, dict)
    ]

    tags = payload.get("tags") or {}
    if isinstance(tags, list):  # Sentry sometimes sends [[k, v], ...]
        tags = {str(k): str(v) for k, v in tags}

    return ErrorEvent(
        exception_type=primary.get("type") or "Error",
        message=primary.get("value") or payload.get("message") or "",
        frames=frames,
        release=payload.get("release"),
        commit=_sentry_commit(payload),
        repo=(payload.get("repo")),
        language=payload.get("platform"),
        runtime=((payload.get("contexts") or {}).get("runtime") or {}).get("name"),
        environment=payload.get("environment") or "production",
        server_name=payload.get("server_name"),
        timestamp=str(payload.get("timestamp")) if payload.get("timestamp") else None,
        breadcrumbs=breadcrumbs,
        tags={str(k): str(v) for k, v in tags.items()},
        extra=payload.get("extra") or {},
        sdk_name=((payload.get("sdk") or {}).get("name")),
        sdk_version=((payload.get("sdk") or {}).get("version")),
        source="sentry",
    )


def _sentry_commit(payload: Dict[str, Any]) -> Any:
    # Release is often "package@sha" or just a sha; also check explicit fields.
    rel = payload.get("release") or ""
    if isinstance(rel, str) and "@" in rel:
        candidate = rel.split("@")[-1]
        if _looks_like_sha(candidate):
            return candidate
    return payload.get("commit") or (payload.get("contexts") or {}).get("commit")


# --- Apple .ips crash reports -----------------------------------------------

def _from_ios(payload: Dict[str, Any]) -> ErrorEvent:
    """Normalize an Apple ``.ips`` crash report body into an ErrorEvent.

    Handles both symbolicated (``symbol``/``sourceFile``/``sourceLine`` present)
    and unsymbolicated (``imageOffset`` only) frames, and maps each frame's
    ``imageIndex`` to its binary name via the ``usedImages`` table.
    """
    if not isinstance(payload, dict):
        raise SchemaError("ios payload must be a JSON object")

    exc = payload.get("exception") or {}
    exc_type = exc.get("type") or "Crash"
    signal = exc.get("signal")
    if signal and signal not in str(exc_type):
        exc_type = f"{exc_type} ({signal})"
    termination = payload.get("termination") or {}
    message = (termination.get("reason")
               or exc.get("type")
               or "iOS crash")

    images = payload.get("usedImages")
    if not isinstance(images, list):
        images = []
    app_name = payload.get("app_name") or payload.get("procName")

    def image_name(idx: Any) -> str:
        try:
            i = int(idx)
        except (TypeError, ValueError):
            return "?"
        if i < 0 or i >= len(images):     # reject negative (no Python wrap-around)
            return "?"
        img = images[i]
        return img.get("name", "?") if isinstance(img, dict) else "?"

    # Pick the triggered thread, else the first dict thread. Tolerate a
    # malformed "threads" container without crashing ingestion.
    threads = payload.get("threads")
    if not isinstance(threads, list):
        threads = []
    triggered = next((t for t in threads if isinstance(t, dict)
                      and t.get("triggered")), None)
    if triggered is None:
        triggered = next((t for t in threads if isinstance(t, dict)), None)

    frames_raw = (triggered or {}).get("frames")
    if not isinstance(frames_raw, list):
        frames_raw = []
    frames: List[Frame] = []
    for fr in frames_raw:
        if not isinstance(fr, dict):
            continue
        img = image_name(fr.get("imageIndex"))
        symbol = fr.get("symbol")
        offset = fr.get("imageOffset")
        function = symbol or (f"{img}+{offset}" if offset is not None else None)
        frames.append(Frame(
            function=function,
            filename=fr.get("sourceFile"),
            lineno=_int(fr.get("sourceLine")),
            module=img,
            in_app=bool(app_name and img == app_name),
        ))
    # Apple frames are innermost-first; schema wants outermost-first.
    frames.reverse()

    os_version = payload.get("os_version") or payload.get("osVersion")
    if isinstance(os_version, dict):
        os_version = os_version.get("train") or os_version.get("build")

    return ErrorEvent(
        exception_type=str(exc_type),
        message=str(message),
        frames=frames,
        release=(payload.get("app_version") or payload.get("bundleVersion")
                 or payload.get("appVersion")),
        language="swift",
        runtime=str(os_version) if os_version else None,
        environment="production",
        server_name=payload.get("modelCode") or payload.get("model"),
        timestamp=str(payload.get("timestamp")) if payload.get("timestamp") else None,
        sdk_name="clawdmon-ips",
        source="ios",
    )


# --- OpenTelemetry ----------------------------------------------------------

def _from_otel(payload: Dict[str, Any]) -> ErrorEvent:
    """Normalize an OTel exception.

    Accepts either a flat record with ``attributes`` carrying the
    ``exception.*`` semantic-convention keys, or a single span-event dict.
    """
    attrs = payload.get("attributes")
    if attrs is None:
        # Try a span/event wrapper.
        attrs = (payload.get("event") or {}).get("attributes") or {}
    exc_type = _otel_attr(attrs, "exception.type") or "Error"
    message = _otel_attr(attrs, "exception.message") or ""
    stacktrace = _otel_attr(attrs, "exception.stacktrace") or ""
    frames = _parse_stacktrace_text(str(stacktrace)) if stacktrace else []

    resource = payload.get("resource") or {}
    res_attrs = resource.get("attributes") if isinstance(resource, dict) else {}

    return ErrorEvent(
        exception_type=str(exc_type),
        message=str(message),
        frames=frames,
        release=_otel_attr(res_attrs, "service.version"),
        commit=_otel_attr(res_attrs, "vcs.repository.ref.revision")
        or _otel_attr(attrs, "commit"),
        language=_otel_attr(res_attrs, "telemetry.sdk.language"),
        runtime=_otel_attr(res_attrs, "process.runtime.name"),
        environment=_otel_attr(res_attrs, "deployment.environment") or "production",
        server_name=_otel_attr(res_attrs, "host.name"),
        timestamp=str(payload.get("timestamp")) if payload.get("timestamp") else None,
        source="otel",
    )


def _otel_attr(attrs: Any, key: str) -> Any:
    """Read an attribute from OTel's two encodings: a dict, or a KV list."""
    if isinstance(attrs, dict):
        if key in attrs:
            v = attrs[key]
            return _otel_value(v)
        return None
    if isinstance(attrs, list):
        for kv in attrs:
            if isinstance(kv, dict) and kv.get("key") == key:
                return _otel_value(kv.get("value"))
    return None


def _otel_value(v: Any) -> Any:
    # OTel JSON wraps values as {"stringValue": "..."} etc.
    if isinstance(v, dict):
        for k in ("stringValue", "intValue", "doubleValue", "boolValue"):
            if k in v:
                return v[k]
    return v


def _parse_stacktrace_text(text: str) -> List[Frame]:
    """Best-effort parse of a textual stack trace into frames.

    Handles Python ("File \"x.py\", line N, in func") and a generic
    "at func (file:line)" form used by Node/Java-ish traces. Unparseable lines
    are skipped — frames are advisory; the message+type still fingerprints.
    """
    import re

    frames: List[Frame] = []
    py = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>.+)')
    # Non-greedy file + end-anchored line/col so Windows drive letters survive.
    node = re.compile(
        r"at (?:(?P<func>.+?) )?\(?(?P<file>.+?):(?P<line>\d+)(?::\d+)?\)?\s*$"
    )
    for line in text.splitlines():
        line = line.strip()
        m = py.search(line)
        if m:
            frames.append(
                Frame(
                    filename=m.group("file"),
                    lineno=int(m.group("line")),
                    function=m.group("func").strip(),
                )
            )
            continue
        m = node.search(line)
        if m and m.group("file"):
            func = (m.group("func") or "").strip() or None
            frames.append(
                Frame(
                    function=func,
                    filename=m.group("file"),
                    lineno=int(m.group("line")),
                )
            )
    return frames


def _int(v: Any) -> Any:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _looks_like_sha(s: str) -> bool:
    """Heuristic: does a release suffix look like a git commit SHA?

    Requires 7-40 hex chars that are *mixed* (at least one digit AND at least
    one a-f letter). This rejects English words that happen to be hex
    (``facade``, ``decade``, ``deadbeef`` — all letters) and pure-decimal build
    numbers (``1234567`` — all digits), both of which produced false-positive
    "commits" before. Real abbreviated/full SHAs are virtually always mixed.
    """
    s = s.strip().lower()
    if not (7 <= len(s) <= 40):
        return False
    if not all(c in "0123456789abcdef" for c in s):
        return False
    has_digit = any(c.isdigit() for c in s)
    has_alpha = any(c in "abcdef" for c in s)
    return has_digit and has_alpha
