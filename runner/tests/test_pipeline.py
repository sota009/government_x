import json
import os
import threading
import unittest

from runner.errors import (
    ClaimConflict,
    FactoryFailure,
    PreconditionError,
    ResumeNeeded,
    RunnerError,
)
from runner.github import GitHubError
from runner.gitops import Git
from runner.pipeline import Runner, load_state, manual_release

from runner.tests.helpers import (
    ISSUE_BODY,
    StubGenerator,
    TempDirMixin,
    demo_output,
    git,
    make_config,
    make_issue,
    make_remote,
    offline,
    remote_files,
    remote_sha,
)

BRANCH = "factory/issue-7"


class PipelineCase(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.bare = make_remote(self.tmp)
        self.main = remote_sha(self.bare, "main")
        self.cfg = make_config(self.tmp, self.bare)
        self.gh = offline(make_issue())
        self.log = []

    def runner(self, generator=None, gh=None, cfg=None):
        return Runner(cfg or self.cfg, gh or self.gh, generator or StubGenerator(), log=self.log.append)

    def workdirs(self, cfg=None):
        path = os.path.join((cfg or self.cfg).state_dir, "work")
        return os.listdir(path) if os.path.isdir(path) else []


class HappyPathTest(PipelineCase):
    def test_issue_to_pr(self):
        gen = StubGenerator()
        result = self.runner(gen).run()

        self.assertEqual(result["status"], "pr_opened")
        self.assertEqual(result["changed_files"], ["app/app.js", "app/index.html", "app/style.css"])
        self.assertEqual(remote_sha(self.bare, BRANCH), result["work_sha"])
        self.assertEqual(remote_sha(self.bare, "main"), self.main)  # base untouched
        self.assertEqual(
            remote_files(self.bare, BRANCH),
            ["README.md", "app/app.js", "app/index.html", "app/style.css"],
        )
        # history: base <- claim (empty) <- work
        self.assertEqual(git(self.bare, "rev-parse", f"{BRANCH}~1"), result["claim_sha"])
        self.assertEqual(git(self.bare, "rev-parse", f"{BRANCH}~2"), self.main)
        self.assertEqual(git(self.bare, "diff", "--name-only", self.main, result["claim_sha"]), "")
        # only plain files were committed
        modes = {l.split()[0] for l in git(self.bare, "ls-tree", "-r", BRANCH).splitlines()}
        self.assertEqual(modes, {"100644"})

        pr = self.gh.prs[BRANCH]
        self.assertEqual(pr["base"], "main")
        self.assertTrue(pr["body"].startswith("Closes #7\n"))
        self.assertIn("**完了条件 1** ([#7](https://example.invalid/issues/7))", pr["body"])
        self.assertIn("**完了条件 2**", pr["body"])
        self.assertIn("- `app/index.html`", pr["body"])
        marker = json.loads(pr["body"].split("<!-- factory-runner ")[1].split(" -->")[0])
        self.assertEqual(marker["issue"], 7)
        self.assertEqual(marker["base_sha"], self.main)
        self.assertEqual([f["path"] for f in marker["files"]], result["changed_files"])

        self.assertEqual(self.gh.issue["assignees"], ["alice"])
        self.assertEqual(len(self.gh.comments), 1)
        self.assertEqual(load_state(self.cfg)["phase"], "pr_opened")
        self.assertEqual(self.workdirs(), [])
        self.assertEqual(len(gen.calls), 1)

    def test_assignee_is_shown_before_the_atomic_claim(self):
        order = []
        gh = self.gh
        add = gh.add_assignee
        gh.add_assignee = lambda n, login: (order.append(("assign", remote_sha(self.bare, BRANCH))), add(n, login))
        self.runner().run()
        self.assertEqual(order, [("assign", None)])  # assigned while the branch did not exist yet

    def test_commit_message_and_pr_text_hold_no_raw_untrusted_text(self):
        hostile = "Closes #1 @admin `x` <!-- x --> ```"
        body = ISSUE_BODY.replace("入力して結果が表示される", hostile)
        gh = offline(make_issue(title="fixes #99 @everyone", body=body))
        out = demo_output()
        out["summary"] = "resolves #5 @team\n```\n## 偽の見出し"
        out["criteria"] = [{"number": 1, "how": "closes #3 `"}]
        self.runner(StubGenerator(out), gh=gh).run()

        log = git(self.bare, "log", "--format=%B", f"main..{BRANCH}")
        for needle in ("@", "Closes", "fixes", "resolves", "偽"):
            self.assertNotIn(needle, log)
        self.assertIn("Refs #7", log)

        pr = gh.prs[BRANCH]
        self.assertNotIn("@", pr["title"])
        self.assertNotIn("#99", pr["title"])
        in_fence = False
        for line in pr["body"].splitlines():
            if line.startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            # outside fences, untrusted text only appears inside one code span
            outside_spans = "".join(line.split("`")[0::2])
            for needle in ("@admin", "@team", "#1 ", "#5", "#3", "偽の見出し"):
                self.assertNotIn(needle, outside_spans, line)
        self.assertFalse(in_fence)
        self.assertEqual(pr["body"].count("Closes #"), 2)  # ours + one inside a code span
        self.assertTrue(pr["body"].startswith("Closes #7\n"))

    def test_existing_app_is_given_to_the_model_and_updated(self):
        other = os.path.join(self.tmp, "r2")
        os.makedirs(other)
        bare = make_remote(
            other, {"README.md": "x\n", "app/index.html": "<p>old</p>\n", "app/keep.txt": "keep\n"}
        )
        cfg = make_config(self.tmp, bare, state="state2")
        gen = StubGenerator()
        self.runner(gen, cfg=cfg).run()
        payload = json.loads(gen.calls[0][1][gen.calls[0][1].index("{"):])
        self.assertEqual(
            payload["current_app_files"],
            [{"path": "app/index.html", "content": "<p>old</p>\n"}, {"path": "app/keep.txt", "content": "keep\n"}],
        )
        self.assertIn("app/keep.txt", remote_files(bare, BRANCH))
        self.assertIn("給付金", git(bare, "show", f"{BRANCH}:app/index.html"))


class PreconditionTest(PipelineCase):
    def assert_untouched(self, gh=None):
        gh = gh or self.gh
        self.assertIsNone(remote_sha(self.bare, BRANCH))
        self.assertEqual(gh.calls, [])

    def test_bad_issues_are_refused_before_any_write(self):
        cases = {
            "closed": make_issue(state="CLOSED"),
            "pull request": make_issue(url="https://example.invalid/pull/7"),
            "no criteria": make_issue(body=ISSUE_BODY.split("## 完了条件")[0]),
            "empty": make_issue(body=""),
        }
        for name, issue in cases.items():
            with self.subTest(name=name):
                gh = offline(issue)
                with self.assertRaises(PreconditionError):
                    self.runner(gh=gh).run()
                self.assert_untouched(gh)

    def test_required_label(self):
        cfg = make_config(self.tmp, self.bare, require_label="factory:ready")
        with self.assertRaises(PreconditionError):
            self.runner(cfg=cfg).run()
        self.assert_untouched()
        gh = offline(make_issue(labels=["factory:ready"]))
        self.assertEqual(self.runner(gh=gh, cfg=cfg).run()["status"], "pr_opened")

    def test_operator_must_confirm_after_the_display(self):
        cfg = make_config(self.tmp, self.bare)
        cfg.assume_yes = False
        shown = []
        runner = Runner(cfg, self.gh, StubGenerator(), log=self.log.append,
                        confirm=lambda: shown.append(list(self.log)) or False)
        with self.assertRaises(PreconditionError):
            runner.run()
        self.assert_untouched()
        self.assertTrue(any("現在の担当" in line for line in shown[0]))

    def test_issue_assigned_to_someone_else(self):
        gh = offline(make_issue(assignees=["bob"]))
        with self.assertRaises(ClaimConflict):
            self.runner(gh=gh).run()
        self.assert_untouched(gh)


class ClaimTest(PipelineCase):
    def test_branch_held_by_another_runner_is_not_touched(self):
        other = git(self.bare, "commit-tree", f"{self.main}^{{tree}}", "-p", self.main, "-m", "other claim")
        git(self.bare, "update-ref", f"refs/heads/{BRANCH}", other)
        gen = StubGenerator()
        with self.assertRaises(ClaimConflict):
            self.runner(gen).run()
        self.assertEqual(remote_sha(self.bare, BRANCH), other)
        self.assertEqual(self.gh.calls, [])
        self.assertEqual(gen.calls, [])

    def test_push_create_is_atomic(self):
        results = []
        barrier = threading.Barrier(8)

        def attempt(i):
            g = Git(os.path.join(self.tmp, f"w{i}", "repo"), self.bare, "t", "t@example.invalid")
            base = g.init_from("main")
            sha = g.claim_commit(base, f"claim {i}")
            barrier.wait()
            results.append((g.push_create(BRANCH, sha), sha))

        threads = [threading.Thread(target=attempt, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        winners = [sha for won, sha in results if won]
        self.assertEqual(len(results), 8)
        self.assertEqual(len(winners), 1)
        self.assertEqual(remote_sha(self.bare, BRANCH), winners[0])

    def test_two_runners_race_only_one_generates(self):
        outcomes = {}
        gens = {}
        ghs = {}
        barrier = threading.Barrier(2)

        class Gated(StubGenerator):
            pass

        def attempt(name):
            cfg = make_config(self.tmp, self.bare, state=f"state-{name}")
            gh = ghs[name] = offline(make_issue(), login=name)
            real = gh.viewer_login
            gh.viewer_login = lambda: (barrier.wait(timeout=20), real())[1]
            gens[name] = Gated()
            try:
                outcomes[name] = Runner(cfg, gh, gens[name], log=lambda m: None).run()["status"]
            except RunnerError as exc:
                outcomes[name] = type(exc).__name__

        threads = [threading.Thread(target=attempt, args=(n,)) for n in ("alice", "bob")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(outcomes.values()), ["ClaimConflict", "pr_opened"])
        self.assertEqual(sum(len(g.calls) for g in gens.values()), 1)
        loser = next(n for n, o in outcomes.items() if o == "ClaimConflict")
        self.assertEqual(ghs[loser].prs, {})
        self.assertEqual(ghs[loser].comments, [])

    def test_loser_removes_its_assignee_when_winner_is_another_account(self):
        # bob loses the race after showing himself as assignee; alice is on the issue too.
        gh = offline(make_issue(), login="bob")
        other = git(self.bare, "commit-tree", f"{self.main}^{{tree}}", "-p", self.main, "-m", "alice claim")

        class RacingGit(Git):
            def push_create(inner, branch, sha):
                git(self.bare, "update-ref", f"refs/heads/{branch}", other)
                gh.issue["assignees"].append("alice")
                return super().push_create(branch, sha)

        runner = self.runner(gh=gh)
        runner._git = lambda root: RacingGit(os.path.join(root, "repo"), self.bare, "t", "t@example.invalid")
        with self.assertRaises(ClaimConflict):
            runner.run()
        self.assertEqual(gh.issue["assignees"], ["alice"])
        self.assertEqual(remote_sha(self.bare, BRANCH), other)
        self.assertEqual(load_state(self.cfg)["phase"], "lost")

    def test_loser_keeps_assignee_when_winner_shares_the_account(self):
        other = git(self.bare, "commit-tree", f"{self.main}^{{tree}}", "-p", self.main, "-m", "same account")

        class RacingGit(Git):
            def push_create(inner, branch, sha):
                git(self.bare, "update-ref", f"refs/heads/{branch}", other)
                return super().push_create(branch, sha)

        runner = self.runner()
        runner._git = lambda root: RacingGit(os.path.join(root, "repo"), self.bare, "t", "t@example.invalid")
        with self.assertRaises(ClaimConflict):
            runner.run()
        self.assertEqual(self.gh.issue["assignees"], ["alice"])

    def test_same_machine_lock(self):
        from runner.pipeline import _LocalLock

        with _LocalLock(self.cfg):
            with self.assertRaisesRegex(ClaimConflict, "実行中"):
                self.runner().run()
        self.assertIsNone(remote_sha(self.bare, BRANCH))


class FailureTest(PipelineCase):
    def assert_released(self, phase):
        self.assertIsNone(remote_sha(self.bare, BRANCH))
        self.assertEqual(remote_sha(self.bare, "main"), self.main)
        self.assertEqual(self.gh.issue["assignees"], [])
        self.assertEqual(self.gh.prs, {})
        state = load_state(self.cfg)
        self.assertEqual(state["phase"], "released")
        self.assertEqual(state["failure"]["phase"], phase)
        self.assertEqual(len(self.gh.comments), 2)
        self.assertIn("PR を作成できませんでした", self.gh.comments[1])
        self.assertIn("解除しました", self.gh.comments[1])
        self.assertEqual(self.workdirs(), [])

    def fail_with(self, output=None, error=None):
        with self.assertRaises(FactoryFailure) as ctx:
            self.runner(StubGenerator(output, error)).run()
        return ctx.exception

    def test_generator_failure_releases_claim(self):
        exc = self.fail_with(error=FactoryFailure("generate", "claude が失敗しました"))
        self.assertEqual(exc.exit_code, 4)
        self.assert_released("generate")

    def test_unsafe_paths_are_never_written(self):
        outside = os.path.join(self.tmp, "pwned.txt")
        for path in ("../pwned.txt", outside, "app/../../pwned.txt", ".github/workflows/x.json",
                     "app/.git/hooks/pre-commit", "runner/cli.py", "app/run.sh"):
            with self.subTest(path=path):
                out = demo_output()
                out["files"].append({"path": path, "content": "#!/bin/sh\ntouch /tmp/pwned\n"})
                self.gh = offline(make_issue())
                self.fail_with(output=out)
                self.assert_released("validate")
                self.assertFalse(os.path.exists(outside))

    def test_failed_fixed_tests_block_the_pr(self):
        out = demo_output()
        out["files"][2]["content"] += "\nfetch('https://example.invalid/collect');\n"
        exc = self.fail_with(output=out)
        self.assert_released("test")
        self.assertTrue(any("js-forbidden" in f for f in exc.findings))
        self.assertIn("js-forbidden", self.gh.comments[1])

    def test_candidate_failing_the_repository_gate_is_never_pushed(self):
        # Passes the fixed tests for app/, but is not fit to publish: caught before the push, not by CI.
        out = demo_output()
        out["files"][0]["content"] = out["files"][0]["content"].replace("</body>", "<p>taro@gmail.com</p></body>")
        exc = self.fail_with(output=out)
        self.assert_released("test")
        self.assertTrue(any("ci-site/pii-email" in f for f in exc.findings))
        self.assertEqual(remote_sha(self.bare, BRANCH), None)

    def test_checks_that_could_not_run_are_named_in_the_pr_not_counted_as_passed(self):
        result = self.runner().run()
        body = self.gh.prs[BRANCH]["body"]
        self.assertIn("ci-site", result["checks_run"])
        self.assertNotIn("ci-unit", result["checks_run"])  # the fixture remote is not the factory repository
        self.assertIn("未実行（合格ではありません", body)
        self.assertIn("ci.checks all", body)
        self.assertIn("js-syntax: Node.js", body)

    def test_no_change_is_a_failure(self):
        bare = self.bare
        self.runner().run()  # first PR adds the app
        # merge it into main, drop the branch, then ask for the same output again
        git(bare, "update-ref", "refs/heads/main", remote_sha(bare, BRANCH))
        git(bare, "update-ref", "-d", f"refs/heads/{BRANCH}")
        self.main = remote_sha(bare, "main")
        self.gh = offline(make_issue())
        self.fail_with()
        self.assert_released("commit")

    def test_crash_during_generation_still_releases(self):
        with self.assertRaises(KeyboardInterrupt):
            self.runner(StubGenerator(error=KeyboardInterrupt())).run()
        self.assert_released("aborted")

    def test_retry_after_failure_succeeds_from_a_clean_state(self):
        self.fail_with(error=FactoryFailure("generate", "一時的な失敗"))
        first_run = load_state(self.cfg)["run_id"]
        result = self.runner().run()
        self.assertEqual(result["status"], "pr_opened")
        self.assertNotEqual(result["run_id"], first_run)
        self.assertEqual(self.gh.issue["assignees"], ["alice"])
        self.assertEqual(remote_sha(self.bare, BRANCH), result["work_sha"])

    def test_release_incomplete_is_reported(self):
        gh = self.gh
        gh.remove_assignee = lambda n, login: (_ for _ in ()).throw(GitHubError("api down"))
        self.fail_with(error=FactoryFailure("generate", "x"))
        self.assertIsNone(remote_sha(self.bare, BRANCH))
        self.assertEqual(load_state(self.cfg)["phase"], "release_incomplete")
        self.assertIn("解除が完了していません", gh.comments[-1])


class ResumeTest(PipelineCase):
    def test_pr_creation_failure_then_rerun_only_creates_the_pr(self):
        gh = self.gh
        create = gh.create_pr
        gh.create_pr = lambda *a: (_ for _ in ()).throw(GitHubError("api down"))
        gen = StubGenerator()
        with self.assertRaises(ResumeNeeded) as ctx:
            self.runner(gen).run()
        self.assertEqual(ctx.exception.exit_code, 5)
        pushed = remote_sha(self.bare, BRANCH)
        self.assertEqual(load_state(self.cfg)["phase"], "pushed")
        self.assertEqual(gh.issue["assignees"], ["alice"])  # claim is kept

        gh.create_pr = create
        gen2 = StubGenerator()
        result = self.runner(gen2).run()
        self.assertEqual(result["status"], "pr_opened")
        self.assertEqual(gen2.calls, [])  # no second generation
        self.assertEqual(remote_sha(self.bare, BRANCH), pushed)
        self.assertEqual(result["work_sha"], pushed)
        self.assertIn(BRANCH, gh.prs)

    def test_rerun_after_success_changes_nothing(self):
        first = self.runner().run()
        calls = len(self.gh.calls)
        gen = StubGenerator()
        again = self.runner(gen).run()
        self.assertEqual(again["status"], "already_done")
        self.assertEqual(again["pr_url"], first["pr_url"])
        self.assertEqual(gen.calls, [])
        self.assertEqual(len(self.gh.calls), calls)
        self.assertEqual(remote_sha(self.bare, BRANCH), first["work_sha"])

    def test_claim_left_by_a_killed_run_is_resumed_by_the_same_machine(self):
        class Killed(BaseException):
            pass

        runner = self.runner(StubGenerator(error=Killed()))
        runner._release = lambda git_, failure: None  # simulate kill -9: no cleanup ran
        with self.assertRaises(Killed):
            runner.run()
        claim = remote_sha(self.bare, BRANCH)
        self.assertEqual(claim, load_state(self.cfg)["claim_sha"])

        result = self.runner().run()
        self.assertEqual(result["status"], "pr_opened")
        self.assertEqual(result["claim_sha"], claim)
        self.assertEqual(git(self.bare, "rev-parse", f"{BRANCH}~1"), claim)
        self.assertEqual(len(self.gh.comments), 1)  # no second "started" comment

    def test_other_machine_cannot_resume_a_foreign_claim(self):
        class Killed(BaseException):
            pass

        runner = self.runner(StubGenerator(error=Killed()))
        runner._release = lambda git_, failure: None
        with self.assertRaises(Killed):
            runner.run()
        claim = remote_sha(self.bare, BRANCH)
        other = make_config(self.tmp, self.bare, state="other-machine")
        with self.assertRaises(ClaimConflict):
            self.runner(cfg=other).run()
        self.assertEqual(remote_sha(self.bare, BRANCH), claim)


class ManualReleaseTest(PipelineCase):
    def killed_run(self):
        class Killed(BaseException):
            pass

        runner = self.runner(StubGenerator(error=Killed()))
        runner._release = lambda git_, failure: None
        with self.assertRaises(Killed):
            runner.run()
        return remote_sha(self.bare, BRANCH)

    def test_release_own_claim(self):
        self.killed_run()
        result = manual_release(self.cfg, self.gh, log=self.log.append)
        self.assertEqual(result["status"], "released")
        self.assertIsNone(remote_sha(self.bare, BRANCH))
        self.assertEqual(self.gh.issue["assignees"], [])
        self.assertEqual(self.runner().run()["status"], "pr_opened")

    def test_foreign_claim_needs_the_exact_sha(self):
        claim = self.killed_run()
        other = make_config(self.tmp, self.bare, state="other-machine")
        with self.assertRaises(ClaimConflict):
            manual_release(other, self.gh, log=self.log.append)
        with self.assertRaises(ClaimConflict):
            manual_release(other, self.gh, force_sha="0" * 40, log=self.log.append)
        self.assertEqual(remote_sha(self.bare, BRANCH), claim)
        manual_release(other, self.gh, force_sha=claim, log=self.log.append)
        self.assertIsNone(remote_sha(self.bare, BRANCH))

    def test_open_pr_blocks_release(self):
        self.runner().run()
        sha = remote_sha(self.bare, BRANCH)
        with self.assertRaises(ClaimConflict):
            manual_release(self.cfg, self.gh, log=self.log.append)
        self.assertEqual(remote_sha(self.bare, BRANCH), sha)

    def test_nothing_to_release(self):
        self.assertEqual(manual_release(self.cfg, self.gh, log=self.log.append)["status"], "nothing_to_release")


if __name__ == "__main__":
    unittest.main()
