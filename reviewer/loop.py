"""One polling cycle: find target pull requests, review each new head once.

GitHub is the record of what has been reviewed (our own verdict comment for a
commit). The local state only holds retry bookkeeping and a verdict that could
not be posted yet, so a restart neither repeats nor loses work.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .errors import GitHubError, ModelError, PreconditionError
from .github import target_issue
from .review import build_prompt, diff_paths, existing_verdict, is_truncated, render_comment, validate

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 60


@dataclass
class Outcome:
    pr: int
    sha: str
    status: str  # posted | already | stale | retry | gave-up | waiting | dry-run
    detail: str = ""

    def line(self) -> str:
        return f"PR #{self.pr} {self.sha[:9]} {self.status} {self.detail}".rstrip()


class State:
    """Per pull request: {sha, attempts, next_try, gave_up, reason, pending}."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "state.json"
        self.data: dict[str, dict[str, Any]] = {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data = {k: v for k, v in loaded.items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass  # missing or damaged state only costs a repeated attempt

    def entry(self, pr: int, sha: str) -> dict[str, Any]:
        cur = self.data.get(str(pr))
        if not cur or cur.get("sha") != sha:
            cur = {"sha": sha, "attempts": 0, "next_try": 0, "gave_up": False, "reason": "", "pending": None}
            self.data[str(pr)] = cur
        return cur

    def forget(self, pr: int) -> None:
        self.data.pop(str(pr), None)

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Only one reviewer per repository on this machine."""
        fh = open(self.dir / "lock", "w")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PreconditionError(f"別の reviewer が動いています（{self.dir}）") from None
            yield
        finally:
            fh.close()

    def heartbeat(self, summary: dict[str, Any]) -> None:
        tmp = self.dir / "heartbeat.tmp"
        tmp.write_text(json.dumps(summary, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.dir / "heartbeat.json")


class Reviewer:
    def __init__(self, gh: Any, model: Any, state: State, base: str = "main", dry_run: bool = False,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.gh, self.model, self.state = gh, model, state
        self.base, self.dry_run, self.clock, self.log = base, dry_run, clock, log
        self._model_name: str | None = None

    def targets(self) -> list[dict[str, Any]]:
        prs = self.gh.list_open_prs(self.base)
        return [p for p in prs if target_issue(p, self.gh.repo, self.base) is not None]

    def cycle(self) -> list[Outcome]:
        """Review every target once. A failure in one pull request never stops the others."""
        outcomes: list[Outcome] = []
        for pr in self.targets():
            number, sha = int(pr["number"]), pr["head"]["sha"]
            try:
                outcome = self.process(pr)
            except PreconditionError:
                raise
            except GitHubError as exc:
                # Temporary by nature: try again next cycle, and keep any verdict waiting to be posted.
                outcome = Outcome(number, sha, "retry", f"GitHub: {exc}")
            except ModelError as exc:
                outcome = self._failed(number, sha, exc)
            except Exception as exc:  # a bug in handling one PR must not block the rest
                outcome = self._failed(number, sha, ModelError(f"内部エラー: {type(exc).__name__}: {exc}"))
            self.log(outcome.line())
            outcomes.append(outcome)
        if not self.dry_run:
            self.state.save()
        return outcomes

    def _failed(self, number: int, sha: str, exc: Exception) -> Outcome:
        if self.dry_run:
            return Outcome(number, sha, "retry", str(exc))
        entry = self.state.entry(number, sha)
        entry["attempts"] += 1
        entry["reason"] = str(exc)[:300]
        if entry["attempts"] >= MAX_ATTEMPTS:
            entry["gave_up"] = True
            return Outcome(number, sha, "gave-up",
                           f"{entry['attempts']} 回失敗。次の push か --reset まで再試行しません: {exc}")
        entry["next_try"] = self.clock() + BACKOFF_SECONDS * 2 ** (entry["attempts"] - 1)
        return Outcome(number, sha, "retry", f"{entry['attempts']}/{MAX_ATTEMPTS} 回目の失敗: {exc}")

    def process(self, pr: dict[str, Any]) -> Outcome:
        number, sha = int(pr["number"]), pr["head"]["sha"]
        issue_number = target_issue(pr, self.gh.repo, self.base)
        assert issue_number is not None
        done = existing_verdict(self.gh.comments(number), self.gh.login, sha)
        if done:
            self.state.forget(number)
            return Outcome(number, sha, "already", f"{done['verdict']} {done['url']}")
        entry = self.state.entry(number, sha)
        if entry["gave_up"]:
            return Outcome(number, sha, "gave-up", entry["reason"])
        if entry["next_try"] > self.clock():
            return Outcome(number, sha, "waiting", f"再試行まで {int(entry['next_try'] - self.clock())} 秒")

        body = entry.get("pending")
        if not body:
            issue = self.gh.get_issue(issue_number)
            if "pull_request" in issue:
                raise GitHubError(f"#{issue_number} は Issue ではありません")
            diff = self.gh.diff(pr["base"]["sha"], sha)
            if not diff.strip():
                raise GitHubError("差分が空です")
            review = validate(self.model.review(build_prompt(issue, pr, diff)), is_truncated(issue, diff), diff_paths(diff))
            if self._model_name is None:
                self._model_name = self.model.version()
            body = render_comment(review, sha, f"Codex CLI（{self._model_name}）")
            if not self.dry_run:
                entry["pending"] = body  # keep the verdict if posting fails; the model is not asked twice
                self.state.save()

        # Just before writing: the verdict must still be about the current head.
        fresh = self.gh.get_pr(number)
        if target_issue(fresh, self.gh.repo, self.base) != issue_number or fresh["head"]["sha"] != sha:
            self.state.forget(number)
            return Outcome(number, sha, "stale", "レビュー中に head か状態が変わったため投稿しません")
        done = existing_verdict(self.gh.comments(number), self.gh.login, sha)
        if done:
            self.state.forget(number)
            return Outcome(number, sha, "already", f"{done['verdict']} {done['url']}")
        verdict = body.split("\n", 1)[0].split(": ", 1)[1]
        if self.dry_run:
            self.log(f"--- PR #{number} に投稿する内容（dry-run のため未投稿） ---\n{body}---")
            return Outcome(number, sha, "dry-run", verdict)
        url = self.gh.post_comment(number, body)
        self.state.forget(number)
        return Outcome(number, sha, "posted", f"{verdict} {url}")
