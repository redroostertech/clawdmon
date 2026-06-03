import json
import threading
import urllib.error
import urllib.request

from clawdmon.config import Config
from clawdmon.dedup import DedupStore
from clawdmon.diagnose import diagnose
from clawdmon.engine import Engine
from clawdmon.pipeline import run_pipeline
from clawdmon.schema import ErrorEvent, Frame
from clawdmon.server import make_server


def _cfg(tmp_path, **kw):
    base = dict(
        llm_backend="mock",
        data_dir=str(tmp_path / "data"),
        reports_dir=str(tmp_path / "reports"),
        repo_path=str(tmp_path),
    )
    base.update(kw)
    return Config(**base)


def _event():
    return ErrorEvent(
        exception_type="KeyError", message="'port'",
        frames=[Frame(function="parse", filename="app.py", lineno=5, in_app=True)],
    )


def test_engine_diagnoses_then_suppresses(tmp_path):
    cfg = _cfg(tmp_path, cooldown_seconds=10_000)
    engine = Engine(cfg)
    r1 = engine.process(_event())
    assert r1.diagnosed and r1.is_new and r1.report_path
    r2 = engine.process(_event())
    assert not r2.diagnosed and r2.suppressed
    assert r2.occurrences == 2


def test_pipeline_ticket_only_when_auto_fix_off(tmp_path):
    cfg = _cfg(tmp_path, tier="pro", auto_fix=False)
    ev = _event()
    diag = diagnose(ev, cfg)
    res = run_pipeline(ev, diag, cfg)
    assert res["status"] == "ticket_only"
    assert res["ticket"]["key"].startswith("CLAWDMON-")
    # ticket file written
    import os
    assert os.path.exists(res["ticket"]["path"])


def test_pipeline_no_patch_stops(tmp_path):
    cfg = _cfg(tmp_path, tier="pro", auto_fix=True)
    ev = _event()
    diag = diagnose(ev, cfg)  # mock backend produces empty patch
    res = run_pipeline(ev, diag, cfg)
    assert res["status"] in ("no_patch", "no_repo")


def test_server_ingest_roundtrip(tmp_path):
    cfg = _cfg(tmp_path, host="127.0.0.1", port=0)  # port 0 = ephemeral
    engine = Engine(cfg)
    httpd = make_server(cfg, engine)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        payload = {
            "exception_type": "KeyError", "message": "'port'",
            "frames": [{"function": "parse", "filename": "app.py",
                        "lineno": 5, "in_app": True}],
        }
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/events?source=native",
            data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 202
            body = json.loads(resp.read())
        assert body["diagnosed"] is True
        assert body["fingerprint"]

        # health + stats
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz") as r:
            assert json.loads(r.read())["status"] == "ok"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/stats") as r:
            stats = json.loads(r.read())
        assert stats["unique_errors"] == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_server_rejects_bad_json(tmp_path):
    cfg = _cfg(tmp_path, port=0)
    httpd = make_server(cfg)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/events", data=b"{not json",
            method="POST", headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=5)
            assert False, "expected HTTP error"
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
    finally:
        httpd.shutdown()
        httpd.server_close()
