"""Tests for the factory portal's Pages deployment. All data here is fictional.

Run from the repository root:
    python3 -m unittest discover -s deploy/tests -p 'test_*.py'

Nothing here reaches GitHub or Cloudflare: `Cloud` imitates the one Pages
project (its production branch, the address of every upload, the redirects of
Pages), Cloudflare's API and the public snapshots, and `wrangler` is a method
that copies the site into it.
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
ACCOUNT, TOKEN = "0123456789abcdef0123456789abcdef", "upload-token-of-the-production-environment"
HOST = f"{fp.PROJECT}.pages.dev"
API_HOST = "api.cloudflare.com"
# What every job gets, and what only the upload step gets on top of it.
SHARED = {"CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "REPO": REPO,
          "DEV_PAGES_PROJECT": "example-app-dev", "DEV_URL": "https://app-dev.example.org",
          "PROD_PAGES_PROJECT": "example-app", "PROD_URL": "https://app.example.org"}
UPLOADING = {**SHARED, "CLOUDFLARE_API_TOKEN": TOKEN}
# The factory monitor (sidebar, stages, inspection panel, Run list). The recorded demo is the same
# screen without the declaration and the reader of real data.
SHELL = '<aside id="appRail"></aside><div id="factoryStages"></div><div id="gateList"></div><ul id="runList"></ul>'
REPLAY = SHELL + '<script src="dashboard-app.js"></script><img src="data:image/png;base64,AA==">'
MONITOR = ('<meta name="factory-dashboard-source" content="live">' + SHELL
           + '<a href="/demo/">d</a><script src="/static/config.js"></script><script src="/static/dashboard.js"></script>')
DATA = f"https://{fp.DATA_HOST}/{REPO}/dashboard-data/"
CONFIG = fp.CONFIG_PREFIX + json.dumps({"repo": REPO, "dataUrls": ["/dashboard-data/", DATA]}) + ";\n"
SNAPSHOTS = {"index.json": {"version": 1, "repo": REPO, "requests": [{"number": 68}, {"number": 57}]},
             "issue-68.json": {"version": 1, "repo": REPO, "issue": 68, "known": {}}}
SITE = {
    "index.html": '<link rel="stylesheet" href="static/portal.css"><script src="/static/portal.js"></script>'
                  '<a href="/dashboard/">m</a><a href="https://github.com/example">f</a>'
                  '<form><textarea name="text"></textarea><button type="submit">s</button></form>',
    "404.html": "<p>not found</p>",
    "static/portal.css": "body{}",
    "static/portal.js": "fetch('/capabilities/catalog.json')",
    "static/dashboard.js": "fetch('https://api.example.org/issues/' + new URLSearchParams(location.search).get('issue'))",
    "capabilities/catalog.json": "{}",
    "static/config.js": CONFIG,
    "dashboard/index.html": MONITOR,
    "demo/index.html": '<iframe src="replay/"></iframe>',
    "demo/replay/index.html": REPLAY,
    "demo/replay/dashboard-app.js": "fetch('sample-log.jsonl')",
    "demo/replay/sample-log.jsonl": '{"n":1}\n',
}
# What a stand-in for the real `python3 -m factory_portal` writes: the smallest deployable portal.
SMALLEST = {"index.html": SITE["index.html"], "static/portal.css": "", "static/portal.js": "",
            "static/dashboard.js": "", "static/config.js": CONFIG, "dashboard/index.html": MONITOR,
            "demo/index.html": "demo"}
WRITE_SMALLEST = "".join(
    f"(out / {rel!r}).parent.mkdir(parents=True, exist_ok=True)\n(out / {rel!r}).write_text({text!r})\n"
    for rel, text in SMALLEST.items())


def builder_of(files: dict):
    def builder(root: Path, dest: Path) -> None:
        for rel, text in files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text, encoding="utf-8")
    return builder


class Cloud:
    """The Pages project, Cloudflare's API, the public snapshots, every upload and every request made."""

    def __init__(self) -> None:
        self.production_branch = "main"
        self.content: dict[str, dict[str, bytes]] = {HOST: {}}  # host -> files it serves
        self.uploads: list[str] = []  # the branch of every upload
        self.requests: list[tuple[str, dict]] = []  # (host, headers sent)
        self.urls: list[str] = []
        self.login: set[str] = set()  # hosts behind a login
        self.redirects: dict[str, str] = {}
        self.keeps_query = True
        self.snapshots: dict[str, object] = dict(SNAPSHOTS)  # the public snapshots of the real requests
        self.read: list[str] = []
        self.api_status = 200
        self.api_answer: object = None
        self.wrangler_env: list[dict] = []
        self.after_upload = lambda host: None

    def wrangler(self, site: Path, sha: str, branch: str, env) -> str:
        files = {path.relative_to(site).as_posix(): path.read_bytes() for path in site.rglob("*") if path.is_file()}
        own = f"{len(self.uploads) + 1:08x}.{HOST}"
        self.uploads.append(branch)
        self.wrangler_env.append(dict(env))
        self.content[own] = dict(files)
        if branch == self.production_branch:
            self.content[HOST] = dict(files)
            self.after_upload(HOST)
            return f"Deployment complete! Take a peek over at https://{own}\n"
        self.content[f"{branch}.{HOST}"] = dict(files)
        self.after_upload(own)
        return (f"Deployment complete! Take a peek over at https://{own}\n"
                f"Deployment alias URL: https://{branch}.{HOST}\n")

    def fetch(self, url: str, headers=None, timeout: float = 15.0):
        link = urllib.parse.urlsplit(url)
        host, path = link.hostname, link.path or "/"
        query = f"?{link.query}" if link.query and self.keeps_query else ""
        sent = dict(headers or {})
        self.requests.append((host, sent))
        self.urls.append(url)
        if host == API_HOST:
            wanted = f"/client/v4/accounts/{ACCOUNT}/pages/projects/{fp.PROJECT}"
            if sent != {"Authorization": f"Bearer {TOKEN}"} or path != wanted or self.api_status != 200:
                return (self.api_status if self.api_status != 200 else 403), "", b'{"success":false}'
            answer = self.api_answer or {"success": True, "result": {
                "name": fp.PROJECT, "production_branch": self.production_branch}}
            return 200, "", answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        if host == fp.DATA_HOST:
            name = url.removeprefix(DATA)
            self.read.append(name)
            if sent or name == url or name not in self.snapshots:
                return 404, "", b"404: Not Found"
            document = self.snapshots[name]
            return 200, "", document if isinstance(document, bytes) else json.dumps(document).encode()
        if host in self.login:
            return 302, f"https://{TEAM}/cdn-cgi/access/login/{host}", b""
        if path in self.redirects:
            return 302, self.redirects[path], b""
        files = self.content.get(host)
        if files is None:
            return 404, "", b""
        if path.endswith("/index.html"):
            return 308, path[: -len("index.html")] + query, b""
        if path.endswith(".html"):
            return 308, path[: -len(".html")] + query, b""
        rel = path.lstrip("/")
        if rel and not path.endswith("/") and rel + "/index.html" in files:
            return 308, path + "/" + query, b""  # /dashboard -> /dashboard/
        for candidate in ([rel + "index.html"] if path.endswith("/") else [rel, rel + ".html"]):
            if candidate in files:
                return 200, "", files[candidate]
        return 404, "", files.get("404.html", b"")

    def with_token(self) -> set[str]:
        """Every host that was sent the upload token, in any header."""
        return {host for host, sent in self.requests if any(TOKEN in value for value in sent.values())}

    def hosts(self) -> set[str]:
        return {host for host, _ in self.requests}


class Portal(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cloud = Cloud()
        self.sleeps: list[float] = []

    def build(self, files: dict | None = None, sha: str = SHA1, name: str = "site") -> tuple[Path, dict]:
        site = self.tmp / name
        return site, fp.build_site(self.tmp, site, sha, builder_of(SITE if files is None else files))

    def upload(self, stage: str, site: Path, info: dict, verdict=None, **changes) -> dict:
        return fp.upload({**UPLOADING, **changes}, stage, site, info["sha"], info["digest"], verdict,
                         wrangler=self.cloud.wrangler, fetch=self.cloud.fetch)

    def verify(self, stage: str, site: Path, info: dict, url: str, **changes) -> dict:
        return fp.verify({**SHARED, **changes}, stage, site, info["sha"], info["digest"], url,
                         fetch=self.cloud.fetch, sleep=self.sleeps.append)

    def stage(self, stage: str, site: Path, info: dict, verdict=None) -> dict:
        """One job of the workflow: the upload step, then the verify step at the address it reported."""
        uploaded = self.upload(stage, site, info, verdict)
        return {**self.verify(stage, site, info, uploaded["url"]), "uploaded": uploaded["uploaded"]}

    def release(self, site: Path, info: dict) -> tuple[dict, dict]:
        preview = self.stage(fp.PREVIEW, site, info)
        return preview, self.stage(fp.PRODUCTION, site, info, preview)

    def stamped(self, files: dict, name: str) -> tuple[Path, dict]:
        """An artifact that was not checked by build_site but carries a valid version file."""
        site = self.tmp / name
        builder_of(files)(self.tmp, site)
        build = fp.build_digest(site, fp.check_tree(site))
        (site / fp.VERSION_FILE).write_text(json.dumps({"sha": SHA1, "build": build}) + "\n", encoding="utf-8")
        return site, {"sha": SHA1, "digest": rl.tree_digest(site)}


class PipelineTest(Portal):
    def test_the_preview_then_the_public_site_serve_the_same_built_bytes(self) -> None:
        site, info = self.build()
        preview, production = self.release(site, info)
        for result in (preview, production):
            self.assertTrue(result["verified"], result["failures"])
            self.assertEqual((result["sha"], result["digest"], result["files"]), (SHA1, info["digest"], len(SITE)))
            self.assertTrue(result["uploaded"])
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH, fp.PRODUCTION_BRANCH])
        self.assertEqual((preview["url"], production["url"]), (f"https://00000001.{HOST}", f"https://{HOST}"))
        self.assertEqual(self.cloud.content[f"00000001.{HOST}"], self.cloud.content[HOST])
        served = self.cloud.content[HOST]
        self.assertEqual(served["index.html"], SITE["index.html"].encode())
        self.assertEqual(json.loads(served[fp.VERSION_FILE]), {"sha": SHA1, "build": info["build"]})

    def test_a_preview_upload_never_changes_the_public_site(self) -> None:
        self.cloud.content[HOST] = {"index.html": b"what the public sees today"}
        site, info = self.build()
        preview = self.stage(fp.PREVIEW, site, info)
        self.assertTrue(preview["verified"])
        self.assertEqual(self.cloud.content[HOST], {"index.html": b"what the public sees today"})
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])

    def test_nothing_is_uploaded_unless_the_projects_production_branch_is_main(self) -> None:
        """If the preview branch were the production branch, the 'preview' would replace the public site."""
        site, info = self.build()
        preview = self.stage(fp.PREVIEW, site, info)
        answers = [
            ("is 'candidate', not 'main'", {"production_branch": fp.PREVIEW_BRANCH}),
            ("is 'master', not 'main'", {"production_branch": "master"}),
            ("HTTP 403", {"api_status": 403}), ("HTTP 404", {"api_status": 404}), ("HTTP 500", {"api_status": 500}),
            ("not the expected JSON", {"api_answer": b"<html>"}),
            ("not the expected JSON", {"api_answer": {"success": True, "result": {"name": fp.PROJECT}}}),
            ("not the expected JSON", {"api_answer": {"success": True, "result": {
                "name": "another-project", "production_branch": "main"}}}),
            ("not the expected JSON", {"api_answer": {"success": False, "result": {
                "name": fp.PROJECT, "production_branch": "main"}}}),
            ("not the expected JSON", {"api_answer": {"success": True, "result": {
                "name": fp.PROJECT, "production_branch": None}}}),
        ]
        for message, state in answers:
            for stage in (fp.PREVIEW, fp.PRODUCTION):
                with self.subTest(message, stage=stage):
                    self.cloud = Cloud()
                    for key, value in state.items():
                        setattr(self.cloud, key, value)
                    with self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                        self.upload(stage, site, info, preview)
                    self.assertEqual(self.cloud.uploads, [])

    def test_a_repeated_run_does_not_upload_to_the_public_site_again(self) -> None:
        site, info = self.build()
        self.release(site, info)
        preview, production = self.release(site, info)
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH, fp.PRODUCTION_BRANCH, fp.PREVIEW_BRANCH])
        self.assertEqual([production["uploaded"], preview["verified"], production["verified"]], [False, True, True])

    def test_a_new_commit_replaces_the_public_site(self) -> None:
        self.release(*self.build())
        site, info = self.build(sha=SHA2, name="site2")
        preview, production = self.release(site, info)
        self.assertTrue(preview["uploaded"] and production["uploaded"] and production["verified"])
        self.assertEqual(json.loads(self.cloud.content[HOST][fp.VERSION_FILE])["sha"], SHA2)

    def test_a_preview_that_serves_other_bytes_stops_production(self) -> None:
        site, info = self.build()

        def corrupt(host: str) -> None:
            self.cloud.content[host]["static/dashboard.js"] = b"changed on the way"
        self.cloud.after_upload = corrupt
        preview = self.stage(fp.PREVIEW, site, info)
        self.assertFalse(preview["verified"])
        self.assertEqual([item["path"] for item in preview["failures"]], ["/static/dashboard.js"])
        with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
            self.upload(fp.PRODUCTION, site, info, preview)
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])

    def test_a_missing_page_or_asset_on_the_preview_fails(self) -> None:
        for rel, path in (("dashboard/index.html", "/dashboard/"), ("static/portal.css", "/static/portal.css")):
            with self.subTest(rel):
                self.cloud = Cloud()
                self.cloud.after_upload = lambda host, rel=rel: self.cloud.content[host].pop(rel)
                site, info = self.build(name=rel.replace("/", "-"))
                preview = self.stage(fp.PREVIEW, site, info)
                self.assertFalse(preview["verified"])
                self.assertIn(path, [item["path"] for item in preview["failures"]])

    def test_production_needs_the_previews_verdict_for_exactly_this_artifact(self) -> None:
        site, info = self.build()
        preview = self.stage(fp.PREVIEW, site, info)
        bad = [None, {}, {**preview, "verified": False}, {**preview, "sha": SHA2}, {**preview, "digest": "0" * 64},
               {**preview, "build": "0" * 64}, {**preview, "files": preview["files"] - 1},
               {**preview, "stage": fp.PRODUCTION}, {**preview, "version": 1},
               {**preview, "url": "https://elsewhere.example.org"}, {**preview, "url": f"https://{HOST}"},
               {**preview, "url": f"https://candidate.{HOST}"}, {**preview, "url": "https://00000001.other.pages.dev"},
               {**preview, "failures": [{"path": "/"}]}, {**preview, "routes": preview["routes"][:-1]},
               {key: value for key, value in preview.items() if key != "routes"},
               {**preview, "pages": ["/", "/dashboard/"]}, {**preview, "data": None},
               {**preview, "data": {**preview["data"], "source": DATA + "x/"}},
               {**preview, "data": {**preview["data"], "requests": 0}}]
        for verdict in bad:
            with self.subTest(verdict=verdict), self.assertRaises(rl.GuardError):
                self.upload(fp.PRODUCTION, site, info, verdict)
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])
        self.assertEqual(self.cloud.with_token(), {API_HOST})

    def test_a_changed_or_unchecked_artifact_is_not_uploaded(self) -> None:
        site, info = self.build()
        (site / "index.html").write_text("something else", encoding="utf-8")
        with self.assertRaisesRegex(rl.GuardError, "digest mismatch"):
            self.upload(fp.PREVIEW, site, info)
        with self.assertRaisesRegex(rl.GuardError, "different commit"):
            fp.read_site(*self.build(name="other")[:1], SHA2, self.build(name="third")[1]["digest"])
        # upload does not trust the build step: it reads the artifact it was given.
        for name, page in (("replay", REPLAY), ("base", MONITOR.replace(SHELL, '<base href="//x.example.net/">' + SHELL))):
            handmade, stamp = self.stamped({**SITE, "dashboard/index.html": page, "dashboard/dashboard-app.js": ""}, name)
            with self.subTest(name), self.assertRaisesRegex(
                    rl.GuardError, "is not the factory monitor with real data|must be a path on the site itself"):
                self.upload(fp.PREVIEW, handmade, stamp)
        self.assertEqual((self.cloud.uploads, self.cloud.requests), ([], []))

    def test_only_the_fixed_project_is_ever_named(self) -> None:
        site, info = self.build()
        cases = {
            "CLOUDFLARE_ACCOUNT_ID must be": {"CLOUDFLARE_ACCOUNT_ID": "not-an-id"},
            "secret CLOUDFLARE_API_TOKEN is not set on the production environment": {"CLOUDFLARE_API_TOKEN": ""},
            "application release": {"PROD_PAGES_PROJECT": fp.PROJECT},
            "application's site (DEV_URL)": {"DEV_URL": f"https://{HOST}/"},
            "application's site (PROD_URL)": {"PROD_URL": f"https://preview.{HOST}"},
        }
        for message, changes in cases.items():
            with self.subTest(message), self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                self.upload(fp.PREVIEW, site, info, **changes)
        self.assertEqual((self.cloud.uploads, self.cloud.requests), ([], []))
        # No setting can move the upload: variables of the earlier design are not read at all.
        preview = fp.upload({**UPLOADING, "FACTORY_PAGES_PROJECT": "example-app", "FACTORY_PAGES_URL":
                             "https://app.example.org", "FACTORY_DEMO_PAGES_PROJECT": "example-app"},
                            fp.PREVIEW, site, SHA1, info["digest"], wrangler=self.cloud.wrangler, fetch=self.cloud.fetch)
        self.assertEqual(preview["url"], f"https://00000001.{HOST}")
        self.assertEqual((fp.PROJECT, fp.SITE_URL, fp.ENVIRONMENT), ("clearpath-factory",
                                                                     "https://clearpath-factory.pages.dev", "production"))


class CredentialTest(Portal):
    """The upload token reaches Cloudflare's API and wrangler, and nothing that is verified."""

    def test_the_token_is_sent_to_cloudflares_api_only(self) -> None:
        site, info = self.build()
        preview, production = self.release(site, info)
        self.assertTrue(production["verified"])
        self.assertEqual(self.cloud.with_token(), {API_HOST})
        self.assertEqual(self.cloud.hosts(), {API_HOST, HOST, f"00000001.{HOST}", fp.DATA_HOST})
        self.assertEqual([sent for host, sent in self.cloud.requests if host != API_HOST and sent], [])
        for child in self.cloud.wrangler_env:
            self.assertEqual(child["CLOUDFLARE_API_TOKEN"], TOKEN)

    def test_verify_refuses_to_run_where_the_token_is(self) -> None:
        site, info = self.build()
        uploaded = self.upload(fp.PREVIEW, site, info)
        before = len(self.cloud.requests)
        for stage, url in ((fp.PREVIEW, uploaded["url"]), (fp.PRODUCTION, fp.SITE_URL)):
            with self.subTest(stage), self.assertRaisesRegex(rl.GuardError, "verify must run without"):
                self.verify(stage, site, info, url, CLOUDFLARE_API_TOKEN=TOKEN)
        self.assertEqual(len(self.cloud.requests), before)

    def test_wrangler_gets_the_token_and_nothing_else_of_the_job(self) -> None:
        site, _ = self.build()
        seen: dict = {}

        def run(argv, cwd, env, **options):
            seen.update(argv=argv, env=env, cwd_files=list(Path(cwd).iterdir()))
            return mock.Mock(returncode=0, stdout=f"https://0a1b2c3d.{HOST}\n")
        job = {**UPLOADING, "PATH": "/usr/bin", "HOME": "/home/x", "GH_TOKEN": "gh", "GITHUB_TOKEN": "gh",
               "CF_ACCESS_CLIENT_SECRET": "s", "ACTIONS_RUNTIME_TOKEN": "r"}
        with mock.patch.object(fp.subprocess, "run", run), contextlib.redirect_stdout(io.StringIO()):
            log = fp.run_wrangler(site, SHA1, fp.PREVIEW_BRANCH, job)
        self.assertEqual(fp.upload_address(log), f"https://0a1b2c3d.{HOST}")
        self.assertEqual(set(seen["env"]), {"PATH", "HOME", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN",
                                            "WRANGLER_SEND_METRICS", "CI"})
        argv = seen["argv"]
        self.assertEqual(argv[:5], ["npx", "--yes", rl.WRANGLER, "pages", "deploy"])
        self.assertEqual((argv[argv.index("--project-name") + 1], argv[argv.index("--branch") + 1]),
                         (fp.PROJECT, fp.PREVIEW_BRANCH))
        self.assertEqual(seen["cwd_files"], [])
        self.assertNotIn(TOKEN, " ".join(argv))

    def test_the_upload_address_is_read_strictly(self) -> None:
        own, alias = f"https://0a1b2c3d.{HOST}", f"https://{fp.PREVIEW_BRANCH}.{HOST}"
        self.assertEqual(fp.upload_address(f"x {own} y\nalias {alias}\n{own}\n"), own)
        for log in ("", alias, f"https://{HOST}", f"{own} https://0a1b2c3e.{HOST}",
                    "https://0a1b2c3d.other-project.pages.dev", f"https://0a1b2c3d.{HOST}.example.net"):
            with self.subTest(log=log), self.assertRaisesRegex(rl.GuardError, "exactly one upload address"):
                fp.upload_address(log)
        for url in (f"https://{HOST}", alias, own + "/", own + "/dashboard/", "http://" + own[8:],
                    f"https://0a1b2c3d.{HOST}.example.net", "https://0a1b2c3d.other.pages.dev", ""):
            with self.subTest(url=url), self.assertRaises(rl.GuardError):
                fp.preview_target(url)
        self.assertEqual(fp.preview_target(own).host, f"0a1b2c3d.{HOST}")

    def test_nothing_secret_is_written_to_the_log_or_the_verdict(self) -> None:
        site, info = self.build()
        out, summary = self.tmp / "out", self.tmp / "summary"
        printed = io.StringIO()
        env = {**UPLOADING, "GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary)}
        argv = ["--site", str(site), "--sha", SHA1, "--digest", info["digest"]]
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed), \
                mock.patch.object(rl, "http_get", self.cloud.fetch), mock.patch.object(fp.time, "sleep"), \
                mock.patch.object(fp, "run_wrangler", self.cloud.wrangler):
            for state in ({}, {"api_status": 403}):
                for key, value in state.items():
                    setattr(self.cloud, key, value)
                with mock.patch.dict(os.environ, env, clear=True):
                    code = fp.main(["upload", "--stage", fp.PREVIEW, *argv])
                self.assertEqual(code, 1 if state else 0)
            with mock.patch.dict(os.environ, {**env, "CLOUDFLARE_API_TOKEN": ""}, clear=True):
                self.assertEqual(fp.main(["verify", "--stage", fp.PREVIEW, *argv, "--url", f"https://00000001.{HOST}",
                                          "--out", str(self.tmp / "verdict.json")]), 0)
        written = printed.getvalue() + out.read_text() + summary.read_text() + (self.tmp / "verdict.json").read_text()
        self.assertIn("HTTP 403", written)
        self.assertNotIn(TOKEN, written)
        self.assertNotIn(ACCOUNT, written)


class PublicAddressTest(Portal):
    """The addresses people open: /dashboard and /dashboard/?issue=N on the site's own host."""

    def test_shared_addresses_reach_the_built_page_with_the_issue_number(self) -> None:
        site, info = self.build()
        preview, production = self.release(site, info)
        self.assertEqual(preview["routes"], ["/dashboard", "/dashboard?issue=68", "/dashboard/?issue=68"])
        self.assertEqual((production["routes"], production["verified"]), (preview["routes"], True))
        for host in (f"00000001.{HOST}", HOST):
            for url in ("/dashboard", "/dashboard?issue=68", "/dashboard/?issue=68", "/dashboard/"):
                self.assertIn(f"https://{host}{url}", self.cloud.urls)

    def test_a_preview_behind_a_login_is_not_verified_and_stops_production(self) -> None:
        site, info = self.build()
        uploaded = self.upload(fp.PREVIEW, site, info)
        self.cloud.login.add(urllib.parse.urlsplit(uploaded["url"]).hostname)
        preview = self.verify(fp.PREVIEW, site, info, uploaded["url"])
        self.assertFalse(preview["verified"])
        self.assertIn("the login of Cloudflare Access", preview["failures"][0]["detail"])
        with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
            self.upload(fp.PRODUCTION, site, info, preview)
        self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])
        self.assertNotIn(TEAM, self.cloud.hosts())

    def test_a_login_page_on_the_public_site_is_not_a_deployment(self) -> None:
        site, info = self.build()
        preview = self.stage(fp.PREVIEW, site, info)
        self.upload(fp.PRODUCTION, site, info, preview)
        self.cloud.login.add(HOST)
        production = self.verify(fp.PRODUCTION, site, info, fp.SITE_URL)
        self.assertFalse(production["verified"])
        self.assertIn("the login of Cloudflare Access", production["failures"][0]["detail"])
        with self.assertRaisesRegex(rl.GuardError, "nowhere else"):
            self.verify(fp.PRODUCTION, site, info, preview["url"])

    def test_a_site_that_sends_visitors_elsewhere_is_not_a_deployment(self) -> None:
        site, info = self.build()
        uploaded = self.upload(fp.PREVIEW, site, info)
        self.cloud.redirects["/"] = "https://collector.example.net/"
        preview = self.verify(fp.PREVIEW, site, info, uploaded["url"])
        self.assertIn("another host", preview["failures"][0]["detail"])
        self.assertNotIn("collector.example.net", self.cloud.hosts())

    def test_only_the_built_dashboard_counts_at_the_shared_addresses(self) -> None:
        """Each case breaks the canonical address in one way; the preview fails and production is never touched."""
        other_host = "https://collector.example.net/dashboard/"
        login = f"https://{TEAM}/cdn-cgi/access/login/x"

        def recorded_demo(host: str) -> None:  # the old replay answers at /dashboard/
            self.cloud.content[host]["dashboard/index.html"] = REPLAY.encode()

        def only_the_old_file(host: str) -> None:  # /dashboard.html exists, /dashboard/ does not
            self.cloud.content[host]["dashboard.html"] = self.cloud.content[host].pop("dashboard/index.html")

        cases = {
            "the recorded demo is served": (recorded_demo, {}, True, "differs from the built file"),
            "only /dashboard.html exists": (only_the_old_file, {}, True, "answered at /dashboard, not at /dashboard/"),
            "the page is missing": (lambda host: self.cloud.content[host].pop("dashboard/index.html"), {}, True,
                                    "HTTP 404"),
            "the issue number is dropped": (None, {}, False, "another address on the site"),
            "redirect to another host": (None, {"/dashboard": other_host}, True, "another host"),
            "redirect to a login page": (None, {"/dashboard": login}, True, "the login of Cloudflare Access"),
            "redirect to the demo": (None, {"/dashboard": "/demo/"}, True, "answered at /demo/, not at /dashboard/"),
            "redirect to the old file": (None, {"/dashboard": "/dashboard.html"}, True, ""),
        }
        for number, (case, (change, redirects, keeps_query, detail)) in enumerate(cases.items()):
            with self.subTest(case):
                self.cloud = Cloud()
                self.cloud.redirects, self.cloud.keeps_query = redirects, keeps_query
                if change:
                    self.cloud.after_upload = change
                site, info = self.build(name=f"case{number}")
                preview = self.stage(fp.PREVIEW, site, info)
                failed = {item["path"]: item["detail"] for item in preview["failures"]}
                self.assertFalse(preview["verified"])
                self.assertTrue(set(failed) & set(preview["routes"]), failed)
                self.assertIn(detail, " ".join(failed[name] for name in preview["routes"] if name in failed))
                with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
                    self.upload(fp.PRODUCTION, site, info, preview)
                self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])
                self.assertFalse({"collector.example.net", TEAM} & self.cloud.hosts())

    def test_real_data_is_read_at_every_stage(self) -> None:
        site, info = self.build()
        preview, production = self.release(site, info)
        expected = {"source": DATA, "requests": 2, "issue": 68}
        self.assertEqual((preview["data"], production["data"]), (expected, expected))
        self.assertEqual(self.cloud.read, ["index.json", "issue-68.json"] * 2)
        broken = {
            "index.json: HTTP 404": {"index.json": None},
            "lists no real request to select": {"index.json": {"repo": REPO, "requests": []}},
            "lists no real request": {"index.json": {"repo": REPO, "requests": [{"number": "68"}]}},
            "index.json is not a snapshot of": {"index.json": {"repo": "other-org/other-repo",
                                                               "requests": [{"number": 68}]}},
            "index.json is not JSON": {"index.json": b"<html>sign in</html>"},
            "issue-68.json: HTTP 404": {"issue-68.json": None},
            "issue-68.json is not the snapshot of that request": {"issue-68.json": {"repo": REPO, "issue": 57,
                                                                                    "known": {}}},
            "issue-68.json is not the snapshot": {"issue-68.json": {"repo": REPO, "issue": 68}},
        }
        for message, changes in broken.items():
            with self.subTest(message):
                self.cloud = Cloud()
                uploaded = self.upload(fp.PREVIEW, site, info)
                for file, document in changes.items():
                    if document is None:
                        del self.cloud.snapshots[file]
                    else:
                        self.cloud.snapshots[file] = document
                unread = self.verify(fp.PREVIEW, site, info, uploaded["url"])
                self.assertFalse(unread["verified"])
                self.assertIn(message, unread["failures"][0]["detail"])
                with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
                    self.upload(fp.PRODUCTION, site, info, unread)
                self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH])
                with self.assertRaisesRegex(fp.NotReady, re.escape(message)):
                    fp.check_data(site, REPO, self.cloud.fetch, self.sleeps.append)
        for repo in ("other-org/other-repo", ""):
            self.assertIn("another repository",
                          self.verify(fp.PREVIEW, site, info, preview["url"], REPO=repo)["failures"][0]["detail"])

    def test_requests_are_only_built_for_the_sites_own_host(self) -> None:
        target = rl.Target(fp.PRODUCTION, fp.PROJECT, fp.SITE_URL)
        for path, query in (("/dashboard", "issue=68&next=https://collector.example.net"), ("/dashboard", "a b"),
                            ("//collector.example.net/", ""), ("/../x", ""), ("/dashboard?issue=68", "")):
            with self.subTest(path=path, query=query), self.assertRaisesRegex(rl.GuardError, "refusing"):
                fp.site_get(target, path, self.cloud.fetch, query)
        self.assertEqual(self.cloud.requests, [])
        self.assertEqual(fp.elsewhere("/dashboard/?issue=68", "a.example.org"), "")
        self.assertEqual(fp.elsewhere("https://a.example.org/x", "a.example.org"), "")
        for location in ("https://b.example.org/x", "http://a.example.org/x", "https://a.example.org:8443/x",
                         "//b.example.org/x", "https://a.example.org:x/"):
            self.assertEqual(fp.elsewhere(location, "a.example.org"), "another host", location)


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
        self.live = self.tmp / fp.LIVE_SOURCE
        self.live.parent.mkdir()
        self.live.write_text("", encoding="utf-8")
        self.form = self.tmp / fp.ISSUE_FORM
        self.form.parent.mkdir(parents=True)
        self.form.write_text("name: request\n", encoding="utf-8")

    def plan(self, event: str = "schedule", repo: FakeRepo | None = None, **changes) -> tuple[str, list[str]]:
        env = {**SHARED, "SHA": SHA1, **changes}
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
        self.live.unlink()
        mode, reasons = self.plan(repo=repo)
        self.assertEqual((mode, len(reasons)), ("waiting", 1))
        self.assertIn("recorded demo is not deployed in its place", reasons[0])
        self.live.write_text("", encoding="utf-8")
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
            "out = Path(sys.argv[3])\n" + WRITE_SMALLEST,
            encoding="utf-8")
        with mock.patch.dict(os.environ, {"CLOUDFLARE_API_TOKEN": "api", "CF_ACCESS_CLIENT_SECRET": "secret",
                                          "GH_TOKEN": "gh"}), contextlib.redirect_stdout(io.StringIO()):
            info = fp.build_site(self.tmp, self.tmp / "out", SHA1)
            self.assertEqual(info["files"], len(SMALLEST))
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
            "page /demo/ is required": {k: v for k, v in SITE.items() if k != "demo/index.html"},
            "loads dashboard-app.js": {k: v for k, v in SITE.items() if k != "demo/replay/dashboard-app.js"},
            "loads /static/dashboard.js": {k: v for k, v in SITE.items() if k != "static/dashboard.js"},
            "static/config.js: contains a credential": {**SITE, "static/config.js": "token='ghp_" + "a" * 36 + "'"},
            "demo/replay/sample-log.jsonl: contains a credential": {
                **SITE, "demo/replay/sample-log.jsonl": '{"env":"CF_ACCESS_CLIENT_SECRET"}'},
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

    def test_only_the_factory_monitor_wired_to_real_data_is_built_for_deployment(self) -> None:
        """Anything else at /dashboard/ is 'not ready': the run waits and nothing is deployed."""
        tracker = '<meta name="factory-dashboard-source" content="live"><script src="/static/dashboard.js"></script>'
        cases = {
            "does not load /static/dashboard.js": {**SITE, "dashboard/index.html": REPLAY,
                                                   "dashboard/dashboard-app.js": ""},
            'does not declare <meta name="factory-dashboard-source" content="live">': {
                **SITE, "dashboard/index.html": MONITOR.replace('content="live"', 'content="recorded"')},
            "is not the factory monitor (sidebar, stages, inspection panel, Run list): no element #appRail, "
            "#factoryStages, #gateList, #runList": {**SITE, "dashboard/index.html": tracker},
            "no element #runList": {**SITE, "dashboard/index.html": MONITOR.replace('<ul id="runList"></ul>', "")},
            "no element #gateList": {**SITE, "dashboard/index.html": MONITOR.replace('id="gateList"', "")},
            "is a recorded page of /demo/": {**SITE, "demo/replay/index.html": MONITOR},
            "demo/replay/index.html: a recorded page must not declare": {
                **SITE, "demo/replay/index.html": MONITOR + "<p>recorded</p>"},
        }
        for number, (message, files) in enumerate(cases.items()):
            with self.subTest(message), self.assertRaisesRegex(fp.NotReady, re.escape(message)):
                self.build(files, name=f"early{number}")

    def test_the_monitor_reads_only_this_repositorys_public_snapshots(self) -> None:
        def config(**values) -> str:
            return fp.CONFIG_PREFIX + json.dumps({"repo": REPO, "dataUrls": [DATA], **values}) + ";\n"
        cases = {
            "does not name the repository": ["{}", "window.OTHER = {};", config(dataUrls="x"), config(repo=1)],
            "may read snapshots only from": [
                config(dataUrls=["https://collector.example.net/" + REPO + "/dashboard-data/"]),
                config(dataUrls=[DATA.replace("https:", "http:")]), config(dataUrls=[DATA + "?token=x"]),
                config(dataUrls=[f"https://{fp.DATA_HOST}/other-org/other-repo/dashboard-data/"]),
                config(dataUrls=[f"https://user:pw@{fp.DATA_HOST}/{REPO}/dashboard-data/"]),
                config(dataUrls=[DATA + "../../x/"])],
            "exactly one snapshot address": [config(dataUrls=["/dashboard-data/"]), config(dataUrls=[DATA, DATA])],
        }
        number = 0
        for message, texts in cases.items():
            for text in texts:
                number += 1
                with self.subTest(text=text), self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                    self.build({**SITE, "static/config.js": text}, name=f"config{number}")
        self.assertEqual(fp.data_source(self.build(name="good")[0]), (REPO, DATA))

    def test_a_base_element_on_the_site_is_followed_like_a_browser_does(self) -> None:
        """The monitor keeps loading the scripts of the published copy under /demo/replay/ through <base>."""
        based = MONITOR.replace(SHELL, '<base href="/demo/replay/">' + SHELL + '<script src="./dashboard-app.js">'
                                '</script><script src="motion.js"></script><img src="../../static/logo.svg">')
        files = {**SITE, "dashboard/index.html": based, "demo/replay/motion.js": "", "static/logo.svg": "<svg/>"}
        site, info = self.build(files, name="based")
        self.assertEqual(info["files"], len(files))
        self.assertEqual(fp.own_assets(site, "dashboard/index.html"),
                         [("./dashboard-app.js", "demo/replay/dashboard-app.js"), ("motion.js", "demo/replay/motion.js"),
                          ("../../static/logo.svg", "static/logo.svg"), ("/static/config.js", "static/config.js"),
                          ("/static/dashboard.js", "static/dashboard.js")])
        self.assertEqual(self.release(site, info)[1]["verified"], True)
        cases = {
            # Without the file under the base address the page is broken, wherever a file of that name is.
            "loads motion.js, which is not in the build": {**files, "demo/replay/motion.js": None,
                                                           "dashboard/motion.js": ""},
            # What comes before <base> is loaded from the page's own address.
            "loads early.js, which is not in the build": {
                **files, "demo/replay/early.js": "",
                "dashboard/index.html": '<script src="early.js"></script>' + based},
            # Only the first <base href> counts.
            "loads ./dashboard-app.js, which is not in the build": {
                **files, "dashboard/index.html": '<base href="/static/">' + based},
            # A relative base is resolved from the page: /dashboard/demo/replay/ here.
            "loads motion.js, which is not": {**files, "dashboard/index.html": based.replace(
                'href="/demo/replay/"', 'href="demo/replay/"')},
        }
        refused = ["https://collector.example.net/demo/replay/", "//collector.example.net/", "http://portal.invalid/",
                   "https://portal.invalid:8443/", "https://user@portal.invalid/", "https://portal.invalid.example.net/",
                   "/\\collector.example.net/", "\\\\collector.example.net/", "/\t/collector.example.net/",
                   "javascript:void(0)", "data:text/html,x", "file:///etc/", "https://[::1",
                   # Read as a path by urllib, as another host by a browser.
                   "///collector.example.net/", "https:///collector.example.net/", "https:/collector.example.net/",
                   "https:collector.example.net/", "/demo/replay/?x=//collector.example.net/", "/demo/\x0breplay/",
                   "\u00a0/demo/replay/", "////collector.example.net/"]
        for base in refused:
            cases[f"<base href> must be a path on the site itself, not {base!r}"] = {
                **files, "dashboard/index.html": based.replace("/demo/replay/", base, 1)}
        self.assertEqual(len(cases), 4 + len(refused))
        for number, (message, changed) in enumerate(cases.items()):
            with self.subTest(message), self.assertRaisesRegex(rl.GuardError, re.escape(message)) as caught:
                self.build({k: v for k, v in changed.items() if v is not None}, name=f"base{number}")
            self.assertNotIsInstance(caught.exception, fp.NotReady)
        # A reference a browser would take to another host never counts as a file of the build,
        # even if the build has a file where urllib would look for it.
        for reference in ("///collector.example.net/static/dashboard.js", "https:///x.example.net/static/dashboard.js",
                          "/\\collector.example.net/static/dashboard.js", "\\\\x.example.net/static/dashboard.js",
                          "/\t/collector.example.net/static/dashboard.js", "https:/static/dashboard.js"):
            with self.subTest(reference=reference), self.assertRaisesRegex(fp.NotReady, "does not load /static/"):
                self.build({**SITE, "dashboard/index.html": MONITOR.replace("/static/dashboard.js", reference),
                            "collector.example.net/static/dashboard.js": "", "x.example.net/static/dashboard.js": ""},
                           name=f"ref{len(list(self.tmp.iterdir()))}")
        self.assertEqual(fp.own_path("dashboard/index.html", " /demo/replay/\n", "\tapp.js "), "/demo/replay/app.js")
        # An empty or same-page base changes nothing, and the form's link to /dashboard/ follows a base too.
        self.build({**SITE, "dashboard/index.html": MONITOR.replace(SHELL, '<base href="">' + SHELL)}, name="empty")
        form = SITE["index.html"].replace('href="/dashboard/"', 'href="dashboard/"')
        self.build({**SITE, "index.html": form}, name="relative")
        with self.assertRaisesRegex(rl.GuardError, "no link to /dashboard/"):
            self.build({**SITE, "index.html": '<base href="/demo/">' + form.replace(
                'href="static/portal.css"', 'href="/static/portal.css"')}, name="moved")

    def test_page_paths(self) -> None:
        self.assertEqual([fp.page_path(rel) for rel in ("index.html", "dashboard/index.html", "static/a.js")],
                         ["/", "/dashboard/", "/static/a.js"])

    def test_this_repository_is_deployed_only_with_the_progress_of_real_requests(self) -> None:
        """The real build of this checkout: deployable once /dashboard/ is the live page, refused before."""
        with contextlib.redirect_stdout(io.StringIO()):
            try:
                info = fp.build_site(ROOT, self.tmp / "real", SHA1)
            except rl.GuardError as error:
                self.assertRegex(str(error), "not deployable|is not the factory monitor with the data of real requests")
                return
        files = fp.check_tree(self.tmp / "real", stamped=True)
        self.assertEqual((len(files), fp.not_live(self.tmp / "real", files)), (info["files"], []))
        self.assertEqual(fp.data_source(self.tmp / "real")[0], "sota009/government_x")


class IndependenceTest(unittest.TestCase):
    """The portal can never be mistaken for the application release, or the other way round."""

    workflow = (ROOT / ".github/workflows/factory-portal.yml").read_text(encoding="utf-8")
    app_workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")

    def jobs(self) -> dict[str, str]:
        body = self.workflow.split("\njobs:\n", 1)[1]
        parts = re.split(r"(?m)^  ([a-z-]+):\n", body)
        return dict(zip(parts[1::2], parts[2::2]))

    def steps(self, job: str) -> list[str]:
        return re.split(r"(?m)^      - ", self.jobs()[job].split("    steps:\n", 1)[1])[1:]

    def test_the_application_release_is_not_affected(self) -> None:
        """It reads the deployment records of `production`; the portal's jobs leave none there."""
        repo = FakeRepo(SHA1)
        repo.api = lambda path: repo.paths.append(path) or []  # type: ignore[method-assign]
        self.assertIsNone(rl.last_production_sha(repo))
        self.assertEqual(repo.paths, ["deployments?environment=production&per_page=100&page=1"])
        jobs = self.jobs()
        self.assertEqual(list(jobs), ["plan", "build", "preview", "production"])
        blocks = {job: re.findall(r"(?m)^    environment:\n((?:      .*\n)+)", text) for job, text in jobs.items()}
        wanted = [f"      name: {fp.ENVIRONMENT}\n      deployment: false\n"]
        self.assertEqual(blocks, {"plan": [], "build": [], "preview": wanted, "production": wanted})
        self.assertNotIn("\n      url:", self.workflow)
        self.assertNotEqual(fp.VERSION_FILE, rl.VERSION_FILE)
        self.assertNotIn(fp.PROJECT, {SHARED["DEV_PAGES_PROJECT"], SHARED["PROD_PAGES_PROJECT"]})
        group = re.search(r"(?m)^concurrency:\n  group: (\S+)\n  cancel-in-progress: false$", self.workflow)
        self.assertEqual(group and group.group(1), "factory-portal")
        self.assertNotIn("group: factory-portal", self.app_workflow)
        ours = set(re.findall(r"(?m)^\s+name: (\S+)\n\s+path:", self.workflow))
        theirs = set(re.findall(r"(?m)^\s+name: (\S+)\n\s+path:", self.app_workflow))
        self.assertTrue(ours and all(name.startswith("factory-portal-") for name in ours) and not ours & theirs)
        self.assertNotIn("factory_portal", self.app_workflow)

    def test_no_new_setting_is_needed(self) -> None:
        """Only what the repository already had for this site: the account id and the upload token."""
        self.assertEqual(set(re.findall(r"secrets\.([A-Z_]+)", self.workflow)), {"CLOUDFLARE_API_TOKEN"})
        self.assertEqual(set(re.findall(r"vars\.([A-Z_]+)", self.workflow)),
                         {"CLOUDFLARE_ACCOUNT_ID", "RELEASE_REQUIRED_CHECK", "DEV_PAGES_PROJECT", "DEV_URL",
                          "PROD_PAGES_PROJECT", "PROD_URL"})
        for word in ("factory-dev", "factory-production", "FACTORY_PAGES", "CF_ACCESS_CLIENT", "project create"):
            self.assertFalse(word in self.workflow, word)
        source = (ROOT / "deploy/factory_portal_pages.py").read_text(encoding="utf-8")
        for word in ("FACTORY_PAGES", "CF_ACCESS_CLIENT_ID", '"project", "create"', "factory-dev"):
            self.assertFalse(word in source, word)

    def test_the_token_is_given_to_the_upload_steps_only(self) -> None:
        holders = []
        for job in self.jobs():
            for step in self.steps(job):
                if "secrets." in step:
                    holders.append((job, re.search(r"factory_portal_pages\.py (\S+) --stage (\S+)", step).groups()))
                    self.assertEqual(step.count("${{ secrets."), 1)
                    self.assertNotIn("uses:", step)
                if "factory_portal_pages.py verify" in step:
                    self.assertNotIn("CLOUDFLARE_API_TOKEN", step)
        self.assertEqual(holders, [("preview", ("upload", "preview")), ("production", ("upload", "production"))])
        head = self.workflow.split("\njobs:\n", 1)[0]
        self.assertNotIn("secrets.", head)
        for job in ("preview", "production"):  # no job-level env carries it into the verify step
            self.assertNotIn("secrets.", self.jobs()[job].split("    steps:\n", 1)[0])

    def test_nothing_else_writes_to_the_public_site(self) -> None:
        """One writer: no other workflow or deploy command can put the recorded demo on the public project."""
        workflows = {path.name: path.read_text(encoding="utf-8")
                     for path in (ROOT / ".github/workflows").glob("*.y*ml")}
        self.assertNotIn("release-factory.yml", workflows)
        self.assertEqual(fp.PROJECT, "clearpath-factory")
        for name, text in workflows.items():
            if name != "factory-portal.yml":
                for word in (fp.PROJECT, "factory_portal_pages", "FACTORY_PAGES_", "gov/demo"):
                    self.assertFalse(word in text, f"{name} mentions {word}")
        release_source = (ROOT / "deploy/release.py").read_text(encoding="utf-8")
        for gone in (fp.PROJECT, "gov/demo", "FACTORY_DEMO", '"project", "create"'):
            self.assertFalse(gone in release_source, f"deploy/release.py mentions {gone}")
        self.assertFalse([name for name in dir(rl) if "factory" in name.lower()])
        self.assertEqual(self.workflow.count("npx"), 0)  # uploads go through factory_portal_pages.py upload
        self.assertEqual(re.findall(r"factory_portal_pages\.py upload --stage (\S+)", self.workflow),
                         [fp.PREVIEW, fp.PRODUCTION])

    def test_actions_are_the_pinned_ones_of_the_application_release(self) -> None:
        pinned = set(re.findall(r"uses: (\S+@[0-9a-f]{40})", self.app_workflow))
        used = set(re.findall(r"uses: (\S+)", self.workflow))
        self.assertTrue(used and used <= pinned, used - pinned)

    def test_production_only_follows_a_verified_preview_of_the_same_commit(self) -> None:
        jobs = self.jobs()
        self.assertIn("needs.preview.outputs.verified == 'true'", jobs["production"])
        self.assertIn("verified: ${{ steps.verify.outputs.verified }}", jobs["preview"])
        self.assertIn('--verdict "$RUNNER_TEMP/preview/verdict.json"', jobs["production"])
        # A waiting build writes no `current`, so nothing is uploaded.
        for job in ("preview", "production"):
            self.assertIn("needs.build.outputs.current == 'false'", jobs[job])
            self.assertEqual(jobs[job].count('--sha "$SHA" --digest "$DIGEST"'), 2)
            self.assertIn("DIGEST: ${{ needs.build.outputs.digest }}", jobs[job])
        self.assertIn("if: steps.build.outputs.current == 'false'", jobs["build"])
        self.assertIn('--event "$EVENT"', jobs["build"])
        head = self.workflow.split("\njobs:\n", 1)[0]
        self.assertIn("  SHA: ${{ github.sha }}\n", head)
        self.assertIn("    workflows: [pr-checks]\n    types: [completed]\n    branches: [main]\n", head)
        self.assertNotIn("ref:", self.workflow)  # nothing but the run's own commit is checked out
        for line in self.workflow.splitlines():  # no expression inside a shell command
            if line.lstrip().startswith(("python3 ", "--", "echo ", "exit ")):
                self.assertNotIn("${{", line)


class CommandLineTest(Portal):
    def run_cli(self, argv: list[str], env: dict) -> tuple[int, dict]:
        out = self.tmp / f"output{len(list(self.tmp.iterdir()))}"
        with mock.patch.dict(os.environ, {**env, "GITHUB_OUTPUT": str(out)}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(rl, "http_get", self.cloud.fetch), mock.patch.object(fp.time, "sleep"), \
                mock.patch.object(fp, "run_wrangler", self.cloud.wrangler):
            code = fp.main(argv)
        lines = out.read_text(encoding="utf-8").splitlines() if out.exists() else []
        return code, dict(line.split("=", 1) for line in lines)

    def package(self, extra: str = "") -> dict:
        package = self.tmp / "factory_portal"
        package.mkdir()
        (package / "__main__.py").write_text(
            "import sys\nfrom pathlib import Path\nout = Path(sys.argv[3])\n" + WRITE_SMALLEST + extra,
            encoding="utf-8")
        return {**SHARED, "PATH": os.environ.get("PATH", "")}

    def test_the_whole_run_from_build_to_the_public_site(self) -> None:
        env = self.package()
        site = str(self.tmp / "one")
        with contextlib.chdir(self.tmp):
            code, built = self.run_cli(["build", "--sha", SHA1, "--out", site, "--event", "schedule"], env)
            self.assertEqual((code, built["state"], built["current"]), (0, "built", "false"))
            common = ["--site", site, "--sha", SHA1, "--digest", built["digest"]]
            verdict = str(self.tmp / "preview.json")
            code, uploaded = self.run_cli(["upload", "--stage", "preview", *common], {**env, "CLOUDFLARE_API_TOKEN": TOKEN})
            self.assertEqual((code, uploaded), (0, {"url": f"https://00000001.{HOST}", "uploaded": "true"}))
            self.assertEqual(self.run_cli(["verify", "--stage", "preview", *common, "--url", uploaded["url"],
                                           "--out", verdict], {**env, "CLOUDFLARE_API_TOKEN": TOKEN})[0], 1)
            code, verified = self.run_cli(["verify", "--stage", "preview", *common, "--url", uploaded["url"],
                                           "--out", verdict], env)
            self.assertEqual((code, verified), (0, {"verified": "true"}))
            self.assertEqual(self.run_cli(["upload", "--stage", "production", *common],
                                          {**env, "CLOUDFLARE_API_TOKEN": TOKEN})[0], 1)  # no verdict
            code, published = self.run_cli(["upload", "--stage", "production", *common, "--verdict", verdict],
                                           {**env, "CLOUDFLARE_API_TOKEN": TOKEN})
            self.assertEqual((code, published), (0, {"url": fp.SITE_URL, "uploaded": "true"}))
            code, verified = self.run_cli(["verify", "--stage", "production", *common, "--url", published["url"],
                                           "--out", str(self.tmp / "production.json")], env)
            self.assertEqual((code, verified), (0, {"verified": "true"}))
            self.assertEqual(self.cloud.uploads, [fp.PREVIEW_BRANCH, fp.PRODUCTION_BRANCH])
            self.assertEqual(self.cloud.with_token(), {API_HOST})
            # The next run of the same commit: the public site is current, nothing is uploaded.
            code, again = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "two"), "--event", "schedule"], env)
            self.assertEqual((code, again["current"], again["digest"]), (0, "true", built["digest"]))
            code, newer = self.run_cli(["build", "--sha", SHA2, "--out", str(self.tmp / "three")], env)
            self.assertEqual((code, newer["current"]), (0, "false"))
            # A preview that does not serve the build fails the step and writes no `verified`.
            self.cloud.content[f"00000001.{HOST}"]["index.html"] = b"other"
            self.assertEqual(self.run_cli(["verify", "--stage", "preview", *common, "--url", uploaded["url"],
                                           "--out", verdict], env), (1, {}))
            self.assertFalse(json.loads(Path(verdict).read_text())["verified"])

    def test_build_waits_while_the_dashboard_is_not_the_monitor_with_real_data(self) -> None:
        env = self.package(f"(out / 'dashboard' / 'index.html').write_text({REPLAY!r})\n"
                           "(out / 'dashboard' / 'dashboard-app.js').write_text('')\n")
        with contextlib.chdir(self.tmp):
            for number, event in enumerate(rl.AUTOMATIC_EVENTS):
                argv = ["build", "--sha", SHA1, "--out", str(self.tmp / f"wait{number}"), "--event", event]
                self.assertEqual(self.run_cli(argv, env), (0, {"state": "waiting"}))  # no `current`: jobs skip
            for extra in (["--event", "workflow_dispatch"], []):
                code, outputs = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / f"ask{len(extra)}"),
                                              *extra], env)
                self.assertEqual((code, outputs), (1, {}))
        self.assertEqual(self.cloud.requests, [])

    def test_build_waits_while_the_real_data_cannot_be_read(self) -> None:
        env = self.package()
        del self.cloud.snapshots["index.json"]
        with contextlib.chdir(self.tmp):
            self.assertEqual(self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "w"), "--event", "schedule"],
                                          env), (0, {"state": "waiting"}))
            self.assertEqual(self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / "x")], env)[0], 1)
        self.assertEqual(self.cloud.hosts(), {fp.DATA_HOST})


if __name__ == "__main__":
    unittest.main()
