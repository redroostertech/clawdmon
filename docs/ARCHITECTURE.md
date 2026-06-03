# Architecture

## The one idea

Everything downstream of capture operates on a single **normalized error event**
(`clawdmon.schema.ErrorEvent`). Capture is per-language and thin; the valuable,
language-agnostic logic (dedup, diagnosis, reporting, fixing) is written once
against that schema. Adopting OpenTelemetry's exception semantics as the schema
shape keeps us interoperable with existing telemetry.

```
Sources                Normalize           Core (language-agnostic)
─────────              ─────────           ────────────────────────
SDK (py/node) ─┐
Sentry webhook ─┼─► ingest.normalize ─► ErrorEvent ─► fingerprint ─► dedup
OTel export   ─┤                                          │
log watcher   ─┘                                          ▼
                                          diagnose (context + LLM) ─► report.md
                                                          │
                                                   (pro) pipeline ─► ticket/worktree/PR
```

## Modules

| Module | Responsibility |
|---|---|
| `schema.py` | Canonical `ErrorEvent` / `Frame` / `Breadcrumb`; (de)serialization + validation. |
| `ingest.py` | Normalize native / Sentry / OTel payloads into `ErrorEvent`. |
| `fingerprint.py` | Stable content hash of an error's structure (noise-scrubbed). |
| `dedup.py` | Fingerprint-keyed occurrence store with cooldown (atomic JSON). |
| `context.py` | Map in-app frames to source; extract crash-site lines (sandboxed to repo). |
| `llm.py` | Pluggable backends: `mock`, `openai`, `anthropic`, `codex`. |
| `diagnose.py` | Build prompt → call backend → parse structured `Diagnosis`. |
| `report.py` | Render `Diagnosis` + event → markdown, one file per fingerprint. |
| `engine.py` | The pipeline every event flows through (used by server/watch/CLI). |
| `watch.py` | nodemon-style process wrapper; multi-line stack-trace assembly. |
| `server.py` | stdlib HTTP ingest endpoints (`/events`, `/sentry`, `/otel`, `/stats`). |
| `pipeline.py` | Pro: ticket → worktree → patch → test → PR, with guardrails. |
| `cli.py` | `serve` / `watch` / `diagnose` / `report` / `version`. |

## Design decisions

- **Fingerprint excludes line numbers.** The same bug shifts lines as
  surrounding code changes; function + normalized file path is stable enough to
  group and granular enough to separate distinct bugs.
- **Cooldown, not just count.** A hot error loop must not fire thousands of LLM
  calls. After a diagnosis, repeats within `cooldown_seconds` are counted and
  suppressed.
- **Context-gathering is sandboxed.** `context.py` refuses to read files outside
  `repo_path` (directory-traversal guard) — a malformed/malicious event cannot
  exfiltrate host files.
- **The pipeline degrades, never crashes ingestion.** Any pipeline failure is
  caught and recorded on the result; it never propagates into capture.
- **`commit`/`release` are first-class.** They tie a production error to the
  exact revision, which is what makes autonomous fixing possible.

## Production-grade vs. scaffolded (honest status)

**Solid for an MVP:** the schema, normalization, fingerprint/dedup, source
context + traversal guard, diagnosis with pluggable backends + robust JSON
parsing, markdown reports, the process watcher's multi-line assembly, and the
pipeline guardrails. All covered by tests.

**Scaffolded / needs hardening before commercial scale:**
- **Persistence** is a single JSON file (fine for one host; swap `DedupStore`
  for Redis/Postgres behind the same interface for scale).
- **Server** is synchronous stdlib `http.server` with no auth/rate-limiting;
  put it behind a queue + authn/z and a real WSGI/ASGI stack.
- **Multi-tenancy, billing, quotas** are absent (the free/pro split is a config
  flag, not an account system).
- **PII scrubbing** of breadcrumbs/payloads is not yet implemented.
- **Repro fidelity** for the fix pipeline is best-effort (breadcrumbs only);
  capturing request payloads/inputs for deterministic repro is future work.
