from clawdmon.ingest import detect_source, normalize


def test_detect_and_normalize_sentry():
    payload = {
        "release": "myapp@abc1234def",
        "environment": "prod",
        "platform": "python",
        "sdk": {"name": "sentry.python", "version": "1.0"},
        "exception": {"values": [{
            "type": "ValueError",
            "value": "bad input",
            "stacktrace": {"frames": [
                {"function": "outer", "filename": "a.py", "lineno": 1,
                 "in_app": True},
                {"function": "inner", "filename": "b.py", "lineno": 2,
                 "in_app": True},
            ]},
        }]},
        "breadcrumbs": {"values": [
            {"category": "http", "message": "GET /x", "level": "info"}]},
    }
    assert detect_source(payload) == "sentry"
    ev = normalize(payload)
    assert ev.exception_type == "ValueError"
    assert ev.message == "bad input"
    assert ev.environment == "prod"
    assert ev.commit == "abc1234def"  # parsed from release "name@sha"
    assert len(ev.frames) == 2
    assert ev.frames[0].function == "outer"
    assert len(ev.breadcrumbs) == 1
    assert ev.source == "sentry"


def test_normalize_otel_kv_attributes():
    payload = {
        "source": "otel",
        "attributes": [
            {"key": "exception.type", "value": {"stringValue": "TypeError"}},
            {"key": "exception.message", "value": {"stringValue": "nope"}},
            {"key": "exception.stacktrace", "value": {"stringValue":
                'Traceback:\n  File "x.py", line 5, in handler\n    foo()'}},
        ],
        "resource": {"attributes": [
            {"key": "service.version", "value": {"stringValue": "1.2.3"}},
            {"key": "telemetry.sdk.language", "value": {"stringValue": "python"}},
        ]},
    }
    ev = normalize(payload)
    assert ev.exception_type == "TypeError"
    assert ev.message == "nope"
    assert ev.release == "1.2.3"
    assert ev.language == "python"
    assert ev.frames and ev.frames[0].function == "handler"
    assert ev.frames[0].lineno == 5


def test_normalize_otel_dict_attributes():
    payload = {
        "attributes": {
            "exception.type": "RuntimeError",
            "exception.message": "boom",
        }
    }
    assert detect_source(payload) == "otel"
    ev = normalize(payload)
    assert ev.exception_type == "RuntimeError"


def test_native_passthrough():
    payload = {"exception_type": "KeyError", "message": "'k'",
               "frames": [{"function": "f", "filename": "x.py", "lineno": 3}]}
    ev = normalize(payload, source="native")
    assert ev.exception_type == "KeyError"
    assert ev.source == "native"


def test_node_stacktrace_parse():
    payload = {
        "source": "otel",
        "attributes": {
            "exception.type": "TypeError",
            "exception.message": "x is not a function",
            "exception.stacktrace":
                "TypeError: x is not a function\n"
                "    at handler (/app/server.js:42:13)\n"
                "    at /app/index.js:10:5",
        },
    }
    ev = normalize(payload)
    assert ev.frames[0].function == "handler"
    assert ev.frames[0].lineno == 42
