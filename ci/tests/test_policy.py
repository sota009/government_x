"""Tests for the shared policy and the pre-publish gate."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ci import gate, policy, site_check, static_check
from ci.common import FACTORY_MARKERS

REPO = Path(policy.__file__).resolve().parent.parent
RUN_FULL = gate.run_full  # the real one; GateTest replaces gate.run_full
PAGE = ('<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>demo</title></head>'
        "<body><p>{}</p></body></html>")


def full_output(failing: str = "", drop: str = "", status: dict[str, str] | None = None,
                notes: dict[str, list[str]] | None = None, extra: list[str] | None = None) -> str:
    """What `ci.checks all --report` writes: one result per check (`extra` adds further entries by name)."""
    results = []
    for name in ["ci-static", "ci-unit", "ci-e2e", "ci-site", "ci-gov", *(extra or [])]:
        if name == drop:
            continue
        bad = name == failing
        findings = [{"check": name, "rule": "suite-failed", "path": "runner/tests", "line": 0,
                     "level": "error", "message": "unittest exit 1"}] if bad else []
        results.append({
            "type": "check_result", "check": name, "status": (status or {}).get(name, "fail" if bad else "pass"),
            "errors": len(findings), "warnings": 0, "findings": findings, "notes": (notes or {}).get(name, []),
        })
    return json.dumps({"type": "check_report", "results": results})


# A test of a fixture tree that prints, as the tests of the checks do, the result of a failing example.
NESTED_FAILURE = {"type": "check_result", "check": "ci-site", "status": "fail", "errors": 1, "warnings": 0, "notes": [],
                  "findings": [{"check": "ci-site", "rule": "nested-example", "path": "app/service.json", "line": 0,
                                "level": "error", "message": "printed by a test"}]}
NESTED_TEST = """import unittest


class T(unittest.TestCase):
    def test_prints_a_failing_example(self):
        print({line!r})
        print("::error file=app/service.json::printed by a test")
"""


class TempTree(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


class PolicyTest(TempTree):
    def test_this_repository_agrees_with_its_policy(self) -> None:
        self.assertEqual([f.render() for f in policy.check(REPO)], [])
        self.assertEqual((REPO / "CLAUDE.md").read_text(encoding="utf-8").strip(), "@AGENTS.md")

    def test_policy_boundary_is_the_one_the_factory_enforces(self) -> None:
        from factory.rules import TARGET_FACTORY
        from runner.generator import APP_SCOPE
        from runner.safe_write import APP_DIR

        rules = policy.load()
        self.assertEqual(rules.scope(APP_SCOPE)["inside"], [APP_DIR + "/"])
        self.assertEqual(rules.scope("factory")["outside"], [APP_DIR + "/"])
        self.assertEqual(rules.scope("factory")["label"], TARGET_FACTORY)

    def test_scope_of_changed_paths(self) -> None:
        rules = policy.load()
        self.assertEqual(rules.scope_of(["app/index.html", "app/js/a.js"]), "app")
        self.assertEqual(rules.scope_of(["runner/cli.py", "AGENTS.md", "application/x.py"]), "factory")
        self.assertIsNone(rules.scope_of(["app/index.html", "ci/checks.py"]))
        self.assertIsNone(rules.scope_of([]))

    def test_rules_are_selected_by_scope_and_audience(self) -> None:
        rules = policy.load()
        by_id = {r["id"]: r["text"] for r in rules.rules}
        generator = rules.prompt_rules("app", "generator")
        self.assertIn(by_id["concise-ui"], generator)
        self.assertIn(by_id["scope"], generator)
        self.assertNotIn(by_id["tests"], generator)
        self.assertNotIn(by_id["on-failure"], generator)
        self.assertIn(by_id["tests"], rules.prompt_rules("factory", "reviewer"))
        self.assertIn(by_id["recurrence"], rules.prompt_rules("factory", "reviewer"))
        with self.assertRaises(policy.PolicyError):
            rules.prompt_rules("elsewhere", "generator")

    def copy_policy_files(self) -> None:
        for rel in (policy.POLICY_FILE, policy.AGENTS_FILE, policy.CLAUDE_FILE):
            self.write(rel, (REPO / rel).read_text(encoding="utf-8"))

    def test_drift_between_policy_and_entry_files_fails_ci_static(self) -> None:
        self.copy_policy_files()
        self.assertEqual(policy.check(self.root), [])
        data = json.loads((self.root / policy.POLICY_FILE).read_text(encoding="utf-8"))
        data["rules"][0]["text"] = "変更した規約"
        self.write(policy.POLICY_FILE, json.dumps(data, ensure_ascii=False))
        findings, _ = static_check.run_hygiene(self.root)
        self.assertEqual({f.rule for f in findings}, {"policy-drift"})
        self.assertEqual(policy.main(["--write", "--root", str(self.root)]), 0)
        self.assertEqual(policy.check(self.root), [])
        self.assertIn("変更した規約", (self.root / policy.AGENTS_FILE).read_text(encoding="utf-8"))

    def test_missing_or_diverging_entry_files_fail(self) -> None:
        self.copy_policy_files()
        self.write(policy.CLAUDE_FILE, "@AGENTS.md\n\n別の規約をここに書く\n")
        (self.root / policy.AGENTS_FILE).unlink()
        self.assertEqual({f.rule for f in policy.check(self.root)}, {"agents-missing", "claude-import"})
        self.write(policy.POLICY_FILE, '{"version": 1, "scopes": []}')
        self.assertEqual({f.rule for f in policy.check(self.root)}, {"policy-invalid"})

    def test_instruction_files_are_not_publishable(self) -> None:
        self.write("app/index.html", PAGE.format("ok"))
        for name in ("AGENTS.md", "docs/CLAUDE.md", ".cursorrules"):
            self.write(f"app/{name}", "rules\n")
        got = {(f.rule, f.path) for f in site_check.run(self.root)[0]}
        self.assertEqual(got, {("forbidden-file", "app/AGENTS.md"), ("forbidden-file", "app/docs/CLAUDE.md"),
                               ("forbidden-file", "app/.cursorrules")})


class GateTest(TempTree):
    def setUp(self) -> None:
        super().setUp()
        self.write("app/index.html", PAGE.format("ok"))
        full = mock.patch.object(gate, "run_full", return_value=(0, full_output()))
        self.full = full.start()
        self.addCleanup(full.stop)
        self.tools = mock.patch.object(static_check, "toolchain_problems", return_value=[])
        self.tools.start()
        self.addCleanup(self.tools.stop)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(gate._DEPTH_ENV, None)

    def factory_tree(self) -> None:
        self.write("ci/checks.py", "")
        for rel in (policy.POLICY_FILE, policy.AGENTS_FILE, policy.CLAUDE_FILE):
            self.write(rel, (REPO / rel).read_text(encoding="utf-8"))

    def test_unpublishable_candidate_fails_before_the_full_run(self) -> None:
        self.factory_tree()
        self.write("app/index.html", PAGE.format("連絡先 taro@gmail.com"))
        result = gate.run(self.root, ["app/index.html"])
        self.assertFalse(result.ok)
        self.assertTrue(any("pii-email" in f for f in result.findings))
        self.full.assert_not_called()

    def test_factory_repository_candidate_gets_the_full_check(self) -> None:
        self.factory_tree()
        result = gate.run(self.root, ["app/index.html"])
        self.full.assert_called_once_with(self.root)
        self.assertTrue(result.ok)
        self.assertEqual(result.ran, ["ci-hygiene", "ci-site", "ci-gov", "ci-static", "ci-unit", "ci-e2e", "ci-site", "ci-gov"])
        self.assertEqual(result.not_run, [])

    def test_failing_full_check_blocks_with_its_findings(self) -> None:
        self.factory_tree()
        self.full.return_value = (1, full_output(failing="ci-unit"))
        result = gate.run(self.root, ["app/index.html"])
        self.assertEqual(result.findings, ["[error] ci-unit/suite-failed runner/tests unittest exit 1",
                                           "[error] gate/full-check ci-unit は合格していません（status=fail）"])
        for code, stdout in ((1, ""), (124, ""), (1, full_output())):  # crash, timeout, failure nobody can read
            self.full.return_value = (code, stdout)
            self.assertFalse(gate.run(self.root, ["app/index.html"]).ok, (code, stdout))

    def test_exit_zero_counts_only_when_every_required_check_reports_pass(self) -> None:
        self.factory_tree()
        unproven = {
            "no output": "",
            "unreadable": "CHECK_RESULT not json\n",
            "results on standard output only": "".join(
                "CHECK_RESULT " + json.dumps(r) + "\n" for r in json.loads(full_output())["results"]),
            "not a report": json.dumps({"results": json.loads(full_output())["results"]}),
            "a check reported twice": full_output(extra=["ci-unit"]),
            "a check nobody asked for": full_output(extra=["ci-other"]),
            "one check missing": full_output(drop="ci-unit"),
            "status not pass": full_output(status={"ci-e2e": "fail"}),
            "status unknown": full_output(status={"ci-static": "skipped"}),
            "check did not run": full_output(notes={"ci-e2e": ["NOT RUN: pipeline incomplete"]}),
        }
        for label, stdout in unproven.items():
            self.full.return_value = (0, stdout)
            result = gate.run(self.root, ["app/index.html"])
            self.assertFalse(result.ok, label)
            self.assertNotIn("ci-unit", result.ran, label)

    def test_second_result_for_a_check_cannot_replace_or_hide_the_first(self) -> None:
        self.factory_tree()
        for order in (["ci-unit"], []):  # the failing entry first, then last
            results = json.loads(full_output(failing="ci-unit", extra=order))["results"]
            if not order:
                results.insert(0, dict(results[0], check="ci-unit"))
            self.full.return_value = (0, json.dumps({"type": "check_report", "results": results}))
            found = gate.run(self.root, ["app/index.html"]).findings
            self.assertIn("[error] ci-unit/suite-failed runner/tests unittest exit 1", found)
            self.assertIn("[error] gate/full-check ci-unit の結果が 2 件あります", found)

    def test_results_printed_by_the_tests_are_not_results_of_the_run(self) -> None:
        """Regression (run 99372c18b0fa): failing examples printed by unit tests were read as the candidate's."""
        line = "CHECK_RESULT " + json.dumps(NESTED_FAILURE)
        self.write("ci/tests/test_nested.py", NESTED_TEST.format(line=line))
        self.write("e2e/test_nested.py", NESTED_TEST.format(line=line))
        proc = subprocess.run(
            [sys.executable, "-m", "ci.checks", "unit", "--root", str(self.root)], cwd=REPO, capture_output=True, text=True, env=gate.child_env(str(self.root)))
        marked = [ln for ln in proc.stdout.splitlines() if "CHECK_RESULT " in ln or ln.startswith("::")]
        self.assertEqual(len(marked), 1, proc.stdout)  # the one result of ci-unit itself
        self.assertEqual(json.loads(marked[0].split(" ", 1)[1])["status"], "pass")
        self.assertIn("    | CHECK_RESULT[nested] ", proc.stdout)  # still in the log, for diagnosis

        code, report = RUN_FULL(self.root)
        results = {r["check"]: r for r in json.loads(report)["results"]}
        self.assertEqual(sorted(results), sorted(gate.REQUIRED_CHECKS))
        self.assertEqual((results["ci-unit"]["status"], results["ci-e2e"]["status"]), ("pass", "pass"))
        self.assertEqual(results["ci-unit"]["notes"][-1], "total: 1 tests in 1 suites")
        # What is left is only what is really true of this tree: it has no pipeline for the end-to-end case.
        found = gate.judge_full(code, report)
        self.assertEqual([f.split(":")[0] for f in found], ["[error] gate/not-run ci-e2e"], found)

    def test_run_without_a_report_is_a_failure(self) -> None:
        printed = "".join("CHECK_RESULT " + json.dumps(r) + "\n" for r in json.loads(full_output())["results"])
        done = subprocess.CompletedProcess([], 0, stdout=printed, stderr="")
        with mock.patch.object(gate.subprocess, "run", return_value=done) as run:
            self.assertEqual(RUN_FULL(self.root), (0, ""))  # every check printed `pass`; nothing was reported
        argv = run.call_args.args[0]
        report = Path(argv[argv.index("--report") + 1])
        self.assertNotIn(str(report.parent), json.dumps(run.call_args.kwargs["env"]))  # not handed on to the tests
        self.assertEqual(gate.judge_full(0, ""), ["[error] gate/full-check ci.checks all の結果を読めません（終了コード 0）"])

    def test_missing_tools_block_every_candidate_of_this_repository(self) -> None:
        self.factory_tree()
        static_check.toolchain_problems.return_value = [
            ("ruff-missing", "ruff 0.17.6 is not installed in this interpreter; run `python3 -m ci.bootstrap`")]
        for paths in (["app/index.html"], ["runner/cli.py"]):  # an app/-only change is no exception
            result = gate.run(self.root, paths)
            self.assertEqual(result.findings, ["[error] gate/ruff-missing ruff 0.17.6 is not installed in this "
                                               "interpreter; run `python3 -m ci.bootstrap`"], paths)
            self.assertEqual(result.ran, ["ci-hygiene", "ci-site", "ci-gov"])
        self.full.assert_not_called()

    def test_removing_a_marker_file_does_not_turn_the_full_check_off(self) -> None:
        for marker in FACTORY_MARKERS:
            with self.subTest(marker=marker):
                for other in FACTORY_MARKERS:
                    (self.root / other).unlink(missing_ok=True)
                self.write(marker, "{}" if marker.endswith(".json") else "")
                self.assertTrue(gate.is_factory_repository(self.root))
        # A clone of this repository is recognised by its history even with every marker gone.
        if subprocess.run(["git", "rev-parse", "--git-dir"], cwd=REPO, capture_output=True).returncode == 0:
            clone = self.root / "clone"
            subprocess.run(["git", "clone", "-q", "--no-checkout", str(REPO), str(clone)], check=True,
                           capture_output=True)
            self.assertFalse(any((clone / m).exists() for m in FACTORY_MARKERS))
            self.assertTrue(gate.is_factory_repository(clone))

    def test_tree_that_is_not_the_factory_gets_the_read_only_checks(self) -> None:
        static_check.toolchain_problems.return_value = [("ruff-missing", "ruff is not installed")]
        self.write("ci/x.py", "X = 1\n")  # a fixture repository, as the runner and repair tests use
        self.assertFalse(gate.is_factory_repository(self.root))
        app = gate.run(self.root, ["app/index.html"])
        self.assertTrue(app.ok)
        self.assertEqual(app.ran, ["ci-hygiene", "ci-site", "ci-gov"])  # never listed as having passed the full check
        self.assertEqual(len(app.not_run), 1)
        self.assertIn("ci.checks all", app.not_run[0])
        self.assertFalse(gate.run(self.root, ["runner/cli.py"]).ok)
        self.full.assert_not_called()

    def test_change_across_scopes_is_refused(self) -> None:
        for paths in (["app/index.html", "runner/cli.py"], []):
            result = gate.run(self.root, paths)
            self.assertTrue(any("gate/scope" in f for f in result.findings))

    def test_full_check_never_starts_inside_a_full_check(self) -> None:
        self.factory_tree()
        os.environ[gate._DEPTH_ENV] = "1"
        result = gate.run(self.root, ["app/index.html"])
        self.assertTrue(any("gate/recursive" in f for f in result.findings))
        self.full.assert_not_called()

    def test_child_gets_no_credentials_and_no_user_configuration(self) -> None:
        env = gate.child_env("/nonexistent/home", {
            "PATH": "/usr/bin", "HOME": "/Users/someone", "GH_TOKEN": "x", "GITHUB_TOKEN": "x",
            "ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "x", "CI": "true", "LANG": "C",
        })
        self.assertEqual(env, {"PATH": "/usr/bin", "LANG": "C", "HOME": "/nonexistent/home",
                               "PYTHONDONTWRITEBYTECODE": "1", gate._DEPTH_ENV: "1"})


if __name__ == "__main__":
    unittest.main()
