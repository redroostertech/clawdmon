# triage — AI-native debugging

Watch logs / capture errors → normalize → dedupe → **diagnose with an LLM** →
write a markdown report. On the **Pro** tier, open a ticket and an autonomous
**fix → test → PR** for the bug.

Think "nodemon for errors": the same watch-and-react loop you know from file
watchers, but the trigger is a production error and the reaction is a
root-cause analysis (and, optionally, a pull request) instead of a restart.

```
 capture ──► normalize ──► fingerprint ──► dedupe ──► diagnose ──► report.md   (free)
 (SDK/watch/   (schema)     (stable hash)  (cooldown)  (LLM +                    │
  Sentry/OTel)                                          source ctx)             ▼
                                                              ticket ─► worktree ─► fix ─► test ─► PR   (pro)
```

Pure-Python, **zero third-party dependencies** (stdlib only). Python 3.8+.

## Why it works without rewriting your logging

Errors are captured from the **runtime's exception mechanism** (Python
`sys.excepthook`, Node `uncaughtException`, …) — not by parsing log strings. You
add two lines of init; you don't rewrite how you log. Already on **Sentry** or
**OpenTelemetry**? Point them at the ingest endpoint and triage normalizes their
payloads into one canonical schema — language-agnostic on day one.

## Install

```bash
pip install -e .            # installs the `triage` CLI
# or run without installing:  PYTHONPATH=src python3 -m triage ...
```

## Quickstart

**1. Wrap a process (no SDK needed)** — like nodemon, you still see your logs:

```bash
triage watch -- python examples/buggy_app.py
triage report                       # list captured errors + report paths
```

**2. Instrument an app with the SDK** and run the ingest server:

```bash
triage serve --port 5305            # terminal 1
```
```python
# terminal 2 — your app
import triage_sdk
triage_sdk.init(dsn="http://localhost:5305", release="myapp@1.2.3",
                commit="<git-sha>")     # commit links errors to source
```
```js
// Node
const triage = require('triage');
triage.init({ dsn: 'http://localhost:5305', release: 'myapp@1.2.3' });
```

**3. Diagnose a single event** (e.g. a Sentry payload) from a file or stdin:

```bash
triage diagnose event.json --source sentry
cat event.json | triage diagnose - --source auto
```

## LLM backends

`mock` (offline, default — runs with no network/keys), `openai`
(OpenAI-compatible; works with **lana-proxy**), `anthropic` (Claude), `codex`
(local `codex` CLI). Configure via env or config file:

```bash
export TRIAGE_LLM_BACKEND=openai
export TRIAGE_LLM_BASE_URL=http://localhost:5304/v1   # lana-proxy
export TRIAGE_LLM_MODEL=claude-sonnet-4-6
```

## Tiers

| | Free | Pro |
|---|---|---|
| Capture (SDK / watch / Sentry / OTel) | ✓ | ✓ |
| Dedup + fingerprint | ✓ | ✓ |
| LLM diagnosis → markdown report | ✓ | ✓ |
| Jira/ticket creation | – | ✓ |
| Autonomous fix → test → PR | – | ✓ |

### Pro pipeline safety (by design)

- Works only inside an **isolated git worktree on a new branch**.
- **Never** pushes to or merges the default branch; **never** auto-merges a PR.
- `auto_fix=false` (default) stops at a **diagnosed ticket** with the proposed
  patch attached — no code is changed.
- A PR is opened only when `auto_open_pr=true` **and** the configured
  `test_command` passes against the patched worktree.

## Configuration

Env vars (`TRIAGE_*`) or a JSON file (`--config triage.json`). Key settings:
`tier`, `llm_backend`, `llm_base_url`, `cooldown_seconds`, `repo_path`,
`auto_fix`, `auto_open_pr`, `test_command`, `jira_*`. See `docs/SCHEMA.md` and
`src/triage/config.py`.

## Development

```bash
pip install -e ".[dev]"
python -m pytest -q
```

## Status / scope

This is a working MVP foundation: every layer is implemented and tested
end-to-end. It is **not** yet a hosted multi-tenant SaaS — auth, billing,
quotas, durable queueing, and horizontal scale are intentionally out of scope
for v1. See `docs/ARCHITECTURE.md` for what's production-grade vs. scaffolded.

## License

Apache-2.0.
