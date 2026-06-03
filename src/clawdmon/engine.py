"""The pipeline that every captured error flows through.

    event -> fingerprint -> dedup decision -> [diagnose -> report] -> [pro pipeline]

This is the single entry point used by the HTTP server, the process watcher, and
the CLI, so behaviour is identical no matter how an error arrives.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from .config import Config
from .dedup import DedupStore
from .diagnose import Diagnosis, diagnose
from .fingerprint import fingerprint, short_title
from .llm import LLMBackend
from .report import write_report
from .schema import ErrorEvent

log = logging.getLogger("clawdmon.engine")


@dataclass
class ProcessResult:
    fingerprint: str
    title: str
    is_new: bool
    diagnosed: bool
    report_path: Optional[str] = None
    occurrences: int = 0
    diagnosis: Optional[Diagnosis] = None
    pipeline_result: Optional[dict] = None
    suppressed: bool = False


class Engine:
    def __init__(self, cfg: Config, store: Optional[DedupStore] = None,
                 backend: Optional[LLMBackend] = None):
        self.cfg = cfg
        self.store = store or DedupStore(
            path=f"{cfg.data_dir}/dedup.json",
            cooldown_seconds=cfg.cooldown_seconds,
        )
        self.backend = backend

    def process(self, event: ErrorEvent) -> ProcessResult:
        fp = fingerprint(event)
        title = short_title(event)
        decision = self.store.record(fp, title=title)
        occ = decision.occurrence

        if not decision.should_diagnose:
            log.info("suppressed %s (%d occurrences, within cooldown)",
                     fp, occ.count)
            return ProcessResult(
                fingerprint=fp, title=title, is_new=False, diagnosed=False,
                occurrences=occ.count, suppressed=True,
            )

        diag = diagnose(event, self.cfg, backend=self.backend)
        report_file = write_report(
            self.cfg.reports_dir, event, diag,
            occurrences=occ.count, repo_path=self.cfg.repo_path,
        )
        self.store.mark_diagnosed(fp, report_path=report_file)
        log.info("diagnosed %s -> %s", fp, report_file)

        result = ProcessResult(
            fingerprint=fp, title=title, is_new=decision.is_new, diagnosed=True,
            report_path=report_file, occurrences=occ.count, diagnosis=diag,
        )

        # Pro tier: hand off to the autonomous fix pipeline.
        if self.cfg.is_pro():
            try:
                from .pipeline import run_pipeline

                result.pipeline_result = run_pipeline(
                    event, diag, self.cfg, store=self.store
                )
            except Exception as exc:  # pipeline must never crash ingestion
                log.exception("pro pipeline failed for %s", fp)
                result.pipeline_result = {"status": "error", "error": str(exc)}
        return result
