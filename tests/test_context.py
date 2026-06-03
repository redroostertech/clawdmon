from clawdmon.context import gather
from clawdmon.schema import ErrorEvent, Frame


def test_reads_source_from_disk(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text("\n".join(f"line{i}" for i in range(1, 21)))
    ev = ErrorEvent(
        exception_type="E",
        frames=[Frame(function="f", filename=str(src), abs_path=str(src),
                      lineno=10, in_app=True)],
    )
    ctx = gather(ev, repo_path=str(tmp_path), window=2)
    fc = ctx.primary()
    assert fc.lines
    assert fc.lines[fc.crash_offset] == "line10"


def test_prefers_captured_context_lines():
    ev = ErrorEvent(
        exception_type="E",
        frames=[Frame(function="f", filename="x.py", lineno=5, in_app=True,
                      pre_context=["a", "b"], context_line="crash here",
                      post_context=["c"])],
    )
    ctx = gather(ev)
    fc = ctx.primary()
    assert fc.lines[fc.crash_offset] == "crash here"


def test_path_traversal_is_blocked(tmp_path):
    # An event pointing outside repo_path must NOT be read.
    secret = tmp_path.parent / "secret.txt"
    secret.write_text("TOP SECRET")
    repo = tmp_path / "repo"
    repo.mkdir()
    ev = ErrorEvent(
        exception_type="E",
        frames=[Frame(function="f", filename=str(secret),
                      abs_path=str(secret), lineno=1, in_app=True)],
    )
    ctx = gather(ev, repo_path=str(repo))
    fc = ctx.primary()
    # No source read because the file is outside the repo sandbox.
    assert fc.lines == []
