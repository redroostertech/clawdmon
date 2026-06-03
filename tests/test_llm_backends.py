"""Tests for the pluggable LLM backends, focused on the agentic-CLI hookups.

These avoid network and the real claude/codex binaries by driving the generic
`cli` backend with deterministic local commands (cat / python), and by
unit-testing the Claude Code envelope parser directly.
"""
import json
import sys

import pytest
from clawdmon.config import Config
from clawdmon.llm import (
    ClaudeCodeBackend,
    CodexBackend,
    CommandBackend,
    LLMError,
    _extract_claude_result,
    get_backend,
)


def test_get_backend_resolves_cli_backends():
    assert isinstance(get_backend(Config(llm_backend="claude_code")), ClaudeCodeBackend)
    assert isinstance(get_backend(Config(llm_backend="claude-code")), ClaudeCodeBackend)
    assert isinstance(get_backend(Config(llm_backend="codex")), CodexBackend)
    cfg = Config(llm_backend="cli", llm_cli_command="cat")
    assert isinstance(get_backend(cfg), CommandBackend)


def test_cli_backend_stdin_delivery_roundtrips_prompt():
    # `cat` echoes stdin -> we get the combined prompt back, proving stdin wiring.
    cfg = Config(llm_backend="cli", llm_cli_command="cat")
    out = CommandBackend(cfg).complete("SYS", "USER")
    assert "SYS" in out and "USER" in out


def test_cli_backend_prompt_placeholder_substitution():
    # {prompt} placeholder -> delivered as an argv arg instead of stdin.
    cmd = f'{sys.executable} -c "import sys;print(sys.argv[1])" {{prompt}}'
    cfg = Config(llm_backend="cli", llm_cli_command=cmd)
    out = CommandBackend(cfg).complete("A", "B")
    assert "A" in out and "B" in out


def test_cli_backend_requires_command():
    with pytest.raises(LLMError):
        CommandBackend(Config(llm_backend="cli", llm_cli_command=""))


def test_cli_backend_missing_binary_raises_llmerror():
    cfg = Config(llm_backend="cli",
                 llm_cli_command="clawdmon-nonexistent-binary-xyz")
    with pytest.raises(LLMError):
        CommandBackend(cfg).complete("s", "u")


def test_cli_backend_nonzero_exit_raises():
    cfg = Config(llm_backend="cli",
                 llm_cli_command=f'{sys.executable} -c "import sys;sys.exit(3)"')
    with pytest.raises(LLMError):
        CommandBackend(cfg).complete("s", "u")


def test_claude_result_envelope_unwrapped():
    envelope = json.dumps({"type": "result", "result": '{"summary":"ok"}',
                           "is_error": False})
    assert _extract_claude_result(envelope) == '{"summary":"ok"}'


def test_claude_result_falls_back_to_raw_when_not_envelope():
    assert _extract_claude_result('{"summary":"x"}') == '{"summary":"x"}'
    assert _extract_claude_result("plain text") == "plain text"


def test_config_rejects_cli_without_command():
    with pytest.raises(ValueError):
        Config(llm_backend="cli").validate()


def test_config_accepts_new_backends():
    for b in ("claude_code", "codex", "cli"):
        cfg = Config(llm_backend=b,
                     llm_cli_command="cat" if b == "cli" else "")
        cfg.validate()  # must not raise
