import json

import pytest
from clawdmon.schema import Breadcrumb, ErrorEvent, Frame, SchemaError


def test_minimal_event_requires_type():
    with pytest.raises(SchemaError):
        ErrorEvent.from_dict({"message": "boom"})


def test_roundtrip_json():
    ev = ErrorEvent(
        exception_type="KeyError",
        message="'port'",
        frames=[Frame(function="parse", filename="a.py", lineno=10)],
        release="app@1.0.0",
        commit="abc1234",
    )
    raw = ev.to_json()
    back = ErrorEvent.from_json(raw)
    assert back.exception_type == "KeyError"
    assert back.frames[0].lineno == 10
    assert back.commit == "abc1234"


def test_type_alias_accepted():
    ev = ErrorEvent.from_dict({"type": "ValueError", "message": "x"})
    assert ev.exception_type == "ValueError"


def test_bad_lineno_raises():
    with pytest.raises(SchemaError):
        Frame.from_dict({"lineno": "not-an-int"})


def test_crash_frame_prefers_in_app():
    ev = ErrorEvent(
        exception_type="E",
        frames=[
            Frame(function="lib", filename="x.py", lineno=1, in_app=False),
            Frame(function="app", filename="y.py", lineno=2, in_app=True),
            Frame(function="deeplib", filename="z.py", lineno=3, in_app=False),
        ],
    )
    cf = ev.crash_frame()
    assert cf.function == "app"


def test_crash_frame_falls_back_to_innermost():
    ev = ErrorEvent(
        exception_type="E",
        frames=[Frame(function="a", filename="x.py", in_app=False),
                Frame(function="b", filename="y.py", in_app=False)],
    )
    assert ev.crash_frame().function == "b"


def test_tags_coerced_to_str():
    ev = ErrorEvent.from_dict({"type": "E", "tags": {"code": 500}})
    assert ev.tags["code"] == "500"


def test_breadcrumb_non_dict_data_wrapped():
    bc = Breadcrumb.from_dict({"message": "m", "data": "scalar"})
    assert bc.data == {"value": "scalar"}
