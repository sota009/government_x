"""Build release notifications from the trusted workflow and its verdict."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

from .github import claim_ref
from .notifications import Event, EventKind, notify_with_claim


def failed_prs(verdict: dict, sha: str, selected: tuple[int, ...]) -> tuple[int, ...]:
    if (verdict.get("version") != 1 or verdict.get("sha") != sha or verdict.get("verified") is not False
            or verdict.get("prs") != list(selected)
            or not str(verdict.get("reason", "")).startswith("not every pull request was verified: ")):
        return ()
    results = verdict.get("results")
    if not isinstance(results, list):
        return ()
    return tuple(item["pr"] for item in results if isinstance(item, dict)
                 and item.get("pr") in selected and item.get("status") == "failed"
                 and isinstance(item.get("checks"), list)
                 and any(isinstance(check, dict) and check.get("ok") is False
                         and type(check.get("status")) is int for check in item["checks"]))


def main() -> int:
    try:
        kind = EventKind(os.environ["FACTORY_NOTIFICATION_KIND"])
        if kind not in (EventKind.DEV_VERIFICATION_FAILED, EventKind.PRODUCTION_DEPLOYED):
            return 0
        selected = tuple(int(part) for part in os.environ["PRS"].split())
        sha = os.environ["SHA"]
        prs = selected
        if kind is EventKind.DEV_VERIFICATION_FAILED:
            verdict = json.loads(Path(os.environ["VERDICT"]).read_text(encoding="utf-8"))
            prs = failed_prs(verdict, sha, selected)
            if not prs:
                print("Factory notification: skipped (no evidenced behavioral failure)")
                return 0
        webhook = os.environ.get("FACTORY_SLACK_WEBHOOK_URL", "").strip()
        if not webhook:
            print("Factory notification: skipped (FACTORY_SLACK_WEBHOOK_URL unset)")
            return 0
        event = Event(kind, os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"], sha, prs=prs)
        outcome = notify_with_claim(event, webhook,
                                    lambda: claim_ref(event, os.environ.get("GITHUB_TOKEN", "")))
        print(f"Factory notification: {outcome.value}")
    except Exception:
        print("Factory notification: unavailable", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
