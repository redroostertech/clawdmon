"""Fingerprint-keyed dedup store with cooldown.

Backed by a single JSON file (atomic write). For an MVP this is deliberately
simple and dependency-free; the interface is what matters, so a Redis/Postgres
backend can be swapped in behind ``DedupStore`` without touching callers.

The store answers one question: "given this fingerprint *now*, should we spend
an LLM call diagnosing it, or have we seen it recently enough to just count it?"
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Callable, Dict, Optional


@dataclass
class Occurrence:
    fingerprint: str
    title: str = ""
    count: int = 0
    first_seen: float = 0.0
    last_seen: float = 0.0
    last_diagnosed: float = 0.0
    # ``count`` snapshot at the last diagnosis, used to report how many
    # occurrences have been suppressed *since* then.
    diagnosed_count: int = 0
    report_path: Optional[str] = None
    ticket: Optional[str] = None


@dataclass
class DedupDecision:
    fingerprint: str
    occurrence: Occurrence
    is_new: bool
    should_diagnose: bool
    suppressed: int = 0  # occurrences seen during cooldown since last diagnosis


class DedupStore:
    def __init__(
        self,
        path: str,
        cooldown_seconds: float = 3600.0,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.path = path
        self.cooldown_seconds = cooldown_seconds
        # Injectable clock keeps this testable without monkeypatching time.
        import time as _time

        self._clock = clock or _time.time
        self._data: Dict[str, Occurrence] = {}
        # The threaded HTTP server shares one store across request threads;
        # guard the read-modify-write + save against races and lost updates.
        self._lock = threading.RLock()
        self._load()

    def _load(self) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (json.JSONDecodeError, OSError):
            # Corrupt store should never crash ingestion; start fresh but keep
            # the bad file aside for forensics.
            try:
                os.replace(self.path, self.path + ".corrupt")
            except OSError:
                pass
            return
        for fp, d in (raw.get("occurrences") or {}).items():
            self._data[fp] = Occurrence(
                fingerprint=fp,
                title=d.get("title", ""),
                count=int(d.get("count", 0)),
                first_seen=float(d.get("first_seen", 0.0)),
                last_seen=float(d.get("last_seen", 0.0)),
                last_diagnosed=float(d.get("last_diagnosed", 0.0)),
                diagnosed_count=int(d.get("diagnosed_count", 0)),
                report_path=d.get("report_path"),
                ticket=d.get("ticket"),
            )

    def _save(self) -> None:
        # Snapshot under the lock-held caller; dict() avoids "changed size
        # during iteration" if another thread mutates between items.
        payload = {
            "version": 1,
            "occurrences": {fp: dict(occ.__dict__)
                            for fp, occ in list(self._data.items())},
        }
        d = os.path.dirname(self.path) or "."
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.path)  # atomic on POSIX
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def record(self, fingerprint: str, title: str = "") -> DedupDecision:
        """Record an occurrence and decide whether it warrants diagnosis."""
        with self._lock:
            now = self._clock()
            occ = self._data.get(fingerprint)
            is_new = occ is None
            if occ is None:
                occ = Occurrence(
                    fingerprint=fingerprint, title=title, first_seen=now
                )
                self._data[fingerprint] = occ
            occ.count += 1
            occ.last_seen = now
            if title and not occ.title:
                occ.title = title

            if is_new:
                should = True
            elif occ.last_diagnosed <= 0:
                should = True  # never successfully diagnosed yet
            elif self.cooldown_seconds <= 0:
                # cooldown <= 0 means "diagnose once, then suppress forever".
                should = False
            else:
                should = (now - occ.last_diagnosed) >= self.cooldown_seconds

            # Occurrences seen since the last diagnosis (this one included).
            suppressed = 0
            if not should and occ.last_diagnosed > 0:
                suppressed = occ.count - occ.diagnosed_count
            self._save()
            return DedupDecision(
                fingerprint=fingerprint,
                occurrence=occ,
                is_new=is_new,
                should_diagnose=should,
                suppressed=suppressed,
            )

    def mark_diagnosed(
        self, fingerprint: str, report_path: Optional[str] = None,
        ticket: Optional[str] = None,
    ) -> None:
        with self._lock:
            occ = self._data.get(fingerprint)
            if occ is None:
                return
            occ.last_diagnosed = self._clock()
            occ.diagnosed_count = occ.count
            if report_path:
                occ.report_path = report_path
            if ticket:
                occ.ticket = ticket
            self._save()

    def get(self, fingerprint: str) -> Optional[Occurrence]:
        with self._lock:
            return self._data.get(fingerprint)

    def all(self) -> Dict[str, Occurrence]:
        with self._lock:
            return dict(self._data)
