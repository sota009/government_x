"""The build publishes an explicit allowlist and the result works from a plain static file server."""
from __future__ import annotations

import contextlib
import functools
import http.server
import io
import json
import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from ci.common import SECRET_PATTERNS
from factory_portal import build

ROOT = build.default_root()
FORM = """name: App request
body:
  - type: textarea
    id: request
    attributes:
      label: What should be built
"""


def built(tmp: str, **kwargs) -> Path:
    out = Path(tmp) / "site"
    with contextlib.redirect_stderr(io.StringIO()):
        build.build(out, **kwargs)
    return out


def published(out: Path) -> list[str]:
    return sorted(p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file())


class BuildTest(unittest.TestCase):
    def test_only_allowlisted_files_are_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            files = published(out)
        self.assertEqual(files, sorted([*build.ASSETS, *build.GENERATED]))
        for name in files:
            self.assertRegex(name, r"^(index\.html|404\.html|static/|capabilities/catalog\.json$|dashboard/|demo/)")
            self.assertRegex(name, r"\.(html|js|css|json|jsonl)$")
        for src in build.ASSETS.values():
            parts = Path(src).parts
            self.assertNotIn(parts[0], build.FORBIDDEN_SOURCE_ROOTS, src)
            self.assertFalse(build.FORBIDDEN_PARTS.intersection(parts), src)

    def test_unsafe_sources_are_refused(self):
        for rel in ("app/index.html", "intake/tests/helpers.py", "intake/.state/x.json", "gov/../app/a.js",
                    ".github/workflows/release.yml", "gov/demo/nope.js"):
            with self.assertRaises(build.BuildError, msg=rel):
                build._source(ROOT, rel)

    def test_demo_replay_is_published_unmodified_with_everything_it_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            for dest, src in build.ASSETS.items():
                if dest.startswith(build.DEMO) or dest.endswith("capabilities/catalog.json"):
                    self.assertEqual((out / dest).read_bytes(), (ROOT / src).read_bytes(), dest)
                if dest.startswith(build.DEMO):
                    self.assertTrue(src.startswith("gov/demo/"), src)
            html = (out / build.DEMO / "index.html").read_text(encoding="utf-8")
            app = (out / build.DEMO / "dashboard-app.js").read_text(encoding="utf-8")
            refs = set(re.findall(r'<script[^>]*\ssrc="(\./[^"]+)"', html))
            refs |= set(re.findall(r'fetch\(\s*"(\.{1,2}/[^"]+)"', app))
            for pair in re.findall(r'\[\s*"(\.\./[^"]+)"\s*,\s*"(\./[^"]+)"\s*\]', app):
                refs.update(pair)
            refs |= set(re.findall(r'"(\./[^"]+\.jsonl)"', app))
            index = json.loads((out / build.DEMO / "data/accountability/index.json").read_text(encoding="utf-8"))
            for incident in index["incidents"]:
                refs.add(f"./data/accountability/{incident['file']}")
                refs |= {f"./data/accountability/{rel}" for rel in incident.get("published", {}).values()}
            self.assertGreaterEqual(len(refs), 16)
            self.assertIn("../capabilities/catalog.json", refs)
            for ref in refs:
                target = (out / build.DEMO / ref).resolve()
                self.assertTrue(target.is_file(), ref)
                self.assertIn(out.resolve(), target.parents, ref)
            # Nothing else is fetched at run time: no API host, no absolute path into the repository.
            self.assertFalse(re.findall(r"localhost|127\.0\.0\.1|/api/", html + app))

    def test_replay_text_is_english_and_the_live_monitor_keeps_its_source(self):
        cjk = re.compile(r"[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            for name in published(out):
                if name.startswith("demo/") and name.endswith((".html", ".js", ".css", ".json", ".jsonl")):
                    self.assertIsNone(cjk.search((out / name).read_text(encoding="utf-8")), name)
            replay = json.loads((out / build.DEMO / "data/gov_baseline.json").read_text(encoding="utf-8"))
            live = json.loads((out / "dashboard/data/gov_baseline.json").read_text(encoding="utf-8"))
            source = json.loads((ROOT / "gov/demo/data/gov_baseline.json").read_text(encoding="utf-8"))
            self.assertEqual(live, source)
        english = json.loads((ROOT / "gov/demo/replay-data/gov_baseline.json").read_text(encoding="utf-8"))

        def compare(a, b, path):
            # Same structure and values, except that each name the source writes in Japanese is English in the replay.
            if isinstance(a, dict):
                self.assertEqual(sorted(a), sorted(b), path)
                for key in a:
                    compare(a[key], b[key], f"{path}.{key}")
            elif isinstance(a, list):
                self.assertEqual(len(a), len(b), path)
                for i, (x, y) in enumerate(zip(a, b)):
                    compare(x, y, f"{path}[{i}]")
            elif path.endswith(".name") and cjk.search(a):
                self.assertIsNone(cjk.search(b), path)
                self.assertTrue(b, path)
            else:
                self.assertEqual(a, b, path)

        compare(source, replay, "gov_baseline")
        compare(source, english, "gov_baseline")
        self.assertEqual(replay, english)
        self.assertNotEqual(replay, source)

    def test_dashboard_is_the_live_page_and_the_replay_is_labelled_as_a_demo(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            live = (out / "dashboard/detail/index.html").read_text(encoding="utf-8")
            demo = (out / "demo/index.html").read_text(encoding="utf-8")
            form = (out / "index.html").read_text(encoding="utf-8")
            self.assertEqual((out / "static/dashboard.js").read_bytes(),
                             (ROOT / "factory_portal/static/dashboard.js").read_bytes())
        # /dashboard/detail/ is the plain evidence page: its own script, the build's config, no sample data.
        self.assertNotIn("{{", live)
        self.assertEqual(re.findall(r'<script src="([^"]+)"', live), ["/static/config.js", "/static/dashboard.js"])
        self.assertIn('<h1 id="title">', live)
        self.assertIn('<div id="app">', live)
        self.assertIn(f"https://github.com/{build.REPO}/issues?q=is%3Aissue+label%3Atarget%3Aapp", live)
        self.assertFalse(re.findall(r"dashboard-app|demo-copy|sample-log|synthetic", live))
        self.assertEqual(re.findall(r'href="(/[^"]*)"', live),
                         ["/static/app.css", "/static/portal.css", "/static/dashboard.css", "/", "/dashboard/", "/demo/"])
        self.assertRegex(live, r'<a class="nav-link" href="/demo/">Recorded demo</a>')
        # The recorded replay is reachable only as a demo, and says so above the replay itself.
        self.assertIn("<title>Demo", demo)
        self.assertRegex(demo, r"<strong>Demo</strong>[^<]*not the progress of real requests")
        self.assertRegex(demo, r'<a class="nav-link" href="/dashboard/">Live request progress</a>')
        self.assertIn('<html lang="en">', demo)
        self.assertIn('title="Demo: recorded sample replay"', demo)
        self.assertEqual(re.findall(r'<iframe[^>]*\ssrc="([^"]+)"', demo), ["/" + build.DEMO])
        self.assertIn('href="/dashboard/"', demo)
        self.assertLess(demo.index("<strong>Demo</strong>"), demo.index("<iframe"))
        self.assertNotIn("<script", demo)
        # The form leads to the live page by name; nothing links straight into the replay.
        self.assertRegex(form, r'<a class="nav-link" href="/dashboard/">View request progress</a>')
        for page in (live, form):
            self.assertNotIn(build.DEMO, page)

    def test_dashboard_is_the_factory_monitor_wired_to_real_data(self):
        source = (ROOT / "gov/demo/dashboard.html").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            files = published(out)
            page = (out / "dashboard/index.html").read_text(encoding="utf-8")
            replay = (out / build.DEMO / "index.html").read_text(encoding="utf-8")
            others = [(out / name).read_text(encoding="utf-8") for name in files
                      if name.endswith(".html") and name != "dashboard/index.html"]
            for name in build._DASHBOARD_SCRIPTS:
                self.assertEqual((out / "dashboard" / name).read_bytes(), (ROOT / "gov/demo" / name).read_bytes())
        # The monitor of gov/demo itself: the same markup and styles, down to the byte, outside the three edits.
        body = lambda text: text[text.index("<body>"):text.index('<script src="./demo-copy.js">')]  # noqa: E731
        self.assertEqual(body(page), body(source))
        styles = lambda text: text[text.index("<style>"):text.index("</style>", text.index("<style>"))]  # noqa: E731
        self.assertGreater(len(styles(source)), 10_000)
        self.assertEqual(styles(page), styles(source))
        for marker in ('id="appRail"', 'id="runList"', 'id="factoryStages"', 'id="gateList"', 'id="viewNav"', 'id="pipelineRoot"'):
            self.assertEqual(page.count(marker), 1, marker)
        # ... with the collector and the feeding script after the monitor's own scripts, and marked as live.
        self.assertEqual(re.findall(r'<script src="([^"]+)"', page), [
            "./demo-copy.js", "./motion-widgets.js", "./factory-board.js", "./accountability-redact.js", "./dashboard-app.js",
            "/static/config.js", "/static/dashboard.js", "/static/monitor.js"])
        self.assertEqual(page.count(build.MONITOR_META), 1)
        self.assertLess(page.index(build.MONITOR_META), page.index("</head>"))
        self.assertNotIn("<base", page)
        # Before static/monitor.js has replaced them, the places whose first text is the sample's are hidden;
        # that script removes the guard only after writing its own text there.
        self.assertEqual(page.count(build.MONITOR_GUARD), 1)
        self.assertLess(page.index(build.MONITOR_GUARD), page.index("<style>"))
        hidden = re.search(r'<style id="factory-live-guard">([^{]+)\{visibility:hidden\}</style>', page).group(1).split(",")
        self.assertEqual(sorted(hidden), ["#commandPalette", "#demoDataNote", "#morphIsland", "#promoStrip", "#railSub", "#storageMeter", "#viewNav"])
        for selector in hidden:
            self.assertEqual(page.count(f'id="{selector[1:]}"'), 1, selector)
        # Outside those places nothing shown before the first read carries the sample's wording
        # (everything under #content is hidden by the page itself until its first render).
        first = body(page)
        first = first[:first.index('<div id="content" hidden>')]
        first = re.sub(r'<nav class="nav-views" id="viewNav">.*?</nav>', "", first, flags=re.S)
        for name in ("railSub", "demoDataNote"):
            first, count = re.subn(rf'<p [^>]*id="{name}"[^>]*>[^<]*</p>', "", first)
            self.assertEqual(count, 1, name)
        self.assertFalse(re.findall(r">[^<>]*(?:synthetic|sample|demo|passed)[^<>]*<", first, re.I))
        for other in others:
            self.assertNotIn("factory-dashboard-source", other)
            self.assertNotEqual(other, page)
        # No recorded run can appear on it: the embedded sample log is gone and the recorded logs are not beside it.
        self.assertIn("run_ward_office_procedures", replay)
        self.assertIn('const EMBEDDED_LOG = "";', page)
        self.assertFalse(re.findall(r"run_ward_office|run_once_only|task_f[0-9]", page))
        self.assertFalse([name for name in files if name.startswith("dashboard/") and name.endswith(".jsonl")])
        self.assertEqual([name for name in files if name.startswith("dashboard/") and name.endswith(".html")],
                         ["dashboard/detail/index.html", "dashboard/index.html"])
        # A monitor page this build cannot wire is an error, never a silently published sample.
        for broken in (source.replace('<script src="./dashboard-app.js"></script>', ""), source.replace("const EMBEDDED_LOG", "const LOG"),
                       source.replace('<meta charset="utf-8">', "")):
            with self.assertRaises(build.BuildError):
                build.monitor_page(broken)

    def test_form_page_is_wired_to_the_official_issue_form(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            html = (out / "index.html").read_text(encoding="utf-8")
            config_js = (out / "static/config.js").read_text(encoding="utf-8")
        self.assertNotIn("{{", html)
        self.assertIn('href="/dashboard/"', html)
        self.assertIn(f"github.com/{build.REPO}", html)
        self.assertIn('href="https://github.com/sota009/government_x/issues/new?template=app-request.yml"', html)
        self.assertEqual(len(re.findall(r"<textarea[^>]*\srequired", html)), 1)
        self.assertEqual(len(re.findall(r'<button type="submit"', html)), 1)
        # The request and the send button come first; the optional picker is folded below them.
        order = [html.index(mark) for mark in ('<textarea id="text"', f"github.com/{build.REPO}</a>",
                                                '<button type="submit"', 'id="tooLong"',
                                                '<details class="panel" id="capPicker" hidden>')]
        self.assertEqual(order, sorted(order))
        self.assertNotRegex(html, r"<details[^>]*\sopen")
        self.assertIn('<summary id="capSummary">Capabilities</summary>', html)
        self.assertIn('role="group" aria-labelledby="capSummary"', html)
        self.assertNotIn("<p class=\"hint", html)
        # Everything the visitor can see on the form is English (#85).
        japanese = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
        self.assertIn('<html lang="en">', html)
        for name in ("index.html", "404.html", "static/portal.js"):
            self.assertIsNone(japanese.search((ROOT / "factory_portal/static" / name.split("/")[-1]).read_text(encoding="utf-8")), name)
        self.assertFalse(re.findall(r"/api/|localhost|127\.0\.0\.1|token", html, re.I))
        config = json.loads(config_js.split("=", 1)[1].rstrip(";\n"))
        self.assertEqual(config, build.portal_config())
        self.assertEqual(config["field"], "request")
        self.assertEqual((config["repo"], config["operator"]), (build.REPO, build.OPERATOR))
        js = (ROOT / "factory_portal/static/portal.js").read_text(encoding="utf-8")
        self.assertFalse(re.findall(r"api\.github\.com|/api/|Authorization|XMLHttpRequest|method:", js))

    def test_no_secrets_in_the_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            for name in published(out):
                text = (out / name).read_text(encoding="utf-8")
                for rule, pattern in SECRET_PATTERNS:
                    self.assertIsNone(re.search(pattern, text), f"{rule} in {name}")

    def test_output_directory_must_be_new_or_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "keep.txt").write_text("mine", encoding="utf-8")
            with self.assertRaises(build.BuildError):
                build.build(Path(tmp))
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["keep.txt"])
        with self.assertRaises(build.BuildError):
            build.build(ROOT)
        with self.assertRaises(build.BuildError):
            build.build(ROOT.parent)

    def test_issue_form_field_is_checked(self):
        build.check_field_id("request")
        for bad in ("", "何を", "a b", "a.b", "a&b", "title", "body", "template"):
            with self.assertRaises(build.BuildError, msg=bad):
                build.check_field_id(bad)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(build.check_issue_form(root))
            path = root / build.ISSUE_TEMPLATE_PATH
            path.parent.mkdir(parents=True)
            path.write_text(FORM, encoding="utf-8")
            self.assertTrue(build.check_issue_form(root))
            path.write_text(FORM.replace("id: request", "id: details"), encoding="utf-8")
            with self.assertRaises(build.BuildError):
                build.check_issue_form(root)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(build.main(["build", "--out", str(Path(tmp) / "site")]), 0)
            self.assertTrue((Path(tmp) / "site/dashboard/index.html").is_file())
            self.assertEqual(build.main(["build", "--out", str(Path(tmp) / "site")]), 1)


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class StaticServingTest(unittest.TestCase):
    """Every published file is reachable from a plain file server; there is no API behind it."""

    def test_form_and_dashboard_are_served_statically(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Quiet, directory=str(out)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"

            def get(path: str) -> bytes:
                with urllib.request.urlopen(base + path, timeout=10) as res:
                    self.assertEqual(res.status, 200, path)
                    return res.read()

            try:
                self.assertIn("App request", get("/").decode("utf-8"))
                self.assertEqual(get("/dashboard/"), (out / "dashboard/index.html").read_bytes())
                self.assertEqual(get("/dashboard/index.html"), (out / "dashboard/index.html").read_bytes())
                self.assertEqual(get("/dashboard/?issue=57"), (out / "dashboard/index.html").read_bytes())
                self.assertEqual(get("/demo/"), (out / "demo/index.html").read_bytes())
                self.assertEqual(get("/" + build.DEMO), (ROOT / "gov/demo/dashboard.html").read_bytes())
                for name in published(out):
                    body = get("/" + name)
                    if name.endswith(".json"):
                        json.loads(body)
                # What the form and the dashboard request, resolved the way a browser would.
                catalog = json.loads((ROOT / "gov/capabilities/catalog.json").read_text(encoding="utf-8"))
                config = build.portal_config()
                self.assertEqual(json.loads(get(config["catalogUrl"])), catalog)
                # Snapshots: a same-origin preview first, then this repository's public data branch. The build
                # itself publishes neither.
                self.assertEqual(config["dataUrls"], [
                    "/dashboard-data/", "https://raw.githubusercontent.com/sota009/government_x/dashboard-data/"])
                with self.assertRaises(urllib.error.HTTPError) as missing:
                    get("/dashboard-data/index.json")
                missing.exception.close()
                self.assertEqual(json.loads(get("/" + build.DEMO + "../capabilities/catalog.json")), catalog)
                for path in ("/api/status", "/api/capabilities", "/api/submit", "/app/index.html"):
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        get(path)
                    self.assertEqual(caught.exception.code, 404, path)
                    caught.exception.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
