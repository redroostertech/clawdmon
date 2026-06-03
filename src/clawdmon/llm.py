"""Pluggable LLM backends.

A backend takes a prompt (system + user) and returns text. The diagnosis engine
asks for JSON and parses it, so backends only need to return a string.

Backends:
  - mock        : deterministic, offline. Used in tests / when no LLM is set up.
  - openai      : OpenAI-compatible /chat/completions (works with lana-proxy).
  - anthropic   : Anthropic Messages API (Claude).
  - claude_code : the local Claude Code CLI (`claude -p`, headless).
  - codex       : the local Codex CLI (`codex exec`, non-interactive).
  - cli         : any agentic CLI via a configured command template
                  (e.g. lana-code) — set llm_cli_command.

The agentic-CLI backends (claude_code / codex / cli) let clawdmon reuse the
exact coding agents you already run locally to diagnose errors, instead of a
raw API. Only stdlib (urllib/subprocess) is used so clawdmon stays dep-free.
"""
from __future__ import annotations

import json
import shlex
import subprocess
from typing import List, Optional

import urllib.error
import urllib.request

from .config import Config


class LLMError(RuntimeError):
    pass


class LLMBackend:
    def complete(self, system: str, user: str) -> str:
        raise NotImplementedError


def get_backend(cfg: Config) -> "LLMBackend":
    name = cfg.llm_backend
    if name == "mock":
        return MockBackend()
    if name == "openai":
        return OpenAIBackend(cfg)
    if name == "anthropic":
        return AnthropicBackend(cfg)
    if name in ("claude_code", "claude-code"):
        return ClaudeCodeBackend(cfg)
    if name == "codex":
        return CodexBackend(cfg)
    if name == "cli":
        return CommandBackend(cfg)
    raise LLMError(f"unknown backend {name!r}")


class MockBackend(LLMBackend):
    """Offline deterministic backend.

    Returns a structurally valid diagnosis JSON derived from the prompt so the
    full pipeline (and tests) runs end-to-end with no network or API keys.
    """

    def complete(self, system: str, user: str) -> str:
        # Pull the exception type out of the user prompt if present, for a
        # slightly less generic mock response.
        exc = "the error"
        for line in user.splitlines():
            if line.startswith("Exception type:"):
                exc = line.split(":", 1)[1].strip() or exc
                break
        diagnosis = {
            "summary": f"Automated diagnosis of {exc} (mock backend).",
            "root_cause": (
                "Mock backend: no live model configured. The crash frame and "
                "surrounding source are included below for manual review."
            ),
            "fix_strategies": [
                "Validate inputs at the crash site before use.",
                "Add a guard / null-check for the failing value.",
                "Write a regression test reproducing this stack trace.",
            ],
            "suggested_patch": "",
            "confidence": "low",
        }
        return json.dumps(diagnosis)


class OpenAIBackend(LLMBackend):
    def __init__(self, cfg: Config):
        self.base_url = (cfg.llm_base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = cfg.llm_model or "gpt-4o-mini"
        self.api_key = cfg.llm_api_key
        self.timeout = cfg.llm_timeout

    def complete(self, system: str, user: str) -> str:
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = _http_post_json(
            f"{self.base_url}/chat/completions", body, headers, self.timeout
        )
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"unexpected OpenAI response shape: {exc}") from exc


class AnthropicBackend(LLMBackend):
    def __init__(self, cfg: Config):
        self.base_url = (cfg.llm_base_url or "https://api.anthropic.com").rstrip("/")
        self.model = cfg.llm_model or "claude-sonnet-4-6"
        self.api_key = cfg.llm_api_key
        self.timeout = cfg.llm_timeout

    def complete(self, system: str, user: str) -> str:
        if not self.api_key:
            raise LLMError("anthropic backend requires llm_api_key")
        body = {
            "model": self.model,
            "max_tokens": 2048,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        data = _http_post_json(
            f"{self.base_url}/v1/messages", body, headers, self.timeout
        )
        try:
            parts = data["content"]
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        except (KeyError, TypeError) as exc:
            raise LLMError(f"unexpected Anthropic response shape: {exc}") from exc


class ClaudeCodeBackend(LLMBackend):
    """Drive the local Claude Code CLI in headless print mode (`claude -p`).

    The prompt is delivered on stdin (avoids ARG_MAX on large source-context
    prompts). With ``--output-format json`` Claude Code returns an envelope
    whose ``result`` field holds the model text; we unwrap it, falling back to
    raw stdout for older CLIs / plain output.
    """

    def __init__(self, cfg: Config):
        self.timeout = cfg.llm_timeout
        self.model = cfg.llm_model

    def complete(self, system: str, user: str) -> str:
        prompt = f"{system}\n\n{user}"
        cmd = ["claude", "-p", "--output-format", "json"]
        if self.model:
            cmd += ["--model", self.model]
        out = _run_cli(cmd, prompt, self.timeout, "claude")
        return _extract_claude_result(out)


def _extract_claude_result(stdout: str) -> str:
    """Unwrap Claude Code's JSON result envelope; fall back to raw text."""
    s = (stdout or "").strip()
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        return s
    if isinstance(data, dict) and isinstance(data.get("result"), str):
        return data["result"]
    return s


class CodexBackend(LLMBackend):
    """Drive the local Codex CLI non-interactively (`codex exec`).

    The prompt is passed as the positional argument (Codex's documented form);
    diagnosis prompts are small enough to stay well under ARG_MAX.
    """

    def __init__(self, cfg: Config):
        self.timeout = cfg.llm_timeout
        self.model = cfg.llm_model

    def complete(self, system: str, user: str) -> str:
        prompt = f"{system}\n\n{user}"
        cmd = ["codex", "exec", "--skip-git-repo-check"]
        if self.model:
            cmd += ["-m", self.model]
        cmd.append(prompt)
        return _run_cli(cmd, None, self.timeout, "codex")


class CommandBackend(LLMBackend):
    """Generic backend: drive ANY agentic CLI via a configured command template.

    ``llm_cli_command`` is parsed shell-style. If any token contains the
    ``{prompt}`` placeholder it is substituted with the combined prompt;
    otherwise the prompt is delivered on stdin. This makes lana-code (or any
    other local coding agent) usable with zero code changes::

        CLAWDMON_LLM_BACKEND=cli
        CLAWDMON_LLM_CLI_COMMAND="lana-code --print"          # prompt via stdin
        CLAWDMON_LLM_CLI_COMMAND="mytool --query {prompt}"    # prompt as arg
    """

    def __init__(self, cfg: Config):
        self.timeout = cfg.llm_timeout
        template = (cfg.llm_cli_command or "").strip()
        if not template:
            raise LLMError("cli backend requires llm_cli_command to be set")
        self.template: List[str] = shlex.split(template)
        if not self.template:
            raise LLMError(f"llm_cli_command is empty after parsing: {template!r}")

    def complete(self, system: str, user: str) -> str:
        prompt = f"{system}\n\n{user}"
        if any("{prompt}" in tok for tok in self.template):
            cmd = [tok.replace("{prompt}", prompt) for tok in self.template]
            stdin_text: Optional[str] = None
        else:
            cmd = list(self.template)
            stdin_text = prompt
        return _run_cli(cmd, stdin_text, self.timeout, self.template[0])


def _run_cli(argv: List[str], stdin_text: Optional[str], timeout: float,
             name: str) -> str:
    """Run a CLI backend command, returning stdout or raising LLMError."""
    kwargs: dict = dict(capture_output=True, text=True, timeout=timeout)
    if stdin_text is not None:
        kwargs["input"] = stdin_text
    else:
        # Never inherit the parent's stdin — a CLI that blocks on stdin would
        # otherwise hang until the timeout (or steal terminal input).
        kwargs["stdin"] = subprocess.DEVNULL
    try:
        proc = subprocess.run(argv, **kwargs)
    except FileNotFoundError as exc:
        raise LLMError(f"{name} CLI not found on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise LLMError(f"{name} timed out after {timeout}s") from exc
    except OSError as exc:
        # e.g. E2BIG (argument list too long) from a very large prompt.
        raise LLMError(f"{name} could not be executed: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:500]
        raise LLMError(f"{name} exited {proc.returncode}: {detail}")
    return proc.stdout


def _http_post_json(url: str, body: dict, headers: dict, timeout: float) -> dict:
    raw = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise LLMError(f"HTTP {exc.code} from {url}: {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise LLMError(f"request to {url} failed: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LLMError(f"non-JSON response from {url}: {exc}") from exc
