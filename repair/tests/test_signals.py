import unittest

from repair.signals import (
    attempt_marker,
    ci_status,
    fix_marker,
    parse_attempts,
    parse_check_results,
    parse_fix_marker,
    parse_review_comment,
    review_verdict,
)

A = "a" * 40
B = "b" * 40


def run(i, name, conclusion, status="completed", app="github-actions"):
    return {"id": i, "name": name, "status": status, "conclusion": conclusion, "app": app, "url": f"u{i}"}


class CiStatusTest(unittest.TestCase):
    def test_pass_fail_and_failed_jobs(self):
        self.assertEqual(ci_status([run(1, "ci-site", "success"), run(2, "factory-ci", "success")]).state, "pass")
        ci = ci_status([run(1, "ci-site", "failure"), run(2, "ci-unit", "success"), run(3, "factory-ci", "failure")])
        self.assertEqual((ci.state, ci.url), ("fail", "u3"))
        self.assertEqual(ci.failed, [{"id": 1, "name": "ci-site", "url": "u1"}])

    def test_pending_until_factory_ci_completes(self):
        self.assertEqual(ci_status([]).state, "pending")
        self.assertEqual(ci_status([run(1, "ci-site", "failure")]).state, "pending")
        self.assertEqual(ci_status([run(1, "factory-ci", None, status="in_progress")]).state, "pending")

    def test_newest_run_wins_and_other_apps_are_ignored(self):
        self.assertEqual(ci_status([run(1, "factory-ci", "failure"), run(5, "factory-ci", "success")]).state, "pass")
        forged = [run(9, "factory-ci", "failure", app="some-app"), run(2, "factory-ci", "success")]
        self.assertEqual(ci_status(forged).state, "pass")

    def test_cancelled_is_not_a_failure_to_repair(self):
        self.assertEqual(ci_status([run(1, "factory-ci", "cancelled")]).state, "inconclusive")


class CheckResultTest(unittest.TestCase):
    def test_error_findings_only(self):
        log = (
            'x CHECK_RESULT {"findings":[{"check":"ci-site","rule":"broken-link","path":"app/index.html",'
            '"line":12,"level":"error","message":"m"},{"check":"ci-site","rule":"w","level":"warning"}]}\n'
            "CHECK_RESULT not json\nCHECK_RESULT [1]\n"
        )
        self.assertEqual(parse_check_results(log), [
            {"check": "ci-site", "rule": "broken-link", "path": "app/index.html", "line": 12, "message": "m"}
        ])
        self.assertEqual(parse_check_results(""), [])

    def test_escape_sequences_in_the_log_are_removed_before_parsing(self):
        log = (
            "\x1b[36;1mRun python3 -m ci.checks site\x1b[0m\r\n"
            '2026-12-05T04:50:00.1Z \x1b[31mCHECK_RESULT {"check":"ci-site","findings":[{"check":"ci-site",'
            '"rule":"broken-link","path":"app/index.html","line":39,"level":"error",'
            '"message":"missing-demo-page.html\\u001b[2J does not exist"}]}\x1b[0m\r\n'
            "\x1b]0;title\x07##[error]Process completed with exit code 1.\n"
        )
        (found,) = parse_check_results(log)
        self.assertEqual((found["path"], found["line"], found["rule"]), ("app/index.html", 39, "broken-link"))
        self.assertNotIn("\x1b", repr(parse_check_results(log.replace("\\u001b", "\x1b"))))


class ReviewTest(unittest.TestCase):
    def test_comment_format(self):
        body = f"factory-review: changes-requested\nsha: {A}\n\n1. リンクを消す\n"
        self.assertEqual(parse_review_comment(body), ("changes", A, "1. リンクを消す"))
        self.assertEqual(parse_review_comment(f"factory-review: approved\nsha: {A}"), ("approved", A, ""))
        self.assertIsNone(parse_review_comment(f"前置き\nfactory-review: changes-requested\nsha: {A}"))
        self.assertIsNone(parse_review_comment("factory-review: changes-requested\nsha: abc"))

    def test_only_trusted_author_and_exact_sha(self):
        body = f"factory-review: changes-requested\nsha: {A}\n直す"
        c = {"user": "codex", "body": body, "url": "u", "at": "2026-01-01T00:00:01Z"}
        self.assertEqual(review_verdict(A, ["codex"], [c], []).instructions, "直す")
        self.assertIsNone(review_verdict(B, ["codex"], [c], []))  # head moved on
        self.assertIsNone(review_verdict(A, ["someone"], [c], []))  # not a trusted reviewer
        self.assertIsNone(review_verdict(A, [], [c], []))

    def test_native_review_and_newest_wins(self):
        changes = {"user": "codex", "body": "直す", "state": "CHANGES_REQUESTED", "commit": A, "url": "r1",
                   "at": "2026-01-01T00:00:01Z"}
        self.assertEqual(review_verdict(A, ["codex"], [], [changes]).kind, "changes")
        self.assertIsNone(review_verdict(B, ["codex"], [], [changes]))
        later = {"user": "codex", "body": f"factory-review: approved\nsha: {A}", "url": "c", "at": "2026-01-01T00:00:09Z"}
        self.assertEqual(review_verdict(A, ["codex"], [later], [changes]).kind, "approved")
        plain = dict(changes, state="COMMENTED")
        self.assertIsNone(review_verdict(A, ["codex"], [], [plain]))


class MarkerTest(unittest.TestCase):
    def test_round_trip(self):
        self.assertEqual(parse_fix_marker("x\n" + fix_marker(15, A, 12)), {"pr": 15, "sha": A, "origin": 12})
        self.assertIsNone(parse_fix_marker("factory-repair pr=15"))
        bodies = [attempt_marker(1, A, B) + "\n本文", attempt_marker(2, B, None), "関係ないコメント"]
        self.assertEqual(parse_attempts(bodies), [(1, A, B), (2, B, None)])


if __name__ == "__main__":
    unittest.main()
