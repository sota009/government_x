"""Repeated failure -> improvement -> a later run is prevented.

The incidents are fake GitHub records; the consumer is the real runner
pipeline against a local bare repository. Nothing leaves the machine.
"""
import json
import os
import unittest

from repair.signals import HANDOFF_MARKER, attempt_marker, fix_marker
from runner.errors import FactoryFailure
from runner.pipeline import Runner
from runner.tests.helpers import StubGenerator, make_config, make_issue, make_remote, offline, remote_sha

from resilience.tests.helpers import CHECKS, EMAIL_LOG, ME, SHA, VERIFY_LOG, AgentCase

BRANCH = "factory/issue-7"
RELEASED = "受付時間は9時から17時です。"
CHECKS_15 = json.dumps({"pr": 15, "checks": [{"name": "受付", "path": "/", "contains": [RELEASED]}]})


def output(body):
    page = ('<!doctype html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>デモ</title>\n</head>\n'
            f"<body>\n<h1>架空のデモ</h1>\n<p>{body}</p>\n</body>\n</html>\n")
    return {"summary": "画面を更新", "files": [{"path": "app/index.html", "content": page}], "criteria": []}


class FeedbackLoopCase(AgentCase, unittest.TestCase):
    def generate(self, body, number, lessons=True, files=None):
        """One later factory run: issue -> generation -> checks -> PR."""
        work = os.path.join(self.tmp, f"gen-{number}")
        os.makedirs(work)
        bare = make_remote(work, files)
        cfg = make_config(work, bare, number=number, lessons_file=self.lessons_path if lessons else "")
        generator = StubGenerator(output(body))
        runner = Runner(cfg, offline(make_issue(number)), generator, log=lambda message: None)
        return runner, generator, bare


class RecurringCiRuleTest(FeedbackLoopCase):
    """The same publishability rule keeps failing on factory changes."""

    BAD = "連絡先: tanaka@city-office.jp"
    GOOD = "連絡先: tanaka@example.jp"

    def test_two_failed_runs_teach_the_runner(self):
        # Before: the pre-publish gate (ci.gate) already keeps the bad page from being pushed,
        # but generation is not told the rule, so it can make the same mistake again.
        runner, _, bare = self.generate(self.BAD, 7)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertTrue(any("ci-site/pii-email" in f for f in caught.exception.findings))
        self.assertIsNone(remote_sha(bare, "factory/issue-7"))

        # 1st failure on main: an incident, a repair request, but not yet a lesson.
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site", sha=SHA)
        self.cycle()
        runner, generator, _ = self.generate(self.BAD, 8)
        with self.assertRaises(FactoryFailure):
            runner.run()
        self.assertNotIn("再発防止", generator.calls[0][0])

        # 2nd failure of the same class: the lesson becomes active and is persisted.
        self.gh.issues[0]["state"] = "CLOSED"
        self.gh.add_run(2, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site", sha="b" * 40)
        status = self.cycle()
        self.assertIn({"action": "lesson", "incident": "run:2", "lesson": "ci-rule:ci-site/pii-email"},
                      status["actions"])
        with open(self.lessons_path, encoding="utf-8") as fh:
            stored = json.load(fh)["lessons"]
        self.assertEqual([(l["id"], l["evidence"], l["active"]) for l in stored],
                         [("ci-rule:ci-site/pii-email", ["run:1", "run:2"], True)])
        self.assertNotIn("city-office", json.dumps(stored))  # identifiers only, no log text

        # After: generation is told the rule, and the same mistake no longer reaches a PR.
        runner, generator, bare = self.generate(self.BAD, 9)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertEqual(caught.exception.phase, "test")
        self.assertEqual(len(caught.exception.findings), 1)
        self.assertIn("[lesson ci-rule:ci-site/pii-email] app/index.html:", caught.exception.findings[0])
        self.assertIsNone(remote_sha(bare, "factory/issue-9"))  # nothing was pushed
        self.assertIn("過去に繰り返し失敗した検査 `ci-site/pii-email`: メールアドレスは example.com", generator.calls[0][0])

        # A change that follows the rule goes through unchanged.
        runner, _, bare = self.generate(self.GOOD, 10)
        self.assertEqual(runner.run()["status"], "pr_opened")
        self.assertIsNotNone(remote_sha(bare, "factory/issue-10"))

    def test_an_exhausted_repair_loop_teaches_the_runner(self):
        head = "c" * 40
        self.gh.issues.append({"number": 41, "title": "[factory-repair] PR #15 の修正", "state": "OPEN",
                               "body": fix_marker(15, SHA, 12) + "\n", "url": "", "user": ME})
        self.gh.comments[41] = [{"user": ME, "body": attempt_marker(1, SHA, "b" * 40)},
                                {"user": ME, "body": attempt_marker(2, "b" * 40, head)},
                                {"user": ME, "body": HANDOFF_MARKER}]
        self.gh.checks[head] = [{"id": n, "name": name, "status": "completed", "conclusion": "failure",
                                 "app": "github-actions"} for n, name in ((7, "ci-site"), (8, "factory-ci"))]
        self.gh.logs[7] = EMAIL_LOG
        self.cycle()

        runner, generator, _ = self.generate(self.BAD, 9)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertIn("[lesson ci-rule:ci-site/pii-email]", caught.exception.findings[0])
        self.assertIn("ci-site/pii-email", generator.calls[0][0])
        # Without the lesson the pre-publish gate still refuses the page; only the prompt rule is missing.
        runner, generator, _ = self.generate(self.BAD, 11, lessons=False)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertNotIn("[lesson", caught.exception.findings[0])
        self.assertNotIn("ci-site/pii-email", generator.calls[0][0])


class RecurringReleaseRegressionTest(FeedbackLoopCase):
    """A released behaviour keeps breaking on dev: later changes must keep it."""

    FILES = {"README.md": "# demo\n", "deploy/release-checks/15.json": CHECKS_15,
             "app/index.html": output(RELEASED)["files"][0]["content"]}
    STEP = ("Verify every selected pull request on dev",)

    def test_failed_dev_verifications_protect_the_released_page(self):
        self.gh.add_run(1, log=VERIFY_LOG, steps=self.STEP)
        self.cycle()
        self.gh.add_run(2, log=VERIFY_LOG, steps=self.STEP, sha="b" * 40)
        status = self.cycle()
        self.assertEqual([l["id"] for l in status["lessons"] if l["active"]], ["release-check:15"])
        self.assertEqual(self.gh.count("issue"), 1)  # the same failure: still one repair request
        self.assertEqual(self.gh.count("rerun"), 0)  # an app fault is not retried into production

        runner, generator, bare = self.generate("受付時間を見直しました。", 9, files=self.FILES)
        with self.assertRaises(FactoryFailure) as caught:
            runner.run()
        self.assertEqual(caught.exception.findings,
                         [f"[lesson release-check:15] app/: 公開済みの文言がありません: {RELEASED}"])
        self.assertIsNone(remote_sha(bare, BRANCH.replace("7", "9")))
        self.assertIn(f"ページ `/` に 「{RELEASED}」 を残す", generator.calls[0][0])

        runner, _, _ = self.generate(f"{RELEASED} 予約もできます。", 10, files=self.FILES)
        self.assertEqual(runner.run()["status"], "pr_opened")


if __name__ == "__main__":
    unittest.main()
