"""Pro tier: autonomous fix pipeline.

    diagnosed error -> ticket -> git worktree -> apply AI fix -> run tests -> PR

Guardrails (non-negotiable, by design):
  * Operates only inside an isolated git worktree on a NEW branch.
  * NEVER pushes to or merges the default branch.
  * NEVER auto-merges a PR.
  * Requires cfg.auto_fix to attempt code changes; otherwise stops at a ticket
    with the proposed patch attached ("diagnosed ticket" mode — the safe v1
    default).
  * Verifies the fix by running the configured test command; a PR is only
    opened when tests pass (and only if cfg.auto_open_pr is set).

Each stage degrades gracefully: a missing `gh`, no test command, or a patch
that won't apply downgrades the result instead of raising.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from typing import Dict, List, Optional

from .config import Config
from .dedup import DedupStore
from .diagnose import Diagnosis
from .schema import ErrorEvent

log = logging.getLogger("clawdmon.pipeline")


def run_pipeline(event: ErrorEvent, diagnosis: Diagnosis, cfg: Config,
                 store: Optional[DedupStore] = None) -> Dict:
    result: Dict = {
        "status": "started",
        "fingerprint": diagnosis.fingerprint,
        "ticket": None,
        "branch": None,
        "tests": None,
        "pr": None,
        "stopped_at": None,
        "notes": [],
    }

    # 1) Ticket — always created (it's the durable record of the issue).
    ticket = create_ticket(event, diagnosis, cfg)
    result["ticket"] = ticket
    if store is not None and ticket.get("key"):
        store.mark_diagnosed(diagnosis.fingerprint, ticket=ticket["key"])

    # Stop here unless explicitly allowed to modify code.
    if not cfg.auto_fix:
        result["status"] = "ticket_only"
        result["stopped_at"] = "auto_fix disabled"
        result["notes"].append(
            "auto_fix is off — created ticket with proposed patch; no code changed."
        )
        return result

    if not diagnosis.suggested_patch.strip():
        result["status"] = "no_patch"
        result["stopped_at"] = "no suggested patch"
        result["notes"].append("Diagnosis produced no patch to apply.")
        return result

    repo = os.path.realpath(cfg.repo_path)
    if not _is_git_repo(repo):
        result["status"] = "no_repo"
        result["stopped_at"] = "repo_path is not a git repository"
        return result

    branch = f"clawdmon/fix-{diagnosis.fingerprint}"
    result["branch"] = branch

    # 2) Isolated worktree on a new branch.
    with _worktree(repo, branch) as wt:
        if wt is None:
            result["status"] = "worktree_failed"
            result["stopped_at"] = "could not create git worktree"
            return result

        # 3) Apply the patch.
        applied = _apply_patch(wt, diagnosis.suggested_patch)
        if not applied:
            result["status"] = "patch_failed"
            result["stopped_at"] = "patch did not apply"
            result["notes"].append("Suggested patch failed to apply cleanly.")
            return result

        # 4) Run tests to verify the fix.
        if cfg.test_command:
            tests = _run_tests(wt, cfg.test_command)
            result["tests"] = tests
            if not tests["passed"]:
                result["status"] = "tests_failed"
                result["stopped_at"] = "tests failed after patch"
                result["notes"].append(
                    "Patch applied but tests failed — not opening a PR."
                )
                return result
        else:
            result["notes"].append(
                "No test_command configured — fix is UNVERIFIED."
            )

        # 5) Commit + (optionally) open a PR. Never auto-merge.
        committed = _commit(wt, branch, event, diagnosis, ticket)
        if not committed:
            result["status"] = "commit_failed"
            result["stopped_at"] = "git commit failed"
            return result

        if cfg.auto_open_pr:
            pr = _open_pr(wt, branch, event, diagnosis, ticket)
            result["pr"] = pr
            result["status"] = "pr_opened" if pr.get("url") else "pr_failed"
        else:
            result["status"] = "fix_committed"
            result["notes"].append(
                f"Fix committed on branch {branch}; auto_open_pr is off."
            )
    return result


# --- ticketing --------------------------------------------------------------

def create_ticket(event: ErrorEvent, diagnosis: Diagnosis, cfg: Config) -> Dict:
    summary = diagnosis.title
    body = _ticket_body(event, diagnosis)
    if cfg.jira_backend == "jira" and cfg.jira_base_url and cfg.jira_token:
        try:
            return _create_jira_ticket(cfg, summary, body)
        except Exception as exc:  # fall back to a file ticket on any failure
            log.warning("jira ticket failed (%s); writing file ticket", exc)
    return _create_file_ticket(cfg, diagnosis.fingerprint, summary, body)


def _ticket_body(event: ErrorEvent, diagnosis: Diagnosis) -> str:
    lines = [
        f"Exception: {event.exception_type}: {event.message}",
        f"Environment: {event.environment}",
        f"Release/commit: {event.release or '?'} / {event.commit or '?'}",
        f"Fingerprint: {diagnosis.fingerprint}",
        "",
        "Root cause:",
        diagnosis.root_cause or "n/a",
        "",
        "Fix strategies:",
    ]
    lines += [f"  - {s}" for s in diagnosis.fix_strategies] or ["  - n/a"]
    if diagnosis.suggested_patch.strip():
        lines += ["", "Proposed patch:", diagnosis.suggested_patch]
    return "\n".join(lines)


def _create_file_ticket(cfg: Config, fp: str, summary: str, body: str) -> Dict:
    tickets_dir = os.path.join(cfg.data_dir, "tickets")
    os.makedirs(tickets_dir, exist_ok=True)
    key = f"CLAWDMON-{fp}"
    path = os.path.join(tickets_dir, f"{key}.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"# {key}: {summary}\n\n{body}\n")
    return {"backend": "file", "key": key, "path": path, "summary": summary}


def _create_jira_ticket(cfg: Config, summary: str, body: str) -> Dict:
    import urllib.request

    url = f"{cfg.jira_base_url.rstrip('/')}/rest/api/2/issue"
    payload = {
        "fields": {
            "project": {"key": cfg.jira_project},
            "summary": summary[:250],
            "description": body,
            "issuetype": {"name": "Bug"},
        }
    }
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {cfg.jira_token}",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        out = json.loads(resp.read().decode("utf-8"))
    return {"backend": "jira", "key": out.get("key"), "summary": summary,
            "url": f"{cfg.jira_base_url.rstrip('/')}/browse/{out.get('key')}"}


# --- git plumbing -----------------------------------------------------------

class _worktree:
    """Context manager: create a temp git worktree on a new branch, clean up after."""

    def __init__(self, repo: str, branch: str):
        self.repo = repo
        self.branch = branch
        self.path: Optional[str] = None

    def __enter__(self) -> Optional[str]:
        tmp = tempfile.mkdtemp(prefix="clawdmon-wt-")
        # Idempotent re-runs: delete a stale branch of the same name, but ONLY
        # within our reserved "clawdmon/fix-" namespace so we can never clobber a
        # human's branch that happens to collide.
        if self.branch.startswith("clawdmon/fix-"):
            _git(self.repo, ["worktree", "prune"])
            _git(self.repo, ["branch", "-D", self.branch])
        rc, _, err = _git(self.repo, ["worktree", "add", "-b", self.branch, tmp])
        if rc != 0:
            log.error("worktree add failed: %s", err)
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        self.path = tmp
        return tmp

    def __exit__(self, *exc) -> None:
        if self.path:
            _git(self.repo, ["worktree", "remove", "--force", self.path])
            shutil.rmtree(self.path, ignore_errors=True)


def _is_git_repo(path: str) -> bool:
    rc, out, _ = _git(path, ["rev-parse", "--is-inside-work-tree"])
    return rc == 0 and out.strip() == "true"


def _apply_patch(wt: str, patch: str) -> bool:
    # Write patch to a temp file and try a couple of strip levels.
    fd, pf = tempfile.mkstemp(suffix=".patch")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(patch if patch.endswith("\n") else patch + "\n")
        for args in (["apply", "--3way", pf], ["apply", pf],
                     ["apply", "-p0", pf]):
            rc, _, err = _git(wt, args)
            if rc == 0:
                return True
        log.warning("patch failed to apply: %s", err)
        return False
    finally:
        os.unlink(pf)


def _run_tests(wt: str, command: str) -> Dict:
    try:
        proc = subprocess.run(
            command, shell=True, cwd=wt, capture_output=True, text=True,
            timeout=600,
        )
        return {
            "command": command,
            "passed": proc.returncode == 0,
            "returncode": proc.returncode,
            "output_tail": (proc.stdout + proc.stderr)[-4000:],
        }
    except subprocess.TimeoutExpired:
        return {"command": command, "passed": False, "returncode": None,
                "output_tail": "test command timed out after 600s"}


def _commit(wt: str, branch: str, event: ErrorEvent, diagnosis: Diagnosis,
            ticket: Dict) -> bool:
    _git(wt, ["add", "-A"])
    subject = f"fix: {diagnosis.title}"[:72]
    key = ticket.get("key", "")
    body = (
        f"Automated fix for {event.exception_type} ({diagnosis.fingerprint}).\n\n"
        f"{diagnosis.summary}\n\nTicket: {key}\n\n"
        "Generated by clawdmon. Review before merging."
    )
    rc, _, err = _git(wt, ["commit", "-m", subject, "-m", body])
    if rc != 0:
        log.error("commit failed: %s", err)
        return False
    return True


def _open_pr(wt: str, branch: str, event: ErrorEvent, diagnosis: Diagnosis,
             ticket: Dict) -> Dict:
    if not shutil.which("gh"):
        return {"url": None, "error": "gh CLI not found"}
    # Push the branch first.
    rc, _, err = _git(wt, ["push", "-u", "origin", branch])
    if rc != 0:
        return {"url": None, "error": f"git push failed: {err.strip()}"}
    title = f"fix: {diagnosis.title}"[:120]
    body = (
        f"## Automated fix by clawdmon\n\n"
        f"**Error:** `{event.exception_type}: {event.message}`\n"
        f"**Fingerprint:** `{diagnosis.fingerprint}`\n"
        f"**Ticket:** {ticket.get('key', 'n/a')}\n\n"
        f"### Root cause\n{diagnosis.root_cause}\n\n"
        f"> ⚠️ Auto-generated. **Do not merge without human review.**\n"
    )
    try:
        proc = subprocess.run(
            ["gh", "pr", "create", "--title", title, "--body", body,
             "--head", branch],
            cwd=wt, capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return {"url": None, "error": str(exc)}
    if proc.returncode != 0:
        return {"url": None, "error": proc.stderr.strip()}
    return {"url": proc.stdout.strip()}


def _git(cwd: str, args: List[str]):
    try:
        proc = subprocess.run(
            ["git", "-C", cwd] + args, capture_output=True, text=True, timeout=120,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return 1, "", str(exc)
