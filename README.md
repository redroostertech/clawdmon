# Clawdmon — AI-native debugging

> Catches your errors mid-air and hands back a fix. "nodemon for production errors."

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
**OpenTelemetry**? Point them at the ingest endpoint and clawdmon normalizes their
payloads into one canonical schema — language-agnostic on day one.

## Install

```bash
pip install -e .            # installs the `clawdmon` CLI
# or run without installing:  PYTHONPATH=src python3 -m clawdmon ...
```

## Hands-free (zero-config) — `init` + `run`

Like nodemon, but it configures itself. From inside any project:

```bash
clawdmon init        # detects the project, reasons about it, writes clawdmon.json
clawdmon run         # captures errors hands-free per that config
```

`init` runs **deterministic detection** (manifest files → language/framework/run
command) and then an **AI profiling pass** using your local Claude Code or Codex
CLI to confirm the entry point and capture mode. It picks one of:

- **watch** — Python / Node / Go / Rust / … : wraps your run command and tails
  its output (zero code changes). `clawdmon run` just works.
- **sdk** — iOS / Android / compiled apps that can't be wrapped: prints exact
  steps to embed the capture SDK (e.g. ClawdmonKit), and `clawdmon run` starts
  the ingest server.

It's plugin-based (`python`, `node`, `generic-process`, `ios`), so special-case
platforms are handled as plugins rather than bolted on.

## Quickstart (manual)

**1. Wrap a process (no SDK needed)** — like nodemon, you still see your logs:

```bash
clawdmon watch -- python examples/buggy_app.py
clawdmon report                       # list captured errors + report paths
```

**2. Instrument an app with the SDK** and run the ingest server:

```bash
clawdmon serve --port 5305            # terminal 1
```
```python
# terminal 2 — your app
import clawdmon_sdk
clawdmon_sdk.init(dsn="http://localhost:5305", release="myapp@1.2.3",
                commit="<git-sha>")     # commit links errors to source
```
```js
// Node
const clawdmon = require('clawdmon');
clawdmon.init({ dsn: 'http://localhost:5305', release: 'myapp@1.2.3' });
```
```swift
// iOS / macOS — embed ClawdmonKit (works on simulator and device)
import ClawdmonKit
Clawdmon.start(dsn: "http://localhost:5305", release: "ADIO@1.4.0", commit: "abc1234")
```
For iOS specifics (device LAN IP, ATS, `.ips` crash-report ingest, symbolication), see **[docs/IOS.md](docs/IOS.md)**.

**3. Diagnose a single event** (e.g. a Sentry payload) from a file or stdin:

```bash
clawdmon diagnose event.json --source sentry
cat event.json | clawdmon diagnose - --source auto
```

## LLM backends

Clawdmon can diagnose with a raw API **or with the agentic coding CLIs you
already run locally** — so the same agent that fixes your code also triages it.

| Backend | Drives | Notes |
|---|---|---|
| `mock` | nothing (offline) | Default. Runs with no network/keys; used in tests. |
| `openai` | OpenAI-compatible `/chat/completions` | Works with **lana-proxy**. |
| `anthropic` | Anthropic Messages API | Needs `CLAWDMON_LLM_API_KEY`. |
| `claude_code` | local **Claude Code** CLI (`claude -p`) | Headless; unwraps the JSON result envelope. |
| `codex` | local **Codex** CLI (`codex exec`) | Non-interactive. |
| `cli` | **any** agentic CLI (e.g. `lana-code`) | Set `llm_cli_command`. |

```bash
# Use your local Claude Code install to diagnose:
export CLAWDMON_LLM_BACKEND=claude_code
export CLAWDMON_LLM_MODEL=claude-sonnet-4-6     # optional

# Or Codex:
export CLAWDMON_LLM_BACKEND=codex

# Or route through lana-proxy (OpenAI-compatible):
export CLAWDMON_LLM_BACKEND=openai
export CLAWDMON_LLM_BASE_URL=http://localhost:5304/v1

# Or ANY other CLI via a command template:
export CLAWDMON_LLM_BACKEND=cli
export CLAWDMON_LLM_CLI_COMMAND="lana-code --print"        # prompt via stdin
# (use a {prompt} placeholder to pass the prompt as an argument instead)
```

The `cli`/`claude_code`/`codex` backends deliver the prompt on stdin (or via a
`{prompt}` placeholder), so large source-context prompts never hit ARG_MAX. The
diagnosis parser tolerates agent chatter — it extracts the JSON even if the CLI
wraps it in prose or code fences.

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

Env vars (`CLAWDMON_*`) or a JSON file (`--config clawdmon.json`). Key settings:
`tier`, `llm_backend`, `llm_base_url`, `cooldown_seconds`, `repo_path`,
`auto_fix`, `auto_open_pr`, `test_command`, `jira_*`. See `docs/SCHEMA.md` and
`src/clawdmon/config.py`.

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
