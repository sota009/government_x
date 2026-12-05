import os
import unittest

from runner.checks import run_fixed_checks
from runner.safe_write import validate_plan, write_plan

from runner.tests.helpers import TempDirMixin, demo_output

GOOD_HTML = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>デモ</title><link rel="stylesheet" href="style.css"></head>
<body><h1>デモ</h1><script src="app.js"></script></body></html>
"""


class ChecksTest(TempDirMixin, unittest.TestCase):
    def write(self, files):
        base = {"index.html": GOOD_HTML, "style.css": "body{margin:0}", "app.js": "var a = 1;"}
        base.update(files)
        for rel, text in base.items():
            if text is None:
                continue
            full = os.path.join(self.tmp, "app", rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8") as fh:
                fh.write(text)
        return os.path.join(self.tmp, "app")

    def checks(self, files, node=""):
        findings, _ = run_fixed_checks(self.write(files), node=node)
        return sorted({f.check for f in findings})

    def test_baseline_passes(self):
        self.assertEqual(self.checks({}), [])

    def test_demo_fixture_passes(self):
        write_plan(self.tmp, validate_plan(demo_output()["files"]))
        findings, ran = run_fixed_checks(os.path.join(self.tmp, "app"), node="")
        self.assertEqual([str(f) for f in findings], [])
        self.assertIn("no-external-resources", ran)
        self.assertNotIn("js-syntax", ran)

    def test_missing_app_or_entry(self):
        findings, _ = run_fixed_checks(os.path.join(self.tmp, "nope"), node="")
        self.assertEqual([f.check for f in findings], ["entry"])
        self.assertIn("entry", self.checks({"index.html": None, "other.html": GOOD_HTML}))

    def test_entry_structure(self):
        self.assertEqual(self.checks({"index.html": "<html><body>x</body></html>"}), ["html-structure"])

    def test_missing_local_reference(self):
        self.assertEqual(self.checks({"app.js": None}), ["local-refs"])
        html = GOOD_HTML.replace("style.css", "../README.md")
        self.assertEqual(self.checks({"index.html": html}), ["local-refs"])
        html = GOOD_HTML.replace("style.css", "/style.css")
        self.assertEqual(self.checks({"index.html": html}), ["local-refs"])

    def test_external_resources(self):
        cases = [
            GOOD_HTML.replace('src="app.js"', 'src="https://cdn.example.invalid/x.js"'),
            GOOD_HTML.replace('href="style.css"', 'href="//cdn.example.invalid/x.css"'),
            GOOD_HTML.replace("<h1>", '<img src="http://example.invalid/t.gif" alt=""><h1>'),
        ]
        for html in cases:
            with self.subTest(html=html[-120:]):
                self.assertEqual(self.checks({"index.html": html}), ["no-external-resources"])
        self.assertEqual(
            self.checks({"style.css": "body{background:url(https://example.invalid/a.png)}"}),
            ["no-external-resources"],
        )
        self.assertEqual(
            self.checks({"app.js": 'var u = "https://example.invalid/collect";'}),
            ["no-external-resources"],
        )

    def test_plain_external_link_is_allowed(self):
        html = GOOD_HTML.replace("<h1>", '<a href="https://example.invalid/">制度の案内</a><h1>')
        self.assertEqual(self.checks({"index.html": html}), [])

    def test_forbidden_html(self):
        cases = [
            "<iframe src='x.html'></iframe>",
            "<base href='https://example.invalid/'>",
            "<meta http-equiv='refresh' content='0;url=x.html'>",
            "<a href='javascript:void(0)'>x</a>",
            "<form action='submit.html'></form>",
        ]
        for snippet in cases:
            with self.subTest(snippet=snippet):
                html = GOOD_HTML.replace("<h1>", snippet + "<h1>")
                self.assertIn("html-forbidden", self.checks({"index.html": html, "x.html": GOOD_HTML}))

    def test_forbidden_js_in_files_inline_and_handlers(self):
        for code in ("eval('1')", "new Function('x')", "fetch('data.json')", "new XMLHttpRequest()",
                     "navigator.sendBeacon('x')", "document.write('x')", "import('./x.js')",
                     "var c = document.cookie"):
            with self.subTest(code=code):
                self.assertEqual(self.checks({"app.js": code}), ["js-forbidden"])
        inline = GOOD_HTML.replace("<h1>", "<script>eval('1')</script><h1>")
        self.assertEqual(self.checks({"index.html": inline}), ["js-forbidden"])
        handler = GOOD_HTML.replace("<h1>", "<h1 onclick=\"fetch('x')\">")
        self.assertEqual(self.checks({"index.html": handler}), ["js-forbidden"])

    def test_forbidden_css_json_and_svg(self):
        self.assertEqual(self.checks({"style.css": "@import 'x.css';"}), ["css-forbidden"])
        self.assertEqual(self.checks({"data.json": "{not json"}), ["json-parse"])
        self.assertEqual(self.checks({"data.json": '{"ok": true}'}), [])
        self.assertEqual(
            self.checks({"logo.svg": '<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>'}),
            ["html-forbidden"],
        )
        self.assertEqual(self.checks({"logo.svg": '<svg xmlns="http://www.w3.org/2000/svg"></svg>'}), [])

    def test_secrets_are_found(self):
        token = "ghp_" + "A1b2C3d4" * 5
        self.assertEqual(self.checks({"app.js": f'var t = "{token}";'}), ["no-secrets"])
        key = "-----BEGIN RSA " + "PRIVATE KEY-----"
        self.assertEqual(self.checks({"note.txt": key}), ["no-secrets"])

    def test_non_utf8_file(self):
        app = self.write({})
        with open(os.path.join(app, "bad.js"), "wb") as fh:
            fh.write(b"\xff\xfe\x00")
        findings, _ = run_fixed_checks(app, node="")
        self.assertEqual([f.check for f in findings], ["encoding"])

    def test_symlink_in_app_is_a_finding(self):
        app = self.write({})
        os.symlink("/etc/hosts", os.path.join(app, "hosts.txt"))
        findings, _ = run_fixed_checks(app, node="")
        self.assertEqual([f.check for f in findings], ["entry"])

    def test_js_syntax_uses_parse_only_checker(self):
        # A stand-in for `node --check`: fails when the file contains "(((".
        fake = os.path.join(self.tmp, "fake-node")
        with open(fake, "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = "--check" ] || exit 9\n'
                     'if grep -q "(((" "$2"; then echo "SyntaxError: bad" >&2; exit 1; fi\n')
        os.chmod(fake, 0o755)
        self.assertEqual(self.checks({}, node=fake), [])
        self.assertEqual(self.checks({"app.js": "var a = (((;"}, node=fake), ["js-syntax"])
        _, ran = run_fixed_checks(os.path.join(self.tmp, "app"), node=fake)
        self.assertIn("js-syntax", ran)


if __name__ == "__main__":
    unittest.main()
