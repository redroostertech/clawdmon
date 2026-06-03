from clawdmon.fingerprint import fingerprint, normalize_message, short_title
from clawdmon.schema import ErrorEvent, Frame


def _ev(msg, frames, exc="KeyError"):
    return ErrorEvent(exception_type=exc, message=msg, frames=frames)


def test_same_bug_same_fingerprint_despite_address_noise():
    a = _ev("object at 0xdeadbeef failed",
            [Frame(function="f", filename="app/x.py", lineno=10)])
    b = _ev("object at 0xcafef00d failed",
            [Frame(function="f", filename="app/x.py", lineno=42)])
    assert fingerprint(a) == fingerprint(b)


def test_different_function_different_fingerprint():
    a = _ev("x", [Frame(function="f", filename="app/x.py", lineno=1)])
    b = _ev("x", [Frame(function="g", filename="app/x.py", lineno=1)])
    assert fingerprint(a) != fingerprint(b)


def test_different_type_different_fingerprint():
    a = _ev("x", [Frame(function="f", filename="x.py")], exc="KeyError")
    b = _ev("x", [Frame(function="f", filename="x.py")], exc="ValueError")
    assert fingerprint(a) != fingerprint(b)


def test_line_number_does_not_affect_fingerprint():
    a = _ev("boom", [Frame(function="f", filename="app/x.py", lineno=10)])
    b = _ev("boom", [Frame(function="f", filename="app/x.py", lineno=999)])
    assert fingerprint(a) == fingerprint(b)


def test_path_prefix_normalized():
    a = _ev("boom", [Frame(function="f",
            filename="/Users/me/proj/src/x.py", in_app=True)])
    b = _ev("boom", [Frame(function="f",
            filename="/srv/app/src/x.py", in_app=True)])
    assert fingerprint(a) == fingerprint(b)


def test_uuid_normalized():
    a = "failed id=550e8400-e29b-41d4-a716-446655440000"
    b = "failed id=550e8400-e29b-41d4-a716-999999999999"
    assert normalize_message(a) == normalize_message(b)


def test_short_title_truncates():
    ev = _ev("x" * 200, [Frame(function="f", filename="x.py", lineno=1)])
    t = short_title(ev)
    assert len(t) < 160
    assert t.startswith("KeyError")
