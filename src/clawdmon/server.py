"""HTTP ingest server (stdlib http.server).

Endpoints:
  GET  /healthz            -> liveness
  GET  /stats              -> dedup summary (occurrences, counts)
  POST /events?source=...  -> ingest one event (native|sentry|otel|auto)
  POST /sentry             -> Sentry webhook alias (source=sentry)
  POST /otel               -> OTel alias (source=otel)

Intentionally minimal and synchronous: one request, one event, processed
inline. For real scale this would sit behind a queue, but the contract — POST a
payload, get back the fingerprint/report — stays the same.
"""
from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .config import Config
from .engine import Engine
from .ingest import normalize
from .schema import SchemaError

log = logging.getLogger("clawdmon.server")

MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MiB cap to bound memory per request


class _Handler(BaseHTTPRequestHandler):
    server_version = "clawdmon/1.0"
    engine: Engine = None  # set on the server instance subclass
    # Reset slow/idle clients instead of parking a thread on them indefinitely
    # (mitigates trivial slowloris-style connection exhaustion).
    timeout = 15

    def log_message(self, fmt, *args):  # route through logging, not stderr
        log.info("%s - %s", self.address_string(), fmt % args)

    # --- helpers ---
    def _send(self, code: int, body: dict) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _read_body(self) -> Optional[bytes]:
        try:
            length = int(self.headers.get("Content-Length", 0))
        except (TypeError, ValueError):
            self._send(400, {"error": "invalid Content-Length"})
            return None
        if length <= 0:
            self._send(400, {"error": "empty body"})
            return None
        if length > MAX_BODY_BYTES:
            self._send(413, {"error": "payload too large"})
            return None
        return self.rfile.read(length)

    def _route(self) -> Tuple[str, dict]:
        parsed = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        return parsed.path.rstrip("/") or "/", query

    # --- handlers ---
    def do_GET(self):
        path, _ = self._route()
        if path == "/healthz":
            self._send(200, {"status": "ok"})
        elif path == "/stats":
            occ = self.engine.store.all()
            self._send(200, {
                "unique_errors": len(occ),
                "total_occurrences": sum(o.count for o in occ.values()),
                "errors": [
                    {"fingerprint": o.fingerprint, "title": o.title,
                     "count": o.count, "report": o.report_path,
                     "ticket": o.ticket}
                    for o in sorted(occ.values(), key=lambda x: -x.count)
                ],
            })
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        path, query = self._route()
        source = query.get("source", "auto")
        if path == "/sentry":
            source = "sentry"
        elif path == "/otel":
            source = "otel"
        elif path != "/events":
            self._send(404, {"error": "not found"})
            return

        body = self._read_body()
        if body is None:
            return
        try:
            payload = json.loads(body.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send(400, {"error": f"invalid JSON: {exc}"})
            return

        try:
            event = normalize(payload, source=source)
        except SchemaError as exc:
            self._send(422, {"error": str(exc)})
            return

        try:
            result = self.engine.process(event)
        except Exception:  # never expose internal details to clients
            # Details (paths, git/gh stderr, config) stay in the server log only.
            log.exception("engine.process failed")
            self._send(500, {"error": "internal error"})
            return

        self._send(202, {
            "fingerprint": result.fingerprint,
            "title": result.title,
            "is_new": result.is_new,
            "diagnosed": result.diagnosed,
            "suppressed": result.suppressed,
            "occurrences": result.occurrences,
            "report": result.report_path,
            "pipeline": result.pipeline_result,
        })


def make_server(cfg: Config, engine: Optional[Engine] = None) -> ThreadingHTTPServer:
    engine = engine or Engine(cfg)

    class Handler(_Handler):
        pass

    Handler.engine = engine
    httpd = ThreadingHTTPServer((cfg.host, cfg.port), Handler)
    httpd.daemon_threads = True  # don't let lingering client threads block shutdown
    return httpd


def serve(cfg: Config, engine: Optional[Engine] = None) -> None:
    httpd = make_server(cfg, engine)
    host, port = httpd.server_address[:2]
    log.info("clawdmon ingest server listening on http://%s:%s (tier=%s, llm=%s)",
             host, port, cfg.tier, cfg.llm_backend)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.shutdown()
        httpd.server_close()
