import json
import os
import unittest
from unittest import mock

from repair.signals import HANDOFF_MARKER, attempt_marker, fix_marker
from runner.issue_spec import parse_issue_body

from resilience import health
from resilience.agent import Policy, redact
from resilience.render import LEARNED_MARKER, parse_incident_marker
from resilience.tests.helpers import (
    CHECKS, EMAIL_LOG, ME, NET_LOG, RELEASE, SHA, T0, VARS_LOG, VERIFY_LOG, AgentCase,
)

VERIFY_STEP = ("Verify every selected pull request on dev",)


class TransientTest(AgentCase, unittest.TestCase):
    def test_retry_is_bounded_backed_off_and_survives_restarts(self):
        self.gh.add_run(1, log=NET_LOG)
        self.cycle()  # first look: the 60 s wait since the failure has not passed
        self.assertEqual(self.gh.count("rerun"), 0)
        self.assertEqual(self.incident(1)["status"], "retry-wait")
        self.assertEqual(self.incident(1)["next_try"], "2027-01-15T08:01:00+00:00")

        self.now = T0 + 61
        self.cycle()
        self.assertEqual(self.gh.count("rerun"), 1)
        self.cycle()  # still queued: nothing more happens
        self.assertEqual((self.gh.count("rerun"), self.incident(1)["status"]), (1, "retrying"))

        self.gh.finish(1, "failure", updated="2027-01-15T08:05:00Z")  # attempt 2 failed too
        self.now = T0 + 300 + 119
        self.cycle()  # the second wait is doubled
        self.assertEqual(self.gh.count("rerun"), 1)
        self.now = T0 + 300 + 121
        self.cycle()
        self.assertEqual(self.gh.count("rerun"), 2)

        self.gh.finish(1, "failure", updated="2027-01-15T08:10:00Z")  # attempt 3: the limit
        self.now = T0 + 100_000
        for _ in range(3):
            self.cycle()
        incident = self.incident(1)
        self.assertEqual(self.gh.count("rerun"), 2)
        self.assertEqual((incident["status"], incident["detail"], incident["repeated"]),
                         ("parked", "retry-exhausted", True))
        self.assertEqual(self.gh.count("issue"), 0)

    def test_losing_the_state_file_cannot_add_retries(self):
        self.gh.add_run(1, log=NET_LOG, attempt=3)  # GitHub already counts two re-runs
        self.now = T0 + 100_000
        self.cycle()
        os.remove(os.path.join(self.dir, "state.json"))
        self.cycle()
        self.assertEqual(self.gh.count("rerun"), 0)

    def test_a_rerun_the_api_does_not_show_yet_is_not_repeated(self):
        run = self.gh.add_run(1, log=NET_LOG)
        self.now = T0 + 61
        self.cycle()
        run.update(status="completed", conclusion="failure", run_attempt=1)  # stale answer from the API
        self.cycle()
        self.assertEqual(self.gh.count("rerun"), 1)

    def test_success_after_retry_resolves(self):
        self.gh.add_run(1, log=NET_LOG)
        self.now = T0 + 61
        self.cycle()
        self.gh.finish(1, "success")
        status = self.cycle()
        self.assertEqual(self.incident(1)["status"], "resolved")
        self.assertEqual((status["open"], status["closed"]), ([], 1))

    def test_one_failing_incident_does_not_block_the_others(self):
        self.gh.add_run(1, log=NET_LOG)
        self.gh.add_run(2, path=CHECKS, event="push", log=NET_LOG)
        self.gh.broken.add(1)
        self.now = T0 + 61
        status = self.cycle()
        self.assertEqual(self.gh.writes, [("rerun", 2)])
        self.assertEqual([e["at"] for e in status["errors"]], ["run:1"])
        self.gh.broken.clear()
        self.cycle()  # the failed action is simply taken again
        self.assertEqual(self.gh.count("rerun"), 2)

    def test_unknown_failures_get_one_retry_then_park(self):
        self.gh.add_run(1, log="release blocked", job="candidate", steps=("Check the candidate",))
        self.now = T0 + 61
        self.cycle()
        self.gh.finish(1, "failure")
        self.now = T0 + 100_000
        self.cycle()
        self.assertEqual((self.gh.count("rerun"), self.incident(1)["status"]), (1, "parked"))


class ProductionTest(AgentCase, unittest.TestCase):
    def test_only_the_newest_run_is_ever_rerun(self):
        # Re-running an old release after a newer one would put an older version on production.
        self.gh.add_run(1, log=NET_LOG)
        self.gh.add_run(2, conclusion="success", sha="b" * 40)
        self.gh.add_run(3, log=NET_LOG, sha="c" * 40)
        self.gh.add_run(4, status="in_progress", conclusion=None, sha="d" * 40)
        self.now = T0 + 100_000
        status = self.cycle()
        self.assertEqual(self.gh.writes, [])
        self.assertEqual(self.incident(3)["status"], "superseded")  # run 4 decides
        self.assertEqual(self.incident(1)["status"], "resolved")  # run 2 passed after it
        self.assertEqual(status["last_good_release"]["sha"], "b" * 40)

    def test_push_and_release_runs_are_separate_streams(self):
        self.gh.add_run(1, log=NET_LOG)  # a requested release
        self.gh.add_run(2, event="push", conclusion="success")  # a later dev-only run proves nothing about it
        self.now = T0 + 61
        self.cycle()
        self.assertEqual(self.gh.writes, [("rerun", 1)])

    def test_untrusted_runs_are_ignored(self):
        self.gh.add_run(1, log=NET_LOG, head_branch="factory/issue-7")
        self.gh.add_run(2, log=NET_LOG, repo="fork/app")
        self.gh.add_run(3, log=NET_LOG, path=".github/workflows/other.yml")
        self.gh.add_run(4, log=NET_LOG, path=CHECKS, event="pull_request")
        self.gh.add_run(5, log=NET_LOG, conclusion="cancelled")
        self.now = T0 + 100_000
        status = self.cycle()
        self.assertEqual((self.gh.writes, status["open"]), ([], []))

    def test_dry_run_writes_nothing(self):
        self.gh.add_run(1, log=NET_LOG)
        self.gh.add_run(2, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site")
        self.now = T0 + 61
        status = self.cycle(dry_run=True)
        self.assertEqual(sorted(a["action"] for a in status["actions"] if a["action"] in ("rerun", "issue")),
                         ["issue", "rerun"])
        self.assertEqual(self.gh.writes, [])
        self.assertFalse(os.path.exists(os.path.join(self.dir, "state.json")))


class ExternalTest(AgentCase, unittest.TestCase):
    def test_missing_setup_waits_without_issue_and_resumes(self):
        self.gh.add_run(1, log=VARS_LOG, job="candidate", steps=("Plan",))
        self.now = T0 + 600
        self.cycle()
        incident = self.incident(1)
        self.assertEqual((incident["kind"], incident["reason"], incident["status"]),
                         ("external", "repo-variables", "waiting-external"))
        self.assertEqual(self.gh.writes, [])  # no retry storm, no issue for the app to "fix"

        self.now = T0 + 1801
        self.cycle()
        self.assertEqual(self.gh.writes, [("rerun", 1)])
        self.gh.finish(1, "success")  # the variables were set in the meantime
        self.cycle()
        self.assertEqual(self.incident(1)["status"], "resolved")

    def test_waiting_is_bounded(self):
        self.gh.add_run(1, log=VARS_LOG, job="candidate", steps=("Plan",), attempt=4)
        self.now = T0 + 10 ** 7
        self.cycle()
        self.cycle()
        self.assertEqual((self.gh.writes, self.incident(1)["detail"]), ([], "retry-exhausted"))
        self.assertEqual(self.incident(1)["status"], "waiting-external")


class AppFaultTest(AgentCase, unittest.TestCase):
    def fail_ci(self, run_id, sha=SHA):
        return self.gh.add_run(run_id, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site", sha=sha)

    def test_one_structured_issue_no_matter_how_often_it_runs(self):
        self.fail_ci(1)
        for _ in range(3):
            self.cycle()
        os.remove(os.path.join(self.dir, "state.json"))  # even without local memory
        self.cycle()
        self.assertEqual(self.gh.writes, [("issue", 100)])
        issue = self.gh.issues[0]
        marker = parse_incident_marker(issue["body"])
        self.assertEqual(marker, {"key": self.incident(1)["key"], "class": "app", "workflow": "pr-checks",
                                  "run": 1, "sha": SHA})
        self.assertTrue(issue["body"].startswith("<!-- factory-incident v=1 key="))
        spec = parse_issue_body(issue["body"])  # the runner takes it like any development issue
        self.assertEqual(len(spec.criteria), 3)
        self.assertIn("ci-site/pii-email app/index.html:3", spec.criteria[0].text)
        # ... and is verified on dev against what the pull request merged with that commit must show.
        self.assertEqual(issue["body"].split("\n")[1], "<!-- factory-repairs prs=15 -->")
        self.assertEqual(spec.criteria[1].text, "トップページのHTMLに「受付時間は9時から17時です。」がそのまま書かれ、画面に表示される")
        self.assertEqual(self.incident(1)["status"], "repair-requested")
        self.assertEqual(self.gh.count("rerun"), 0)

    def test_revalidation_closes_the_incident(self):
        self.fail_ci(1)
        self.cycle()
        self.gh.add_run(2, path=CHECKS, event="push", conclusion="success", sha="b" * 40)  # the fix was merged
        self.cycle()
        self.cycle()
        self.assertEqual(self.incident(1)["status"], "resolved")
        self.assertEqual(self.gh.writes, [("issue", 100), ("close", 100)])

    def test_superseded_incident_is_still_resolved_and_its_issue_closed(self):
        self.fail_ci(1)
        self.cycle()
        self.gh.add_run(2, path=CHECKS, event="push", status="in_progress", conclusion=None, sha="b" * 40)
        self.cycle()  # seen while the newer run is still going
        self.assertEqual((self.incident(1)["status"], self.incident(1)["issue"]), ("superseded", 100))
        self.gh.finish(2, "success")
        self.cycle()
        self.cycle()
        self.assertEqual(self.incident(1)["status"], "resolved")
        self.assertEqual(self.gh.writes, [("issue", 100), ("close", 100)])

    def test_superseded_incident_acts_again_when_the_newer_run_disappears(self):
        self.fail_ci(1)
        self.gh.add_run(2, path=CHECKS, event="push", status="in_progress", conclusion=None, sha="b" * 40)
        self.cycle()
        self.assertEqual((self.incident(1)["status"], self.gh.writes), ("superseded", []))
        self.gh.finish(2, "cancelled")  # cancelled runs decide nothing
        self.cycle()
        self.assertEqual((self.incident(1)["status"], self.gh.writes), ("repair-requested", [("issue", 100)]))

    def test_superseded_by_a_newer_failure_stays_without_action(self):
        self.gh.add_run(1, log=NET_LOG)
        self.gh.add_run(2, log=NET_LOG, sha="b" * 40, attempt=3)
        self.now = T0 + 100_000
        for _ in range(3):
            self.cycle()
        self.assertEqual((self.incident(1)["status"], self.gh.writes), ("superseded", []))

    def test_recurrence_after_repair_is_bounded(self):
        for run_id in (1, 2, 3):
            self.fail_ci(run_id, sha=str(run_id) * 40)
            self.cycle()
            for issue in self.gh.issues:
                issue["state"] = "CLOSED"  # merged "fix" that did not help
        self.assertEqual(self.gh.count("issue"), 2)  # max_issues_per_key
        third = self.incident(3)
        self.assertEqual((third["status"], third["detail"], third["repeated"]), ("parked", "repair-limit", True))

    def test_issue_closed_without_a_new_commit_is_not_reopened(self):
        self.fail_ci(1)
        self.cycle()
        self.gh.issues[0]["state"] = "CLOSED"
        self.cycle()
        self.assertEqual(self.gh.count("issue"), 1)
        self.assertEqual(self.incident(1)["detail"], "issue-closed")

    def test_issues_from_other_accounts_or_with_a_marker_further_down_do_not_count(self):
        self.fail_ci(1)
        self.cycle()
        body = self.gh.issues[0]["body"]
        self.gh.issues[0]["body"] = "あいさつ\n" + body  # a quoted marker is not a marker
        self.cycle()
        self.assertEqual(self.gh.count("issue"), 2)

    def test_dev_verification_failure_lists_the_released_behaviour(self):
        self.gh.add_run(1, log=VERIFY_LOG, steps=VERIFY_STEP)
        self.cycle()
        body = self.gh.issues[0]["body"]
        self.assertIn("\n1. トップページのHTMLに「受付時間は9時から17時です。」がそのまま書かれ、画面に表示される\n", body)
        self.assertIn("本番環境は最後に成功した版のままです", body)
        self.assertEqual(self.incident(1)["reason"], "dev-verification")

    def test_no_declared_checks_means_no_vague_issue(self):
        self.gh.add_run(1, log=VERIFY_LOG, steps=VERIFY_STEP)
        self.gh.pulls.clear()
        status = self.cycle(release_checks=lambda prs: {})  # no file, and the pull request cannot be read
        self.assertEqual((self.gh.writes, self.incident(1)["detail"]), ([], "no-verifiable-check"))
        self.assertEqual([e["at"] for e in status["errors"]], ["pull:15", "pull:15"])
        self.gh.add_pull(15, closes=12, text="受付時間は9時から17時です")  # readable later: asked again
        self.cycle(release_checks=lambda prs: {})
        self.assertEqual((self.gh.writes, self.incident(1)["status"]), ([("issue", 100)], "repair-requested"))

    def test_new_issues_per_cycle_are_capped(self):
        logs = [EMAIL_LOG.replace("pii-email", rule) for rule in ("pii-email", "pii-ssn", "local-path")]
        for n, path in enumerate((CHECKS, RELEASE, RELEASE)):
            self.gh.add_run(n + 1, path=path, event=("push", "push", "workflow_dispatch")[n], log=logs[n],
                            job="ci-site")
        self.cycle(policy=Policy(max_new_issues=2))
        self.assertEqual(self.gh.count("issue"), 2)
        self.cycle(policy=Policy(max_new_issues=2))
        self.assertEqual(self.gh.count("issue"), 3)

    def test_evidence_is_redacted_and_escaped(self):
        token = "ghp_" + "A" * 36
        self.assertEqual(redact(f"see {token} or mail a.b@city-office.jp"), "see [redacted] or mail [redacted]")
        log = EMAIL_LOG.replace("use example.com", f"@octocat closes #1 `x` {token}")
        self.gh.add_run(1, path=CHECKS, event="push", log=log, job="ci-site")
        self.cycle()
        body = self.gh.issues[0]["body"]
        self.assertNotIn(token, body + json.dumps(self.incident(1)))
        line = next(ln for ln in body.splitlines() if "octocat" in ln)
        self.assertRegex(line, r"^1\. 次の指摘を解消する: `[^`]*@octocat closes #1 'x' \[redacted\][^`]*`$")


class RepairExhaustedTest(AgentCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        new = "c" * 40
        self.gh.issues.append({"number": 41, "title": "[factory-repair] PR #15 の修正", "state": "OPEN",
                               "body": fix_marker(15, SHA, 12) + "\n…", "url": "https://example.invalid/issues/41",
                               "user": ME})
        self.gh.comments[41] = [
            {"user": ME, "body": attempt_marker(1, SHA, "b" * 40)},
            {"user": ME, "body": attempt_marker(2, "b" * 40, new)},
            {"user": "someone", "body": HANDOFF_MARKER},
        ]
        self.gh.checks[new] = [
            {"id": 7, "name": "ci-site", "status": "completed", "conclusion": "failure", "app": "github-actions"},
            {"id": 8, "name": "factory-ci", "status": "completed", "conclusion": "failure", "app": "github-actions"},
        ]
        self.gh.logs[7] = EMAIL_LOG

    def test_only_our_own_handoff_counts(self):
        self.cycle()
        self.assertEqual(self.agent().lessons.active(), [])

    def test_exhausted_repair_becomes_a_lesson_once(self):
        self.gh.comments[41].append({"user": ME, "body": HANDOFF_MARKER})
        status = self.cycle()
        self.assertEqual([l["id"] for l in status["lessons"] if l["active"]], ["ci-rule:ci-site/pii-email"])
        self.assertEqual(State_incident(self, "repair:41")["status"], "learned")
        self.cycle()
        os.remove(os.path.join(self.dir, "state.json"))
        self.cycle()
        self.assertEqual(self.gh.writes, [("comment", 41)])
        self.assertIn(LEARNED_MARKER, self.gh.comments[41][-1]["body"])

    def test_exhausted_repair_requests_slack_handoff(self):
        self.gh.comments[41].append({"user": ME, "body": HANDOFF_MARKER})
        with mock.patch("resilience.agent.try_notify_handoff") as notify:
            self.cycle()
            notify.assert_called_once()
            kwargs = notify.call_args.kwargs
            self.assertEqual(kwargs["issue_number"], 41)
            self.assertEqual(kwargs["pr_number"], 15)
            self.assertEqual(kwargs["commit_sha"], "c" * 40)


def State_incident(case, rid):
    with open(os.path.join(case.dir, "state.json"), encoding="utf-8") as fh:
        return json.load(fh)["incidents"][rid]


class HealthTest(AgentCase, unittest.TestCase):
    ENV = {"DEV_PAGES_PROJECT": "demo-dev", "DEV_URL": "https://demo-dev.pages.dev",
           "CF_ACCESS_TEAM_DOMAIN": "team.cloudflareaccess.com"}

    def test_probe_uses_the_release_checks_and_skips_unconfigured_environments(self):
        login = lambda url, headers=None: (302, "https://team.cloudflareaccess.com/cdn-cgi/access/login", b"")
        self.assertEqual(health.probe(self.ENV, fetch=login), [{"env": "dev", "ok": True, "reason": "protected"}])
        public = lambda url, headers=None: (200, "", b"<html>")
        self.assertEqual(health.probe(self.ENV, fetch=public), [{"env": "dev", "ok": False, "reason": "public"}])
        self.assertEqual(health.probe({}, fetch=public), [])

    def test_unhealthy_site_is_reported_and_nothing_is_deployed(self):
        results = [{"env": "production", "ok": False, "reason": "unreachable"}]
        self.cycle(health=lambda: results)
        status = self.cycle(health=lambda: results)
        self.assertEqual([(i["id"], i["status"], i["repeated"]) for i in status["open"]],
                         [("health:production", "unhealthy", True)])
        self.assertEqual(self.gh.writes, [])
        results[0].update(ok=True, reason="protected")
        self.assertEqual(self.cycle(health=lambda: results)["open"], [])


if __name__ == "__main__":
    unittest.main()
