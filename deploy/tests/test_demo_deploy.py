"""Tests for the demo deployment guards. All data here is fictional.

Run from the repository root:
    python3 -m unittest discover -s deploy/tests -p 'test_*.py'
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))

import demo_deploy as dd  # noqa: E402

SHA = "a" * 40
TEAM = "example-team.cloudflareaccess.com"
DEMO = "https://example-demo.pages.dev"
CONFIG = {
    "DEMO_DEPLOY_ENABLED": "true",
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "CF_PAGES_PROJECT": "example-demo",
    "DEMO_URL": DEMO,
    "CF_ACCESS_TEAM_DOMAIN": TEAM,
}
HOST = "example-demo.pages.dev"
LOGIN = f"https://{TEAM}/cdn-cgi/access/login/example-demo.pages.dev?kid=x"


def make_app(root: Path, files=None) -> Path:
    app = root / "app"
    for rel, text in (files or {"index.html": "<h1>demo</h1>", "css/site.css": "h1{}"}).items():
        path = app / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return app


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)


class GateTest(TempDirTest):
    def test_waits_when_nothing_is_ready(self):
        status, reasons = dd.gate({}, self.tmp / "app")
        self.assertEqual(status, "waiting")
        self.assertEqual(len(reasons), 3)

    def test_waits_without_app_even_when_configured(self):
        status, reasons = dd.gate(CONFIG, self.tmp / "app")
        self.assertEqual(status, "waiting")
        self.assertIn("index.html", reasons[0])

    def test_waits_until_switch_is_on(self):
        app = make_app(self.tmp)
        for value in ("", "false", "yes", "1"):
            status, _ = dd.gate({**CONFIG, "DEMO_DEPLOY_ENABLED": value}, app)
            self.assertEqual(status, "waiting", value)

    def test_waits_and_names_missing_variables(self):
        app = make_app(self.tmp)
        env = {**CONFIG, "DEMO_URL": "", "CF_PAGES_PROJECT": " "}
        status, reasons = dd.gate(env, app)
        self.assertEqual(status, "waiting")
        self.assertIn("CF_PAGES_PROJECT, DEMO_URL", reasons[0])

    def test_ready(self):
        self.assertEqual(dd.gate(CONFIG, make_app(self.tmp)), ("ready", []))

    def test_enabled_with_bad_values_fails_instead_of_waiting(self):
        app = make_app(self.tmp)
        bad = {
            "CLOUDFLARE_ACCOUNT_ID": "not-an-id",
            "CF_PAGES_PROJECT": "Bad_Name",
            "CF_ACCESS_TEAM_DOMAIN": "example-team.example.com",
            "DEMO_URL": "http://example-demo.pages.dev",
            "DEMO_REQUIRED_CHECK": " factory-ci",
        }
        for name, value in bad.items():
            with self.assertRaises(dd.GuardError, msg=name):
                dd.gate({**CONFIG, name: value}, app)

    def test_required_check_defaults_to_factory_ci(self):
        self.assertEqual(dd.required_check({}), "factory-ci")
        self.assertEqual(dd.required_check({"DEMO_REQUIRED_CHECK": ""}), "factory-ci")
        self.assertEqual(dd.required_check({"DEMO_REQUIRED_CHECK": "renamed-ci"}), "renamed-ci")
        self.assertNotIn("DEMO_REQUIRED_CHECK", dd.REQUIRED_VARS)

    def test_demo_url_must_be_plain_https_root(self):
        for url in (
            "https://user:pw@example-demo.pages.dev",
            "https://example-demo.pages.dev:8443",
            "https://example-demo.pages.dev/path",
            "https://example-demo.pages.dev/?q=1",
            "ftp://example-demo.pages.dev",
            "https://example-demo.pages.dev:notaport",
            "https://192.0.2.10",
            "https://[2001:db8::1]",
            "https://localhost",
            "https://bad_host.example",
            "https://-bad.example",
            "https://",
            "",
        ):
            with self.assertRaises(dd.GuardError, msg=url):
                dd.validate_demo_url(url)
        dd.validate_demo_url(DEMO + "/")
        self.assertEqual(dd.demo_host("https://Example-Demo.Pages.Dev/"), HOST)
        self.assertEqual(dd.demo_host("https://demo.example.org"), "demo.example.org")

    def test_cli_gate_waiting_exits_zero_and_reports(self):
        out_file, summary = self.tmp / "out", self.tmp / "summary"
        env = {"GITHUB_OUTPUT": str(out_file), "GITHUB_STEP_SUMMARY": str(summary)}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            code = dd.main(["gate", "--app", str(self.tmp / "app")])
        self.assertEqual(code, 0)
        self.assertEqual(out_file.read_text(), "status=waiting\n")
        self.assertIn("Nothing was deployed", summary.read_text())

    def test_cli_reports_guard_errors_with_exit_one(self):
        app = make_app(self.tmp)
        env = {**CONFIG, "DEMO_URL": "http://insecure.example"}
        with mock.patch.dict(os.environ, env, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dd.main(["gate", "--app", str(app)]), 1)


class MergeTest(unittest.TestCase):
    def pull(self, **changes):
        base = {
            "number": 12,
            "title": "Add demo page",
            "body": "Closes #5\nRefs #3, #4",
            "merged_at": "2026-12-05T05:00:00Z",
            "merge_commit_sha": SHA,
            "base": {"ref": "main"},
            "head": {"sha": "b" * 40},
        }
        return {**base, **changes}

    def test_selects_the_merged_pull(self):
        self.assertEqual(dd.select_merged_pull([self.pull()], SHA)["number"], 12)

    def test_rejects_direct_push_unmerged_or_other_base(self):
        cases = (
            [],
            [self.pull(merged_at=None)],
            [self.pull(base={"ref": "develop"})],
            [self.pull(merge_commit_sha="c" * 40)],
        )
        for pulls in cases:
            with self.assertRaises(dd.GuardError):
                dd.select_merged_pull(pulls, SHA)

    @staticmethod
    def run_(name="factory-ci", conclusion="success", status="completed", app="github-actions"):
        return {"name": name, "status": status, "conclusion": conclusion, "app": {"slug": app}}

    def test_required_check_by_name_and_issuer(self):
        runs = [self.run_(), self.run_("optional", "skipped")]
        self.assertEqual(dd.verify_checks(runs, "factory-ci", total=2), ["factory-ci (github-actions)"])

    def test_required_check_failures(self):
        ok = self.run_()
        failing = {
            "no checks": [],
            "unrelated success only": [self.run_("lint")],
            "required skipped": [self.run_(conclusion="skipped"), self.run_("lint")],
            "required neutral": [self.run_(conclusion="neutral")],
            "required failed": [self.run_(conclusion="failure")],
            "required running": [self.run_(conclusion=None, status="in_progress")],
            "same name, other issuer": [self.run_(app="some-other-app"), self.run_("lint")],
            "issuer missing": [{"name": "factory-ci", "status": "completed", "conclusion": "success"}],
            "one of two same-name runs failed": [ok, self.run_(conclusion="failure")],
            "other check failed": [ok, self.run_("lint", "failure")],
            "other check cancelled": [ok, self.run_("lint", "cancelled")],
            "other check running": [ok, self.run_("lint", None, "queued")],
        }
        for label, runs in failing.items():
            with self.subTest(label), self.assertRaises(dd.GuardError):
                dd.verify_checks(runs, "factory-ci")

    def test_incomplete_listing_is_rejected(self):
        with self.assertRaises(dd.GuardError):
            dd.verify_checks([self.run_()], "factory-ci", total=101)

    def test_cli_uses_default_check_and_honours_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "pulls.json").write_text(json.dumps([self.pull()]))
            (tmp / "checks.json").write_text(json.dumps({"check_runs": [self.run_("lint")]}))
            argv = ["verify-merge", "--sha", SHA, "--pulls", str(tmp / "pulls.json"),
                    "--checks", str(tmp / "checks.json")]
            quiet = (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()))
            with mock.patch.dict(os.environ, {}, clear=True), quiet[0], quiet[1]:
                self.assertEqual(dd.main(argv), 1)
            with mock.patch.dict(os.environ, {"DEMO_REQUIRED_CHECK": "lint"}, clear=True), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dd.main(argv), 0)

    def test_issue_references(self):
        self.assertEqual(dd.referenced_issues("Closes #5\nRefs #3, #4 and #5"), [5, 3, 4])
        self.assertEqual(dd.referenced_issues("fixes: #7"), [7])
        self.assertEqual(dd.referenced_issues("see #9 maybe"), [])
        self.assertEqual(dd.referenced_issues(None), [])

    def test_cli_writes_trace_without_pr_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "pulls.json").write_text(json.dumps([self.pull(title="SECRET TITLE")]))
            checks = {"total_count": 1, "check_runs": [self.run_()]}
            (tmp / "checks.json").write_text(json.dumps(checks))
            env = {"GITHUB_OUTPUT": str(tmp / "out"), "GITHUB_STEP_SUMMARY": str(tmp / "sum")}
            argv = ["verify-merge", "--sha", SHA, "--pulls", str(tmp / "pulls.json")]
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dd.main(argv), 0)
                self.assertIn("head_sha=" + "b" * 40, (tmp / "out").read_text())
                self.assertEqual(dd.main(argv + ["--checks", str(tmp / "checks.json")]), 0)
            summary = (tmp / "sum").read_text()
            self.assertIn("#5, #3, #4", summary)
            self.assertIn("factory-ci (github-actions)", summary)
            self.assertIn("#12", summary)
            self.assertIn(SHA, summary)
            self.assertNotIn("SECRET TITLE", summary)


class StageTest(TempDirTest):
    def test_copies_only_app_and_adds_version(self):
        app = make_app(self.tmp)
        (self.tmp / "gov").mkdir()
        (self.tmp / "gov" / "private.json").write_text("{}")
        dest = self.tmp / "site"
        dest.mkdir()
        files = dd.stage(app, dest, SHA)
        self.assertEqual(files, ["css/site.css", "index.html"])
        staged = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        self.assertEqual(staged, ["css/site.css", "demo-version.json", "index.html"])
        self.assertEqual(json.loads((dest / "demo-version.json").read_text()), {"sha": SHA})

    def rejects(self, files, expected):
        with tempfile.TemporaryDirectory(dir=self.tmp) as root:
            app = make_app(Path(root), {"index.html": "x", **files})
            with self.assertRaises(dd.GuardError) as caught:
                dd.check_static_tree(app)
        self.assertIn(expected, str(caught.exception))

    def test_rejects_dotfiles(self):
        self.rejects({".env": "TOKEN=x"}, ".env")

    def test_rejects_dot_directories(self):
        self.rejects({".git/config": "x"}, ".git")

    def test_rejects_non_static_types(self):
        for name in ("server.py", "run.sh", "data.jsonl", "key.pem", "dump.sqlite", "notes.md", "Makefile"):
            with self.subTest(name):
                self.rejects({f"sub/{name}": "x"}, name)

    def test_rejects_pages_control_files(self):
        for name in ("_worker.js", "_routes.json", "_headers", "_redirects"):
            with self.subTest(name):
                self.rejects({name: "x"}, name)
            with self.subTest(name + " nested"):
                self.rejects({f"sub/{name}": "x"}, name)
            with self.subTest(name + " as directory"):
                self.rejects({f"{name}/index.js": "x"}, name)

    def test_rejects_control_file_names_in_any_case(self):
        # Separate from the lower-case cases: some file systems fold case.
        self.rejects({"_Worker.JS": "x"}, "_Worker.JS")

    def test_rejects_reserved_version_file(self):
        self.rejects({"demo-version.json": "{}"}, "demo-version.json")

    def test_rejects_symlinks_to_files_and_directories(self):
        app = make_app(self.tmp)
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.html").write_text("private")
        (app / "leak.html").symlink_to(outside / "secret.html")
        (app / "linked").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(dd.GuardError) as caught:
            dd.check_static_tree(app)
        self.assertIn("leak.html: symlinks", str(caught.exception))
        self.assertIn("linked: symlinks", str(caught.exception))

    def test_rejects_symlinked_app_and_missing_index(self):
        real = make_app(self.tmp)
        link = self.tmp / "app-link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(dd.GuardError):
            dd.check_static_tree(link)
        with self.assertRaises(dd.GuardError):
            dd.check_static_tree(make_app(self.tmp / "other", {"page.html": "x"}))

    def test_rejects_large_files_and_too_many_files(self):
        app = make_app(self.tmp)
        with mock.patch.object(dd, "MAX_FILE_BYTES", 3), self.assertRaises(dd.GuardError):
            dd.check_static_tree(app)
        with mock.patch.object(dd, "MAX_FILES", 1), self.assertRaises(dd.GuardError):
            dd.check_static_tree(app)

    def test_nothing_is_staged_when_the_tree_is_rejected(self):
        app = make_app(self.tmp, {"index.html": "x", "server.py": "x"})
        dest = self.tmp / "site"
        dest.mkdir()
        with self.assertRaises(dd.GuardError):
            dd.stage(app, dest, SHA)
        self.assertEqual(list(dest.iterdir()), [])

    def test_requires_full_sha_and_empty_destination(self):
        app = make_app(self.tmp)
        dest = self.tmp / "site"
        dest.mkdir()
        with self.assertRaises(dd.GuardError):
            dd.stage(app, dest, "abc123")
        (dest / "old.html").write_text("old")
        with self.assertRaises(dd.GuardError):
            dd.stage(app, dest, SHA)


class ProbeTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(dd.classify(302, LOGIN, TEAM), "protected")
        self.assertEqual(dd.classify(200, "", TEAM), "public")
        self.assertEqual(dd.classify(204, "", TEAM), "public")
        # A redirect anywhere else is not proof of the team's Access.
        self.assertEqual(dd.classify(302, "https://other.cloudflareaccess.com/login", TEAM), "unknown")
        self.assertEqual(dd.classify(302, f"https://{TEAM}.evil.example/", TEAM), "unknown")
        self.assertEqual(dd.classify(302, f"http://{TEAM}/", TEAM), "unknown")
        self.assertEqual(dd.classify(301, "https://example-demo.pages.dev/index", TEAM), "unknown")
        for status in (401, 403, 404, 500, 522):
            self.assertEqual(dd.classify(status, "", TEAM), "unknown")

    def test_protected(self):
        self.assertEqual(dd.probe_protected(DEMO, TEAM, fetch=lambda url: (302, LOGIN, b"")), "protected")

    def test_public_fails_immediately_without_retry(self):
        calls = []

        def fetch(url):
            calls.append(url)
            return 200, "", b"<h1>demo</h1>"

        with self.assertRaises(dd.GuardError) as caught:
            dd.probe_protected(DEMO, TEAM, attempts=5, fetch=fetch, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        self.assertIn("NOT behind", str(caught.exception))

    def test_retries_then_succeeds(self):
        answers = [(404, "", b""), urllib.error.URLError("dns"), (302, LOGIN, b"")]
        sleeps = []

        def fetch(url):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        dd.probe_protected(DEMO, TEAM, attempts=3, fetch=fetch, sleep=sleeps.append)
        self.assertEqual(len(sleeps), 2)

    def test_unknown_fails_after_all_attempts(self):
        with self.assertRaises(dd.GuardError):
            dd.probe_protected(DEMO, TEAM, attempts=2, fetch=lambda url: (404, "", b""), sleep=lambda s: None)

    def test_rejects_non_https_targets(self):
        with self.assertRaises(dd.GuardError):
            dd.probe_protected("http://example-demo.pages.dev", TEAM, fetch=lambda url: (302, LOGIN, b""))

    def test_content_matches_sha_and_sends_service_token(self):
        seen = {}

        def fetch(url, headers):
            seen.update(url=url, headers=headers)
            return 200, "", json.dumps({"sha": SHA}).encode()

        dd.probe_content(DEMO + "/", SHA, "id.access", "fictional-secret", HOST, fetch=fetch)
        self.assertEqual(seen["url"], DEMO + "/demo-version.json")
        self.assertEqual(seen["headers"]["CF-Access-Client-Id"], "id.access")

    def test_content_failures_do_not_leak_the_secret(self):
        answers = (
            (302, LOGIN, b""),
            (200, "", b"<html>"),
            (200, "", json.dumps({"sha": "c" * 40}).encode()),
        )
        for answer in answers:
            with self.assertRaises(dd.GuardError) as caught:
                dd.probe_content(DEMO, SHA, "id.access", "fictional-secret", HOST, attempts=2,
                                 fetch=lambda url, headers: answer, sleep=lambda s: None)
            self.assertNotIn("fictional-secret", str(caught.exception))

    def test_service_token_is_never_sent_to_an_unapproved_host(self):
        calls = []

        def fetch(url, headers):
            calls.append(url)
            return 200, "", json.dumps({"sha": SHA}).encode()

        cases = (
            (DEMO, ""),
            (DEMO, "other.pages.dev"),
            (DEMO, "pages.dev"),
            (DEMO, "x.example-demo.pages.dev"),
            (DEMO, " " + HOST),
            ("https://1a2b3c4d.example-demo.pages.dev", HOST),
            ("https://example-demo.pages.dev.evil.example", HOST),
            ("http://example-demo.pages.dev", HOST),
            ("https://example-demo.pages.dev/elsewhere", HOST),
        )
        for url, allowed in cases:
            with self.subTest(url=url, allowed=allowed), self.assertRaises(dd.GuardError):
                dd.probe_content(url, SHA, "id.access", "fictional-secret", allowed, fetch=fetch)
        self.assertEqual(calls, [])

    def test_service_token_is_not_forwarded_on_redirect(self):
        calls = []

        def fetch(url, headers):
            calls.append(url)
            return 302, "https://elsewhere.example/demo-version.json", b""

        with self.assertRaises(dd.GuardError):
            dd.probe_content(DEMO, SHA, "id.access", "fictional-secret", HOST, attempts=2,
                             fetch=fetch, sleep=lambda s: None)
        self.assertEqual(set(calls), {DEMO + "/demo-version.json"})

    def test_cli_content_check_fails_closed_without_approved_host(self):
        env = {"CF_ACCESS_CLIENT_ID": "id.access", "CF_ACCESS_CLIENT_SECRET": "fictional-secret"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(dd, "http_get") as get, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(dd.main(["probe-content", "--url", DEMO, "--sha", SHA]), 1)
        get.assert_not_called()

    def test_cli_content_check_is_reported_unverified_without_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary"
            env = {"GITHUB_STEP_SUMMARY": str(summary)}
            with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dd.main(["probe-content", "--url", DEMO, "--sha", SHA]), 0)
            self.assertIn("not verified", summary.read_text())

    def test_http_get_does_not_follow_redirects(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/public":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"private page")
                else:
                    self.send_response(302)
                    self.send_header("Location", "/public")
                    self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, location, body = dd.http_get(f"http://127.0.0.1:{server.server_port}/")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((status, location, body), (302, "/public", b""))


class DeploymentUrlTest(unittest.TestCase):
    LOG = (
        "Uploading... (3/3)\n"
        "Deployment complete! Take a peek over at https://1a2b3c4d.example-demo.pages.dev\n"
    )

    def test_extracts_the_deployment_url(self):
        self.assertEqual(dd.deployment_url(self.LOG, DEMO), "https://1a2b3c4d.example-demo.pages.dev")

    def test_ignores_production_and_repeated_urls(self):
        log = self.LOG + "alias https://example-demo.pages.dev\n" + self.LOG
        self.assertEqual(dd.deployment_url(log, DEMO), "https://1a2b3c4d.example-demo.pages.dev")

    def test_custom_domain_accepts_the_single_pages_url(self):
        self.assertEqual(dd.deployment_url(self.LOG, "https://demo.example.org"),
                         "https://1a2b3c4d.example-demo.pages.dev")

    def test_fails_when_missing_ambiguous_or_foreign(self):
        for log in (
            "no url here",
            self.LOG + "https://ffff0000.example-demo.pages.dev\n",
            "https://1a2b3c4d.someone-else.pages.dev\n",
        ):
            with self.assertRaises(dd.GuardError):
                dd.deployment_url(log, DEMO)


class WorkflowTest(unittest.TestCase):
    """Text-level invariants of the workflow (no YAML dependency)."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github" / "workflows" / "deploy-demo.yml").read_text(encoding="utf-8")

    def test_triggers_are_main_push_and_manual_only(self):
        self.assertIn("branches: [main]", self.text)
        self.assertIn('- "app/**"', self.text)
        self.assertIn("workflow_dispatch:", self.text)
        for trigger in ("pull_request", "pull_request_target", "schedule:", "workflow_run", "issue_comment"):
            self.assertNotIn(trigger, self.text)

    def test_default_permissions_are_empty_and_nothing_is_writable(self):
        self.assertIn("\npermissions: {}\n", self.text)
        self.assertNotIn(": write", self.text)
        self.assertNotIn("write-all", self.text)

    def test_actions_are_pinned_to_commit_ids(self):
        uses = re.findall(r"uses:\s*(\S+)", self.text)
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"^actions/[a-z-]+@[0-9a-f]{40}$")
        self.assertRegex(self.text, r"wrangler@\d+\.\d+\.\d+ pages deploy")

    def test_deploys_only_the_staged_copy_to_a_named_project(self):
        self.assertIn('pages deploy "$RUNNER_TEMP/site"', self.text)
        self.assertIn('--project-name "$CF_PAGES_PROJECT"', self.text)
        self.assertIn("--branch main", self.text)
        self.assertNotIn("project create", self.text)
        self.assertNotIn("api.cloudflare.com", self.text)

    def test_deploy_job_waits_for_gate_and_uses_demo_environment(self):
        self.assertIn("if: needs.gate.outputs.status == 'ready'", self.text)
        self.assertIn("name: demo", self.text)
        self.assertEqual(self.text.count("environment:"), 1)

    def test_required_check_name_reaches_the_merge_verification(self):
        self.assertEqual(self.text.count("DEMO_REQUIRED_CHECK: ${{ vars.DEMO_REQUIRED_CHECK }}"), 2)

    def test_secrets_reach_only_the_steps_that_need_them(self):
        self.assertEqual(self.text.count("${{ secrets.CLOUDFLARE_API_TOKEN }}"), 1)
        self.assertEqual(self.text.count("${{ secrets.CF_ACCESS_CLIENT_SECRET }}"), 1)
        self.assertEqual(self.text.count("secrets."), 4)
        gate_job = self.text.split("\n  deploy:\n")[0]
        self.assertNotIn("secrets.", gate_job)

    def test_no_expression_is_interpolated_into_shell(self):
        in_run = False
        for line in self.text.splitlines():
            stripped = line.strip()
            if re.match(r"run:\s*[|>]?", stripped):
                in_run = stripped in ("run: |", "run: >")
                self.assertNotIn("${{", stripped)
                indent = len(line) - len(line.lstrip())
                continue
            if in_run:
                if stripped and len(line) - len(line.lstrip()) <= indent:
                    in_run = False
                else:
                    self.assertNotIn("${{", line)

    def test_order_is_stage_probe_deploy_probe(self):
        order = [
            "demo_deploy.py stage",
            "--label before-deploy",
            "pages deploy",
            "--label demo-url",
            "--label deployment-url",
            "demo_deploy.py probe-content",
        ]
        positions = [self.text.index(marker) for marker in order]
        self.assertEqual(positions, sorted(positions))

    def test_submission_files_do_not_reference_development_notes(self):
        for path in (ROOT / "deploy").rglob("*"):
            if path.is_file() and path.suffix in (".md", ".py") and "tests" not in path.parts:
                self.assertNotIn("_dev_" + "share", path.read_text(encoding="utf-8"), path)
        self.assertNotIn("_dev_" + "share", self.text)


if __name__ == "__main__":
    unittest.main()
