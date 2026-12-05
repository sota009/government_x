import json
import unittest

from gov_gate.tests.helpers import declare
from repair.tests.helpers import BRANCH, BROKEN_LINK, ME, RepairCase, StubGenerator, git, output, page, runs

from runner.errors import ClaimConflict, PreconditionError

from repair.loop import CiNotReady, HandoffNeeded, close_after_merge, manual_unlock
from repair.render import lock_branch
from repair.signals import fix_marker, sync_marker


class RepairAfterCiFailureTest(RepairCase):
    def test_files_one_issue_and_repairs_the_same_branch(self):
        gen = StubGenerator(output())
        result = self.repairer(gen).run()

        self.assertEqual(result["status"], "repaired")
        new = self.head_now()
        self.assertNotEqual(new, self.head)
        self.assertEqual(result["pushed"], [new])
        self.assertEqual(git(self.bare, "rev-parse", f"{new}^"), self.head)  # on top of the PR head
        self.assertEqual(git(self.bare, "diff", "--name-only", self.head, new), "app/index.html")
        self.assertNotIn("missing-demo-page", git(self.bare, "show", f"{new}:app/index.html"))
        self.assertEqual(self.branches(), [BRANCH, "main"])  # lock branch is gone

        (fix,) = self.gh.fix_issues()
        body = fix["body"]
        self.assertIn(fix_marker(15, self.head, 12), body)
        for link in ("元の Issue: #12", "対象の PR: #15", f"`{self.head}`",
                     "https://example.invalid/runs/103", "https://example.invalid/runs/102", "broken-link"):
            self.assertIn(link, body)
        self.assertEqual(fix["assignees"], [ME])
        notes = [c["body"] for c in self.gh.comments[fix["number"]]]
        self.assertIn(f"from={self.head} to={new}", notes[0])
        self.assertIn(f"factory-repair-green sha={new}", notes[1])
        self.assertIn(f"#{fix['number']}", self.gh.comments[15][0]["body"])

        # the model saw the fix issue, the original issue and the finding as data
        system, user = gen.calls[0]
        payload = json.loads(user.split("\n", 1)[1])
        self.assertEqual(payload["original_issue"]["number"], 12)
        self.assertEqual(payload["repair"]["findings"][0]["rule"], "broken-link")
        self.assertEqual(payload["repair"]["target_sha"], self.head)
        self.assertIn(BROKEN_LINK, payload["current_app_files"][0]["content"])
        self.assertIn("修復", system)

    def test_rerun_after_success_changes_nothing(self):
        self.repairer().run()
        head, writes = self.head_now(), list(self.gh.writes)
        gen = StubGenerator(output())
        result = self.repairer(gen).run()
        self.assertEqual((result["status"], result["pushed"]), ("repaired", []))
        self.assertEqual((self.head_now(), self.gh.writes, gen.calls), (head, writes, []))
        self.assertEqual(len(self.gh.fix_issues()), 1)

    def test_green_pr_without_fix_issue_is_left_alone(self):
        self.push_page(page())
        gen = StubGenerator(output())
        self.assertEqual(self.repairer(gen).run()["status"], "nothing_to_repair")
        self.assertEqual((self.gh.writes, gen.calls), ([], []))

    def test_existing_fix_issue_is_reused_not_filed_again(self):
        self.gh.create_issue("既存", fix_marker(15, self.head, 12) + "\n## 達成したいこと\n\n直す\n\n"
                             "## 仕様・制約\n\n- app のみ\n\n## 完了条件\n\n1. CI が通る\n")
        self.gh.writes.clear()
        self.repairer(state="other-machine").run()
        self.assertEqual(len(self.gh.fix_issues()), 1)
        self.assertNotIn("create_issue", [w[0] for w in self.gh.writes])

    def test_second_attempt_when_ci_still_fails_then_handoff(self):
        self.gh.ci = lambda sha: runs(False)  # CI never recovers
        outs = iter([output("<p>一回目</p>"), output("<p>二回目</p>")])
        gen = StubGenerator()
        gen.generate = lambda system, user: next(outs)
        r = self.repairer(gen)
        with self.assertRaises(HandoffNeeded):
            r.run()
        self.assertEqual(len(r.pushed), 2)
        self.assertEqual(self.head_now(), r.pushed[-1])
        (fix,) = self.gh.fix_issues()
        bodies = [c["body"] for c in self.gh.comments[fix["number"]]]
        self.assertEqual(sum("factory-repair-attempt" in b for b in bodies), 2)
        self.assertEqual(sum("factory-repair-handoff" in b for b in bodies), 1)
        self.assertIn("factory-repair-handoff", self.gh.comments[15][-1]["body"])

        # rerun: still handed off, no further push, no second handoff comment
        writes = list(self.gh.writes)
        again = self.repairer()
        with self.assertRaises(HandoffNeeded):
            again.run()
        self.assertEqual((again.pushed, self.gh.writes), ([], writes))
        self.assertEqual(self.branches(), [BRANCH, "main"])

    def never_pushed(self, bad):
        gen = StubGenerator(bad)
        r = self.repairer(gen)
        with self.assertRaises(HandoffNeeded):
            r.run()
        self.assertEqual((r.pushed, self.head_now(), len(gen.calls)), ([], self.head, 2))
        (fix,) = self.gh.fix_issues()
        self.assertIn("to=none", self.gh.comments[fix["number"]][0]["body"])
        self.assertEqual(self.branches(), [BRANCH, "main"])

    def test_output_outside_app_is_never_pushed_and_counts_as_attempt(self):
        self.never_pushed(output(path="ci/checks.py"))

    def test_output_failing_the_fixed_checks_is_never_pushed(self):
        self.never_pushed(output(BROKEN_LINK))

    def test_output_failing_the_repository_gate_is_never_pushed(self):
        self.never_pushed(output("<p>taro@gmail.com</p>"))  # fixed tests pass; the publishability check does not
        (fix,) = self.gh.fix_issues()
        self.assertIn("ci-site/pii-email", self.gh.comments[fix["number"]][0]["body"])


class ApiDeclarationTest(RepairCase):
    """A repair is held to the original issue's route: it can neither drop nor invent the API declaration."""

    SELECTED = "\n<!-- intake-capabilities-v1:citizen-agent-mcp -->\n"
    SERVICE = {"path": "app/service.json", "content": (
        '{"version": 2, "procedures": ["move-in"], "workflows": {"move-in": '
        '{"title": "転入の届出", "reuse": ["identity", "address"], "persist": ["current_address"]}}}')}
    never_pushed = RepairAfterCiFailureTest.never_pushed

    def with_service(self, content=None):
        out = output()
        out["files"].append(dict(self.SERVICE, content=content or self.SERVICE["content"]))
        return out

    def test_selected_api_must_still_be_declared_after_the_repair(self):
        self.gh.issues[12]["body"] += self.SELECTED
        self.never_pushed(output())  # the page is fixed, but it is only a page

    def test_selected_api_with_a_malformed_declaration_is_never_pushed(self):
        self.gh.issues[12]["body"] += self.SELECTED
        self.never_pushed(self.with_service('{"version": 1, "procedures": ["passport"]}'))

    def test_selected_api_with_only_a_list_of_procedure_ids_is_never_pushed(self):
        self.gh.issues[12]["body"] += self.SELECTED  # valid for an earlier app, but it defines no workflow of this one
        self.never_pushed(self.with_service('{"version": 1, "procedures": ["move-in"]}'))

    def test_selected_api_is_repaired_with_its_declaration_and_the_fixed_rules(self):
        self.gh.issues[12]["body"] += self.SELECTED
        gen = StubGenerator(declare(self.with_service(), ("citizen-agent-mcp",)))  # with its manifest (gov_gate)
        result = self.repairer(gen).run()
        self.assertEqual(result["status"], "repaired")
        self.assertEqual(git(self.bare, "show", f"{self.head_now()}:app/service.json"), self.SERVICE["content"])
        self.assertIn("citizen-agent-mcp", gen.calls[0][0])

    def test_a_repair_cannot_switch_the_api_on(self):
        self.never_pushed(self.with_service())

    def test_named_procedures_must_be_declared_exactly(self):
        self.gh.issues[12]["body"] += self.SELECTED + "<!-- intake-agent-procedures-v1:move-in,childbirth -->\n"
        self.never_pushed(self.with_service())  # only move-in: half of what was asked

    def test_a_route_marker_that_is_not_in_the_fixed_form_stops_the_repair(self):
        self.gh.issues[12]["body"] += self.SELECTED.rstrip("\n") + " x\n"
        gen = StubGenerator(self.with_service())
        r = self.repairer(gen)
        with self.assertRaises(HandoffNeeded):
            r.run()
        self.assertEqual((r.pushed, self.head_now(), gen.calls), ([], self.head, []))  # the model is not even asked


class ReviewTriggerTest(RepairCase):
    def setUp(self):
        super().setUp()
        self.head = self.push_page(page("<p>誤字</p>"))  # CI is green; only the review asks for a change

    def review(self, sha, user="codex-reviewer"):
        self.gh.comment(15, f"factory-review: changes-requested\nsha: {sha}\n\n1. 誤字を直す", user=user)
        self.gh.writes.clear()

    def test_trusted_review_for_head_sha_triggers_repair(self):
        self.review(self.head)
        gen = StubGenerator(output("<p>修正済み</p>"))
        result = self.repairer(gen, reviewers=("codex-reviewer",)).run()
        self.assertEqual(result["status"], "repaired")
        (fix,) = self.gh.fix_issues()
        self.assertIn("https://example.invalid/comment/1", fix["body"])
        self.assertIn("誤字を直す", fix["body"])
        self.assertIn("誤字を直す", json.loads(gen.calls[0][1].split("\n", 1)[1])["repair"]["review_instructions"])
        self.assertIn("修正済み", git(self.bare, "show", f"{self.head_now()}:app/index.html"))

    def test_untrusted_or_stale_review_is_ignored(self):
        self.review(self.head, user="stranger")
        self.review("0" * 40)
        self.assertEqual(self.repairer(reviewers=("codex-reviewer",)).run()["status"], "nothing_to_repair")
        self.review(self.head)
        self.assertEqual(self.repairer().run()["status"], "nothing_to_repair")  # no reviewer configured
        self.assertEqual(self.gh.writes, [])


class GuardTest(RepairCase):
    def refused(self, error=PreconditionError, **over):
        gen = StubGenerator(output())
        with self.assertRaises(error):
            self.repairer(gen, **over).run()
        self.assertEqual((self.gh.writes, gen.calls, self.head_now()), ([], [], self.head))
        self.assertEqual(self.branches(), [BRANCH, "main"])

    def test_refuses_what_it_must_not_touch(self):
        for change in ({"cross_repo": True}, {"state": "MERGED"}, {"state": "CLOSED"}, {"author": "someone-else"},
                       {"base": "release"}, {"changed_files": 101},
                       {"files": ["app/index.html", ".github/workflows/x.yml"]}):
            saved = dict(self.gh.pr)
            self.gh.pr.update(change)
            self.refused()
            self.gh.pr = saved

    def test_refuses_a_non_factory_branch(self):
        git(self.seed, "push", "-q", self.bare, f"{BRANCH}:feature/x")
        self.gh.pr["head_ref"] = "feature/x"
        with self.assertRaises(PreconditionError):
            self.repairer().run()
        self.assertEqual(self.gh.writes, [])

    def test_other_author_only_when_explicitly_trusted(self):
        self.gh.pr["author"] = "factory-bot"
        self.refused()
        self.assertEqual(self.repairer(trusted_authors=("factory-bot",)).run()["status"], "repaired")

    def test_replaced_head_is_not_repaired(self):
        self.gh.create_issue("既存", fix_marker(15, "f" * 40, 12))
        self.gh.writes.clear()
        self.refused(ClaimConflict)

    def test_recorded_base_sync_is_not_a_replaced_head(self):
        old = "f" * 40
        fix = self.gh.create_issue("既存", fix_marker(15, old, 12) + "\n## 達成したいこと\n\n直す\n\n"
                                   "## 仕様・制約\n\n- app のみ\n\n## 完了条件\n\n1. CI が通る\n")
        self.gh.comment(fix["number"], sync_marker("e" * 40, self.head))  # not a chain from the recorded SHA
        self.gh.comment(fix["number"], sync_marker(old, self.head), user="someone-else")
        self.gh.writes.clear()
        self.refused(ClaimConflict)
        self.gh.comment(fix["number"], sync_marker(old, self.head))
        self.assertEqual(self.repairer().run()["status"], "repaired")

    def test_lock_held_by_another_machine(self):
        git(self.seed, "push", "-q", self.bare, f"HEAD:refs/heads/{lock_branch(15)}")
        gen = StubGenerator(output())
        with self.assertRaises(ClaimConflict):
            self.repairer(gen).run()
        self.assertEqual((self.gh.writes, gen.calls, self.head_now()), ([], [], self.head))
        self.assertIn(lock_branch(15), self.branches())  # theirs: untouched
        with self.assertRaises(ClaimConflict):
            manual_unlock(self.config(), log=self.logs.append)
        sha = git(self.bare, "rev-parse", f"refs/heads/{lock_branch(15)}")
        self.assertEqual(manual_unlock(self.config(), sha, log=self.logs.append)["status"], "unlocked")
        self.assertEqual(self.repairer().run()["status"], "repaired")

    def test_pending_ci_stops_after_the_wait_limit(self):
        self.gh.ci = lambda sha: []
        with self.assertRaises(CiNotReady):
            self.repairer(wait_seconds=60, poll_seconds=15).run()
        self.assertGreaterEqual(self.clock.now, 60)
        self.assertEqual(self.gh.writes, [])
        self.gh.ci = lambda sha: [dict(runs(False)[2], conclusion="cancelled")]
        with self.assertRaises(CiNotReady):
            self.repairer().run()

    def test_status_is_read_only(self):
        status = self.repairer().status()
        self.assertEqual((status["status"], status["ci"], status["head_sha"]), ("status", "fail", self.head))
        self.assertEqual(self.gh.writes, [])


class CloseTest(RepairCase):
    def test_closes_fix_issue_only_after_merge(self):
        self.repairer().run()
        with self.assertRaises(PreconditionError):
            close_after_merge(self.config(), self.gh, log=self.logs.append)
        self.gh.pr.update(state="MERGED", merge_sha="c" * 40)
        result = close_after_merge(self.config(), self.gh, log=self.logs.append)
        (fix,) = self.gh.fix_issues()
        self.assertEqual((result["closed"], fix["state"]), ([fix["number"]], "CLOSED"))
        self.assertEqual(self.gh.issues[12]["state"], "OPEN")
        with self.assertRaises(PreconditionError):  # merged PRs are not repaired
            self.repairer().run()


if __name__ == "__main__":
    unittest.main()
