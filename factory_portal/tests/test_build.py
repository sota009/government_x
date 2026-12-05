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
FORM = """name: 開発要求
body:
  - type: textarea
    id: request
    attributes:
      label: 何を作ってほしいか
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
            self.assertRegex(name, r"^(index\.html|404\.html|static/|capabilities/catalog\.json$|dashboard/)")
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

    def test_dashboard_is_published_unmodified_with_everything_it_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = built(tmp)
            for dest, src in build.ASSETS.items():
                if dest.startswith("dashboard/") or dest.startswith("capabilities/"):
                    self.assertEqual((out / dest).read_bytes(), (ROOT / src).read_bytes(), dest)
            html = (out / "dashboard/index.html").read_text(encoding="utf-8")
            app = (out / "dashboard/dashboard-app.js").read_text(encoding="utf-8")
            refs = set(re.findall(r'<script[^>]*\ssrc="(\./[^"]+)"', html))
            refs |= set(re.findall(r'fetch\(\s*"(\.{1,2}/[^"]+)"', app))
            for pair in re.findall(r'\[\s*"(\.\./[^"]+)"\s*,\s*"(\./[^"]+)"\s*\]', app):
                refs.update(pair)
            refs |= set(re.findall(r'"(\./[^"]+\.jsonl)"', app))
            index = json.loads((out / "dashboard/data/accountability/index.json").read_text(encoding="utf-8"))
            for incident in index["incidents"]:
                refs.add(f"./data/accountability/{incident['file']}")
                refs |= {f"./data/accountability/{rel}" for rel in incident.get("published", {}).values()}
            self.assertGreaterEqual(len(refs), 16)
            for ref in refs:
                target = (out / "dashboard" / ref).resolve()
                self.assertTrue(target.is_file(), ref)
                self.assertIn(out.resolve(), target.parents, ref)
            # Nothing else is fetched at run time: no API host, no absolute path into the repository.
            self.assertFalse(re.findall(r"localhost|127\.0\.0\.1|/api/", html + app))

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
        self.assertIn('<summary id="capSummary">使う機能</summary>', html)
        self.assertIn('role="group" aria-labelledby="capSummary"', html)
        self.assertNotIn("<p class=\"hint", html)
        self.assertFalse(re.findall(r"/api/|localhost|127\.0\.0\.1|token", html, re.I))
        config = json.loads(config_js.split("=", 1)[1].rstrip(";\n"))
        self.assertEqual(config, build.portal_config())
        self.assertEqual(config["field"], "request")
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
                self.assertIn("アプリへの要求", get("/").decode("utf-8"))
                self.assertEqual(get("/dashboard/"), (out / "dashboard/index.html").read_bytes())
                self.assertEqual(get("/dashboard/index.html"), (out / "dashboard/index.html").read_bytes())
                for name in published(out):
                    body = get("/" + name)
                    if name.endswith(".json"):
                        json.loads(body)
                # What the form and the dashboard request, resolved the way a browser would.
                self.assertEqual(json.loads(get("/dashboard/../capabilities/catalog.json")),
                                 json.loads((ROOT / "gov/capabilities/catalog.json").read_text(encoding="utf-8")))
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
