"""Incident issue -> generated pull request -> release candidate.

The agent's issue is closed by a pull request the runner generates, and the
automatic release verifies that pull request against the issue like any other.
Here the three real pieces meet: the agent writes the issue, the runner's
pipeline builds the pull request, and deploy/release.py decides the candidate.
GitHub is a fake on both sides; nothing is relaxed in the release script.
"""
import os
import unittest
from pathlib import Path
from unittest import mock

from runner.pipeline import Runner
from runner.tests.helpers import StubGenerator, git, make_config, make_issue, make_remote, offline

from resilience import acceptance, render
from resilience.classify import diagnose
from resilience.lessons import release_module
from resilience.tests.helpers import CHECKS, EMAIL_LOG, RELEASE, REPO, VERIFY_LOG, AgentCase

rl = release_module()
TEXT = "受付時間は9時から17時です"
STEP = ("Verify every collected pull request on dev",)
NO_FILES = {"release_checks": lambda prs: {}}
CI_OK = {"total_count": 1, "check_runs": [{"name": "factory-ci", "status": "completed", "conclusion": "success",
                                            "app": {"slug": "github-actions"}}]}


def sha(n):
    return f"{n:040x}"


class World(rl.Repo):
    """What the release reads from GitHub and git: main is a line of merge commits, one per pull request."""

    def __init__(self):
        super().__init__(REPO, Path("."))
        self.pulls, self.issues = {}, {}

    def merge(self, number, body, created_at):
        self.pulls[number] = {
            "number": number, "title": f"[factory] #{number}", "body": body, "created_at": created_at,
            "merged_at": created_at, "merge_commit_sha": sha(number), "head": {"sha": sha(number + 1000)},
            "base": {"ref": "main", "repo": {"full_name": REPO}}}

    @property
    def head(self):
        return sha(max(self.pulls))

    def api(self, path):
        if path == "branches/main":
            return {"commit": {"sha": self.head}}
        if path.startswith("deployments?"):
            return []  # nothing released yet: every pull request is in this release
        if path.endswith("/pulls"):
            return [p for p in self.pulls.values() if p["merge_commit_sha"] == path.split("/")[1]]
        if "/check-runs" in path:
            return CI_OK
        if path.startswith("issues/"):
            return self.issues[int(path.split("/")[1])]
        raise AssertionError(path)

    def is_ancestor(self, older, newer):
        return int(older, 16) <= int(newer, 16)

    def app_commits(self, base, commit):
        return [p["merge_commit_sha"] for p in self.pulls.values()]

    def candidate(self, checks_dir):
        info = rl.check_release_candidate(self, self.head, "factory-ci", Path(checks_dir))
        return {record["number"]: [c["contains"] for c in record["checks"]] for record in info["prs"]}


class ContractCase(AgentCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.world = World()
        self.checks_dir = os.path.join(self.tmp, "release-checks")  # no declaration files at all
        self.pr = 200

    def original(self):
        """PR 15 closes intake issue 12 and failed its verification on dev."""
        self.gh.add_pull(15, closes=12, text=TEXT)
        self.world.merge(15, "Closes #12\n", "2027-01-02T00:00:00Z")
        self.world.issues[12] = dict(self.gh.records[12])
        self.gh.add_run(1, event="workflow_run", log=VERIFY_LOG, steps=STEP)

    def incident_issue(self, association="COLLABORATOR", created="2027-01-15T08:00:00Z"):
        """The newest issue the agent opened, as the GitHub API returns it to the release."""
        issue = self.gh.issues[-1]
        self.world.issues[issue["number"]] = {
            "number": issue["number"], "body": issue["body"], "author_association": association,
            "created_at": created}
        return issue

    def generate(self, issue, body_text):
        """The real runner builds the pull request for the incident issue; returns (PR body, page)."""
        work = os.path.join(self.tmp, f"gen-{issue['number']}-{self.pr}")
        os.makedirs(work)
        bare = make_remote(work)
        page = ('<!doctype html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
                '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>デモ</title>\n</head>\n'
                f"<body>\n<h1>架空のデモ</h1>\n<p>{body_text}</p>\n</body>\n</html>\n")
        gh = offline(make_issue(issue["number"], body=issue["body"], title=issue["title"]))
        runner = Runner(make_config(work, bare, number=issue["number"]), gh,
                        StubGenerator({"summary": "修正", "criteria": [],
                                       "files": [{"path": "app/index.html", "content": page}]}),
                        log=lambda message: None)
        self.assertEqual(runner.run()["status"], "pr_opened")
        branch = f"factory/issue-{issue['number']}"
        self.pr += 1
        self.world.merge(self.pr, gh.prs[branch]["body"], "2027-01-15T09:00:00Z")
        return self.pr, git(bare, "show", f"{branch}:app/index.html")


class RepairPullRequestIsReleasableTest(ContractCase):
    def test_dev_verification_incident_passes_together_with_the_original_pull_request(self):
        self.original()
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        own = acceptance.body_texts(issue["body"])
        self.assertEqual(own, [f"不具合修正 {self.incident(1)['key']}-1 を反映済み"])
        self.assertIn(f"`{TEXT}`", issue["body"])  # the released text is still asked for, as a plain criterion

        number, page = self.generate(issue, f"{TEXT}。<small>{own[0]}</small>")
        # Both are in the same release. Each keeps a check of its own: the original its
        # acceptance text, the repair its record. Verification on dev asks for both.
        self.assertEqual(self.world.candidate(self.checks_dir), {15: [[TEXT]], number: [own]})
        for text in (TEXT, own[0]):
            self.assertIn(text, page)

    def test_ci_incident_passes_alone(self):
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site")
        self.cycle()
        issue = self.incident_issue()
        own = acceptance.body_texts(issue["body"])
        number, _ = self.generate(issue, f"連絡先 tanaka@example.jp <small>{own[0]}</small>")
        self.assertEqual(self.world.candidate(self.checks_dir), {number: [own]})

    def test_a_second_repair_of_the_same_failure_has_its_own_check_too(self):
        self.original()
        self.cycle(**NO_FILES)
        first = self.incident_issue()
        one, _ = self.generate(first, "x")
        self.gh.issues[0]["state"] = "CLOSED"  # merged, but dev verification fails again for the same reason
        self.gh.add_run(2, event="workflow_run", log=VERIFY_LOG, steps=STEP, sha="b" * 40)
        self.cycle(**NO_FILES)
        second = self.incident_issue()
        self.assertEqual(self.incident(2)["key"], self.incident(1)["key"])
        two, _ = self.generate(second, "x")
        found = self.world.candidate(self.checks_dir)
        self.assertEqual(sorted(found), [15, one, two])
        self.assertNotEqual(found[one], found[two])

    def test_criteria_from_logs_cannot_become_release_checks(self):
        sentence = acceptance.acceptance_line("すべての検査に合格")
        log = EMAIL_LOG.replace("use example.com", sentence)
        self.gh.add_run(1, path=CHECKS, event="push", log=log, job="ci-site")
        self.cycle()
        issue = self.incident_issue()
        self.assertIn("すべての検査に合格", issue["body"])
        self.assertEqual(acceptance.body_texts(issue["body"]), [f"不具合修正 {self.incident(1)['key']}-1 を反映済み"])


class ReleaseStopsWithoutVerificationTest(ContractCase):
    """The guards of the release are the same as for intake issues: these still stop."""

    def blocked(self):
        with self.assertRaises(rl.GuardError) as caught:
            self.world.candidate(self.checks_dir)
        return str(caught.exception)

    def test_incident_issue_without_an_acceptance_line_blocks_the_release(self):
        self.original()
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        own = acceptance.acceptance_line(acceptance.body_texts(issue["body"])[0])
        issue["body"] = issue["body"].replace(own, "修正が反映されている")  # the issue as it was before this contract
        self.incident_issue()
        number, _ = self.generate(issue, TEXT)
        message = self.blocked()
        self.assertIn(f"#{number}: no behaviour check: issue #{issue['number']} has no verifiable acceptance line",
                      message)
        # ... and the agent sees that stop as what it is, not as an app fault to "repair" again.
        jobs = [{"id": 10, "name": "candidate", "conclusion": "failure",
                 "steps": ["Collect the pull requests since production and their checks"]}]
        found = diagnose({"path": RELEASE, "conclusion": "failure"}, jobs, {10: "##[error]" + message})
        self.assertEqual((found.kind, found.reason), ("unknown", "no-behaviour-check"))

    def test_repeating_the_original_text_would_leave_no_own_check(self):
        self.original()
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        own = acceptance.body_texts(issue["body"])[0]
        issue["body"] = issue["body"].replace(own, TEXT)  # a repair that only restates the original expectation
        self.incident_issue()
        self.generate(issue, TEXT)
        self.assertIn("has no check of its own (every check is shared with another pull request)", self.blocked())

    def test_issue_not_written_by_a_member_or_written_after_the_pull_request_blocks(self):
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site")
        self.cycle()
        issue = self.incident_issue(association="NONE")
        self.generate(issue, "x")
        self.assertIn("was not written by a member of this repository", self.blocked())
        self.incident_issue(created="2027-01-15T10:00:00Z")
        self.assertIn("was not written before the pull request", self.blocked())

    def test_agent_does_not_open_an_issue_the_release_could_not_verify(self):
        self.original()
        old_format = render.incident_body

        def without_line(incident, checks):
            body = old_format(incident, checks)
            return body.replace(acceptance.acceptance_line(acceptance.repair_text(incident["key"], 1)), "直っている")

        with mock.patch.object(render, "incident_body", without_line):
            self.cycle(**NO_FILES)
            self.cycle(**NO_FILES)
        self.assertEqual((self.gh.writes, self.incident(1)["status"], self.incident(1)["detail"]),
                         ([], "parked", "no-acceptance"))


class SentenceTest(unittest.TestCase):
    def test_the_sentence_is_the_one_intake_writes_and_the_release_reads(self):
        from intake.formatter import MAX_VERIFY_CHARS, MIN_VERIFY_CHARS, VERIFY_LINE, _VERIFY_UNSAFE
        self.assertEqual(acceptance.ACCEPTANCE_SENTENCE, VERIFY_LINE)
        text = acceptance.repair_text("0123456789ab", 99999999999)
        self.assertEqual(rl.ACCEPTANCE_LINE.match("3. " + acceptance.acceptance_line(text)).group(1), text)
        self.assertTrue(MIN_VERIFY_CHARS <= len(text) <= MAX_VERIFY_CHARS and not _VERIFY_UNSAFE.search(text))
        self.assertTrue(acceptance.safe_text(text))
        self.assertEqual((acceptance.MIN_TEXT, acceptance.MAX_TEXT), (MIN_VERIFY_CHARS, MAX_VERIFY_CHARS))


if __name__ == "__main__":
    unittest.main()
