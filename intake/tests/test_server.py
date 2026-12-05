import http.client
import io
import json
import re
import tempfile
import threading
import unittest

from intake.server import make_server
from intake.service import IntakeService
from intake.store import Store

from helpers import FAKE_TOKEN, SAMPLE_REQUEST, FakeFormatter, FakeIssueClient

REPO = "example-org/example-repo"


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.formatter, self.client = FakeFormatter(), FakeIssueClient()
        service = IntakeService(self.formatter, self.client, Store(tmp.name), f"github:{REPO}")
        self.log = io.StringIO()
        self.server = make_server(service, 0, dry_run=False, secrets=(FAKE_TOKEN,), log_stream=self.log)
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.server.shutdown(), self.server.server_close(), thread.join(5)))
        self.seen = []  # ブラウザへ返したすべての本文とヘッダ

    def request(self, method, path, payload=None, headers=None, raw=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        base = {"Host": f"127.0.0.1:{self.port}"}
        body = raw
        if payload is not None:
            body = json.dumps(payload).encode()
            base.update({"Content-Type": "application/json", "X-Intake-Request": "1",
                         "Origin": f"http://127.0.0.1:{self.port}"})
        base.update(headers or {})
        base = {k: v for k, v in base.items() if v is not None}
        conn.request(method, path, body=body, headers=base)
        res = conn.getresponse()
        text = res.read().decode("utf-8")
        self.seen.append(text + str(res.getheaders()))
        conn.close()
        return res.status, text, dict(res.getheaders())

    def post(self, path, payload, **kw):
        status, text, _ = self.request("POST", path, payload, **kw)
        return status, json.loads(text)

    def test_binds_to_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_page_is_english_and_self_contained(self):
        status, html, headers = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('<html lang="en">', html)
        self.assertIn("This may be public", html)
        self.assertIn('<h1><label for="text">App request</label></h1>', html)
        self.assertEqual(html.count("App request"), 2)  # 題名と入力欄の見出しだけ。重ねた見出しや説明文は置かない
        # 画面の文言はすべて英語（#85）。配る JS にも日本語の文言を残さない。
        self.assertIn('id="capPicker"', html)
        japanese = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
        self.assertIsNone(japanese.search(html))
        for path in ("/static/app.js", "/static/motion-intake.js"):
            self.assertIsNone(japanese.search(self.request("GET", path)[1]), path)
        for needed in ('<label for="text">', 'id="public_ok"', 'role="alert"', 'aria-live="polite"', 'id="create"',
                       'id="submit"', 'id="format"', 'id="morphIsland"', 'id="commandPalette"', 'id="fileDrop"'):
            self.assertIn(needed, html)
        # 作成後に出すのは状態とリンクだけ: 結果は下書きの表示（article）の外にある
        self.assertLess(html.index("</article>"), html.index('id="result"'))
        self.assertNotIn("http://", html)
        self.assertNotIn("https://", html)  # 外部の資源を読み込まない
        self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
        self.assertEqual(headers["Cache-Control"], "no-store")
        for path in ("/static/app.js", "/static/app.css", "/static/motion-intake.js"):
            self.assertEqual(self.request("GET", path)[0], 200)
        for path in ("/static/../config.py", "/config.py", "/.state/requests", "/static/app.js/../../server.py"):
            self.assertEqual(self.request("GET", path)[0], 404)

    def test_full_flow_returns_numbered_link(self):
        status, formatted = self.post("/api/format", {"text": SAMPLE_REQUEST, "public_ok": True})
        self.assertEqual(status, 200)
        self.assertIn("## 達成したいこと", formatted["body"])
        status, created = self.post("/api/issues", {"request_id": formatted["request_id"]})
        self.assertEqual(status, 200)
        self.assertEqual(created["issue"], {"number": 1, "url": f"https://github.com/{REPO}/issues/1", "dry_run": False})
        status, again = self.post("/api/issues", {"request_id": formatted["request_id"]})
        self.assertEqual(again["issue"], created["issue"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(self.client.create_calls, 1)

    def test_one_submission_creates_the_issue(self):
        payload = {"text": SAMPLE_REQUEST, "public_ok": True, "title": "偽の題", "body": "偽の本文"}
        status, created = self.post("/api/submit", payload)
        self.assertEqual(status, 200)
        self.assertEqual(created["issue"], {"number": 1, "url": f"https://github.com/{REPO}/issues/1", "dry_run": False})
        self.assertFalse(created["duplicate"])
        self.assertNotIn("偽", self.client.issues[0]["title"] + self.client.issues[0]["body"])
        status, again = self.post("/api/submit", payload)  # 再送信・再読み込み後の送信
        self.assertEqual((again["issue"], again["duplicate"]), (created["issue"], True))
        self.assertEqual((self.client.create_calls, len(self.formatter.calls)), (1, 1))

    def test_submission_keeps_consent_and_secret_checks(self):
        status, body = self.post("/api/submit", {"text": SAMPLE_REQUEST, "public_ok": False})
        self.assertEqual((status, body["error"]["code"]), (400, "not_public"))
        status, body = self.post("/api/submit", {"text": SAMPLE_REQUEST + " " + FAKE_TOKEN, "public_ok": True})
        self.assertEqual(body["error"]["code"], "secret_detected")
        self.assertEqual((self.client.create_calls, self.formatter.calls), (0, []))

    def test_browser_cannot_supply_issue_content(self):
        _, formatted = self.post("/api/format", {"text": SAMPLE_REQUEST, "public_ok": True})
        self.post("/api/issues", {"request_id": formatted["request_id"], "title": "偽の題", "body": "偽の本文",
                                  "repo": "evil/evil", "token": "x"})
        self.assertNotIn("偽", self.client.issues[0]["title"] + self.client.issues[0]["body"])

    def test_status_reveals_mode_only(self):
        status, text, _ = self.request("GET", "/api/status")
        self.assertEqual(json.loads(text), {"dry_run": False})
        cap_status, cap_text, _ = self.request("GET", "/api/capabilities")
        self.assertEqual(cap_status, 200)
        cap = json.loads(cap_text)
        self.assertEqual(cap.get("version"), 1)
        self.assertTrue(cap.get("capabilities"))

    def test_no_response_ever_contains_server_side_settings(self):
        self.client.fail_before_create = 1  # 失敗の詳細にトークンが入る場合
        self.request("GET", "/")
        self.request("GET", "/static/app.js")
        self.request("GET", "/api/status")
        _, formatted = self.post("/api/format", {"text": SAMPLE_REQUEST, "public_ok": True})
        status, failed = self.post("/api/issues", {"request_id": formatted["request_id"]})
        self.assertEqual(status, 502)
        self.post("/api/format", {"text": SAMPLE_REQUEST + " " + FAKE_TOKEN, "public_ok": True})
        self.post("/api/issues", {"request_id": "bad"})
        everything = "\n".join(self.seen)
        self.assertNotIn(FAKE_TOKEN, everything)
        self.assertNotIn("Traceback", everything)
        # 作成前の応答には作成先のリポジトリ名も出ない。
        self.assertNotIn(REPO, everything)
        self.assertNotIn(FAKE_TOKEN, self.log.getvalue())
        self.assertIn("github_failed", self.log.getvalue())

    def test_rejects_other_hosts_and_origins(self):
        ok_payload = {"text": SAMPLE_REQUEST, "public_ok": True}
        self.assertEqual(self.request("GET", "/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("GET", "/", headers={"Host": f"evil.example:{self.port}"})[0], 403)
        self.assertEqual(self.post("/api/format", ok_payload, headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.post("/api/format", ok_payload, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.post("/api/format", ok_payload, headers={"Origin": "null"})[0], 403)
        self.assertEqual(self.post("/api/format", ok_payload, headers={"X-Intake-Request": None})[0], 403)
        self.assertEqual(self.post("/api/format", ok_payload, headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.formatter.calls, [])
        self.assertEqual(self.post("/api/format", ok_payload, headers={"Host": f"localhost:{self.port}",
                                                                      "Origin": f"http://localhost:{self.port}"})[0], 200)

    def test_rejects_bad_bodies(self):
        headers = {"Content-Type": "application/json", "X-Intake-Request": "1"}
        self.assertEqual(self.request("POST", "/api/format", raw=b"{not json", headers=headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/format", raw=b"[1]", headers=headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/format", raw=b"x" * 40000, headers=headers)[0], 413)
        self.assertEqual(self.post("/api/unknown", {})[0], 404)
        self.assertEqual(self.post("/api/format", {"text": SAMPLE_REQUEST})[0], 400)
        self.assertEqual(self.post("/api/issues", {"request_id": "0" * 24})[0], 404)
        self.assertEqual(self.formatter.calls, [])

    def test_parallel_http_submissions_make_one_issue(self):
        self.formatter.delay = self.client.delay = 0.05
        results = []

        def work():
            _, formatted = self.post("/api/format", {"text": SAMPLE_REQUEST, "public_ok": True})
            results.append(self.post("/api/issues", {"request_id": formatted["request_id"]})[1])

        threads = [threading.Thread(target=work) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(len(results), 6)
        self.assertEqual(len(self.formatter.calls), 1)
        self.assertEqual(len(self.client.issues), 1)
        self.assertEqual({r["issue"]["number"] for r in results}, {1})


if __name__ == "__main__":
    unittest.main()
