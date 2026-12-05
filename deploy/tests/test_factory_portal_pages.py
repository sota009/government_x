"""Tests for the factory portal's Pages deployment. All data here is fictional.

Run from the repository root:
    python3 -m unittest discover -s deploy/tests -p 'test_*.py'

Nothing here reaches GitHub or Cloudflare: `Cloud` imitates two Pages projects
behind Access (login redirect, service tokens, the .html redirects of Pages)
and `wrangler` is a function that copies the site into it.
"""
import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "deploy"), str(ROOT)]

import factory_portal_pages as fp  # noqa: E402
import release as rl  # noqa: E402

TEAM = "example-team.cloudflareaccess.com"
REPO = "example-org/example-repo"
SHA1, SHA2 = "1" * 40, "2" * 40
HOSTS = {name: f"{project}.pages.dev" for name, project in fp.EXPECTED_PROJECT.items()}
URLS = {name: f"https://{host}" for name, host in HOSTS.items()}
SHARED = {"CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef", "CF_ACCESS_TEAM_DOMAIN": TEAM,
          "DEV_PAGES_PROJECT": "example-app-dev", "DEV_URL": "https://app-dev.example.org",
          "PROD_PAGES_PROJECT": "example-app", "PROD_URL": "https://app.example.org"}
PEER = {fp.DEV: fp.PRODUCTION, fp.PRODUCTION: fp.DEV}
SITE = {
    "index.html": '<link rel="stylesheet" href="static/portal.css"><script src="/static/portal.js"></script>'
                  '<a href="/dashboard/">m</a><a href="https://github.com/example">f</a>'
                  '<form><textarea name="text"></textarea><button type="submit">s</button></form>',
    "404.html": "<p>not found</p>",
    "static/portal.css": "body{}",
    "static/portal.js": "fetch('/capabilities/catalog.json')",
    "capabilities/catalog.json": "{}",
    "dashboard/index.html": '<script src="dashboard-app.js"></script><img src="data:image/png;base64,AA==">',
    "dashboard/dashboard-app.js": "fetch('sample-log.jsonl')",
    "dashboard/sample-log.jsonl": '{"n":1}\n',
}


def env_of(name: str, **changes: str) -> dict:
    """What the workflow passes to a job of one Environment."""
    return {**SHARED, "FACTORY_PAGES_PROJECT": fp.EXPECTED_PROJECT[name], "FACTORY_PAGES_URL": URLS[name],
            "CLOUDFLARE_API_TOKEN": f"api-{name}", "CF_ACCESS_CLIENT_ID": f"id-{name}",
            "CF_ACCESS_CLIENT_SECRET": f"secret-{name}", **changes}


def builder_of(files: dict):
    def builder(root: Path, dest: Path) -> None:
        for rel, text in files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text, encoding="utf-8")
    return builder


class Cloud:
    """Two Pages projects behind Access, their uploads and every request made."""

    def __init__(self) -> None:
        self.content: dict[str, dict[str, bytes]] = {host: {} for host in HOSTS.values()}
        self.uploads: list[str] = []
        self.requests: list[tuple[str, bool]] = []
        self.public: set[str] = set()
        self.redirects: dict[str, str] = {}
        self.after_upload = lambda host: None

    def wrangler(self, target, site: Path, sha: str, env) -> str:
        host = urllib.parse.urlsplit(target.url).hostname
        self.content[host] = {path.relative_to(site).as_posix(): path.read_bytes()
                              for path in site.rglob("*") if path.is_file()}
        self.uploads.append(target.project)
        self.after_upload(host)
        return f"Deployment complete! Take a peek over at https://abc123.{target.project}.pages.dev\n"

    def fetch(self, url: str, headers=None, timeout: float = 15.0):
        link = urllib.parse.urlsplit(url)
        host, path = link.hostname, link.path or "/"
        sent = dict(headers or {})
        self.requests.append((host, "CF-Access-Client-Secret" in sent))
        name = next((n for n, h in HOSTS.items() if h == host), None)
        allowed = name is not None and sent.get("CF-Access-Client-Id") == f"id-{name}" \
            and sent.get("CF-Access-Client-Secret") == f"secret-{name}"
        if host not in self.public and not allowed:
            return 302, f"https://{TEAM}/cdn-cgi/access/login/{host}", b""
        if path in self.redirects:
            return 302, self.redirects[path], b""
        files = self.content.get(host, {})
        if path.endswith("/index.html"):
            return 308, path[: -len("index.html")], b""
        if path.endswith(".html"):
            return 308, path[: -len(".html")], b""
        rel = path.lstrip("/")
        for candidate in ([rel + "index.html"] if path.endswith("/") else [rel, rel + ".html"]):
            if candidate in files:
                return 200, "", files[candidate]
        return 404, "", files.get("404.html", b"")


class Portal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cloud = Cloud()
        self.sleeps: list[float] = []

    def build(self, files: dict | None = None, sha: str = SHA1, name: str = "site") -> tuple[Path, dict]:
        site = self.tmp / name
        return site, fp.build_site(self.tmp, site, sha, builder_of(SITE if files is None else files))

    def deploy(self, name: str, site: Path, info: dict, verdict=None, **changes) -> dict:
        return fp.deploy(env_of(name, **changes), name, site, info["sha"], info["digest"], URLS[PEER[name]],
                         verdict, wrangler=self.cloud.wrangler, fetch=self.cloud.fetch, sleep=self.sleeps.append)

    def release(self, site: Path, info: dict) -> tuple[dict, dict]:
        dev = self.deploy(fp.DEV, site, info)
        return dev, self.deploy(fp.PRODUCTION, site, info, dev)


class PipelineTest(Portal):
    def test_dev_then_production_serve_the_same_built_bytes(self) -> None:
        site, info = self.build()
        dev, production = self.release(site, info)
        for result in (dev, production):
            self.assertTrue(result["verified"], result["failures"])
            self.assertEqual((result["sha"], result["digest"], result["files"]), (SHA1, info["digest"], len(SITE)))
            self.assertTrue(result["uploaded"])
        self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV], fp.EXPECTED_PROJECT[fp.PRODUCTION]])
        self.assertEqual(self.cloud.content[HOSTS[fp.DEV]], self.cloud.content[HOSTS[fp.PRODUCTION]])
        served = self.cloud.content[HOSTS[fp.PRODUCTION]]
        self.assertEqual(served["index.html"], SITE["index.html"].encode())
        self.assertEqual(json.loads(served[fp.VERSION_FILE]), {"sha": SHA1, "build": info["build"]})

    def test_a_repeated_run_uploads_nothing(self) -> None:
        site, info = self.build()
        self.release(site, info)
        dev, production = self.release(site, info)
        self.assertEqual(len(self.cloud.uploads), 2)
        self.assertEqual([dev["uploaded"], production["uploaded"], dev["verified"], production["verified"]],
                         [False, False, True, True])

    def test_a_new_commit_replaces_both_environments(self) -> None:
        self.release(*self.build())
        site, info = self.build(sha=SHA2, name="site2")
        dev, production = self.release(site, info)
        self.assertTrue(dev["uploaded"] and production["uploaded"] and production["verified"])
        self.assertEqual(json.loads(self.cloud.content[HOSTS[fp.PRODUCTION]][fp.VERSION_FILE])["sha"], SHA2)

    def test_dev_that_serves_other_bytes_stops_production(self) -> None:
        site, info = self.build()

        def corrupt(host: str) -> None:
            self.cloud.content[host]["dashboard/dashboard-app.js"] = b"changed on the way"
        self.cloud.after_upload = corrupt
        dev = self.deploy(fp.DEV, site, info)
        self.assertFalse(dev["verified"])
        self.assertEqual([item["path"] for item in dev["failures"]], ["/dashboard/dashboard-app.js"])
        with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
            self.deploy(fp.PRODUCTION, site, info, dev)
        self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV]])

    def test_a_missing_page_or_asset_on_the_site_fails(self) -> None:
        for rel, path in (("dashboard/index.html", "/dashboard/"), ("static/portal.css", "/static/portal.css")):
            with self.subTest(rel):
                self.cloud = Cloud()
                self.cloud.after_upload = lambda host, rel=rel: self.cloud.content[host].pop(rel)
                site, info = self.build(name=rel.replace("/", "-"))
                dev = self.deploy(fp.DEV, site, info)
                self.assertFalse(dev["verified"])
                self.assertIn(path, [item["path"] for item in dev["failures"]])

    def test_production_needs_devs_verdict_for_exactly_this_artifact(self) -> None:
        site, info = self.build()
        dev = self.deploy(fp.DEV, site, info)
        bad = [None, {}, {**dev, "verified": False}, {**dev, "sha": SHA2}, {**dev, "digest": "0" * 64},
               {**dev, "build": "0" * 64}, {**dev, "files": dev["files"] - 1}, {**dev, "environment": fp.PRODUCTION},
               {**dev, "url": "https://elsewhere.example.org"}, {**dev, "failures": [{"path": "/"}]}]
        for verdict in bad:
            with self.subTest(verdict=verdict), self.assertRaises(rl.GuardError):
                self.deploy(fp.PRODUCTION, site, info, verdict)
        self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV]])

    def test_a_changed_artifact_is_not_deployed(self) -> None:
        site, info = self.build()
        (site / "index.html").write_text("something else", encoding="utf-8")
        with self.assertRaisesRegex(rl.GuardError, "digest mismatch"):
            self.deploy(fp.DEV, site, info)
        with self.assertRaisesRegex(rl.GuardError, "different commit"):
            fp.read_site(*self.build(name="other")[:1], SHA2, self.build(name="third")[1]["digest"])
        self.assertEqual(self.cloud.uploads, [])

    def test_a_public_site_is_never_uploaded_to(self) -> None:
        site, info = self.build()
        self.cloud.public.add(HOSTS[fp.DEV])
        for content in ({}, {"index.html": b"public"}):
            self.cloud.content[HOSTS[fp.DEV]] = content
            with self.assertRaisesRegex(rl.GuardError, "NOT behind" if content else "could not confirm"):
                self.deploy(fp.DEV, site, info)
        self.assertEqual(self.cloud.uploads, [])

    def test_the_service_token_only_goes_to_the_environments_own_host(self) -> None:
        site, info = self.build()
        self.cloud.redirects["/static/portal.js"] = "https://collector.example.net/static/portal.js"
        dev = self.deploy(fp.DEV, site, info)
        self.assertEqual([item["path"] for item in dev["failures"]], ["/static/portal.js"])
        self.assertIn("another host", dev["failures"][0]["detail"])
        self.assertEqual({host for host, with_token in self.cloud.requests if with_token}, {HOSTS[fp.DEV]})
        self.assertNotIn("collector.example.net", {host for host, _ in self.cloud.requests})

    def test_settings_are_checked_before_anything_is_uploaded(self) -> None:
        site, info = self.build()
        cases = {
            "must be 'government-x-factory-dev'": {"FACTORY_PAGES_PROJECT": "some-other-project"},
            "application release": {"FACTORY_PAGES_PROJECT": "example-app-dev"},
            "must be https://government-x-factory-dev.pages.dev": {"FACTORY_PAGES_URL": "https://app.example.org"},
            "not another host": {"FACTORY_PAGES_URL": URLS[fp.PRODUCTION]},
            "(the normal host": {"FACTORY_PAGES_URL": f"https://preview.{HOSTS[fp.DEV]}"},
            "application's site": {"DEV_URL": f"https://{HOSTS[fp.DEV]}/"},
            "site root": {"FACTORY_PAGES_URL": URLS[fp.DEV] + "/dashboard/"},
            "secrets not set": {"CF_ACCESS_CLIENT_SECRET": ""},
            "CLOUDFLARE_API_TOKEN": {"CLOUDFLARE_API_TOKEN": ""},
            "variables not set": {"FACTORY_PAGES_URL": ""},
            "CLOUDFLARE_ACCOUNT_ID": {"CLOUDFLARE_ACCOUNT_ID": "not-an-id"},
        }
        for message, changes in cases.items():
            with self.subTest(message), self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                self.deploy(fp.DEV, site, info, **changes)
        with self.assertRaisesRegex(rl.GuardError, "application release"):
            self.deploy(fp.DEV, site, info, DEV_PAGES_PROJECT=fp.EXPECTED_PROJECT[fp.DEV])
        for peer in ("", URLS[fp.DEV], "https://app.example.org", "https://collector.example.net"):
            with self.subTest(peer=peer), self.assertRaisesRegex(rl.GuardError, "factory-production"):
                fp.deploy(env_of(fp.DEV), fp.DEV, site, SHA1, info["digest"], peer, wrangler=self.cloud.wrangler,
                          fetch=self.cloud.fetch, sleep=self.sleeps.append)
        self.assertEqual((self.cloud.uploads, self.cloud.requests), ([], []))


class SettingsTest(Portal):
    def check(self, name: str, event: str = "schedule", **changes) -> dict:
        return fp.settings(env_of(name, **changes), name, event, fetch=self.cloud.fetch)

    def test_unset_variables_wait_on_automatic_runs_and_fail_on_request(self) -> None:
        for changes in ({"FACTORY_PAGES_PROJECT": ""}, {"FACTORY_PAGES_URL": " "},
                        {"FACTORY_PAGES_PROJECT": "", "FACTORY_PAGES_URL": "", "CLOUDFLARE_API_TOKEN": ""}):
            for event in rl.AUTOMATIC_EVENTS:
                self.assertEqual(self.check(fp.DEV, event, **changes)["state"], "waiting")
            with self.assertRaisesRegex(rl.GuardError, "not possible yet"):
                self.check(fp.DEV, "workflow_dispatch", **changes)
        self.assertEqual(self.cloud.requests, [])

    def test_invalid_settings_fail_even_on_automatic_runs(self) -> None:
        for changes in ({"FACTORY_PAGES_PROJECT": "example-app"}, {"FACTORY_PAGES_URL": "http://" + HOSTS[fp.DEV]},
                        {"FACTORY_PAGES_URL": "https://collector.example.net"},
                        {"FACTORY_PAGES_URL": URLS[fp.PRODUCTION]}, {"PROD_URL": URLS[fp.DEV]},
                        {"CF_ACCESS_CLIENT_ID": ""}, {"CF_ACCESS_TEAM_DOMAIN": "example.org"}):
            with self.subTest(changes=changes), self.assertRaises(rl.GuardError):
                self.check(fp.DEV, **changes)
        with self.assertRaisesRegex(rl.GuardError, "must be 'government-x-factory-prod'"):
            self.check(fp.PRODUCTION, FACTORY_PAGES_PROJECT=fp.EXPECTED_PROJECT[fp.DEV])
        self.assertEqual(self.cloud.requests, [], "no request, with or without a token, before the settings are valid")

    def test_ready_reports_what_the_environment_serves(self) -> None:
        self.assertEqual(self.check(fp.PRODUCTION),
                         {"state": "ready", "reasons": [], "url": URLS[fp.PRODUCTION], "sha": "", "build": ""})
        site, info = self.build()
        self.release(site, info)
        result = self.check(fp.PRODUCTION)
        self.assertEqual((result["sha"], result["build"]), (SHA1, info["build"]))


class FakeRepo:
    def __init__(self, head: str, conclusion: str = "success") -> None:
        self.head, self.conclusion, self.paths = head, conclusion, []

    def api(self, path: str):
        self.paths.append(path)
        if path == "branches/main":
            return {"commit": {"sha": self.head}}
        return {"total_count": 1, "check_runs": [{"name": "factory-ci", "status": "completed",
                                                   "conclusion": self.conclusion, "app": {"slug": "github-actions"}}]}


class PlanTest(Portal):
    def setUp(self) -> None:
        super().setUp()
        (self.tmp / "factory_portal").mkdir()
        (self.tmp / "factory_portal" / "__main__.py").write_text("", encoding="utf-8")
        self.form = self.tmp / fp.ISSUE_FORM
        self.form.parent.mkdir(parents=True)
        self.form.write_text("name: request\n", encoding="utf-8")

    def plan(self, event: str = "schedule", repo: FakeRepo | None = None, **changes) -> tuple[str, list[str]]:
        env = {**SHARED, "SHA": SHA1, "REPO": REPO, **changes}
        return fp.plan(env, event, self.tmp, repo or FakeRepo(SHA1))

    def test_green_head_of_main_is_deployed(self) -> None:
        for event in ("schedule", "workflow_dispatch"):
            self.assertEqual(self.plan(event), ("deploy", []))
        trigger = {"TRIGGER_PATH": rl.CI_WORKFLOW, "TRIGGER_CONCLUSION": "success", "TRIGGER_EVENT": "push",
                   "TRIGGER_BRANCH": "main", "TRIGGER_REPOSITORY": REPO, "TRIGGER_SHA": SHA1}
        self.assertEqual(self.plan("workflow_run", **trigger), ("deploy", []))
        for name, value in (("TRIGGER_CONCLUSION", "failure"), ("TRIGGER_EVENT", "pull_request"),
                            ("TRIGGER_REPOSITORY", "fork/example-repo"), ("TRIGGER_SHA", SHA2),
                            ("TRIGGER_PATH", ".github/workflows/other.yml")):
            self.assertEqual(self.plan("workflow_run", **{**trigger, name: value})[0], "skipped")

    def test_only_the_current_green_head_is_deployed(self) -> None:
        self.assertEqual(self.plan(repo=FakeRepo(SHA2))[0], "skipped")
        self.assertEqual(self.plan(repo=FakeRepo(SHA1, "failure"))[0], "skipped")
        with self.assertRaisesRegex(rl.GuardError, "CI on"):
            self.plan("workflow_dispatch", repo=FakeRepo(SHA1, "failure"))
        with self.assertRaises(rl.GuardError):
            self.plan("push")

    def test_waits_until_the_portal_and_the_shared_variables_exist(self) -> None:
        repo = FakeRepo(SHA1)
        self.assertEqual(self.plan(repo=repo, CLOUDFLARE_ACCOUNT_ID="")[0], "waiting")
        self.form.unlink()
        mode, reasons = self.plan(repo=repo)
        self.assertEqual((mode, len(reasons)), ("waiting", 1))
        self.assertIn(fp.ISSUE_FORM, reasons[0])
        (self.tmp / "factory_portal" / "__main__.py").unlink()
        mode, reasons = self.plan(repo=repo)
        self.assertEqual((mode, len(reasons), repo.paths), ("waiting", 2, []))
        with self.assertRaisesRegex(rl.GuardError, "not possible yet"):
            self.plan("workflow_dispatch")


class BuildTest(Portal):
    def test_the_real_build_command_runs_without_credentials(self) -> None:
        package = self.tmp / "factory_portal"
        package.mkdir()
        (package / "__main__.py").write_text(
            "import os, sys\nfrom pathlib import Path\n"
            "assert sys.argv[1:3] + sys.argv[4:] == ['build', '--out', '--require-issue-form'], sys.argv\n"
            "leaked = [k for k in os.environ if 'TOKEN' in k or k.startswith('CF_')]\n"
            "assert not leaked, leaked\n"
            "out = Path(sys.argv[3])\n(out / 'dashboard').mkdir(parents=True)\n"
            "(out / 'index.html').write_text(" + repr(SITE["index.html"]) + ")\n"
            "(out / 'static').mkdir()\n(out / 'static' / 'portal.css').write_text('')\n"
            "(out / 'static' / 'portal.js').write_text('')\n"
            "(out / 'dashboard' / 'index.html').write_text('monitoring')\n",
            encoding="utf-8")
        with mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "api", "CF_ACCESS_CLIENT_SECRET": "secret",
                                          "GH_TOKEN": "gh"}), contextlib.redirect_stdout(io.StringIO()):
            info = fp.build_site(self.tmp, self.tmp / "out", SHA1)
            self.assertEqual(info["files"], 4)
            (package / "__main__.py").write_text("raise SystemExit('boom')", encoding="utf-8")
            with self.assertRaisesRegex(rl.GuardError, "build failed"):
                fp.build_site(self.tmp, self.tmp / "out2", SHA1)

    def test_the_build_is_identified_by_its_bytes(self) -> None:
        first, again = self.build(name="a")[1], self.build(name="b")[1]
        self.assertEqual((first["build"], first["digest"]), (again["build"], again["digest"]))
        other_commit = self.build(sha=SHA2, name="c")[1]
        self.assertEqual(other_commit["build"], first["build"])
        self.assertNotEqual(other_commit["digest"], first["digest"])
        changed = self.build({**SITE, "static/portal.css": "body{color:red}"}, name="d")[1]
        self.assertNotEqual(changed["build"], first["build"])

    def test_builds_that_cannot_be_deployed_are_refused(self) -> None:
        cases = {
            "page /dashboard/ is required": {k: v for k, v in SITE.items() if k != "dashboard/index.html"},
            "page / is required": {k: v for k, v in SITE.items() if k != "index.html"},
            "loads static/portal.css": {k: v for k, v in SITE.items() if k != "static/portal.css"},
            "loads dashboard-app.js": {k: v for k, v in SITE.items() if k != "dashboard/dashboard-app.js"},
            "no <form>": {**SITE, "index.html": SITE["index.html"].replace("form>", "div>")},
            "no <textarea> the visitor": {**SITE, "index.html": SITE["index.html"].replace(
                '<textarea name="text">', '<textarea hidden>')},
            "no submit button": {**SITE, "index.html": SITE["index.html"].replace('type="submit"', 'type="button"')},
            "no link to /dashboard/": {**SITE, "index.html": SITE["index.html"].replace('href="/dashboard/"', "")},
            "_headers: dotfile, Pages control file": {**SITE, "_headers": "/*\n  X: y"},
            "_worker.js": {**SITE, "_worker.js": "export default {}"},
            "reserved name": {**SITE, fp.VERSION_FILE: "{}"},
            ".env: dotfile": {**SITE, ".env": "A=b"},
            "name must use only": {**SITE, "static/a b.js": ""},
            "larger than": {**SITE, "static/big.js": "x" * (fp.MAX_FILE_BYTES + 1)},
        }
        for number, (message, files) in enumerate(cases.items()):
            with self.subTest(message), self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                self.build(files, name=f"bad{number}")
        with self.assertRaisesRegex(rl.GuardError, "must be empty"):
            self.build(name="bad0")

    def test_page_paths(self) -> None:
        self.assertEqual([fp.page_path(rel) for rel in ("index.html", "dashboard/index.html", "static/a.js")],
                         ["/", "/dashboard/", "/static/a.js"])


class IndependenceTest(unittest.TestCase):
    """The portal can never be mistaken for the application release, or the other way round."""

    workflow = (ROOT / ".github/workflows/factory-portal.yml").read_text(encoding="utf-8")
    app_workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    def jobs(self) -> dict[str, str]:
        body = self.workflow.split("\njobs:\n", 1)[1]
        parts = re.split(r"(?m)^  ([a-z-]+):\n", body)
        return dict(zip(parts[1::2], parts[2::2]))

    def test_the_application_release_reads_only_its_own_production_environment(self) -> None:
        repo = FakeRepo(SHA1)
        repo.api = lambda path: repo.paths.append(path) or []  # type: ignore[method-assign]
        self.assertIsNone(rl.last_production_sha(repo))
        self.assertEqual(repo.paths, ["deployments?environment=production&per_page=100&page=1"])
        self.assertFalse({fp.DEV, fp.PRODUCTION} & {rl.DEV, rl.PRODUCTION})
        self.assertNotEqual(fp.VERSION_FILE, rl.VERSION_FILE)
        self.assertFalse(set(fp.EXPECTED_PROJECT.values()) & {"", SHARED["DEV_PAGES_PROJECT"]})

    def test_environments_names_and_groups_are_the_portals_own(self) -> None:
        jobs = self.jobs()
        self.assertEqual(list(jobs), ["plan", "dev-settings", "production-settings", "build", "dev", "production"])
        names = {job: re.findall(r"(?m)^    environment:\n      name: (\S+)\n", text) for job, text in jobs.items()}
        self.assertEqual(names, {"plan": [], "build": [], "dev-settings": [fp.DEV], "dev": [fp.DEV],
                                 "production-settings": [fp.PRODUCTION], "production": [fp.PRODUCTION]})
        for job in ("dev-settings", "production-settings"):
            self.assertIn("      deployment: false\n", jobs[job])
        for job in ("plan", "build"):
            self.assertNotIn("secrets.", jobs[job])
        group = re.search(r"(?m)^concurrency:\n  group: (\S+)\n  cancel-in-progress: false$", self.workflow)
        self.assertEqual(group and group.group(1), "factory-portal")
        self.assertNotIn("group: factory-portal", self.app_workflow)
        ours = set(re.findall(r"(?m)^\s+name: (\S+)\n\s+path:", self.workflow))
        theirs = set(re.findall(r"(?m)^\s+name: (\S+)\n\s+path:", self.app_workflow))
        self.assertTrue(ours and all(name.startswith("factory-portal-") for name in ours) and not ours & theirs)
        self.assertNotIn("factory_portal", self.app_workflow)

    def test_actions_are_the_pinned_ones_of_the_application_release(self) -> None:
        pinned = set(re.findall(r"uses: (\S+@[0-9a-f]{40})", self.app_workflow))
        used = set(re.findall(r"uses: (\S+)", self.workflow))
        self.assertTrue(used and used <= pinned, used - pinned)

    def test_production_only_follows_a_verified_dev(self) -> None:
        jobs = self.jobs()
        self.assertIn("needs.dev.outputs.verified == 'true'", jobs["production"])
        self.assertIn("--verdict", jobs["production"])
        self.assertIn("needs.dev-settings.outputs.state == 'ready'", jobs["build"])
        self.assertIn("needs.production-settings.outputs.state == 'ready'", jobs["build"])


class CommandLineTest(Portal):
    def run_cli(self, argv: list[str], env: dict) -> tuple[int, dict]:
        out = self.tmp / f"output{len(list(self.tmp.iterdir()))}"
        with mock.patch.dict(os.environ, {**env, "GITHUB_OUTPUT": str(out)}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(rl, "http_get", self.cloud.fetch), mock.patch.object(fp.time, "sleep"):
            code = fp.main(argv)
        lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
        return code, dict(line.split("=", 1) for line in lines)

    def test_unconfigured_environments_report_waiting_and_invalid_ones_fail(self) -> None:
        argv = ["settings", "--env", fp.DEV, "--event", "schedule"]
        self.assertEqual(self.run_cli(argv, SHARED), (0, {"state": "waiting", "url": "", "served_sha": "",
                                                           "served_build": ""}))
        self.assertEqual(self.run_cli(argv, env_of(fp.DEV, FACTORY_PAGES_PROJECT="example-app"))[0], 1)
        self.assertEqual(self.run_cli(argv[:-1] + ["workflow_dispatch"], SHARED)[0], 1)

    def test_build_reports_when_production_is_already_current(self) -> None:
        package = self.tmp / "factory_portal"
        package.mkdir()
        (package / "__main__.py").write_text(
            "import sys\nfrom pathlib import Path\nout = Path(sys.argv[3])\n(out / 'dashboard').mkdir(parents=True)\n"
            "(out / 'index.html').write_text(" + repr(SITE["index.html"]) + ")\n"
            "(out / 'static').mkdir()\n(out / 'static' / 'portal.css').write_text('')\n"
            "(out / 'static' / 'portal.js').write_text('')\n"
            "(out / 'dashboard' / 'index.html').write_text('monitoring')\n",
            encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", "")}
        with contextlib.chdir(self.tmp):
            code, first = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "one")], env)
            self.assertEqual((code, first["current"]), (0, "false"))
            code, second = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "two"), "--production-sha",
                                         SHA1, "--production-build", first["build"]], env)
            self.assertEqual((code, second["current"], second["digest"]), (0, "true", first["digest"]))
            code, third = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "three"), "--production-sha",
                                        SHA2, "--production-build", first["build"]], env)
            self.assertEqual((code, third["current"]), (0, "false"))


if __name__ == "__main__":
    unittest.main()
