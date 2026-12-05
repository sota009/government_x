"""The service around the coordinator, against stand-in commands: a `gh` that
answers from canned data and records every call, and `claude` / `codex` that
must never be started. Nothing here reaches GitHub or changes launchd."""

import contextlib
import io
import json
import os
import plistlib
import stat
import sys
import time
import unittest
from unittest import mock

from factory.tests.helpers import ME, REPO, form_body, source_body
from runner.tests.helpers import TempDirMixin

from factory import cli, service
from factory.github import FlowGh, use_account

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as fh:
    fh.write(json.dumps({"args": args, "token": os.environ.get("GH_TOKEN", "")}) + "\n")
data = json.load(open(os.environ["FAKE_GH_DATA"]))
text = " ".join(args)
if args[:2] == ["auth", "token"]:
    print(data["tokens"].get(args[args.index("--user") + 1], "")); sys.exit(0 if args[-1] in data["tokens"] else 1)
if args[:2] == ["api", "user"]:
    print(data["owner_of"].get(os.environ.get("GH_TOKEN", ""), "nobody"))
elif "/merge" in text:
    print("f" * 40)
elif "PATCH" in args:
    with open(os.environ["FAKE_GH_LOG"], "a") as fh:
        fh.write(json.dumps({"args": ["stdin"], "token": "", "stdin": sys.stdin.read()}) + "\n")
elif "/compare/" in text:
    print(3)
elif "issues?state=open" in text:
    print("\n".join(json.dumps(i) for i in data["items"]))
elif "pulls?state=open" in text:
    print("\n".join(json.dumps(p) for p in data["prs"]))
elif "pulls?head=" in text:
    print("\n".join(json.dumps(p) for p in data.get("pr_list", [])))
elif "/comments" in text:
    pass
else:
    sys.exit("unexpected gh call: " + text)
'''


class CommandCase(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for name, text in (("gh", FAKE_GH), ("claude", "#!/bin/sh\nexit 97\n"), ("codex", "#!/bin/sh\nexit 97\n")):
            path = os.path.join(self.bin, name)
            with open(path, "w") as fh:
                fh.write(text.replace("#!/usr/bin/env python3", "#!" + sys.executable))
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.log = os.path.join(self.tmp, "gh.log")
        self.data = {"tokens": {ME: "token-of-o-shina", "sota009": "token-of-sota"},
                     "owner_of": {"token-of-o-shina": ME, "token-of-sota": "sota009"}, "items": [], "prs": []}
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")}
        env.update(PATH=self.bin + os.pathsep + env["PATH"], FAKE_GH_LOG=self.log,
                   FAKE_GH_DATA=os.path.join(self.tmp, "gh.json"), GH_TOKEN="token-of-sota")  # the shell's other account
        patch = mock.patch.dict(os.environ, env, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.save()

    def save(self):
        with open(os.environ["FAKE_GH_DATA"], "w") as fh:
            json.dump(self.data, fh)

    def calls(self):
        with open(self.log) as fh:
            return [json.loads(line) for line in fh]

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main([*argv, "--repo", REPO, "--state-dir", os.path.join(self.tmp, "state")])
        return code, out.getvalue() + err.getvalue()


class AccountTest(CommandCase):
    def test_every_call_uses_the_expected_account_whatever_the_shell_has(self):
        use_account(REPO, ME)
        FlowGh(REPO, ME).open_items(ME)
        self.assertEqual(self.calls()[-1]["token"], "token-of-o-shina")

    def test_stops_when_the_account_is_missing_or_is_someone_else(self):
        self.assertEqual(self.run_cli("once", "--dry-run", "--login", "nobody-here")[0], 2)
        self.data["owner_of"]["token-of-o-shina"] = "sota009"
        self.save()
        code, text = self.run_cli("once", "--dry-run")
        self.assertEqual(code, 2)
        self.assertNotIn("token-of", text)
        self.assertFalse(any("issues" in " ".join(c["args"]) for c in self.calls()))  # nothing was even read


class GhCallsTest(CommandCase):
    def test_merge_names_the_exact_head_and_listing_keeps_structure(self):
        self.data["items"] = [{"number": 7, "title": "t", "body": source_body(7), "state": "open", "url": "u",
                               "user": ME, "is_pr": False}]
        self.save()
        gh = FlowGh(REPO, ME)
        self.assertEqual(gh.open_items(ME)[0]["number"], 7)
        self.assertEqual(gh.behind_by("main", "a" * 40), 3)
        self.assertEqual(gh.merge_pr(12, "a" * 40), "f" * 40)
        listing, _, merge = (c["args"] for c in self.calls())
        self.assertIn(f"repos/{REPO}/issues?state=open&creator={ME}&per_page=100", listing)
        self.assertEqual(merge[:4], ["api", "--method", "PUT", f"repos/{REPO}/pulls/12/merge"])
        self.assertIn("sha=" + "a" * 40, merge)
        self.assertIn("merge_method=merge", merge)

    def test_form_requests_are_listed_by_label_and_edited_in_place(self):
        gh = FlowGh(REPO, ME)
        gh.open_form_items()
        gh.edit_issue(9, "@題名 true", "本文\n@someone 123\n")
        listing, edit, sent = self.calls()
        self.assertIn(f"repos/{REPO}/issues?state=open&labels=target:app,intake:request&per_page=100", listing["args"])
        self.assertIn("--paginate", listing["args"])
        self.assertEqual(edit["args"][:4], ["api", "--method", "PATCH", f"repos/{REPO}/issues/9"])
        # the title is one raw string argument and the body goes through stdin: neither is read as a file or a type
        self.assertEqual(edit["args"][-4:], ["-f", "title=@題名 true", "-F", "body=@-"])
        self.assertEqual(sent["stdin"], "本文\n@someone 123\n")

    def test_a_fork_or_another_author_cannot_occupy_a_factory_branch(self):
        fork = {"number": 50, "url": "u", "state": "open", "merged": False, "user": ME, "repo": "fork/app"}
        other = {"number": 51, "url": "u", "state": "closed", "merged": True, "user": "x", "repo": REPO}
        self.data["pr_list"] = [fork, other]
        self.save()
        gh = FlowGh(REPO, ME)
        self.assertIsNone(gh.find_pr("factory/issue-7"))
        self.data["pr_list"] += [{"number": 52, "url": "u", "state": "closed", "merged": True, "user": ME, "repo": REPO}]
        self.save()
        self.assertEqual(gh.find_pr("factory/issue-7"), {"number": 52, "url": "u", "state": "MERGED"})
        query = self.calls()[-1]["args"]
        self.assertIn(f"repos/{REPO}/pulls?head=demo:factory/issue-7&state=all&per_page=100", query)  # owner-scoped
        self.assertIn("--paginate", query)


class CliTest(CommandCase):
    def test_dry_run_pass_only_reads(self):
        self.data["items"] = [
            {"number": 7, "title": "t", "body": source_body(7), "state": "open", "url": "u", "user": ME, "is_pr": False},
            {"number": 28, "title": "[sota] 運用", "body": "Slack 通知をお願いします", "state": "open", "url": "u",
             "user": ME, "is_pr": False}]
        self.save()
        code, text = self.run_cli("once", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("issue #7 would-implement factory/issue-7", text)
        self.assertNotIn("#28", text)
        for call in self.calls():
            args = call["args"]  # reads only: token lookup, plain GET api calls, pr list
            self.assertTrue(args[:2] == ["auth", "token"] or
                            (args[0] == "api" and "--method" not in args and "-f" not in args), args)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state", "heartbeat.json")))

    def test_dry_run_shows_a_form_request_without_formatting_or_writing(self):
        form = {"number": 9, "title": "[App request]", "body": form_body(), "state": "open", "url": "u", "is_pr": False,
                "labels": ["target:app", "intake:request"]}
        self.data["items"] = [dict(form, user="sota009"), dict(form, number=10, user="mallory")]
        self.save()
        code, text = self.run_cli("once", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("issue #9 would-normalize", text)
        self.assertNotIn("#10", text)
        self.assertFalse(any("--method" in c["args"] or "comment" in c["args"] for c in self.calls()))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "state", "form-intake")))  # `claude` exits 97 if started

    def test_missing_model_cli_stops_before_any_issue_is_touched(self):
        os.remove(os.path.join(self.bin, "claude"))
        with mock.patch.dict(os.environ, {"PATH": self.bin + os.pathsep + "/usr/bin:/bin"}):
            code, text = self.run_cli("once", "--claude-bin", "claude-not-installed")
        self.assertEqual(code, 2)
        self.assertIn("claude-not-installed", text)

    def test_service_does_not_start_without_the_pinned_check_tools(self):
        missing = [("ruff-missing", "ruff 0.17.6 is not installed in this interpreter; run `python3 -m ci.bootstrap`")]
        with mock.patch.object(cli.static_check, "toolchain_problems", return_value=missing), \
                mock.patch.object(cli.sys, "platform", "darwin"), mock.patch.object(service, "install") as install:
            for command in ("once", "install"):
                code, text = self.run_cli(command)
                self.assertEqual(code, 2, command)
                self.assertIn("python3 -m ci.bootstrap", text)
                self.assertIn(".venv/bin/python -m factory", text)
            install.assert_not_called()
            self.assertEqual(self.run_cli("once", "--dry-run")[0], 0)  # reading only publishes nothing
        self.assertEqual([c for c in self.calls() if "--method" in c["args"]], [])

    def test_install_registers_the_same_arguments_as_watch(self):
        with mock.patch.object(cli.sys, "platform", "darwin"), mock.patch.object(service, "install") as install, \
                mock.patch.object(cli.static_check, "toolchain_problems", return_value=[]):
            install.return_value = "/x.plist"
            code, _ = self.run_cli("install", "--interval", "90", "--no-intake")
        self.assertEqual(code, 0)
        repo, argv, root, log_path = install.call_args.args
        self.assertEqual(argv[:6], [sys.executable, "-m", "factory", "watch", "--interval", "90"])
        self.assertEqual((repo, argv.count("--repo"), os.path.isdir(os.path.join(root, "factory"))), (REPO, 1, True))
        self.assertTrue(log_path.endswith("service.log"))


class ServiceTest(TempDirMixin, unittest.TestCase):
    def test_plist_restarts_after_a_crash_and_carries_no_token(self):
        environ = {"PATH": "/opt/bin:/usr/bin", "GH_TOKEN": "secret", "ANTHROPIC_API_KEY": "secret", "LANG": "ja_JP.UTF-8"}
        data = plistlib.loads(service.build_plist(REPO, ["python3", "-m", "factory", "watch"], "/repo", "/log", environ))
        self.assertEqual((data["KeepAlive"], data["RunAtLoad"], data["WorkingDirectory"]), (True, True, "/repo"))
        self.assertEqual(data["Label"], "x.government.factory.demo.app")
        self.assertEqual(data["EnvironmentVariables"], {"PATH": "/opt/bin:/usr/bin", "LANG": "ja_JP.UTF-8"})
        self.assertNotIn(b"secret", service.build_plist(REPO, ["x"], "/repo", "/log", environ))

    def wait(self, condition):
        deadline = time.time() + 20
        while not condition() and time.time() < deadline:
            time.sleep(0.02)
        self.assertTrue(condition())

    def test_companion_is_started_again_after_it_exits_or_crashes(self):
        marks, logs = os.path.join(self.tmp, "marks"), []
        code = "import sys; open(sys.argv[1], 'a').write('x'); sys.exit(3)"
        car = service.Sidecar("reviewer", [sys.executable, "-c", code, marks], 0.05, log=logs.append)
        car.start()
        self.wait(lambda: car.runs >= 3)
        car.close()
        car.join(10)
        self.assertFalse(car.is_alive())
        with open(marks) as fh:
            self.assertGreaterEqual(len(fh.read()), 3)
        self.assertEqual(len(logs), 1)  # the exit code is reported when it changes, not on every run

    def test_long_running_companion_is_stopped_with_the_service(self):
        car = service.Sidecar("intake", [sys.executable, "-c", "import time; time.sleep(600)"], 30, log=lambda m: None)
        car.start()
        self.wait(lambda: car.proc is not None)
        car.close()
        car.join(10)
        self.assertFalse(car.is_alive())
        self.assertIsNotNone(car.proc.poll())

    def test_companion_that_is_not_installed_yet_is_not_started(self):
        car = service.Sidecar("resilience", [sys.executable, "-c", "raise SystemExit(1)"], 0.01,
                              available=lambda: False, log=lambda m: None)
        car.start()
        time.sleep(0.2)
        car.close()
        car.join(10)
        self.assertEqual(car.runs, 0)

    def test_companions_are_the_agreed_commands(self):
        args = cli.build_parser().parse_args(["watch", "--repo", REPO])
        cars = {c.name: c for c in service.sidecars(args, "/repo", print)}
        self.assertEqual(cars["resilience"].argv[1:], ["-m", "resilience", "once", "--repo", REPO, "--login", ME])
        self.assertEqual(cars["reviewer"].argv[1:], ["-m", "reviewer", "once", "--repo", REPO, "--login", ME,
                                                     "--base", "main", "--codex-bin", "codex"])
        self.assertEqual(cars["intake"].env["INTAKE_GITHUB_REPO"], REPO)
        self.assertNotIn("INTAKE_DRY_RUN", cars["intake"].env)
        # resilience/ is started only while the package is in this checkout, whichever way that is right now
        with mock.patch.object(service.importlib.util, "find_spec", return_value=None) as find:
            self.assertFalse(cars["resilience"].available())
            find.assert_called_with("resilience")
        with mock.patch.object(service.importlib.util, "find_spec", return_value=object()):
            self.assertTrue(cars["resilience"].available())
        self.assertTrue(cars["reviewer"].available() and cars["intake"].available())
        custom = cli.build_parser().parse_args(["watch", "--repo", REPO, "--codex-bin", "/opt/codex"])
        reviewer = service.sidecars(custom, "/repo", print)[0].argv
        self.assertEqual(reviewer[reviewer.index("--codex-bin") + 1], "/opt/codex")

    def test_dry_run_reaches_every_companion(self):
        from intake.config import load_config
        from reviewer.cli import build_parser as reviewer_parser

        args = cli.build_parser().parse_args(["watch", "--repo", REPO, "--dry-run"])
        with mock.patch.dict(os.environ, {"INTAKE_DRY_RUN": ""}):
            cars = {c.name: c for c in service.sidecars(args, "/repo", print)}
        self.assertTrue(reviewer_parser().parse_args(cars["reviewer"].argv[3:]).dry_run)  # the reviewer's own flag
        self.assertEqual(cars["resilience"].argv[-1], "--dry-run")
        self.assertTrue(load_config(cars["intake"].env).dry_run)  # the form does not create issues
        live = cli.build_parser().parse_args(["watch", "--repo", REPO])
        with mock.patch.dict(os.environ, {"INTAKE_DRY_RUN": "1"}):  # left over in the shell: the service decides
            intake = {c.name: c for c in service.sidecars(live, "/repo", print)}["intake"]
        self.assertFalse(load_config(intake.env).dry_run)

    def test_companions_can_be_left_out(self):
        off = cli.build_parser().parse_args(["watch", "--repo", REPO, "--no-intake", "--no-reviewer", "--no-resilience"])
        self.assertEqual(service.sidecars(off, "/repo", print), [])
