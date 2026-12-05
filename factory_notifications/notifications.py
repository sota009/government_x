"""Validated factory events and an at-most-once Slack delivery boundary."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from enum import Enum
import json
from pathlib import Path
import re
import sqlite3
from typing import Callable
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


class EventKind(str, Enum):
    RECOVERY_HANDOFF = "recovery_handoff"
    DEV_VERIFICATION_FAILED = "dev_verification_failed"
    PRODUCTION_DEPLOYED = "production_deployed"


@dataclass(frozen=True)
class Event:
    kind: EventKind
    repository: str
    run_id: str
    commit: str
    issues: tuple[int, ...] = ()
    prs: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.kind, EventKind):
            raise ValueError("invalid event kind")
        if not isinstance(self.repository, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise ValueError("invalid GitHub repository")
        if any(part in (".", "..") for part in self.repository.split("/")):
            raise ValueError("invalid GitHub repository")
        if not isinstance(self.run_id, str) or not re.fullmatch(r"[1-9][0-9]*", self.run_id):
            raise ValueError("invalid run id")
        if not isinstance(self.commit, str) or not re.fullmatch(r"[0-9a-f]{40}", self.commit):
            raise ValueError("invalid commit")
        if type(self.issues) is not tuple or type(self.prs) is not tuple:
            raise ValueError("issue and pull request numbers must be tuples")
        if not self.prs or (self.kind is EventKind.RECOVERY_HANDOFF and not self.issues):
            raise ValueError("a PR is required; recovery also requires an issue")
        if any(type(n) is not int or n <= 0 for n in (*self.issues, *self.prs)):
            raise ValueError("invalid issue or pull request number")

    def message(self) -> str:
        root = f"https://github.com/{self.repository}"
        labels = {
            EventKind.RECOVERY_HANDOFF: "Recovery agent took over after the repair limit",
            EventKind.DEV_VERIFICATION_FAILED: "Release-target behavioral verification failed on dev",
            EventKind.PRODUCTION_DEPLOYED: "Verified production deployment completed",
        }
        links = [f"{root}/issues/{n}" for n in self.issues]
        links += [f"{root}/pull/{n}" for n in self.prs]
        links += [f"{root}/actions/runs/{self.run_id}", f"{root}/commit/{self.commit}"]
        return labels[self.kind] + "\n" + "\n".join(links)


class Delivery(str, Enum):
    SENT = "sent"
    DUPLICATE = "duplicate"
    UNAVAILABLE = "unavailable"


def _post(webhook: str, payload: bytes) -> None:
    request = Request(webhook, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urlopen(request, timeout=5) as response:
        if response.status != 200:
            raise OSError("webhook returned non-success")


def _claim_sqlite(event: Event, ledger: Path) -> bool:
    with closing(sqlite3.connect(ledger, timeout=5)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS sent (repository TEXT NOT NULL, run_id TEXT NOT NULL, "
                   "kind TEXT NOT NULL, PRIMARY KEY (repository, run_id, kind))")
        result = db.execute("INSERT OR IGNORE INTO sent VALUES (?, ?, ?)",
                            (event.repository.lower(), event.run_id, event.kind.value))
        return result.rowcount == 1


def notify(event: Event, webhook: str, ledger: Path, *,
           post: Callable[[str, bytes], None] = _post) -> Delivery:
    return notify_with_claim(event, webhook, lambda: _claim_sqlite(event, ledger), post=post)


def notify_with_claim(event: Event, webhook: str, claim: Callable[[], bool], *,
                      post: Callable[[str, bytes], None] = _post) -> Delivery:
    """Make one attempt per repository, run and kind using a durable shared ledger.

    Claim before posting: a crash or failure can lose the message but a retry
    cannot duplicate it. Fail closed if the ledger is unavailable.
    """
    try:
        url = urlsplit(webhook)
        if (url.scheme != "https" or url.netloc != "hooks.slack.com"
                or not re.fullmatch(r"/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+", url.path)
                or url.query or url.fragment):
            return Delivery.UNAVAILABLE
        if not claim():
            return Delivery.DUPLICATE
        payload = json.dumps({"text": event.message()}, ensure_ascii=False).encode("utf-8")
        post(webhook, payload)
        return Delivery.SENT
    except Exception:
        return Delivery.UNAVAILABLE
