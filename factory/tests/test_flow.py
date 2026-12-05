import os
import shutil
import threading

from factory.tests.helpers import ME, FlowCase, Model, git, page, remote_sha, source_body

from repair.signals import HANDOFF_MARKER, fix_marker
from runner.github import GitHubError
from runner.render import failure_comment

from factory import rules
from factory.flow import State


class HappyPathTest(FlowCase):
    def test_issue_becomes_pr_then_merges_and_closes_without_any_input(self):
        n = self.hub.add_issue()
        self.assertEqual(self.tick(), {("issue", n): "pr_opened"})
        pr = self.pr_of(n)
        head = self.hub.head(pr)
        self.assertIn(f"Closes #{n}\n", self.hub.prs[pr]["body"])

        self.hub.ci[head] = "pending"
        self.assertEqual(self.tick(), {("pr", pr): "waiting"})  # neither verdict yet
        self.hub.ci[head] = "pass"
        self.assertEqual(self.tick(), {("pr", pr): "waiting"})  # CI alone is not enough
        self.hub.ci[head] = "pending"
        self.hub.review(pr, "approved")
        self.assertEqual(self.tick(), {("pr", pr): "waiting"})  # the review alone is not enough
        self.assertEqual(self.wrote("merge"), [])

        self.hub.ci[head] = "pass"
        self.assertEqual(self.tick(), {("pr", pr): "merged"})
        self.assertEqual(self.hub.prs[pr]["state"], "MERGED")
        self.assertEqual(git(self.bare, "rev-parse", "main^2"), head)  # exactly the judged commit
        self.assertIn(f"app/issue-{n}.html", self.main_files())
        self.assertEqual(self.hub.issues[n]["state"], "CLOSED")

        writes = list(self.hub.writes)
        self.assertEqual(self.tick(), {})  # nothing left to do, nothing written
        self.assertEqual((self.hub.writes, self.model.calls), (writes, [("implement", n)]))

    def test_source_issue_is_closed_even_when_github_does_not_close_it(self):
        self.hub.auto_close = False
        n = self.hub.add_issue()
        self.tick()
        self.hub.review(self.pr_of(n), "approved")
        self.tick()
        self.assertEqual((self.hub.issues[n]["state"], self.wrote("close_issue")), ("CLOSED", [n]))

    def test_incident_issue_with_its_fixed_marker_is_a_source_too(self):
        body = source_body(7, "incident")
        self.hub.add_issue(body, user="sota009")
        self.hub.add_issue("関連:\n" + body, title="1 行目ではない目印")
        self.hub.add_issue(body.replace("class=app", "class=environment"), title="app の不具合ではない")
        n = self.hub.add_issue(body)
        self.assertEqual(self.tick(), {("issue", n): "pr_opened"})

    def test_labels_classify_but_never_authorise(self):
        factory = self.hub.add_issue(title="ファクトリー本体の作業")
        self.hub.issues[factory]["labels"] = ["target:factory", "target:app"]
        outsider = self.hub.add_issue(user="sota009")
        self.hub.issues[outsider]["labels"] = ["target:app"]
        unmarked = self.hub.add_issue("## 達成したいこと\n\n- x\n", title="目印なし")
        self.hub.issues[unmarked]["labels"] = ["target:app"]
        labelled = self.hub.add_issue()
        self.hub.issues[labelled]["labels"] = ["target:app", "role:intake"]
        before = self.hub.add_issue()
        del self.hub.issues[before]["labels"]  # an issue from before the labels existed
        self.assertEqual(set(self.tick()), {("issue", labelled), ("issue", before)})

    def test_dry_run_reads_and_decides_but_writes_nothing(self):
        n = self.hub.add_issue()
        self.assertEqual(self.tick(dry_run=True), {("issue", n): "would-implement"})
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "flow", "state.json")))
        self.tick()
        pr = self.pr_of(n)
        self.hub.review(pr, "approved")
        writes, head = list(self.hub.writes), self.hub.head(pr)
        self.assertEqual(self.tick(dry_run=True), {("pr", pr): "would-merge"})
        self.hub.ci[head] = "fail"
        self.assertEqual(self.tick(dry_run=True), {("pr", pr): "would-repair"})
        self.assertEqual((self.hub.writes, self.hub.head(pr), self.model.calls), (writes, head, [("implement", n)]))


class OutOfScopeTest(FlowCase):
    """Operations issues, other people's work and non-factory pull requests are not touched."""

    def test_issues_that_are_not_factory_sources(self):
        body = source_body(3)
        self.hub.add_issue("sota さん、Slack 通知をお願いします。\n\n関連 #4、#5。", title="[sota] 運用作業")
        self.hub.add_issue("## 達成したいこと\n\n- x\n\n## 仕様・制約\n\n- y\n\n## 完了条件\n\n- z\n", title="目印なし")
        self.hub.add_issue("受付から…自動化する。\n\n<!-- intake-request-id: " + "0" * 24 + " -->\n", title="見出しなし")
        self.hub.add_issue(body, user="sota009")
        self.hub.add_issue(body, state="CLOSED")
        self.hub.add_issue(body + "\n<!-- intake-request-id: " + "1" * 24 + " -->\n", title="目印が 2 つ")
        self.hub.add_issue(fix_marker(15, "a" * 40, 12) + "\n" + body, title="[factory-repair] 修正 Issue")
        self.hub.add_issue(body.replace("<!-- intake", "`<!-- intake"), title="行の途中の目印")
        self.hub.prs[15] = {"number": 15, "state": "CLOSED", "head_ref": "factory/issue-12", "base": "main",
                            "author": ME, "cross_repo": False, "draft": False, "merge_sha": "", "body": "",
                            "title": "", "url": "u", "head_sha": "a" * 40, "files": ["app/index.html"]}
        outcomes = self.tick()
        self.assertEqual(set(outcomes.values()), {"parked"})  # only the fix issue of the closed PR is even looked at
        self.assertEqual((self.hub.writes, self.model.calls), ([], []))

    def test_pull_requests_that_are_not_factory_prs(self):
        n = self.hub.add_issue()
        self.tick()
        real = self.pr_of(n)
        body, head = self.hub.prs[real]["body"], self.hub.head(real)
        self.hub.prs[real]["state"] = "CLOSED"
        git(self.bare, "branch", "ops", head)
        other = self.hub.add_issue("運用メモ", title="[sota] 運用")
        cases = {
            "fork": self.hub.add_pr(f"factory/issue-{n}", body, cross_repo=True, head_sha=head, files=["app/a.html"]),
            "other author": self.hub.add_pr(f"factory/issue-{n}", body, user="sota009"),
            "draft": self.hub.add_pr(f"factory/issue-{n}", body, draft=True),
            "no runner marker": self.hub.add_pr(f"factory/issue-{n}", f"Closes #{n}\n"),
            "marker of another issue": self.hub.add_pr(f"factory/issue-{n}", body.replace(f'"issue": {n}', '"issue": 6')),
            "not a factory branch": self.hub.add_pr("ops", body),
            "other base": self.hub.add_pr(f"factory/issue-{n}", body, base="release"),
            "issue is not a source": self.hub.add_pr(f"factory/issue-{other}", body),
        }
        for name, number in cases.items():
            self.hub.review(number, "approved", sha=head)  # green and approved: it would merge if it qualified
        self.hub.writes.clear()
        for _ in range(3):
            outcomes = self.tick()
            self.clock.sleep(3600)
        self.assertEqual(outcomes, {("issue", n): "skipped"})
        self.assertEqual((self.hub.writes, self.model.calls), ([], [("implement", n)]))
        self.assertEqual({self.hub.prs[number]["state"] for number in cases.values()}, {"OPEN"})

    def test_factory_pr_that_changes_files_outside_app_is_never_merged_or_repaired(self):
        n = self.hub.add_issue()
        self.tick()
        pr = self.pr_of(n)
        work = os.path.join(self.tmp, "seed")
        git(work, "fetch", "-q", self.bare, f"factory/issue-{n}")
        git(work, "checkout", "-q", "FETCH_HEAD")
        with open(os.path.join(work, "ci", "x.py"), "w") as fh:
            fh.write("X = 2\n")
        git(work, "commit", "-q", "-am", "edit the checks")
        git(work, "push", "-q", self.bare, f"HEAD:refs/heads/factory/issue-{n}")
        self.hub.review(pr, "approved")
        self.hub.writes.clear()
        self.assertEqual(self.tick(), {("pr", pr): "skipped"})
        self.hub.prs[pr].update(files=["app/a.html"], changed_files=101)  # a capped file list is not trusted either
        self.assertEqual(self.tick(state="other"), {("pr", pr): "skipped"})
        self.assertEqual(self.hub.writes, [])

    def test_closed_source_issue_stops_its_pr(self):
        n = self.hub.add_issue()
        self.tick()
        self.hub.review(self.pr_of(n), "approved")
        self.hub.issues[n]["state"] = "CLOSED"
        self.hub.writes.clear()
        self.assertEqual(self.tick(), {})
        self.assertEqual(self.hub.writes, [])

    def test_pr_closed_by_a_person_is_not_reopened(self):
        n = self.hub.add_issue()
        self.tick()
        self.hub.prs[self.pr_of(n)]["state"] = "CLOSED"
        self.hub.writes.clear()
        for state in ("flow", "after-restart"):
            self.assertEqual(self.tick(state=state), {("issue", n): "parked"})
        self.assertEqual((self.hub.writes, len(self.model.calls)), ([], 1))


class ExactHeadTest(FlowCase):
    def setUp(self):
        super().setUp()
        self.n = self.hub.add_issue()
        self.tick()
        self.pr = self.pr_of(self.n)
        self.first = self.hub.head(self.pr)

    def test_changes_requested_is_repaired_in_the_same_pr_and_old_verdicts_do_not_count(self):
        self.hub.review(self.pr, "changes-requested")
        self.assertEqual(self.tick(), {("pr", self.pr): "repair-pushed"})
        head = self.hub.head(self.pr)
        self.assertNotEqual(head, self.first)
        self.assertEqual(git(self.bare, "rev-parse", f"{head}^"), self.first)  # same branch, on top
        (fix,) = self.wrote("create_issue")
        self.assertIn(fix_marker(self.pr, self.first, self.n), self.hub.issues[fix]["body"])

        self.hub.review(self.pr, "approved", sha=self.first)  # a late approval of the old commit
        self.assertEqual(self.tick(), {("pr", self.pr): "waiting"})
        self.assertEqual(self.wrote("merge"), [])

        self.hub.review(self.pr, "approved")
        self.assertEqual(self.tick(), {("pr", self.pr): "merged"})
        self.assertEqual(git(self.bare, "rev-parse", "main^2"), head)
        self.assertEqual({self.hub.issues[i]["state"] for i in (self.n, fix)}, {"CLOSED"})
        self.assertEqual(self.model.calls, [("implement", self.n), ("repair", self.n)])
        self.assertEqual(self.tick(), {})

    def test_stale_ci_success_does_not_merge_a_newer_head(self):
        self.hub.ci[self.first] = "fail"
        self.assertEqual(self.tick(), {("pr", self.pr): "repair-pushed"})
        head = self.hub.head(self.pr)
        self.hub.ci.update({self.first: "pass", head: "pending"})  # CI of the old commit was re-run and passed
        self.hub.review(self.pr, "approved")
        self.assertEqual(self.tick(), {("pr", self.pr): "waiting"})
        self.hub.ci[head] = "fail"
        self.assertEqual(self.tick(), {("pr", self.pr): "repair-pushed"})
        self.assertEqual(self.wrote("merge"), [])

    def test_head_that_moves_after_the_decision_is_not_merged(self):
        self.hub.review(self.pr, "approved")
        real = self.hub.merge_pr

        def pushed_meanwhile(number, sha):
            git(self.bare, "update-ref", f"refs/heads/factory/issue-{self.n}", git(self.bare, "rev-parse", "main"))
            return real(number, sha)

        self.hub.merge_pr = pushed_meanwhile
        self.assertEqual(self.tick(), {("pr", self.pr): "error"})
        self.assertEqual((self.wrote("merge"), self.hub.prs[self.pr]["state"]), ([], "OPEN"))

    def test_a_newer_changes_request_beats_an_approval_of_the_same_commit(self):
        self.hub.review(self.pr, "approved")
        self.hub.review(self.pr, "changes-requested")
        self.assertEqual(self.tick(), {("pr", self.pr): "repair-pushed"})

    def test_verdict_from_another_account_does_not_count(self):
        self.hub.review(self.pr, "approved", user="sota009")
        self.assertEqual(self.tick(), {("pr", self.pr): "waiting"})

    def test_base_that_moved_is_merged_into_the_branch_and_judged_again(self):
        self.hub.review(self.pr, "approved")
        tip = self.hub.push_main("gov/notes.md", "別の担当の変更\n")
        self.assertEqual(self.tick(), {("pr", self.pr): "synced"})  # the old verdicts saw an older base
        head = self.hub.head(self.pr)
        self.assertEqual(git(self.bare, "rev-list", "--parents", "-n", "1", head).split()[1:], [self.first, tip])
        self.assertEqual(self.hub.get_pr(self.pr)["files"], [f"app/issue-{self.n}.html"])
        self.assertEqual(self.tick(), {("pr", self.pr): "waiting"})  # the approval was for the old head
        self.assertEqual(self.wrote("merge"), [])
        self.hub.review(self.pr, "approved")
        self.assertEqual(self.tick(), {("pr", self.pr): "merged"})
        self.assertIn("gov/notes.md", self.main_files())

    def test_base_sync_is_recorded_so_a_later_repair_still_trusts_the_head(self):
        self.hub.review(self.pr, "changes-requested")
        self.tick()
        (fix,) = self.wrote("create_issue")
        self.hub.review(self.pr, "approved")
        self.hub.push_main("gov/notes.md", "別の担当の変更\n")
        self.assertEqual(self.tick(), {("pr", self.pr): "synced"})
        self.assertIn("factory-repair-sync", self.hub.comments[fix][-1]["body"])
        self.hub.ci[self.hub.head(self.pr)] = "fail"
        self.assertEqual(self.tick(), {("pr", self.pr): "repair-pushed"})  # not refused as a replaced head

    def test_base_conflict_is_parked_with_one_comment(self):
        self.hub.review(self.pr, "approved")
        self.hub.push_main(f"app/issue-{self.n}.html", page("<p>先に入った別の内容</p>"))
        for state in ("flow", "flow", "after-restart"):
            self.assertEqual(self.tick(state=state), {("pr", self.pr): "parked"})
        marker = rules.conflict_marker(self.pr, self.first)
        self.assertEqual(sum(marker in c["body"] for c in self.hub.comments[self.pr]), 1)
        self.assertEqual((self.wrote("merge"), self.hub.head(self.pr)), ([], self.first))


class RestartAndDuplicateTest(FlowCase):
    def test_every_step_survives_a_restart_with_the_state_lost(self):
        n = self.hub.add_issue()
        steps = [lambda: None,
                 lambda: self.hub.review(self.pr_of(n), "changes-requested"),
                 lambda: self.hub.review(self.pr_of(n), "approved"),
                 lambda: None]
        for i, event in enumerate(steps):
            event()
            self.tick(state=f"run-{i}")  # a new state directory: nothing remembered locally
            self.tick(state=f"run-{i}")  # and the same pass delivered twice
        self.assertEqual(self.hub.issues[n]["state"], "CLOSED")
        self.assertEqual([len(self.wrote(k)) for k in ("create_pr", "create_issue", "merge")], [1, 1, 1])
        self.assertEqual(self.model.calls, [("implement", n), ("repair", n)])

    def test_crash_between_merge_and_close_is_finished_by_the_next_pass(self):
        self.hub.auto_close = False
        n = self.hub.add_issue()
        self.tick()
        pr = self.pr_of(n)
        self.hub.review(pr, "changes-requested")
        self.tick()
        self.hub.review(pr, "approved")
        real, self.hub.close_issue = self.hub.close_issue, lambda number, body: (_ for _ in ()).throw(GitHubError("down"))
        self.assertEqual(self.tick(), {("pr", pr): "error"})
        self.assertEqual((self.hub.prs[pr]["state"], self.hub.issues[n]["state"]), ("MERGED", "OPEN"))
        self.hub.close_issue = real
        shutil.rmtree(os.path.join(self.tmp, "flow"))
        self.assertEqual(set(self.tick().values()), {"closed"})
        self.assertEqual({i["state"] for i in self.hub.issues.values()}, {"CLOSED"})
        self.assertEqual((len(self.wrote("merge")), len(self.wrote("close_issue"))), (1, 2))
        self.assertEqual(self.tick(), {})

    def test_two_coordinators_at_once_make_one_pr_and_one_merge(self):
        n = self.hub.add_issue()

        def both():
            threads = [threading.Thread(target=self.coordinator(state=s).tick) for s in ("mac-a", "mac-b")]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)

        both()
        both()
        pr = self.pr_of(n)
        self.assertEqual(len(self.wrote("create_pr")), 1)
        self.assertEqual(len(self.model.calls), 1)
        self.hub.review(pr, "approved")
        both()
        both()
        self.assertEqual((len(self.wrote("merge")), self.hub.issues[n]["state"]), (1, "CLOSED"))

    def test_second_coordinator_on_the_same_state_is_refused(self):
        from runner.errors import PreconditionError
        a, b = self.coordinator(), self.coordinator()
        with a.state.lock():
            with self.assertRaises(PreconditionError):
                with b.state.lock():
                    pass


class Refused(Model):
    """Output the host writes and the local checks then refuse (an address that looks real)."""

    def generate(self, system, user):
        out = super().generate(system, user)
        out["files"][0]["content"] = page("<p>連絡先 taro@gmail.com</p>")
        return out


class ExhaustedTest(FlowCase):
    """An item that cannot make progress is given up on once and never holds up the others."""

    def test_runner_failures_stop_after_the_limit_and_say_so_once(self):
        self.model = Model(bad=True)
        bad = self.hub.add_issue()
        self.assertEqual(self.tick(), {("issue", bad): "retry"})
        self.assertEqual(self.tick(), {("issue", bad): "waiting"})  # backing off, the model is not called
        self.clock.sleep(600)
        self.assertEqual(self.tick(), {("issue", bad): "parked"})
        writes, calls = list(self.hub.writes), list(self.model.calls)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sum("factory-flow-parked" in c["body"] for c in self.hub.comments[bad]), 1)
        self.assertIsNone(remote_sha(self.bare, f"factory/issue-{bad}"))  # the claim was released

        self.model = Model()
        good = self.hub.add_issue()
        for state in ("flow", "after-restart", "after-restart"):  # GitHub remembers the give-up, not only this machine
            self.clock.sleep(7200)
            outcomes = self.tick(state=state)
            self.assertEqual(outcomes[("issue", bad)], "parked")
        self.assertIsNotNone(self.pr_of(good))  # the other issue went ahead in the same passes
        self.assertEqual([w for w in self.hub.writes[len(writes):] if w[1] == bad], [])

        self.hub.issues[bad]["body"] = source_body(999)  # the request was corrected
        self.assertEqual(self.tick()[("issue", bad)], "pr_opened")

    def retries(self, n):
        return [c["body"].split("\n")[0] for c in self.hub.comments[n] if "factory-flow-gate-retry" in c["body"]]

    def parks(self, n):
        return [c["body"].split("\n")[0] for c in self.hub.comments[n] if "factory-flow-parked" in c["body"]]

    def refused_by_the_local_checks(self):
        """An issue given up on because the local checks refused both attempts (the runner's phase `test`)."""
        self.model = Refused()
        n = self.hub.add_issue()
        self.assertEqual(self.tick(), {("issue", n): "retry"})
        self.clock.sleep(600)
        self.assertEqual(self.tick(), {("issue", n): "parked"})
        self.assertEqual(self.parks(n), [rules.park_marker(n, rules.digest(self.hub.issues[n]["body"]), "1" * 12)])
        return n

    def test_refusal_by_the_local_checks_is_tried_again_once_per_revision_of_the_checks(self):
        n = self.refused_by_the_local_checks()
        writes = list(self.hub.writes)
        for state in ("flow", "after-restart"):  # the same checks would say the same: nothing is reopened
            self.clock.sleep(7200)
            self.assertEqual(self.tick(state=state), {("issue", n): "parked"})
        self.assertEqual((self.hub.writes, len(self.model.calls)), (writes, 2))

        self.gate_revision = "2" * 12  # the service now runs other checks
        self.assertEqual(self.tick(dry_run=True), {("issue", n): "would-retry"})
        self.assertEqual(self.hub.writes, writes)
        self.assertEqual(self.tick(), {("issue", n): "retry"})  # a full round again, counted from 1
        self.clock.sleep(600)
        self.assertEqual(self.tick(), {("issue", n): "parked"})
        key = rules.digest(self.hub.issues[n]["body"])
        self.assertEqual(self.retries(n), [rules.gate_retry_marker(n, key, "2" * 12)])
        self.assertEqual(self.parks(n)[-1], rules.park_marker(n, key, "2" * 12))
        writes, calls = list(self.hub.writes), len(self.model.calls)
        for revision in ("2" * 12, "1" * 12, ""):  # both were tried; an unreadable revision reopens nothing
            self.gate_revision = revision
            for state in ("flow", "after-restart", "third-machine"):
                self.clock.sleep(7200)
                self.assertEqual(self.tick(state=state), {("issue", n): "parked"}, (revision, state))
        self.assertEqual((self.hub.writes, len(self.model.calls)), (writes, calls))

        self.gate_revision, self.model = "3" * 12, Model()
        self.assertEqual(self.tick(), {("issue", n): "pr_opened"})
        self.assertEqual(len(self.retries(n)), 2)

    def test_give_up_recorded_before_revisions_is_reopened_only_for_a_refusal_by_the_checks(self):
        """Run 99372c18b0fa: both attempts were refused by a defect of the checks, and the issue was left parked."""
        for phase, expected in (("test", "pr_opened"), ("validate", "parked"), ("generate", "parked")):
            for state in ("kept", "lost"):
                with self.subTest(phase=phase, state=state):
                    n = self.hub.add_issue()
                    key = rules.digest(self.hub.issues[n]["body"])
                    branch = f"factory/issue-{n}"
                    for run in ("a", "b"):
                        self.hub._comment(n, failure_comment(branch, run, phase, "x", ["[error] y"], True), ME)
                    self.hub._comment(n, rules.park_marker(n, key) + "\n🤖 factory: 止めました。", ME)
                    name = f"{phase}-{state}"
                    if state == "kept":  # the state file as the earlier service left it
                        earlier = State(os.path.join(self.tmp, name))
                        earlier.entry("issue", n, key).update(parked="runner-exhausted", fails=2, checked=True)
                        earlier.save()
                    self.assertEqual(self.tick(state=name)[("issue", n)], expected)
                    self.assertEqual(len(self.retries(n)), expected == "pr_opened")
                    self.hub.issues[n]["state"] = "CLOSED"

    def test_reopening_needs_the_operators_own_record(self):
        n = self.hub.add_issue()
        key = rules.digest(self.hub.issues[n]["body"])
        self.hub._comment(n, failure_comment(f"factory/issue-{n}", "a", "generate", "x", [], True), ME)
        self.hub._comment(n, failure_comment(f"factory/issue-{n}", "b", "test", "x", [], True), "sota009")
        self.hub._comment(n, rules.park_marker(n, key), ME)
        self.hub._comment(n, rules.gate_retry_marker(n, key, "1" * 12), "sota009")  # nobody else can announce one
        self.assertEqual(self.tick(), {("issue", n): "parked"})
        self.assertEqual((self.model.calls, self.retries(n)), ([], [rules.gate_retry_marker(n, key, "1" * 12)]))

    def test_repair_limit_hands_off_once_and_then_stays_quiet(self):
        stuck, fine = self.hub.add_issue(), self.hub.add_issue()
        self.tick()
        pr, other = self.pr_of(stuck), self.pr_of(fine)
        for _ in range(2):
            self.hub.ci[self.hub.head(pr)] = "fail"
            self.assertEqual(self.tick()[("pr", pr)], "repair-pushed")
        self.hub.ci[self.hub.head(pr)] = "fail"
        self.assertEqual(self.tick()[("pr", pr)], "parked")
        (fix,) = self.wrote("create_issue")
        writes, calls, head = list(self.hub.writes), list(self.model.calls), self.hub.head(pr)
        self.hub.review(other, "approved")
        for state in ("flow", "flow", "after-restart", "after-restart"):
            outcomes = self.tick(state=state)
            self.assertEqual(outcomes[("pr", pr)], "parked")
        self.assertEqual(self.hub.prs[other]["state"], "MERGED")  # not held up by the stuck one
        self.assertEqual([w for w in self.hub.writes[len(writes):] if w[1] in (pr, fix, stuck)], [])
        self.assertEqual((self.model.calls, self.hub.head(pr)), (calls, head))
        self.assertEqual(sum(HANDOFF_MARKER in c["body"] for c in self.hub.comments[fix]), 1)

    def test_github_failure_on_one_item_does_not_stop_the_pass(self):
        a, b = self.hub.add_issue(), self.hub.add_issue()
        real = self.hub.find_pr
        self.hub.find_pr = lambda branch: (_ for _ in ()).throw(GitHubError("502")) if branch.endswith(str(a)) else real(branch)
        self.assertEqual(self.tick(), {("issue", a): "error", ("issue", b): "pr_opened"})
        self.hub.find_pr = real
        self.assertEqual(self.tick()[("issue", a)], "waiting")
        self.clock.sleep(600)
        self.assertEqual(self.tick()[("issue", a)], "pr_opened")

    def test_fix_issue_of_a_pr_closed_without_merge_is_left_open(self):
        n = self.hub.add_issue()
        self.tick()
        pr = self.pr_of(n)
        self.hub.review(pr, "changes-requested")
        self.tick()
        (fix,) = self.wrote("create_issue")
        self.hub.prs[pr]["state"] = "CLOSED"
        self.hub.issues[n]["state"] = "CLOSED"
        self.hub.writes.clear()
        self.assertEqual(self.tick(), {("fix", pr): "parked"})
        self.assertEqual((self.hub.issues[fix]["state"], self.hub.writes), ("OPEN", []))
