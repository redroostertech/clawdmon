import os

from clawdmon.dedup import DedupStore


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_new_fingerprint_should_diagnose(tmp_path):
    store = DedupStore(str(tmp_path / "d.json"), cooldown_seconds=100)
    d = store.record("abc", title="boom")
    assert d.is_new
    assert d.should_diagnose
    assert d.occurrence.count == 1


def test_cooldown_suppresses_then_reopens(tmp_path):
    clock = FakeClock()
    store = DedupStore(str(tmp_path / "d.json"), cooldown_seconds=100, clock=clock)

    d1 = store.record("abc")
    assert d1.should_diagnose
    store.mark_diagnosed("abc")

    # within cooldown -> suppressed
    clock.t += 50
    d2 = store.record("abc")
    assert not d2.should_diagnose
    assert d2.occurrence.count == 2

    # past cooldown -> diagnose again
    clock.t += 100
    d3 = store.record("abc")
    assert d3.should_diagnose


def test_persistence_across_instances(tmp_path):
    p = str(tmp_path / "d.json")
    s1 = DedupStore(p, cooldown_seconds=100)
    s1.record("abc", title="boom")
    s2 = DedupStore(p, cooldown_seconds=100)
    occ = s2.get("abc")
    assert occ is not None
    assert occ.count == 1
    assert occ.title == "boom"


def test_corrupt_store_recovers(tmp_path):
    p = str(tmp_path / "d.json")
    with open(p, "w") as fh:
        fh.write("{ this is not json")
    store = DedupStore(p, cooldown_seconds=100)  # must not raise
    assert store.all() == {}
    assert os.path.exists(p + ".corrupt")


def test_never_diagnosed_should_diagnose_again(tmp_path):
    # If we recorded but never marked diagnosed (e.g. crash mid-pipeline),
    # the next occurrence should still attempt diagnosis.
    store = DedupStore(str(tmp_path / "d.json"), cooldown_seconds=100)
    store.record("abc")
    d2 = store.record("abc")
    assert d2.should_diagnose
