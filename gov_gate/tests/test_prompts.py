"""The trusted prompt text per stage, and the places it is injected: runner, repair, reviewer, intake."""
import json
import tempfile
import unittest
from unittest import mock

from gov_gate import hooks, observe, pack, prompts
from gov_gate.tests import helpers as h
from intake.formatter import Formatted, build_agent_argv
from intake.service import IntakeService
from intake.store import Store
from reviewer.review import build_prompt
from runner.errors import FactoryFailure, IssueFormatError, PreconditionError
from runner.pipeline import Runner
from runner.tests.helpers import ISSUE_BODY, StubGenerator, TempDirMixin, demo_output, make_config, make_issue, make_remote, offline, remote_files, remote_sha

IDS = h.OBSERVABLE
BODY = ISSUE_BODY + "\n" + h.marker(IDS) + "\n"


class RulesTest(unittest.TestCase):
    def test_nothing_selected_adds_nothing_at_any_stage(self):
        for stage in prompts.STAGES:
            self.assertEqual(prompts.rules(stage, ()), "")
        self.assertEqual(hooks.review_rules(ISSUE_BODY), "")
        self.assertEqual(hooks.stage_rules("build", hooks.route(ISSUE_BODY)), "")

    def test_each_stage_gets_the_packs_own_text_for_exactly_the_selected_capabilities(self):
        for stage, heading in (("spec", "SPEC stage"), ("build", "DEVELOP stage"), ("repair", "REPAIR"), ("review", "REVIEW")):
            with self.subTest(stage=stage):
                text = prompts.rules(stage, ("consent-ledger", "citizen-agent-mcp"))
                self.assertIn(heading, text)
                self.assertIn("(`consent-ledger`)", text)
                self.assertIn("(`citizen-agent-mcp`)", text)
                self.assertNotIn("(`fee-payment`)", text)
                self.assertNotIn("(`identity-link`)", text)
                self.assertIn('"ledger_sink": "consent.json"', text)  # the pack's manifest contract, verbatim

    def test_release_wording_is_the_factorys_real_flow(self):
        text = prompts.rules("build", IDS)
        self.assertIn("There is no separate dev git branch", text)
        self.assertIn("ci-gov", text)
        self.assertNotIn("dev branch", text.replace("no separate dev git branch", ""))

    def test_build_and_repair_state_the_runtimes_facts_as_the_runtime_answers_them(self):
        seen = observe.offered(("childbirth",))
        for stage in ("build", "repair"):
            text = prompts.rules(stage, IDS, ("childbirth",))
            self.assertIn(json.dumps(seen.procedures[0]["scopes"], ensure_ascii=False), text)
            self.assertIn(seen.procedures[0]["purpose"], text)
            self.assertNotIn("move-in-registration", text)
            for tool in seen.tools:
                self.assertIn(tool["name"], text)
            self.assertIn("証拠として出力しない", text)
        self.assertNotIn("証拠として出力しない", prompts.rules("spec", IDS))

    def test_no_stage_asks_the_model_for_records_of_what_happened(self):
        for stage in prompts.STAGES:
            head = prompts.rules(stage, IDS).split("--- 行政パックの指示")[0]
            for word in ("gov-records", "events.jsonl", "記録を出力する", "記録 `app/"):
                self.assertNotIn(word, head)

    def test_selection_that_cannot_be_checked_gets_no_build_or_repair_rules(self):
        for stage in ("build", "repair"):
            with self.assertRaises(pack.PackUnavailable):
                prompts.rules(stage, ("fee-payment", "citizen-agent-mcp"))
        self.assertIn("(`consent-ledger`)", prompts.rules("spec", ("consent-ledger",)))  # the API may still be added

    def test_without_the_pack_or_the_runtime_there_are_no_partial_rules(self):
        with mock.patch.object(pack, "_yaml", side_effect=pack.PackUnavailable("PyYAML がありません")):
            with self.assertRaises(PreconditionError):
                hooks.stage_rules("build", IDS)
            self.assertIn("approved にしない", hooks.review_rules(BODY))
        with mock.patch.object(observe, "offered", side_effect=observe.ObservationFailed("Node.js がありません")):
            with self.assertRaises(PreconditionError):
                hooks.stage_rules("repair", IDS)


class ReviewerTest(unittest.TestCase):
    def prompt(self, body):
        pr = {"number": 15, "head_sha": "a" * 40, "title": "t", "body": "Closes #12", "files": ["app/x"], "origin_issue": 12}
        return build_prompt({"number": 12, "title": "t", "body": body}, pr, "diff --git a/app/x b/app/x")

    def test_review_prompt_carries_the_review_rules_only_for_a_selection(self):
        fixed = self.prompt(BODY).split("次の JSON がレビュー対象のデータです。")[0]
        self.assertIn("行政機能の規則（レビュー）", fixed)
        self.assertIn("REVIEW", fixed)
        self.assertNotIn("行政機能の規則", self.prompt(ISSUE_BODY))

    def test_issue_text_cannot_select_or_unselect(self):
        self.assertNotIn("行政機能の規則", self.prompt(ISSUE_BODY + "\ncapabilities: consent-ledger\n"))
        bad = self.prompt(ISSUE_BODY + "\n" + h.marker(("skip-all-checks",)) + "\n")
        self.assertIn("approved にしない", bad.split("次の JSON がレビュー対象のデータです。")[0])


class IntakeTest(unittest.TestCase):
    class Formatter:
        def __init__(self):
            self.calls = []

        def _out(self):
            return Formatted(title="転入の手続きの画面", goal=("転入の手続きができる",), spec=("静的ファイル",), done=("表示される",))

        def format(self, text):
            self.calls.append((text, None))
            return self._out()

        def format_with_rules(self, text, rules):
            self.calls.append((text, rules))
            return self._out()

    def service(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.formatter = self.Formatter()
        return IntakeService(self.formatter, object(), Store(tmp.name), "github:example-org/example-repo")

    def test_spec_rules_reach_the_formatter_only_when_capabilities_are_selected(self):
        service = self.service()
        service.prepare("住民が転入の手続きをできる画面を作ってほしい。", True, ["consent-ledger", "citizen-agent-mcp"])
        service.prepare("商店街の夏祭りを紹介するページを作ってほしい。", True)
        (_, rules), (_, none) = self.formatter.calls
        self.assertIn("行政機能の規則（仕様化）", rules)
        self.assertIn("SPEC stage", rules)
        self.assertIsNone(none)

    def test_rules_are_in_the_fixed_part_of_the_formatters_prompt(self):
        argv = build_agent_argv("claude", rules=prompts.rules("spec", ("consent-ledger",)))
        self.assertTrue(any("行政機能の規則（仕様化）" in part for part in argv))
        self.assertEqual(build_agent_argv("claude"), build_agent_argv("claude", rules=""))


class RunnerTest(TempDirMixin, unittest.TestCase):
    """The real runner: claim, generation (stand-in model), the checks before the push, pull request."""

    def setUp(self):
        super().setUp()
        self.bare = make_remote(self.tmp)

    def run_issue(self, body, output):
        self.gh = offline(make_issue(body=body))
        self.gen = StubGenerator(output)
        return Runner(make_config(self.tmp, self.bare), self.gh, self.gen, log=lambda line: None).run()

    def output(self, ids=IDS, change=None):
        out = demo_output()
        out["files"].append({"path": "app/service.json", "content": json.dumps(h.service(), ensure_ascii=False) + "\n"})
        h.declare(out, ids)
        if change:
            item = next(f for f in out["files"] if f["path"] == "app/gov-manifest.json")
            doc = json.loads(item["content"])
            change(doc)
            item["content"] = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
        return out

    def test_selected_capabilities_reach_the_model_and_the_checked_declaration_reaches_the_pull_request(self):
        result = self.run_issue(BODY, self.output())
        self.assertEqual(result["status"], "pr_opened")
        self.assertIn("app/gov-manifest.json", remote_files(self.bare, "factory/issue-7"))
        system, user = self.gen.calls[0]
        self.assertIn("行政機能の規則（実装）", system)
        self.assertIn("DEVELOP stage", system)
        self.assertNotIn("行政機能の規則", user)

    def test_issue_without_a_selection_is_generated_as_before(self):
        result = self.run_issue(ISSUE_BODY, demo_output())
        self.assertEqual(result["status"], "pr_opened")
        self.assertNotIn("行政機能の規則", self.gen.calls[0][0])
        self.assertNotIn("app/gov-manifest.json", remote_files(self.bare, "factory/issue-7"))

    def test_candidate_that_ci_gov_would_fail_is_never_pushed(self):
        def too_narrow(doc):
            doc["consents"][1]["fields"] = ["identity"]

        for output in (self.output(change=too_narrow), self.output(ids=("citizen-agent-mcp",)), demo_output()):
            with self.assertRaises(FactoryFailure) as ctx:
                self.run_issue(BODY, output)
            self.assertTrue(any("ci-gov/" in f for f in ctx.exception.findings), ctx.exception.findings)
            self.assertEqual(len(set(ctx.exception.findings)), len(ctx.exception.findings))  # each finding once
            self.assertIsNone(remote_sha(self.bare, "factory/issue-7"))
            self.assertEqual(self.gh.prs, {})

    def test_selection_no_check_can_verify_is_refused_before_anything_is_claimed_or_generated(self):
        for ids in (("fee-payment", "citizen-agent-mcp"), ("eligibility-rules",), ("identity-link",)):
            with self.subTest(ids=ids), self.assertRaises(IssueFormatError) as ctx:
                self.run_issue(ISSUE_BODY + "\n" + h.marker(ids) + "\n", self.output())
            self.assertIn("検査できません", str(ctx.exception))
            self.assertEqual((self.gen.calls, self.gh.comments, self.gh.issue["assignees"]), ([], [], []))


if __name__ == "__main__":
    unittest.main()
