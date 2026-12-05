"""Notify when the incident agent takes over after the repair loop limit."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from .notifications import Delivery, Event, EventKind, notify

_RUN_IN_URL = re.compile(r"/actions/runs/([1-9][0-9]*)")
_PR_CHECKS = "pr-checks.yml"


def run_id_from_checks(check_runs) -> str:
    found = ""
    for run in check_runs or ():
        if run.get("app") != "github-actions":
            continue
        match = _RUN_IN_URL.search(str(run.get("url") or ""))
        if match:
            found = match.group(1)
    return found


def run_id_for_pr_sha(gh, pr_number: int, sha: str) -> str:
    """Resolve a stable Actions run id for the PR head at `sha`."""
    try:
        pr = gh.get_pr(pr_number)
    except Exception:
        return ""
    branch = pr.get("head_ref") or ""
    if branch:
        for run in gh.workflow_runs(branch, 40):
            path = str(run.get("path") or "")
            if run.get("head_sha") == sha and path.endswith(_PR_CHECKS):
                return str(run["id"])
    return run_id_from_checks(gh.check_runs(sha))


def try_notify_handoff(*, repository: str, issue_number: int, pr_number: int, commit_sha: str,
                       gh, ledger: Path) -> Delivery | None:
    """Best-effort Slack delivery; never raises. Returns None when skipped."""
    webhook = os.environ.get("FACTORY_SLACK_WEBHOOK_URL", "").strip()
    if not webhook:
        print("Factory notification: skipped (FACTORY_SLACK_WEBHOOK_URL unset)", file=sys.stderr)
        return None
    run_id = run_id_for_pr_sha(gh, pr_number, commit_sha)
    if not run_id:
        print("Factory notification: skipped (no workflow run for recovery handoff)", file=sys.stderr)
        return None
    try:
        event = Event(EventKind.RECOVERY_HANDOFF, repository, run_id, commit_sha,
                      issues=(issue_number,), prs=(pr_number,))
    except ValueError:
        print("Factory notification: unavailable", file=sys.stderr)
        return None
    outcome = notify(event, webhook, ledger)
    print(f"Factory notification: {outcome.value}", file=sys.stderr)
    return outcome