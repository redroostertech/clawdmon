import json

from clawdmon.config import Config
from clawdmon.diagnose import _parse_json, build_prompt, diagnose
from clawdmon.llm import LLMBackend
from clawdmon.report import render, write_report
from clawdmon.schema import ErrorEvent, Frame


def _event():
    return ErrorEvent(
        exception_type="KeyError",
        message="'port'",
        frames=[Frame(function="parse_config", filename="app.py", lineno=5,
                      in_app=True, context_line="return int(raw['port'])")],
        release="app@1.0.0",
    )


class StubBackend(LLMBackend):
    def __init__(self, payload):
        self.payload = payload

    def complete(self, system, user):
        return self.payload


def test_diagnose_with_mock_backend():
    cfg = Config(llm_backend="mock")
    diag = diagnose(_event(), cfg)
    assert diag.ok()
    assert diag.fingerprint
    assert diag.fix_strategies


def test_diagnose_parses_fenced_json():
    cfg = Config(llm_backend="mock")
    payload = "```json\n" + json.dumps({
        "summary": "s", "root_cause": "rc",
        "fix_strategies": ["a", "b"], "suggested_patch": "", "confidence": "high",
    }) + "\n```"
    diag = diagnose(_event(), cfg, backend=StubBackend(payload))
    assert diag.summary == "s"
    assert diag.confidence == "high"
    assert diag.fix_strategies == ["a", "b"]


def test_diagnose_handles_prose_fallback():
    cfg = Config(llm_backend="mock")
    diag = diagnose(_event(), cfg, backend=StubBackend("just some prose, no json"))
    assert diag.ok()
    assert "prose" in diag.root_cause


def test_diagnose_handles_backend_error():
    from clawdmon.llm import LLMError

    class Boom(LLMBackend):
        def complete(self, s, u):
            raise LLMError("network down")

    cfg = Config(llm_backend="mock")
    diag = diagnose(_event(), cfg, backend=Boom())
    assert not diag.ok()
    assert "network down" in diag.error


def test_parse_json_balanced_span():
    raw = 'Here is the answer: {"summary": "x", "confidence": "low"} thanks!'
    out = _parse_json(raw)
    assert out["summary"] == "x"


def test_build_prompt_includes_source_and_frames():
    from clawdmon.context import gather

    ev = _event()
    prompt = build_prompt(ev, gather(ev))
    assert "KeyError" in prompt
    assert "parse_config" in prompt
    assert "port" in prompt


def test_write_report(tmp_path):
    cfg = Config(llm_backend="mock")
    ev = _event()
    diag = diagnose(ev, cfg)
    path = write_report(str(tmp_path), ev, diag, occurrences=3)
    text = open(path).read()
    assert "# " in text
    assert diag.fingerprint in text
    assert "Occurrences:** 3" in text
    assert "Fix strategies" in text


def test_render_shows_diagnosis_failure():
    from clawdmon.diagnose import Diagnosis

    ev = _event()
    diag = Diagnosis(fingerprint="ff", title="t", error="boom")
    text = render(ev, diag)
    assert "could not be generated" in text
