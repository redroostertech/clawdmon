from clawdmon.watch import LogWatcher, is_continuation, is_trigger, parse_block

PY_TRACE = """Traceback (most recent call last):
  File "/app/server.py", line 42, in handle
    result = parse(data)
  File "/app/parser.py", line 10, in parse
    return int(raw["port"])
KeyError: 'port'"""

NODE_TRACE = """Uncaught TypeError: x is not a function
    at handler (/app/server.js:42:13)
    at /app/node_modules/express/index.js:5:1"""


def test_python_block_detection():
    assert is_trigger("Traceback (most recent call last):")
    assert is_continuation('  File "/app/x.py", line 1, in f')
    # The exception class line continues the block (so it isn't lost on flush).
    assert is_continuation("KeyError: 'port'")


def test_parse_python_block():
    ev = parse_block(PY_TRACE, language="python")
    assert ev.exception_type == "KeyError"
    assert ev.message == "'port'"
    assert len(ev.frames) == 2
    assert ev.frames[-1].function == "parse"
    assert ev.frames[-1].lineno == 10


def test_parse_node_block():
    ev = parse_block(NODE_TRACE, language="javascript")
    assert ev.exception_type == "TypeError"
    assert "not a function" in ev.message
    assert ev.frames[0].in_app or ev.frames[1].in_app
    # express frame should be marked library
    lib = [f for f in ev.frames if "node_modules" in (f.filename or "")]
    assert lib and lib[0].in_app is False


def test_watcher_emits_one_event_for_multiline_trace():
    events = []
    w = LogWatcher(events.append)
    for line in PY_TRACE.splitlines():
        w.feed(line)
    # A trailing non-continuation line flushes the block.
    w.feed("server ready")
    assert len(events) == 1
    assert events[0].exception_type == "KeyError"


def test_watcher_flush_on_close():
    events = []
    w = LogWatcher(events.append)
    for line in PY_TRACE.splitlines():
        w.feed(line)
    w.close()
    assert len(events) == 1


def test_normal_logs_produce_no_events():
    events = []
    w = LogWatcher(events.append)
    for line in ["listening on :3000", "GET /health 200", "cache warmed"]:
        w.feed(line)
    w.close()
    assert events == []
