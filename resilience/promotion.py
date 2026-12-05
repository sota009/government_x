"""Promotion: a lesson one machine learned becomes a rule of the repository.

Two separate steps of the agent's cycle. Neither hands anything to the other
except through GitHub, so any workstation can do either one.

  propose   a lesson that is active here and can be shared (shared.py) gets one
            pull request, `factory/lesson-<slug>`, that adds exactly one file.
            The local file only *selects* run ids. What is written comes from
            GitHub: each run is read again and must be a failed run of main
            that shows this failure; the checks of a release-check lesson are
            the ones the release itself would use.
  review    every open pull request of that shape is validated from GitHub's
            records alone, whoever proposed it: one added file at the allowed
            path, canonical bytes, evidence that reads back identically, a
            layer that provably refuses the failure. The verdict is recorded
            once per head commit. An approved head that contains the base and
            has a green `factory-ci` is merged, with that exact SHA.

The pull request never changes code, a workflow or a check. A wrong one can
only be refused; a merged one can only add a prevention sentence and a
read-only check (lessons.py). Nothing is overwritten or force-pushed.
"""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from repair.signals import ci_status
from runner.github import GitHubError

from . import acceptance, shared
from .lessons import release_module

BRANCH = re.compile(r"^factory/lesson-([a-z0-9-]{1,60})$")
REVIEW = re.compile(r"^<!-- factory-lesson-review sha=([0-9a-f]{40}) verdict=(approved|rejected) "
                    r"reason=([a-z-]{1,40}) -->$", re.M)
_RUN = re.compile(r"^run:(\d{1,15})$")
MAX_EVIDENCE_READS = 4  # runs read again for one proposal

# How a repeated finding is handled, in this order (README "対応の順序").
GAIN = {
    shared.RELEASE_CHECK: "new-gate",  # found only on the deployed site until now
    shared.CI_SITE: "earlier",  # CI refuses it on every pull request already
}


def branch_name(lesson):
    return f"factory/lesson-{shared.slug(lesson)}"


def review_marker(sha, verdict, reason):
    return f"<!-- factory-lesson-review sha={sha} verdict={verdict} reason={reason} -->"


def expectation(gh, base_sha, pr):
    """The storable checks the release verifies for one pull request, as GitHub has them:
    the declaration on the base branch, else the acceptance lines of the issue it closes."""
    release = release_module()
    text = gh.file_text(f"{release.CHECKS_DIR}/{int(pr)}.json", base_sha)
    if text is None:
        found = acceptance.resolve(gh, pr)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, f"{int(pr)}.json").write_text(text, encoding="utf-8")
            try:
                found = release.load_checks(Path(tmp), int(pr))
            except release.GuardError:
                found = []
    return acceptance.clean_checks(found)


def title(lesson):
    return f"[factory-lesson] 再発防止を共有する: {lesson}"


def body(repo, item, test):
    """The report. Every value comes from the entry (GitHub's records) or is host-written."""
    lesson, kind = item["id"], shared.kind_of(item["id"])
    lines = [
        f"<!-- factory-lesson v=1 id={lesson} -->",
        "🤖 factory resilience が、繰り返した障害の再発防止をリポジトリで共有するために作った PR です。",
        "追加するのは下のファイル 1 つだけで、コード・ワークフロー・検査は変えません。",
        "",
        "## 報告（GitHub の記録から自動生成）",
        "",
        "| 項目 | 値 |",
        "|---|---|",
        f"| 再発防止 | `{lesson}` |",
        f"| 追加するファイル | `{shared.repo_path(lesson)}` |",
        f"| 検査を置く層 | `{item['layer']}` |",
    ]
    if kind == shared.RELEASE_CHECK:
        lines += [
            "| これまで分かった時点 | マージ後、開発環境に配備したあとの動作確認（`release.yml` の `dev`） |",
            "| これから止める時点 | PR を作る前（`runner`）と、PR の `ci-unit`（`resilience/tests/test_shared_policy.py`） |",
            "| 効果 | 新しい検査: 公開後の実地確認でしか分からなかった不具合を、PR の前に必ず止める |",
        ]
    else:
        lines += [
            "| これまで分かった時点 | PR の `ci-site`（すでに全ての PR で必須） |",
            "| これから止める時点 | PR を作る前（`runner`）。生成の指示にもこの規則を足す |",
            "| 効果 | 前倒しのみ: 検査そのものは CI に既にあり、新しい保護ではない |",
        ]
    lines += ["", "### 再発の証拠（同じ実行は再実行しても 1 回）", "", "| 実行 | 対象コミット | 障害の識別子 |", "|---|---|---|"]
    for e in item["evidence"]:
        lines.append(f"| [run:{e['run']}](https://github.com/{repo}/actions/runs/{e['run']}) "
                     f"| `{e['sha']}` | `{e['key']}` |")
    lines += ["", "### 強化した検査と、その結果", ""]
    for check in item.get("checks", []):
        texts = "、".join(f"`{t}`" for t in check["contains"])
        lines.append(f"- ページ `{check['path']}` に {texts} が残っていること")
    lines += [
        f"- 障害を再現したツリー: {'検出した（不合格）' if test['red'] else '検出できない'}",
        f"- 正常なツリー: {'通過した' if test['green'] else '通過しない'}",
        "",
        "### マージの条件",
        "",
        "- このファイルの内容が、上の実行を GitHub から読み直した結果と 1 バイトも違わないこと（`resilience` が検証）",
        "- 同じ head SHA で `factory-ci` が成功していること",
    ]
    return "\n".join(lines) + "\n"


class Promoter:
    def __init__(self, agent):
        self.a = agent
        self.gh, self.base = agent.gh, agent.policy.base

    def step(self):
        """One pass: review open promotions, then propose. Returns the reports for status.json."""
        a = self.a
        self.reports, self.new = [], 0
        self.base_sha = self.gh.branch_sha(self.base)
        if not self.base_sha:
            return self.reports
        reviewed = 0
        for pull in self.gh.lesson_pulls(self.base):
            lesson = self._ours(pull)
            if lesson and reviewed < a.policy.max_promotion_reviews:
                reviewed += 1
                self._guarded(f"pull:{pull['number']}", self._review, pull, lesson)
        for lesson in sorted(i for i in a.lessons.entries if a.lessons.is_local(i)):
            self._guarded(f"lesson:{lesson}", self._propose, lesson)
        return self.reports

    def _guarded(self, label, fn, *args):
        try:
            self.reports.append(fn(*args))
        except GitHubError as exc:  # this one is looked at again in the next cycle
            self.a.errors.append({"at": label, "error": str(exc)[:200]})

    def _act(self, decision, lesson, **extra):
        self.a.actions.append({"action": "promotion", "lesson": lesson, "decision": decision, **extra})

    def _evidence(self, lesson, run_id):
        """{"key", "run", "sha"} when GitHub shows this run as a failure of this lesson, else None."""
        found = self.a.evidence(run_id)
        if not found or lesson not in found["lessons"]:
            return None
        return {"key": found["key"], "run": found["run"], "sha": found["sha"]}

    def _checks(self, lesson):
        if shared.kind_of(lesson) != shared.RELEASE_CHECK:
            return None
        return expectation(self.gh, self.base_sha, int(lesson.partition(":")[2]))

    # ----------------------------------------------------------------- propose

    def _propose(self, lesson):
        a, kind = self.a, shared.kind_of(lesson)
        report = {"step": "propose", "id": lesson, "layer": shared.layer(lesson) if kind else "",
                  "gain": GAIN.get(kind, "")}
        if not kind:
            # Not in the shared vocabulary: applied on this machine only, and said so.
            return dict(report, decision="novel")
        path = report["path"] = shared.repo_path(lesson)
        if lesson in a.lessons.shared:
            return dict(report, decision="shared")
        if a.state.promotions.get(lesson) == "declined":
            return dict(report, decision="declined")
        if self.gh.file_text(path, self.base_sha) is not None:
            return dict(report, decision="shared", detail="update-checkout")
        pull = self.gh.branch_pull(branch_name(lesson), a.me)
        if pull:
            if pull["state"] == "OPEN":
                return dict(report, decision="proposed", pr=pull["number"])
            if pull["state"] == "MERGED" and self.gh.file_text(path, self.gh.branch_sha(self.base)) is not None:
                return dict(report, decision="shared", detail="update-checkout")  # merged a moment ago
            # Merged and removed again, or closed without a merge: a decision, not asked twice.
            a.state.promotions[lesson] = "declined"
            return dict(report, decision="declined", pr=pull["number"])
        branch_sha = self.gh.branch_sha(branch_name(lesson))
        if branch_sha:
            # The branch was created but the pull request was not (a crash in between).
            item = self._read(lesson, branch_sha)
            if item is None:
                return dict(report, decision="unverified", detail="branch")
        else:
            if self.new >= a.policy.max_promotions:
                return dict(report, decision="pending")
            item = self._build(lesson)
            if isinstance(item, str):
                return dict(report, decision="unverified" if item == "evidence" else "unsupported", detail=item)
        test = shared.self_test(lesson, item.get("checks"))
        if not (test["red"] and test["green"]):
            return dict(report, decision="unsupported", detail="layer")  # never claimed as enforced
        report["evidence"] = [dict(e) for e in item["evidence"]]
        self.new += 1
        if not a.dry_run:
            if not branch_sha:
                self.gh.publish_file(branch_name(lesson), self.base_sha, path, shared.render(item),
                                     f"resilience: share lesson {lesson}\n")
            report["pr"] = self.gh.open_pull(branch_name(lesson), self.base, title(lesson),
                                             body(self.gh.repo, item, test))
        self._act("proposed", lesson, **({"pr": report["pr"]} if "pr" in report else {}))
        return dict(report, decision="proposed")

    def _build(self, lesson):
        """The entry GitHub's records support, or the fixed word for what is missing."""
        runs = sorted({int(m.group(1)) for m in map(_RUN.match, self.a.lessons.entries[lesson]["evidence"]) if m})
        evidence = []
        for run_id in runs[:MAX_EVIDENCE_READS]:
            found = self._evidence(lesson, run_id)
            if found:
                evidence.append(found)
            if len(evidence) == shared.THRESHOLD:
                break
        if len(evidence) < shared.THRESHOLD:
            return "evidence"
        checks = self._checks(lesson)
        if checks is not None and not checks:
            return "no-storable-check"
        return shared.entry(lesson, evidence, checks)

    def _read(self, lesson, sha):
        text = self.gh.file_text(shared.repo_path(lesson), sha)
        try:
            return shared.parse(text, shared.slug(lesson) + ".json")
        except shared.SharedError:
            return None

    # ------------------------------------------------------------------ review

    def _ours(self, pull):
        """The lesson an open pull request proposes, when it has the shape of a promotion:
        this account, a branch of this repository with the fixed name, not a draft."""
        m = BRANCH.match(str(pull.get("ref") or ""))
        ok = (m and pull.get("user") == self.a.me and str(pull.get("repo")).lower() == self.gh.repo.lower()
              and pull.get("base") == self.base and pull.get("draft") is False
              and re.fullmatch(r"[0-9a-f]{40}", str(pull.get("sha") or "")))
        return shared.lesson_of(m.group(1)) if ok and m else ""

    def _validate(self, lesson, sha, compared):
        """'' when the head is exactly what GitHub's records imply, else a fixed word."""
        path = shared.repo_path(lesson)
        if compared["files"] != [{"path": path, "status": "added"}]:
            return "files"
        try:
            item = shared.parse(self.gh.file_text(path, sha), shared.slug(lesson) + ".json")
        except shared.SharedError as exc:
            return "content-" + exc.reason
        if any(self._evidence(lesson, e["run"]) != e for e in item["evidence"]):
            return "evidence"
        if item.get("checks") != self._checks(lesson):
            return "checks"
        test = shared.self_test(lesson, item.get("checks"))
        return "" if test["red"] and test["green"] else "layer"

    def _review(self, pull, lesson):
        a, number, sha = self.a, pull["number"], pull["sha"]
        report = {"step": "review", "id": lesson, "pr": number, "sha": sha, "layer": shared.layer(lesson)}
        if self.gh.file_text(shared.repo_path(lesson), self.base_sha) is not None:
            if not a.dry_run:
                self.gh.close_pull(number, "🤖 factory resilience: この再発防止は既に共有されているため閉じます。")
            self._act("redundant", lesson, pr=number)
            return dict(report, decision="redundant")
        verdicts = {m.group(2): m.group(3)
                    for c in self.gh.issue_comments(number) if c.get("user") == a.me
                    for m in REVIEW.finditer(c.get("body") or "") if m.group(1) == sha}
        if "rejected" in verdicts:
            return dict(report, decision="rejected", detail=verdicts["rejected"])
        compared = self.gh.compare(self.base_sha, sha)
        behind = compared.get("behind_by") != 0
        ci = ci_status(self.gh.check_runs(sha))
        if "approved" in verdicts and not behind and ci.state != "pass":
            return dict(report, decision="approved", detail=f"ci-{ci.state}")  # nothing to do yet
        reason = self._validate(lesson, sha, compared)
        verdict = "rejected" if reason else "approved"
        if verdict not in verdicts:
            if not a.dry_run:
                self.gh.comment(number, review_comment(sha, verdict, reason or "exact"))
            self._act(verdict, lesson, pr=number, **({"reason": reason} if reason else {}))
        if reason:
            return dict(report, decision="rejected", detail=reason)
        if behind:
            # Checked against an older base: take the base in, and start over on the new head.
            if not a.dry_run:
                self.gh.update_branch(number, sha)
            self._act("synced", lesson, pr=number)
            return dict(report, decision="approved", detail="synced")
        if ci.state != "pass":
            return dict(report, decision="approved", detail=f"ci-{ci.state}")
        if not a.dry_run:
            self.gh.merge_pull(number, sha)
        self._act("merged", lesson, pr=number, sha=sha)
        return dict(report, decision="merged")


def review_comment(sha, verdict, reason):
    if verdict == "approved":
        text = ("この head の内容は、証拠の実行を GitHub から読み直した結果と一致しました。"
                "同じ SHA で `factory-ci` が成功し、`main` の最新を含んでいればマージします。")
    else:
        text = (f"この head は再発防止の共有として受け付けられません（理由: `{reason}`）。マージしません。"
                "新しいコミットが来たら、もう一度確かめます。")
    return f"{review_marker(sha, verdict, reason)}\n🤖 factory resilience（共有の検証）: {text}\n\n- 対象の SHA: `{sha}`"
