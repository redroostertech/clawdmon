"""Tests for iOS support: .ips crash-report ingest + the Apple SDK contract."""
import json

from clawdmon.engine import Engine
from clawdmon.config import Config
from clawdmon.ingest import detect_source, normalize, parse_ips_text

# Minimal but realistic Apple .ips body (iOS 15+ JSON format).
IPS_BODY = {
    "app_name": "ADIO",
    "app_version": "1.4.0",
    "os_version": "iPhone OS 17.4 (21E219)",
    "modelCode": "iPhone16,2",
    "exception": {"type": "EXC_BAD_INSTRUCTION", "signal": "SIGILL"},
    "termination": {"namespace": "SIGNAL",
                    "reason": "Fatal error: Unexpectedly found nil"},
    "usedImages": [
        {"name": "ADIO", "path": "/var/containers/.../ADIO"},
        {"name": "UIKitCore", "path": "/System/.../UIKitCore"},
    ],
    "threads": [
        {"triggered": True, "frames": [
            {"imageIndex": 0, "symbol": "ParseConfig.run()",
             "sourceFile": "ParseConfig.swift", "sourceLine": 42},
            {"imageIndex": 1, "imageOffset": 12345},
        ]},
        {"frames": [{"imageIndex": 1, "imageOffset": 999}]},
    ],
}


def test_detect_ios_source():
    assert detect_source(IPS_BODY) == "ios"


def test_normalize_ios_crash():
    ev = normalize(IPS_BODY, source="ios")
    assert ev.exception_type == "EXC_BAD_INSTRUCTION (SIGILL)"
    assert "found nil" in ev.message
    assert ev.release == "1.4.0"
    assert ev.language == "swift"
    assert ev.runtime == "iPhone OS 17.4 (21E219)"
    # triggered thread used, frames reversed to outermost-first
    assert len(ev.frames) == 2
    assert ev.frames[-1].function == "ParseConfig.run()"   # crash site last
    assert ev.frames[-1].filename == "ParseConfig.swift"
    assert ev.frames[-1].lineno == 42
    assert ev.frames[-1].in_app is True                    # ADIO == app_name
    # the UIKitCore frame is a library frame
    assert ev.frames[0].module == "UIKitCore"
    assert ev.frames[0].in_app is False


def test_parse_ips_text_header_plus_body():
    header = json.dumps({"app_name": "ADIO", "bug_type": "309"})
    body = json.dumps(IPS_BODY)
    merged = parse_ips_text(header + "\n" + body)
    assert merged["app_name"] == "ADIO"
    assert merged["exception"]["signal"] == "SIGILL"


def test_parse_ips_text_single_json_object():
    merged = parse_ips_text(json.dumps(IPS_BODY))
    assert merged["app_version"] == "1.4.0"


def test_ios_crash_flows_through_engine(tmp_path):
    cfg = Config(llm_backend="mock", data_dir=str(tmp_path / "d"),
                 reports_dir=str(tmp_path / "r"), repo_path=str(tmp_path))
    ev = normalize(IPS_BODY, source="ios")
    result = Engine(cfg).process(ev)
    assert result.diagnosed
    assert result.report_path
    assert "EXC_BAD_INSTRUCTION" in result.title


def test_ios_malformed_threads_does_not_crash():
    # A bad "threads" shape must degrade, not raise (would crash ingestion).
    for bad in ({"bad": "shape"}, ["oops"], 42, None):
        payload = {"exception": {"type": "EXC_CRASH"}, "usedImages": [],
                   "threads": bad}
        ev = normalize(payload, source="ios")  # must not raise
        assert ev.exception_type == "EXC_CRASH"
        assert ev.frames == []


def test_ios_negative_image_index_not_wrapped():
    payload = {
        "exception": {"type": "EXC_CRASH"},
        "usedImages": [{"name": "ADIO"}, {"name": "UIKitCore"}],
        "threads": [{"triggered": True,
                     "frames": [{"imageIndex": -1, "imageOffset": 1}]}],
    }
    ev = normalize(payload, source="ios")
    # -1 must NOT resolve to usedImages[-1] ("UIKitCore"); it's unknown.
    assert ev.frames[0].module == "?"


def test_ios_out_of_range_image_index():
    payload = {
        "exception": {"type": "EXC_CRASH"},
        "usedImages": [{"name": "ADIO"}],
        "threads": [{"triggered": True,
                     "frames": [{"imageIndex": 99, "imageOffset": 1}]}],
    }
    ev = normalize(payload, source="ios")
    assert ev.frames[0].module == "?"


def test_apple_sdk_native_payload_is_accepted():
    # The shape ClawdmonKit POSTs (source=native with schema field names).
    payload = {
        "exception_type": "NSRangeException",
        "message": "index 5 beyond bounds",
        "frames": [{"function": "f", "module": "ADIO", "in_app": True}],
        "language": "swift",
        "runtime": "iOS 17.4",
        "release": "ADIO@1.4.0",
        "sdk_name": "clawdmon-apple",
        "source": "native",
    }
    ev = normalize(payload, source="native")
    assert ev.exception_type == "NSRangeException"
    assert ev.language == "swift"
    assert ev.frames[0].in_app is True
