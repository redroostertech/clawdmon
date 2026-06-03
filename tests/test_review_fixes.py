"""Regression tests for issues found in the adversarial review pass."""
from clawdmon.config import Config
from clawdmon.dedup import DedupStore
from clawdmon.diagnose import _balanced_object, _parse_json, build_prompt
from clawdmon.fingerprint import fingerprint
from clawdmon.ingest import _looks_like_sha, normalize
from clawdmon.schema import ErrorEvent, Frame
from clawdmon.watch import LogWatcher


def _ev(frames, msg="boom", exc="KeyError"):
    return ErrorEvent(exception_type=exc, message=msg, frames=frames)


# --- fingerprint: cross-host stability + recursion collapse ---

def test_same_bug_different_hosts_same_fingerprint():
    a = _ev([Frame(function="f", filename="/Users/alice/myapp/foo.py", in_app=True)])
    b = _ev([Frame(function="f", filename="/srv/app/foo.py", in_app=True)])
    assert fingerprint(a) == fingerprint(b)


def test_recursion_depth_does_not_change_fingerprint():
    fr = lambda: Frame(function="rec", filename="r.py", in_app=True)
    shallow = _ev([fr(), fr(), fr()], exc="RecursionError")
    deep = _ev([fr() for _ in range(50)], exc="RecursionError")
    assert fingerprint(shallow) == fingerprint(deep)


def test_windows_basename_fingerprint():
    a = _ev([Frame(function="f", filename=r"C:\app\foo.py", in_app=True)])
    b = _ev([Frame(function="f", filename="/srv/app/foo.py", in_app=True)])
    assert fingerprint(a) == fingerprint(b)


# --- watcher: multi-line assembly robustness ---

CHAINED = """Traceback (most recent call last):
  File "/app/a.py", line 1, in f
    g()
ValueError: bad

During handling of the above exception, another exception occurred:

Traceback (most recent call last):
  File "/app/b.py", line 2, in h
    boom()
RuntimeError: worse"""


def test_chained_exception_stays_one_event():
    events = []
    w = LogWatcher(events.append)
    for line in CHAINED.splitlines():
        w.feed(line)
    w.feed("normal log line")
    assert len(events) == 1
    ev = events[0]
    # Final exception wins; both tracebacks' frames are retained.
    assert ev.exception_type == "RuntimeError"
    assert len(ev.frames) == 2


def test_blank_line_inside_trace_does_not_split():
    trace = ('Traceback (most recent call last):\n'
             '  File "/app/a.py", line 1, in f\n'
             '\n'
             '    g()\n'
             "KeyError: 'x'")
    events = []
    w = LogWatcher(events.append)
    for line in trace.splitlines():
        w.feed(line)
    w.close()
    assert len(events) == 1
    assert events[0].exception_type == "KeyError"


def test_plain_error_log_line_is_not_an_event():
    events = []
    w = LogWatcher(events.append)
    w.feed("12:00:00 [ERROR] request failed for user 42")
    w.feed("GET /health 200")
    w.close()
    assert events == []  # no frames, no real exception -> junk, dropped


def test_unrelated_back_to_back_traces_split_into_two():
    # No bridge line between them -> two separate errors, not merged.
    back_to_back = (
        'Traceback (most recent call last):\n'
        '  File "/app/a.py", line 1, in f\n'
        "KeyError: 'x'\n"
        'Traceback (most recent call last):\n'
        '  File "/app/b.py", line 2, in g\n'
        "ValueError: y"
    )
    events = []
    w = LogWatcher(events.append)
    for line in back_to_back.splitlines():
        w.feed(line)
    w.close()
    assert len(events) == 2
    assert {e.exception_type for e in events} == {"KeyError", "ValueError"}


def test_distinct_same_basename_files_do_not_collide():
    a = _ev([Frame(function="run", filename="/x/src/pkg_a/utils.py", in_app=True)])
    b = _ev([Frame(function="run", filename="/y/src/pkg_b/utils.py", in_app=True)])
    assert fingerprint(a) != fingerprint(b)


def test_two_blank_lines_close_block():
    events = []
    w = LogWatcher(events.append)
    for line in ['Traceback (most recent call last):',
                 '  File "/app/a.py", line 1, in f',
                 "KeyError: 'x'", "", ""]:
        w.feed(line)
    assert len(events) == 1


# --- ingest: SHA heuristic ---

def test_sha_heuristic_rejects_words_and_decimals():
    assert not _looks_like_sha("deadbeef")   # all letters
    assert not _looks_like_sha("facade")     # english word, all letters
    assert not _looks_like_sha("1234567")    # pure decimal build number
    assert _looks_like_sha("abc1234")        # mixed -> sha-like
    assert _looks_like_sha("abc1234def5678") # mixed


def test_release_with_word_suffix_not_treated_as_commit():
    payload = {
        "release": "service@deadbeef",
        "exception": {"values": [{"type": "E", "value": "x",
                                  "stacktrace": {"frames": []}}]},
    }
    ev = normalize(payload, source="sentry")
    assert ev.commit is None


# --- diagnose: string-aware JSON scanner ---

def test_balanced_object_ignores_braces_in_strings():
    raw = 'prefix {"summary": "use a } brace", "confidence": "high"} suffix'
    out = _parse_json(raw)
    assert out is not None
    assert out["summary"] == "use a } brace"
    assert out["confidence"] == "high"


def test_balanced_object_handles_nested():
    raw = 'x {"a": {"b": 1}, "c": 2} y'
    assert _balanced_object(raw) == '{"a": {"b": 1}, "c": 2}'


def test_build_prompt_caps_frames():
    frames = [Frame(function=f"f{i}", filename="x.py", lineno=i, in_app=True)
              for i in range(500)]
    ev = _ev(frames)
    prompt = build_prompt(ev, __import__("clawdmon.context",
                          fromlist=["gather"]).gather(ev))
    assert "frames elided" in prompt


# --- schema: payload caps ---

def test_schema_caps_frames():
    payload = {"exception_type": "E",
               "frames": [{"function": f"f{i}", "filename": "x.py"}
                          for i in range(1000)]}
    ev = ErrorEvent.from_dict(payload)
    assert len(ev.frames) <= 250
    # innermost frame (crash site) preserved
    assert ev.frames[-1].function == "f999"


def test_schema_caps_breadcrumbs():
    payload = {"exception_type": "E",
               "breadcrumbs": [{"message": str(i)} for i in range(500)]}
    ev = ErrorEvent.from_dict(payload)
    assert len(ev.breadcrumbs) <= 100
    assert ev.breadcrumbs[-1].message == "499"


# --- dedup: cooldown<=0 and suppressed counter ---

class _Clock:
    def __init__(self): self.t = 1000.0
    def __call__(self): return self.t


def test_cooldown_zero_diagnoses_once(tmp_path):
    store = DedupStore(str(tmp_path / "d.json"), cooldown_seconds=0)
    d1 = store.record("fp")
    assert d1.should_diagnose
    store.mark_diagnosed("fp")
    d2 = store.record("fp")
    assert not d2.should_diagnose  # suppressed forever after first


def test_suppressed_counts_since_last_diagnosis(tmp_path):
    clock = _Clock()
    store = DedupStore(str(tmp_path / "d.json"), cooldown_seconds=1000, clock=clock)
    store.record("fp")            # count 1
    store.mark_diagnosed("fp")    # diagnosed_count = 1
    d2 = store.record("fp")       # count 2, suppressed
    d3 = store.record("fp")       # count 3, suppressed
    assert d2.suppressed == 1
    assert d3.suppressed == 2


def test_context_offset_alignment_when_pre_exceeds_lineno():
    from clawdmon.context import gather

    ev = ErrorEvent(
        exception_type="E",
        frames=[Frame(function="f", filename="x.py", lineno=2, in_app=True,
                      pre_context=["a", "b", "c", "d", "e"],
                      context_line="CRASH", post_context=["f"])],
    )
    fc = gather(ev).primary()
    # The marked line must actually be the crash line, and numbering aligned.
    assert fc.lines[fc.crash_offset] == "CRASH"
    assert fc.start_line >= 1
    assert fc.start_line + fc.crash_offset == 2
