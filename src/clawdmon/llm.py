"""Pluggable LLM backends.

A backend takes a prompt (system + user) and returns text. The diagnosis engine
asks for JSON and parses it, so backends only need to return a string.

Backends:
  - mock    : deterministic, offline. Used in tests and when no LLM is set up.
  - openai  : OpenAI-compatible /chat/completions (works with lana-proxy).
  - anthropic: Anthropic Messages API (Claude).
  - codex   : shells out to the local `codex` CLI in non-interactive mode.

Only stdlib (urllib) is used for HTTP so clawdmon stays dependency-free.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from typing import Optional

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
    if name == "codex":
        return CodexBackend(cfg)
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


class CodexBackend(LLMBackend):
    """Shell out to the local `codex` CLI (non-interactive)."""

    def __init__(self, cfg: Config):
        self.timeout = cfg.llm_timeout
        self.model = cfg.llm_model

    def complete(self, system: str, user: str) -> str:
        prompt = f"{system}\n\n{user}"
        cmd = ["codex", "exec", "--skip-git-repo-check"]
        if self.model:
            cmd += ["-m", self.model]
        try:
            proc = subprocess.run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except FileNotFoundError as exc:
            raise LLMError("codex CLI not found on PATH") from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMError(f"codex timed out after {self.timeout}s") from exc
        if proc.returncode != 0:
            raise LLMError(f"codex exited {proc.returncode}: {proc.stderr.strip()}")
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
