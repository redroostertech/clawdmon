"""nodemon-style process watcher.

Wraps a target command (``clawdmon watch -- node server.js``), streams its
stdout+stderr through, and assembles multi-line error blocks (stack traces) into
single ErrorEvents that flow into the Engine. This is the "watch logs, capture
errors" half of the product, for apps that aren't instrumented with an SDK.

The hard part is multi-line assembly: a stack trace is one logical event spread
over many lines. We use a small state machine — a trigger line starts a block,
continuation lines (indented / "at " / "File ..." / caused-by) extend it, and a
non-continuation line or timeout flushes it.
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .schema import ErrorEvent, Frame

log = logging.getLogger("clawdmon.watch")

# A line that begins a new error block.
_TRIGGERS = [
    re.compile(r"\bTraceback \(most recent call last\)"),     # Python
    re.compile(r"^\s*(Unhandled|Uncaught)\b", re.I),          # Node
    re.compile(r"^\s*panic:"),                                # Go
    re.compile(r"^\s*Exception in thread"),                   # Java
    re.compile(r"^[\w.$]+(Error|Exception):"),                # generic Foo.Bar Error:
    re.compile(r"\b(ERROR|FATAL|CRITICAL)\b"),                # log-level
]

# Lines that continue an in-progress error block.
_CONTINUATIONS = [
    re.compile(r"^\s+"),                                      # indented
    re.compile(r"^\s*at\s"),                                  # Node/Java frame
    re.compile(r'^\s*File ".*", line \d+'),                   # Python frame
    re.compile(r"^\s*(Caused by|During handling|The above)"),
    re.compile(r"^[\w.$]+(Error|Exception):"),               # exception class line
    re.compile(r"^\s*\.\.\."),                                # truncation marker
]

# Lines bridging two tracebacks of one chained exception (Python). Their
# presence means a following "Traceback" trigger continues the same error.
_CHAIN_BRIDGE = re.compile(r"^\s*(Caused by|During handling|The above)", re.I)

# Frame extractors reused from ingest-style parsing.
_PY_FRAME = re.compile(r'File "(?P<file>[^"]+)", line (?P<line>\d+), in (?P<func>.+)')
# File group is non-greedy and the line/col are anchored to the end of the
# match, so Windows drive letters (``C:\app\x.js:5:1``) parse correctly instead
# of the file being truncated at the drive colon.
_NODE_FRAME = re.compile(
    r"at (?:(?P<func>.+?) )?\(?(?P<file>.+?):(?P<line>\d+)(?::\d+)?\)?\s*$"
)
# The type must start with a letter and end in a real exception-ish suffix, so
# log noise like a "12:00:00" timestamp is not mistaken for "type: message".
_EXC_LINE = re.compile(
    r"^(?P<type>[A-Za-z_][\w.$]*"
    r"(?:Error|Exception|Warning|Panic|Fault|Interrupt|Exit)):\s?(?P<msg>.*)$"
)


@dataclass
class _Block:
    lines: List[str] = field(default_factory=list)

    def text(self) -> str:
        return "\n".join(self.lines)


def is_trigger(line: str) -> bool:
    return any(p.search(line) for p in _TRIGGERS)


def is_continuation(line: str) -> bool:
    if line.strip() == "":
        return False
    return any(p.search(line) for p in _CONTINUATIONS)


def parse_block(text: str, language: Optional[str] = None) -> ErrorEvent:
    """Parse an assembled error block into an ErrorEvent."""
    lines = text.splitlines()
    frames: List[Frame] = []
    exc_type = "Error"
    message = ""

    for line in lines:
        m = _PY_FRAME.search(line)
        if m:
            frames.append(Frame(
                filename=m.group("file"), lineno=int(m.group("line")),
                function=m.group("func").strip(),
                in_app=_is_in_app(m.group("file")),
            ))
            continue
        m = _NODE_FRAME.search(line)
        if m and m.group("file"):
            frames.append(Frame(
                function=(m.group("func") or "").strip() or None,
                filename=m.group("file"), lineno=int(m.group("line")),
                in_app=_is_in_app(m.group("file")),
            ))
            continue

    # Find the exception type/message line. For Python it's the LAST non-frame
    # line; for others it's often the trigger line itself.
    for line in reversed(lines):
        s = line.strip()
        if not s or s.startswith(("File ", "at ", "...")):
            continue
        m = _EXC_LINE.match(s)
        if m:
            exc_type = m.group("type")
            message = m.group("msg").strip()
            break
        # Node "Uncaught X: msg" style.
        m2 = re.search(r"\b([\w.$]*(?:Error|Exception))\b:?\s*(.*)", s)
        if m2:
            exc_type = m2.group(1)
            message = m2.group(2).strip()
            break

    return ErrorEvent(
        exception_type=exc_type or "Error",
        message=message,
        frames=frames,
        language=language,
        source="native",
        sdk_name="clawdmon-watch",
        extra={"raw": text[:8000]},
    )


def _is_in_app(path: str) -> bool:
    return not any(seg in path for seg in (
        "site-packages", "node_modules", "/dist/", "lib/python",
        "<frozen", "internal/", "runtime/",
    ))


class LogWatcher:
    """Assembles lines into error blocks and emits ErrorEvents via ``on_event``."""

    def __init__(self, on_event: Callable[[ErrorEvent], None],
                 language: Optional[str] = None):
        self.on_event = on_event
        self.language = language
        self._block: Optional[_Block] = None
        # Blank lines are buffered, not flushed: a chained Python traceback has
        # blank lines around "During handling of the above exception". We keep
        # them only if the block continues, and discard them on a real boundary.
        self._pending_blanks: List[str] = []
        # Set when a chain-bridge line is seen, so the *next* "Traceback" trigger
        # is recognised as a continuation of the same logical error rather than
        # a new, unrelated one.
        self._chain_pending = False

    def feed(self, line: str) -> None:
        line = line.rstrip("\n")
        if self._block is None:
            if is_trigger(line):
                self._block = _Block(lines=[line])
                self._chain_pending = False
            return

        # A block is open.
        if line.strip() == "":
            self._pending_blanks.append(line)
            # Two consecutive blank lines is a definite boundary.
            if len(self._pending_blanks) >= 2:
                self._flush()
            return

        if is_continuation(line):
            self._block.lines.extend(self._pending_blanks)
            self._pending_blanks = []
            self._block.lines.append(line)
            if _CHAIN_BRIDGE.search(line):
                self._chain_pending = True
            return

        if is_trigger(line):
            if self._chain_pending:
                # Chained exception (had a "During handling"/"Caused by" bridge):
                # same logical error, keep assembling.
                self._block.lines.extend(self._pending_blanks)
                self._pending_blanks = []
                self._block.lines.append(line)
                self._chain_pending = False
                return
            # A fresh trigger with no bridge = a new, unrelated error. Flush the
            # current block and start a new one (don't merge two errors).
            self._flush()
            self._block = _Block(lines=[line])
            return

        # A non-blank, non-continuation line ends the block.
        self._flush()

    def _flush(self) -> None:
        self._pending_blanks = []
        self._chain_pending = False
        if self._block is None:
            return
        block, self._block = self._block, None
        # Drop trailing blank lines that crept in before a boundary.
        while block.lines and block.lines[-1].strip() == "":
            block.lines.pop()
        if not block.lines:
            return
        try:
            event = parse_block(block.text(), language=self.language)
            # Drop junk: a log line that merely contained "ERROR" with no
            # parseable exception type or frames is not an error event.
            if not event.frames and event.exception_type == "Error" \
                    and not event.message.strip():
                return
            self.on_event(event)
        except Exception:  # never let a parse error kill the watcher
            log.exception("failed to handle error block")

    def close(self) -> None:
        self._flush()


def run_watch(cmd: List[str], on_event: Callable[[ErrorEvent], None],
              language: Optional[str] = None,
              out: Optional[object] = None) -> int:
    """Run ``cmd``, tee its combined output, and emit detected error events.

    Returns the child's exit code. The child's output is also forwarded to
    ``out`` (default: this process's stdout) so clawdmon is transparent — like
    nodemon, you still see your app's logs.
    """
    sink = out if out is not None else sys.stdout
    watcher = LogWatcher(on_event, language=language)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # merge so interleaved traces stay together
        text=True,
        bufsize=1,
    )

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                sink.write(line)
                sink.flush()
            except (BrokenPipeError, ValueError):
                pass
            watcher.feed(line)
        watcher.close()

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        proc.wait()
    except KeyboardInterrupt:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
    t.join(timeout=5)
    return proc.returncode if proc.returncode is not None else 1
