"""Incident issue -> generated pull request -> release candidate.

The agent's issue is closed by a pull request the runner generates, and the
automatic release verifies that pull request against the issue like any other.
Here the three real pieces meet: the agent writes the issue, the runner's
pipeline builds the pull request, and deploy/release.py decides the candidate.
GitHub is a fake on both sides.

A repair is verified against what the pull requests it restores must show.
It never has to show a text of its own: nothing about the incident reaches
the page.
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
from resilience.tests.helpers import CHECKS, EMAIL_LOG, RELEASE, REPO, SHA, VERIFY_LOG, AgentCase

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

    def original(self, number=15, closes=12, text=TEXT, fail=True, **over):
        """A factory PR that closes an intake issue; with `fail`, it failed its verification on dev."""
        self.gh.add_pull(number, closes=closes, text=text, **over)
        self.world.merge(number, f"Closes #{closes}\n", "2027-01-02T00:00:00Z")
        self.world.issues[closes] = dict(self.gh.records[closes])
        if fail:
            self.gh.add_run(1, event="workflow_run", log=VERIFY_LOG, steps=STEP)

    def assert_nothing_internal(self, issue, page=""):
        """The app is never asked to show anything about the incident or the repair."""
        incident = self.incident(1)
        wanted = acceptance.body_texts(issue["body"])
        self.assertEqual(wanted, [TEXT])  # only what the original request asked for
        for internal in (incident["key"], incident["sha"][:12], "不具合修正", "障害", "反映済み", "incident", "factory"):
            for text in wanted:
                self.assertNotIn(internal, text)
            self.assertNotIn(internal, page)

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
    def test_dev_verification_repair_is_verified_against_the_original_expectation(self):
        self.original()
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        self.assertEqual(issue["body"].split("\n")[1], "<!-- factory-repairs prs=15 -->")
        self.assertEqual(acceptance.body_texts(issue["body"]), [TEXT])  # the request's own text, nothing else

        number, page = self.generate(issue, f"{TEXT}。")
        # Same release, same expectation: accepted because the member-written incident issue
        # names #15. Verification on dev asks both for the text the request wanted.
        self.assertEqual(self.world.candidate(self.checks_dir), {15: [[TEXT]], number: [[TEXT]]})
        self.assertIn(TEXT, page)
        self.assert_nothing_internal(issue, page)

    def test_ci_incident_is_verified_against_the_pull_request_merged_with_that_commit(self):
        self.original(fail=False)
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site", sha=SHA)
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        self.assertEqual((self.incident(1)["repairs"], acceptance.body_texts(issue["body"])), ([15], [TEXT]))
        number, page = self.generate(issue, f"{TEXT}。連絡先 tanaka@example.jp")
        self.assertEqual(self.world.candidate(self.checks_dir), {15: [[TEXT]], number: [[TEXT]]})
        self.assert_nothing_internal(issue, page)

    def test_a_second_repair_of_the_same_failure_passes_too(self):
        self.original()
        self.cycle(**NO_FILES)
        one, _ = self.generate(self.incident_issue(), "x")
        self.gh.issues[0]["state"] = "CLOSED"  # merged, but dev verification fails again for the same reason
        self.gh.add_run(2, event="workflow_run", log=VERIFY_LOG, steps=STEP, sha="b" * 40)
        self.cycle(**NO_FILES)
        two, _ = self.generate(self.incident_issue(), TEXT)
        self.assertEqual(self.world.candidate(self.checks_dir), {15: [[TEXT]], one: [[TEXT]], two: [[TEXT]]})

    def test_repair_alone_in_a_release_is_verified_like_any_pull_request(self):
        self.original()
        self.cycle(**NO_FILES)
        number, _ = self.generate(self.incident_issue(), TEXT)
        del self.world.pulls[15]  # the original is not part of this release
        self.assertEqual(self.world.candidate(self.checks_dir), {number: [[TEXT]]})

    def test_criteria_from_logs_cannot_become_release_checks(self):
        self.original(fail=False)
        log = EMAIL_LOG.replace("use example.com", acceptance.acceptance_line("すべての検査に合格"))
        self.gh.add_run(1, path=CHECKS, event="push", log=log, job="ci-site")
        self.cycle(**NO_FILES)
        issue = self.incident_issue()
        self.assertIn("すべての検査に合格", issue["body"])
        self.assertEqual(acceptance.body_texts(issue["body"]), [TEXT])


class ReleaseStopsWithoutVerificationTest(ContractCase):
    """Normal pull requests are judged as before, and a repair link is honoured only when it is real."""

    def blocked(self):
        with self.assertRaises(rl.GuardError) as caught:
            self.world.candidate(self.checks_dir)
        return str(caught.exception)

    def repair(self, change=lambda body: body, **issue):
        self.original()
        self.cycle(**NO_FILES)
        opened = self.gh.issues[-1]
        opened["body"] = change(opened["body"])
        return self.generate(self.incident_issue(**issue), TEXT)[0]

    def test_incident_issue_without_an_acceptance_line_blocks_the_release(self):
        sentence = acceptance.acceptance_line(TEXT)
        number = self.repair(lambda body: body.replace(sentence, "受付時間が表示されている"))
        message = self.blocked()
        self.assertIn(f"#{number}: no behaviour check: issue #100 has no verifiable acceptance line", message)
        # ... and the agent sees that stop as what it is, not as an app fault to "repair" again.
        jobs = [{"id": 10, "name": "candidate", "conclusion": "failure",
                 "steps": ["Collect the pull requests since production and their checks"]}]
        found = diagnose({"path": RELEASE, "conclusion": "failure"}, jobs, {10: "##[error]" + message})
        self.assertEqual((found.kind, found.reason), ("unknown", "no-behaviour-check"))

    def test_same_text_without_a_repair_link_still_has_no_own_check(self):
        self.repair(lambda body: body.replace("<!-- factory-repairs prs=15 -->\n", ""))
        self.assertIn("has no check of its own (every check is shared with another pull request)", self.blocked())

    def test_the_link_must_be_line_two_of_an_incident_issue(self):
        # An ordinary issue that merely contains the line (quoted, or further down) is no repair.
        self.original()
        self.original(16, closes=13, fail=False)
        self.world.issues[13]["body"] = "<!-- factory-repairs prs=15 -->\n" + self.world.issues[13]["body"]
        self.assertIn("#15 has no check of its own", self.blocked())
        self.world.issues[13]["body"] = ("挨拶\n<!-- factory-repairs prs=15 -->\n"
                                          + self.world.issues[13]["body"].split("\n", 1)[1])
        self.assertIn("#15 has no check of its own", self.blocked())

    def test_a_repair_cannot_cover_checks_of_pull_requests_it_does_not_name(self):
        other = "予約は窓口で受け付けます"
        self.original(16, closes=13, text=other, fail=False)
        extra = "3. " + acceptance.acceptance_line(other) + "\n"
        self.repair(lambda body: body.replace("\n2. マージ後", "\n" + extra + "2. マージ後").replace("3. トップ", "2. トップ")
                    .replace("2. マージ後", "3. マージ後"))
        self.assertIn("has no check of its own", self.blocked())

    def test_a_repair_cannot_name_a_later_or_absent_pull_request(self):
        self.repair(lambda body: body.replace("prs=15 -->", "prs=15,999 -->"))
        self.assertIn("has no check of its own", self.blocked())

    def test_issue_not_written_by_a_member_or_written_after_the_pull_request_blocks(self):
        self.repair(association="NONE")
        self.assertIn("was not written by a member of this repository", self.blocked())
        self.incident_issue(created="2027-01-15T10:00:00Z")
        self.assertIn("was not written before the pull request", self.blocked())

    def test_two_ordinary_pull_requests_with_the_same_text_are_still_blocked(self):
        self.original(fail=False)
        self.original(16, closes=13, fail=False)
        self.assertIn("has no check of its own", self.blocked())


class AgentHoldsWithoutVerificationTest(ContractCase):
    """No trustworthy expectation, no issue: the incident is parked instead."""

    def parked(self, **over):
        self.cycle(**(over or NO_FILES))
        self.cycle(**(over or NO_FILES))
        incident = self.incident(1)
        self.assertEqual((self.gh.writes, incident["status"], incident["detail"]),
                         ([], "parked", "no-verifiable-check"))

    def test_ci_failure_on_a_commit_that_belongs_to_no_merged_pull_request(self):
        self.gh.pulls.clear()
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site")
        self.parked()

    def test_original_issue_not_written_by_a_member(self):
        self.original(association="NONE")
        self.parked()

    def test_expectation_that_the_fixed_sentence_cannot_express(self):
        self.original()
        for check in ({"path": "/guide.html", "status": 200, "contains": [TEXT]},
                      {"path": "/", "status": 404, "contains": [TEXT]},
                      {"path": "/", "status": 200, "contains": ["「窓口」の案内"]}):
            self.gh.writes.clear()
            self.parked(release_checks=lambda prs, check=check: {pr: [dict(check, name="x")] for pr in prs})
            os.remove(os.path.join(self.dir, "state.json"))

    def test_release_script_without_repair_links(self):
        self.original()
        with mock.patch.object(rl, "repair_targets"):
            delattr(rl, "repair_targets")
            self.parked()

    def test_issue_that_does_not_read_back_as_intended_is_not_opened(self):
        self.original()
        written = render.incident_body
        with mock.patch.object(render, "incident_body",
                               lambda incident, checks: written(incident, checks).replace("「", "『")):
            self.parked()


class SentenceTest(unittest.TestCase):
    def test_the_sentence_is_the_one_intake_writes_and_the_release_reads(self):
        from intake.formatter import MAX_VERIFY_CHARS, MIN_VERIFY_CHARS, VERIFY_LINE
        self.assertEqual(acceptance.ACCEPTANCE_SENTENCE, VERIFY_LINE)
        self.assertEqual(rl.ACCEPTANCE_LINE.match("3. " + acceptance.acceptance_line(TEXT)).group(1), TEXT)
        self.assertEqual((acceptance.MIN_TEXT, acceptance.MAX_TEXT), (MIN_VERIFY_CHARS, MAX_VERIFY_CHARS))

    def test_incident_and_repair_lines_are_the_ones_the_release_reads(self):
        marker = render.incident_marker("0123456789ab", "release", 7, "a" * 40)
        self.assertTrue(rl.INCIDENT_LINE.match(marker))
        self.assertEqual(rl.REPAIR_LINE.match(render.repairs_line([16, 15])).group(1), "15,16")


if __name__ == "__main__":
    unittest.main()
