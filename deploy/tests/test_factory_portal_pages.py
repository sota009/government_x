"""Tests for the factory portal's Pages deployment. All data here is fictional.

Run from the repository root:
    python3 -m unittest discover -s deploy/tests -p 'test_*.py'

Nothing here reaches GitHub or Cloudflare: `Cloud` imitates the two Pages
projects (dev behind Access with its login redirect and service token,
production public, the redirects of Pages) and `wrangler` is a function that
copies the site into it.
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
PUBLIC_ENV, DEV_TOKEN = fp.PRODUCTION, ("id-" + fp.DEV, "secret-" + fp.DEV)
# What a stand-in for the real `python3 -m factory_portal` writes: the smallest deployable portal.
SMALLEST = {"index.html": SITE["index.html"], "static/portal.css": "", "static/portal.js": "",
            "static/dashboard.js": "", "static/config.js": CONFIG, "dashboard/index.html": MONITOR,
            "demo/index.html": "demo"}
WRITE_SMALLEST = "".join(
    f"(out / {rel!r}).parent.mkdir(parents=True, exist_ok=True)\n(out / {rel!r}).write_text({text!r})\n"
    for rel, text in SMALLEST.items())


def env_of(name: str, **changes: str) -> dict:
    """What the workflow passes to a job of one Environment: the public one has no service token."""
    access = {} if name in fp.PUBLIC else {"CF_ACCESS_CLIENT_ID": f"id-{name}",
                                           "CF_ACCESS_CLIENT_SECRET": f"secret-{name}"}
    return {**SHARED, "REPO": REPO, "FACTORY_PAGES_PROJECT": fp.EXPECTED_PROJECT[name],
            "FACTORY_PAGES_URL": URLS[name], "CLOUDFLARE_API_TOKEN": f"api-{name}", **access, **changes}


def builder_of(files: dict):
    def builder(root: Path, dest: Path) -> None:
        for rel, text in files.items():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            (dest / rel).write_text(text, encoding="utf-8")
    return builder


class Cloud:
    """The two Pages projects (dev behind Access, production public), their uploads and every request made."""

    def __init__(self) -> None:
        self.content: dict[str, dict[str, bytes]] = {host: {} for host in HOSTS.values()}
        self.uploads: list[str] = []
        self.requests: list[tuple[str, bool]] = []
        self.urls: list[str] = []
        self.public: set[str] = {HOSTS[name] for name in fp.PUBLIC}
        self.redirects: dict[str, str] = {}
        self.keeps_query = True
        self.snapshots: dict[str, object] = dict(SNAPSHOTS)  # the public snapshots of the real requests
        self.read: list[str] = []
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
        query = f"?{link.query}" if link.query and self.keeps_query else ""
        sent = dict(headers or {})
        self.requests.append((host, bool(sent)))
        self.urls.append(url)
        if host == fp.DATA_HOST:
            name = url.removeprefix(DATA)
            self.read.append(name)
            if sent or name == url or name not in self.snapshots:
                return 404, "", b"404: Not Found"
            document = self.snapshots[name]
            return 200, "", document if isinstance(document, bytes) else json.dumps(document).encode()
        name = next((n for n, h in HOSTS.items() if h == host), None)
        allowed = name is not None and sent.get("CF-Access-Client-Id") == f"id-{name}" \
            and sent.get("CF-Access-Client-Secret") == f"secret-{name}"
        site = next((h for h in HOSTS.values() if host == h or host.endswith("." + h)), host)
        if site not in self.public and not allowed:
            return 302, f"https://{TEAM}/cdn-cgi/access/login/{host}", b""
        if path in self.redirects:
            return 302, self.redirects[path], b""
        files = self.content.get(host, {})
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
            self.cloud.content[host]["static/dashboard.js"] = b"changed on the way"
        self.cloud.after_upload = corrupt
        dev = self.deploy(fp.DEV, site, info)
        self.assertFalse(dev["verified"])
        self.assertEqual([item["path"] for item in dev["failures"]], ["/static/dashboard.js"])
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
               {**dev, "url": "https://elsewhere.example.org"}, {**dev, "failures": [{"path": "/"}]},
               {**dev, "routes": dev["routes"][:-1]}, {key: value for key, value in dev.items() if key != "routes"},
               {**dev, "pages": ["/", "/dashboard/"]}]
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

    def test_a_public_dev_is_never_uploaded_to(self) -> None:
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
        self.assertEqual({host for host, _ in self.cloud.requests},
                         {HOSTS[fp.DEV], "abc123." + HOSTS[fp.DEV], fp.DATA_HOST})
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
            "secrets not set on the factory-dev environment: CF_ACCESS_CLIENT_SECRET": {"CF_ACCESS_CLIENT_SECRET": ""},
            "secrets not set on the factory-dev environment: CLOUDFLARE_API_TOKEN": {"CLOUDFLARE_API_TOKEN": ""},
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


class PublicAddressTest(Portal):
    """The addresses people open: /dashboard and /dashboard/?issue=N on the public site's own host."""

    def routes(self, name: str = fp.DEV) -> list[str]:
        host = HOSTS[name]
        return [url for url in self.cloud.urls if url.startswith(f"https://{host}/dashboard")]

    def test_shared_addresses_reach_the_built_page_with_the_issue_number(self) -> None:
        site, info = self.build()
        dev, production = self.release(site, info)
        self.assertEqual(dev["routes"], ["/dashboard", "/dashboard?issue=68", "/dashboard/?issue=68"])
        self.assertEqual((production["routes"], production["verified"], production["public"], dev["public"]),
                         (dev["routes"], True, True, False))
        for name in (fp.DEV, fp.PRODUCTION):
            asked = self.routes(name)
            for url in ("/dashboard", "/dashboard?issue=68", "/dashboard/?issue=68", "/dashboard/"):
                self.assertIn(f"https://{HOSTS[name]}{url}", asked)

    def test_production_is_read_without_any_credential(self) -> None:
        site, info = self.build()
        self.release(site, info)
        to_production = [sent for host, sent in self.cloud.requests if host.endswith(HOSTS[fp.PRODUCTION])]
        self.assertTrue(to_production and not any(to_production))
        # Even if someone stores a service token on the public Environment, it is not sent.
        self.cloud = Cloud()
        dev = self.deploy(fp.DEV, site, info)
        self.deploy(fp.PRODUCTION, site, info, dev, CF_ACCESS_CLIENT_ID="id-x", CF_ACCESS_CLIENT_SECRET="secret-x")
        self.assertFalse(any(sent for host, sent in self.cloud.requests if host.endswith(HOSTS[fp.PRODUCTION])))
        self.assertEqual(fp.secrets_of(fp.PRODUCTION), ("CLOUDFLARE_API_TOKEN",))

    def test_a_login_page_on_production_is_not_a_deployment(self) -> None:
        site, info = self.build()
        dev = self.deploy(fp.DEV, site, info)
        self.cloud.public.clear()
        with self.assertRaisesRegex(rl.GuardError, "login of Cloudflare Access"):
            self.deploy(fp.PRODUCTION, site, info, dev)
        self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV]])
        # Access switched on while the upload is in progress: uploaded, but reported as a failure.
        self.cloud.public.add(HOSTS[fp.PRODUCTION])
        self.cloud.after_upload = lambda host: self.cloud.public.clear()
        with self.assertRaisesRegex(rl.GuardError, "login of Cloudflare Access"):
            self.deploy(fp.PRODUCTION, site, info, dev)

    def test_a_site_that_sends_visitors_elsewhere_is_not_a_deployment(self) -> None:
        site, info = self.build()
        dev = self.deploy(fp.DEV, site, info)
        self.cloud.redirects["/"] = "https://collector.example.net/"
        with self.assertRaisesRegex(rl.GuardError, "another host"):
            self.deploy(fp.PRODUCTION, site, info, dev)
        self.assertNotIn("collector.example.net", {host for host, _ in self.cloud.requests})
        self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV]])

    def test_only_the_built_dashboard_counts_at_the_shared_addresses(self) -> None:
        """Each case breaks the canonical address in one way; dev fails and production is never touched."""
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
            "redirect to a login page": (None, {"/dashboard": login}, True, "another host"),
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
                dev = self.deploy(fp.DEV, site, info)
                failed = {item["path"]: item["detail"] for item in dev["failures"]}
                self.assertFalse(dev["verified"])
                self.assertTrue(set(failed) & set(dev["routes"]), failed)
                self.assertIn(detail, " ".join(failed[name] for name in dev["routes"] if name in failed))
                with self.assertRaisesRegex(rl.GuardError, "did not succeed"):
                    self.deploy(fp.PRODUCTION, site, info, dev)
                self.assertEqual(self.cloud.uploads, [fp.EXPECTED_PROJECT[fp.DEV]])
                self.assertNotIn("collector.example.net", {host for host, _ in self.cloud.requests})
                self.assertNotIn(TEAM, {host for host, _ in self.cloud.requests})

    def test_real_data_is_read_before_anything_is_uploaded(self) -> None:
        site, info = self.build()
        dev, production = self.release(site, info)
        expected = {"source": DATA, "requests": 2, "issue": 68}
        self.assertEqual((dev["data"], production["data"]), (expected, expected))
        self.assertEqual(self.cloud.read, ["index.json", "issue-68.json"] * 2)
        self.assertFalse(any(sent for host, sent in self.cloud.requests if host == fp.DATA_HOST))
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
            for name in (fp.DEV, fp.PRODUCTION):
                with self.subTest(message, name=name):
                    self.cloud = Cloud()
                    for file, document in changes.items():
                        if document is None:
                            del self.cloud.snapshots[file]
                        else:
                            self.cloud.snapshots[file] = document
                    with self.assertRaisesRegex(rl.GuardError, re.escape(message)):
                        self.deploy(name, site, info, dev)
                    self.assertEqual(self.cloud.uploads, [])
                    self.assertEqual({host for host, _ in self.cloud.requests}, {fp.DATA_HOST})
        with self.assertRaisesRegex(rl.GuardError, "another repository"):
            self.deploy(fp.DEV, site, info, REPO="other-org/other-repo")
        with self.assertRaisesRegex(rl.GuardError, "another repository"):
            self.deploy(fp.DEV, site, info, REPO="")
        for verdict in ({**dev, "data": None}, {**dev, "data": {**expected, "source": DATA + "x/"}},
                        {**dev, "data": {**expected, "requests": 0}},
                        {key: value for key, value in dev.items() if key != "data"}):
            with self.subTest(verdict=verdict.get("data")), self.assertRaisesRegex(rl.GuardError, "real data"):
                self.deploy(fp.PRODUCTION, site, info, verdict)

    def test_an_artifact_without_the_monitor_is_not_deployed_even_if_it_was_stamped(self) -> None:
        """deploy does not trust the build step: it reads the artifact it was given."""
        site = self.tmp / "handmade"
        builder_of({**SITE, "dashboard/index.html": REPLAY, "dashboard/dashboard-app.js": ""})(self.tmp, site)
        files = fp.check_tree(site)
        stamp = {"sha": SHA1, "build": fp.build_digest(site, files)}
        (site / fp.VERSION_FILE).write_text(json.dumps(stamp) + "\n", encoding="utf-8")
        info = {"sha": SHA1, "digest": rl.tree_digest(site)}
        with self.assertRaisesRegex(rl.GuardError, "is not the factory monitor with real data"):
            self.deploy(fp.DEV, site, info)
        self.assertEqual((self.cloud.uploads, self.cloud.requests), ([], []))

    def test_requests_are_only_built_for_the_sites_own_host(self) -> None:
        target = rl.Target(fp.PRODUCTION, fp.EXPECTED_PROJECT[fp.PRODUCTION], URLS[fp.PRODUCTION])
        for path, query in (("/dashboard", "issue=68&next=https://collector.example.net"), ("/dashboard", "a b"),
                            ("//collector.example.net/", ""), ("/../x", ""), ("/dashboard?issue=68", "")):
            with self.subTest(path=path, query=query), self.assertRaisesRegex(rl.GuardError, "refusing"):
                fp.site_get(target, path, None, self.cloud.fetch, query)
        self.assertEqual(self.cloud.requests, [])
        self.assertEqual(fp.elsewhere("/dashboard/?issue=68", "a.example.org"), "")
        self.assertEqual(fp.elsewhere("https://a.example.org/x", "a.example.org"), "")
        for location in ("https://b.example.org/x", "http://a.example.org/x", "https://a.example.org:8443/x",
                         "//b.example.org/x", "https://a.example.org:x/"):
            self.assertEqual(fp.elsewhere(location, "a.example.org"), "another host", location)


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
        with self.assertRaisesRegex(rl.GuardError, "must be 'clearpath-factory'"):
            self.check(fp.PRODUCTION, FACTORY_PAGES_PROJECT=fp.EXPECTED_PROJECT[fp.DEV])
        self.assertEqual(self.cloud.requests, [], "no request, with or without a token, before the settings are valid")

    def test_waiting_names_what_the_administrator_has_to_enter(self) -> None:
        reasons = {name: self.check(name, FACTORY_PAGES_PROJECT="", FACTORY_PAGES_URL="")["reasons"][0]
                   for name in (fp.DEV, fp.PRODUCTION)}
        self.assertIn("FACTORY_PAGES_URL=https://clearpath-factory.pages.dev and the secrets CLOUDFLARE_API_TOKEN",
                      reasons[fp.PRODUCTION])
        self.assertNotIn("CF_ACCESS", reasons[fp.PRODUCTION])
        self.assertIn("FACTORY_PAGES_PROJECT=government-x-factory-dev", reasons[fp.DEV])
        self.assertIn("CF_ACCESS_CLIENT_SECRET", reasons[fp.DEV])

    def test_the_public_site_that_still_serves_the_old_demo_is_ready_but_not_current(self) -> None:
        self.cloud.content[HOSTS[fp.PRODUCTION]] = {"index.html": b"old", "dashboard.html": REPLAY.encode()}
        result = self.check(fp.PRODUCTION)
        self.assertEqual((result["state"], result["sha"], result["build"]), ("ready", "", ""))
        self.assertFalse(any(sent for _, sent in self.cloud.requests))
        with self.assertRaisesRegex(rl.GuardError, "secrets not set on the factory-production environment"):
            self.check(fp.PRODUCTION, CLOUDFLARE_API_TOKEN="")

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
        self.live = self.tmp / fp.LIVE_SOURCE
        self.live.parent.mkdir()
        self.live.write_text("", encoding="utf-8")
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
        # deploy reads the artifact itself, so a base that leaves the site stops it there as well.
        handmade = self.tmp / "handmade-base"
        builder_of({**files, "dashboard/index.html": based.replace("/demo/replay/", "//collector.example.net/", 1)})(
            self.tmp, handmade)
        listed = fp.check_tree(handmade)
        (handmade / fp.VERSION_FILE).write_text(
            json.dumps({"sha": SHA1, "build": fp.build_digest(handmade, listed)}) + "\n", encoding="utf-8")
        self.cloud = Cloud()
        with self.assertRaisesRegex(rl.GuardError, "must be a path on the site itself"):
            self.deploy(fp.DEV, handmade, {"sha": SHA1, "digest": rl.tree_digest(handmade)})
        self.assertEqual((self.cloud.uploads, self.cloud.requests), ([], []))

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

    def test_nothing_else_writes_to_the_public_site(self) -> None:
        """One writer: no other workflow or deploy command can put the recorded demo on the public project."""
        workflows = {path.name: path.read_text(encoding="utf-8")
                     for path in (ROOT / ".github/workflows").glob("*.y*ml")}
        self.assertNotIn("release-factory.yml", workflows)
        public = fp.EXPECTED_PROJECT[fp.PRODUCTION]
        self.assertEqual(public, "clearpath-factory")
        for name, text in workflows.items():
            if name != "factory-portal.yml":
                for word in (public, "factory_portal_pages", "FACTORY_PAGES_", "gov/demo"):
                    self.assertFalse(word in text, f"{name} mentions {word}")
        release_source = (ROOT / "deploy/release.py").read_text(encoding="utf-8")
        for gone in (public, "gov/demo", "FACTORY_DEMO", '"project", "create"'):
            self.assertFalse(gone in release_source, f"deploy/release.py mentions {gone}")
        self.assertFalse([name for name in dir(rl) if "factory" in name.lower()])
        jobs = self.jobs()
        for job in ("production-settings", "production"):
            self.assertNotIn("CF_ACCESS_CLIENT", jobs[job])
        self.assertEqual(self.workflow.count("wrangler"), 0)  # uploads go through factory_portal_pages.py deploy
        self.assertEqual(len(re.findall(r"factory_portal_pages\.py deploy --env", self.workflow)), 2)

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
        # A waiting build writes no `current`, so neither Environment is touched.
        for job in ("dev", "production"):
            self.assertIn("needs.build.outputs.current == 'false'", jobs[job])
        self.assertIn("if: steps.build.outputs.current == 'false'", jobs["build"])
        self.assertIn('--event "$EVENT"', jobs["build"])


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
            "import sys\nfrom pathlib import Path\nout = Path(sys.argv[3])\n" + WRITE_SMALLEST,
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
            self.assertEqual((code, third["current"], third["state"]), (0, "false", "built"))

    def test_build_waits_while_the_dashboard_is_not_the_monitor_with_real_data(self) -> None:
        package = self.tmp / "factory_portal"
        package.mkdir()
        early = WRITE_SMALLEST + f"(out / 'dashboard' / 'index.html').write_text({REPLAY!r})\n" \
            "(out / 'dashboard' / 'dashboard-app.js').write_text('')\n"
        (package / "__main__.py").write_text(
            "import sys\nfrom pathlib import Path\nout = Path(sys.argv[3])\n" + early, encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", "")}
        with contextlib.chdir(self.tmp):
            for number, event in enumerate(rl.AUTOMATIC_EVENTS):
                argv = ["build", "--sha", SHA1, "--out", str(self.tmp / f"wait{number}"), "--event", event]
                self.assertEqual(self.run_cli(argv, env), (0, {"state": "waiting"}))  # no `current`: jobs skip
            for extra in (["--event", "workflow_dispatch"], []):
                code, outputs = self.run_cli(["build", "--sha", SHA1, "--out", str(self.tmp / f"ask{len(extra)}"),
                                              *extra], env)
                self.assertEqual((code, outputs), (1, {}))


if __name__ == "__main__":
    unittest.main()
