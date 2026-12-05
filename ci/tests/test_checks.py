"""Tests for the checks: each rule is shown to fail on a planted problem and pass when clean."""
from __future__ import annotations

import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from ci import checks, site_check, static_check, suites
from ci.common import DEV_NOTES_DIR, Finding, report

FAKE_TOKEN = "ghp_" + "Z" * 36  # fictional; assembled here so the repo scan does not see a token
GOOD_PAGE = ('<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>demo</title>'
             '<link rel="stylesheet" href="style.css"></head><body><a href="about.html">about</a>'
             '<script src="app.js"></script></body></html>')


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


def rules(findings: list[Finding], level: str = "error") -> set[str]:
    return {f.rule for f in findings if f.level == level}


class TempRepo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()


class StaticCheckTest(TempRepo):
    def test_clean_tree_passes(self) -> None:
        write(self.root, "pkg/mod.py", "def f() -> int:\n    return 1\n")
        findings, _ = static_check.run(self.root, require_tools=False)
        self.assertEqual(rules(findings), set())

    def test_syntax_error_is_reported_with_location(self) -> None:
        write(self.root, "pkg/bad.py", "def f(:\n    pass\n")
        findings, _ = static_check.run(self.root, require_tools=False)
        hit = [f for f in findings if f.rule == "py-syntax"]
        self.assertEqual([(f.path, f.line) for f in hit], [("pkg/bad.py", 1)])

    def test_other_tracks_are_not_linted_but_are_scanned_for_secrets(self) -> None:
        write(self.root, "gov/broken.py", "def f(:\n")
        write(self.root, "gov/notes.txt", f"token {FAKE_TOKEN}\n")
        findings, _ = static_check.run(self.root, require_tools=False)
        self.assertEqual(rules(findings), {"secret-github-token"})

    def test_fictional_credentials_are_allowed_only_in_tests(self) -> None:
        write(self.root, "pkg/tests/test_a.py", f"SAMPLE = '{FAKE_TOKEN}'\n")
        write(self.root, "pkg/tests/helpers.py", "def f() -> int:\n    return 'not checked by mypy'\n")
        findings, _ = static_check.run(self.root, require_tools=False)
        self.assertEqual(rules(findings), set())

    def test_reference_to_development_notes_fails(self) -> None:
        write(self.root, "README.md", f"see {DEV_NOTES_DIR}/memo.md\n")
        write(self.root, f"{DEV_NOTES_DIR}/memo.md", f"this file may name {DEV_NOTES_DIR} itself\n")
        findings, _ = static_check.run(self.root, require_tools=False)
        self.assertEqual([(f.rule, f.path) for f in findings], [("dev-notes-reference", "README.md")])

    def test_missing_or_wrong_tools_fail_and_are_never_a_pass(self) -> None:
        write(self.root, "pkg/mod.py", "x = 1\n")
        pins = static_check.pinned_tools(Path(static_check.__file__).resolve().parent)
        self.assertEqual(set(pins), {"ruff", "mypy"})
        for installed, expected in (({}, {"ruff-missing", "mypy-missing"}),
                                    ({"ruff": "0.0.1", "mypy": pins["mypy"]}, {"ruff-version"})):
            with mock.patch.object(static_check, "_installed_version", installed.get), \
                    mock.patch.dict(os.environ, {"CI": "", "GITHUB_ACTIONS": ""}):
                findings, _ = static_check.run(self.root)  # no environment setting relaxes this
            self.assertEqual(rules(findings), expected)
        # The in-process switch used by the tests above says so instead of looking like a pass.
        _, notes = static_check.run(self.root, require_tools=False)
        self.assertTrue(any(n.startswith("NOT RUN") for n in notes))

    @unittest.skipIf(static_check.toolchain_problems(),
                     "pinned ruff/mypy not installed here; the ci-static job installs and runs them")
    def test_ruff_and_mypy_catch_real_bugs(self) -> None:
        write(self.root, "pkg/mod.py", """\
            def total(n: int) -> int:
                return n + undefined_name

            def label() -> int:
                return "three"
            """)
        findings, _ = static_check.run(self.root, require_tools=True)
        self.assertEqual(rules(findings), {"ruff", "mypy"})
        self.assertTrue(all(f.path == "pkg/mod.py" and f.line for f in findings))


class WorkflowPolicyTest(unittest.TestCase):
    def lint(self, text: str) -> set[str]:
        return rules(static_check.lint_workflow(".github/workflows/x.yml", textwrap.dedent(text)))

    def test_this_repositorys_workflows_pass(self) -> None:
        root = Path(static_check.__file__).resolve().parent.parent
        for path in sorted((root / ".github" / "workflows").glob("*.y*ml")):
            findings = static_check.lint_workflow(path.name, path.read_text(encoding="utf-8"))
            self.assertEqual(rules(findings), set(), path.name)

    def test_pull_request_workflow_may_not_use_secrets_or_write(self) -> None:
        got = self.lint("""\
            on: [push, pull_request]
            permissions:
              contents: write
            jobs:
              a:
                steps:
                  - uses: actions/checkout@v4
                  - run: deploy
                    env:
                      TOKEN: ${{ secrets.DEPLOY_TOKEN }}
            """)
        self.assertEqual(got, {"workflow-pr-secrets", "workflow-pr-write", "workflow-unpinned-action"})

    def test_pull_request_workflow_needs_explicit_permissions(self) -> None:
        self.assertEqual(self.lint("on:\n  pull_request:\njobs: {}\n"), {"workflow-permissions"})

    def test_pull_request_target_may_not_reach_for_pr_code(self) -> None:
        got = self.lint("""\
            on:
              pull_request_target:
            permissions:
              contents: read
            jobs:
              a:
                steps:
                  - run: git fetch origin "${{ github.event.pull_request.head.sha }}"
            """)
        self.assertEqual(got, {"workflow-prt-untrusted-ref"})

    def test_push_only_deploy_workflow_may_use_secrets(self) -> None:
        got = self.lint("""\
            on:
              push:
                branches: [main]
            permissions: {}
            jobs:
              deploy:
                permissions:
                  contents: read
                  pull-requests: read
                steps:
                  - uses: actions/checkout@0123456789abcdef0123456789abcdef01234567 # v4
                  - run: echo "pr=${{ github.event.pull_request.number }}"
                    env:
                      TOKEN: ${{ secrets.DEPLOY_TOKEN }}
            """)
        self.assertEqual(got, set())


class SiteCheckTest(TempRepo):
    def site(self, files: dict[str, str]) -> list[Finding]:
        for rel, text in files.items():
            write(self.root, f"app/{rel}", text)
        return site_check.run(self.root)[0]

    def good(self) -> dict[str, str]:
        return {"index.html": GOOD_PAGE, "about.html": GOOD_PAGE, "style.css": "body{}", "app.js": "let a = 1;"}

    def test_no_app_directory_is_reported_as_not_run(self) -> None:
        findings, notes = site_check.run(self.root)
        self.assertEqual(findings, [])
        self.assertTrue(notes[0].startswith("NOT RUN"))

    def test_good_site_passes(self) -> None:
        self.assertEqual(self.site(self.good()), [])

    def test_api_declaration_is_checked_against_the_one_shape(self) -> None:
        good = dict(self.good(), **{"service.json": '{"version": 1, "procedures": ["move-in", "childbirth"]}'})
        self.assertEqual(self.site(good), [])
        self.assertIn("app/service.json declares the government API: move-in, childbirth", site_check.run(self.root)[1])
        for bad in ('{"version": 1, "procedures": []}', '{"version": 1, "procedures": ["move-in"], "url": "x"}',
                    '{"version": 2, "procedures": ["move-in"]}', '{"version": 1, "version": 1, "procedures": ["move-in"]}',
                    "[]", "{"):
            with self.subTest(bad=bad):
                got = self.site(dict(self.good(), **{"service.json": bad}))
                self.assertIn(("service-contract", "app/service.json"), {(f.rule, f.path) for f in got})
                self.assertEqual(checks.main(["site", "--root", str(self.root)]), 1)

    def test_broken_and_escaping_links(self) -> None:
        page = GOOD_PAGE.replace("about.html", "missing.html").replace("style.css", "../README.md")
        self.assertEqual(rules(self.site({**self.good(), "index.html": page})), {"broken-link", "link-escapes-site"})

    def test_third_party_script_and_insecure_url(self) -> None:
        page = GOOD_PAGE.replace('src="app.js"', 'src="https://cdn.example.com/x.js"').replace(
            'href="about.html"', 'href="http://example.com/"')
        self.assertEqual(rules(self.site({**self.good(), "index.html": page})),
                         {"external-script-no-sri", "insecure-url"})

    def test_missing_lang_and_title(self) -> None:
        got = self.site({"index.html": "<!doctype html><html><head><meta charset='utf-8'></head><body></body></html>"})
        self.assertEqual(rules(got), {"html-lang", "html-title"})

    def test_personal_data_and_secrets_are_not_publishable(self) -> None:
        data = "\n".join(["ssn 123-45-6789", "fake ssn 900-12-3456", "mail taro@real-domain.co.jp",
                          "mail taro@example.com", "key " + FAKE_TOKEN, "path /Users/someone/work/x",
                          "api http://localhost:8000/x"])
        got = self.site({**self.good(), "data.json": data})
        self.assertEqual(rules(got), {"pii-ssn", "pii-email", "secret-github-token", "local-path", "localhost-url"})
        self.assertEqual(sorted(f.line for f in got if f.rule in ("pii-ssn", "pii-email")), [1, 3])

    def test_forbidden_files_symlinks_and_missing_index(self) -> None:
        write(self.root, "app/.env", "A=1\n")
        write(self.root, "app/page.html", GOOD_PAGE.replace("about.html", "page.html").replace(
            '<link rel="stylesheet" href="style.css">', "").replace('<script src="app.js"></script>', ""))
        os.symlink(self.root / "app" / "page.html", self.root / "app" / "link.html")
        got = site_check.run(self.root)[0]
        self.assertEqual(rules(got), {"forbidden-file", "symlink", "index-missing"})


    def test_nothing_under_app_escapes_the_scan(self) -> None:
        for rel, text in self.good().items():
            write(self.root, f"app/{rel}", text)
        write(self.root, "app/.ENV", "A=1\n")
        write(self.root, "app/Server.PEM", "x\n")
        write(self.root, "app/notes.bin", "token " + FAKE_TOKEN + "\n")
        write(self.root, "app/tests/sample.txt", "token " + FAKE_TOKEN + "\n")
        (self.root / "app" / "logo.png").write_bytes(b"\x89PNG\x00\x00" + FAKE_TOKEN.encode() + b"\x00")
        (self.root / "app" / "blob.json").write_bytes(b"{\x00}")
        (self.root / "app" / "ok.png").write_bytes(b"\x89PNG\x00\x00")
        got = {(f.rule, f.path) for f in site_check.run(self.root)[0]}
        self.assertEqual(got, {
            ("forbidden-file", "app/.ENV"), ("forbidden-file", "app/Server.PEM"),
            ("unknown-file-type", "app/notes.bin"), ("secret-github-token", "app/tests/sample.txt"),
            ("secret-github-token", "app/logo.png"), ("not-text", "app/blob.json")})


class SuiteRunnerTest(TempRepo):
    PASSING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"
    FAILING = "import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1, 2)\n"
    SKIPPING = ("import unittest\n\n@unittest.skip('not yet')\nclass T(unittest.TestCase):\n"
                "    def test_later(self):\n        pass\n")

    def setUp(self) -> None:
        super().setUp()
        import contextlib
        import io

        quiet = contextlib.redirect_stdout(io.StringIO())  # the runner echoes each suite's output
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_noisy_test_output_is_not_mistaken_for_the_summary(self) -> None:
        write(self.root, "runner/tests/test_a.py", self.PASSING.replace(
            "self.assertTrue(True)", "print('Ran 7 tests in 0.1s'); print('FAIL: test_x (m.T)')"))
        findings, notes = suites.run_unit(self.root)
        self.assertEqual(findings, [])
        self.assertIn("runner/tests: 1 tests", notes)

    def test_passing_suite_can_import_its_component(self) -> None:
        write(self.root, "intake/__init__.py", "VALUE = 3\n")
        write(self.root, "intake/tests/test_a.py",
              "import unittest\nimport intake\n\nclass T(unittest.TestCase):\n"
              "    def test_ok(self):\n        self.assertEqual(intake.VALUE, 3)\n")
        findings, notes = suites.run_unit(self.root)
        self.assertEqual(findings, [])
        self.assertIn("intake/tests: 1 tests", notes)

    def test_failure_names_the_failing_test(self) -> None:
        write(self.root, "runner/tests/test_a.py", self.FAILING)
        findings, _ = suites.run_unit(self.root)
        self.assertEqual(rules(findings), {"suite-failed"})
        self.assertIn("test_bad", findings[0].message)

    def test_empty_suite_and_component_without_tests_fail(self) -> None:
        write(self.root, "runner/tests/helpers.py", "x = 1\n")
        write(self.root, "deploy/tool.py", "x = 1\n")
        findings, _ = suites.run_unit(self.root)
        self.assertEqual({(f.rule, f.path) for f in findings},
                         {("suite-empty", "runner/tests"), ("tests-missing", "deploy")})

    def test_other_tracks_suites_are_not_run_here(self) -> None:
        write(self.root, "gov/tests/test_a.py", self.FAILING)
        write(self.root, "ci/tests/test_a.py", self.PASSING)
        self.assertEqual(suites.discover_test_dirs(self.root), ["ci/tests"])

    def test_e2e_skip_is_allowed_only_while_pipeline_is_incomplete(self) -> None:
        write(self.root, "e2e/test_a.py", self.SKIPPING)
        findings, notes = suites.run_e2e(self.root)
        self.assertEqual(findings, [])
        self.assertTrue(any(n.startswith("NOT RUN") for n in notes))
        (self.root / "intake").mkdir()
        (self.root / "runner").mkdir()
        findings, _ = suites.run_e2e(self.root)
        self.assertEqual(rules(findings), {"e2e-skipped"})

    def test_e2e_runs_and_fails_or_passes_once_pipeline_exists(self) -> None:
        (self.root / "intake").mkdir()
        (self.root / "runner").mkdir()
        write(self.root, "e2e/test_a.py", self.PASSING)
        self.assertEqual(suites.run_e2e(self.root)[0], [])
        write(self.root, "e2e/test_a.py", self.FAILING)
        self.assertEqual(rules(suites.run_e2e(self.root)[0]), {"suite-failed"})

    def test_missing_e2e_directory_fails(self) -> None:
        self.assertEqual(rules(suites.run_e2e(self.root)[0]), {"e2e-missing"})


class ReportTest(TempRepo):
    def test_exit_codes_and_machine_readable_line(self) -> None:
        import contextlib
        import io
        import json

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ok = report("ci-x", [Finding("ci-x", "r", "m", level="warning")])
            bad = report("ci-x", [Finding("ci-x", "r", "m", "a.py", 3)])
        self.assertEqual((ok, bad), (0, 1))
        lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("CHECK_RESULT ")]
        results = [json.loads(ln.split(" ", 1)[1]) for ln in lines]
        self.assertEqual([r["status"] for r in results], ["pass", "fail"])
        self.assertEqual(results[1]["findings"][0]["path"], "a.py")

    def test_quoted_output_holds_no_result_line_and_no_annotation(self) -> None:
        from ci.common import quote_output

        quoted = quote_output('CHECK_RESULT {"check":"ci-site"}\n::error::x\nlog CHECK_RESULT {}\nplain')
        self.assertEqual(quoted.splitlines(), ['    | CHECK_RESULT[nested] {"check":"ci-site"}', "    | ::error::x",
                                               "    | log CHECK_RESULT[nested] {}", "    | plain"])

    def test_report_file_lists_each_check_of_the_run_once(self) -> None:
        import contextlib
        import io
        import json

        write(self.root, "app/index.html", "<!doctype html><html><head></head></html>")
        out = self.root.parent / (self.root.name + "-report.json")
        self.addCleanup(lambda: out.unlink(missing_ok=True))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = checks.main(["app", "--root", str(self.root), "--report", str(out)])
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(data["type"], "check_report")
        self.assertEqual([r["check"] for r in data["results"]], ["ci-hygiene", "ci-site", "ci-gov"])
        printed = [json.loads(ln.split(" ", 1)[1]) for ln in buf.getvalue().splitlines() if ln.startswith("CHECK_RESULT ")]
        self.assertEqual(data["results"], printed)
        self.assertEqual(code, max(r["status"] == "fail" for r in data["results"]))

    def test_cli_runs_one_check_against_a_root(self) -> None:
        import contextlib
        import io

        write(self.root, "app/index.html", "<!doctype html><html><head></head></html>")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(checks.main(["site", "--root", str(self.root)]), 1)


if __name__ == "__main__":
    unittest.main()
