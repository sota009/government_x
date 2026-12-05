"""The hosted form's behaviour, run under Node with a stub DOM: no browser, no network, no GitHub."""
from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

from factory_portal import build

HERE = Path(__file__).resolve().parent
PORTAL_JS = HERE.parent / "static" / "portal.js"
NODE = shutil.which("node")
CONFIG = build.portal_config()
CATALOG = {"version": 1, "capabilities": [
    {"id": "identity-link", "name": "National ID sign-in", "summary": "s", "status": "mock"},
    {"id": "resident-prefill", "name": "Resident prefill", "summary": "s", "status": "ready"},
    {"id": "Bad Id!", "name": "ignored", "summary": "s", "status": "ready"},
]}
SPECIAL = ("住民票の交付申請に必要な持ち物を一覧で見たい。\n"
           "条件: a&b=c #1 100% + \"引用\" 'x' <b>tag</b> `code` \\ / ? ; : @ ~ 🙂\n"
           "  - 箇条書き\tタブ　全角空白\n"
           "https://example.com/?q=1&r=2#frag\n")


def node(scenario: dict) -> dict:
    proc = subprocess.run([NODE, str(HERE / "portal_harness.js"), str(PORTAL_JS)],
                          input=json.dumps({"config": CONFIG, **scenario}),
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(proc.stdout)


def request_field(url: str) -> str:
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == f"https://github.com/{build.REPO}/issues/new", url
    assert [k for k, _ in query] == ["template", build.ISSUE_FIELD], query
    assert query[0][1] == build.ISSUE_TEMPLATE
    return query[1][1]


@unittest.skipUnless(NODE, "node is required to execute the form script")
class PortalFormTest(unittest.TestCase):
    def test_request_is_handed_to_the_official_form_unchanged(self):
        got = node({"catalog": CATALOG, "text": SPECIAL})
        self.assertEqual(len(got["opened"]), 1)
        self.assertEqual(request_field(got["opened"][0]), SPECIAL)
        self.assertTrue(got["tooLongHidden"])
        self.assertEqual(got["copied"], [])
        self.assertEqual(got["fetched"], ["/capabilities/catalog.json"])

    def test_selected_known_capabilities_go_on_a_separate_final_line(self):
        got = node({"catalog": CATALOG, "text": "窓口の手続きをまとめたい", "check": ["resident-prefill", "identity-link"]})
        body = request_field(got["opened"][0])
        self.assertEqual(body, "窓口の手続きをまとめたい\n\nCapabilities: identity-link,resident-prefill")
        self.assertEqual(got["rendered"], ["identity-link", "resident-prefill"])
        self.assertFalse(got["pickerHidden"])

    def test_no_selection_adds_no_capabilities_line(self):
        got = node({"catalog": CATALOG, "text": "一覧がほしい"})
        self.assertEqual(request_field(got["opened"][0]), "一覧がほしい")

    def test_unknown_ids_are_never_sent(self):
        got = node({"plan": {"text": "x", "selected": ["nope", "identity-link", "identity-link", "Bad Id!"],
                             "catalogIds": ["identity-link", "Bad Id!", "identity-link"]}})
        self.assertEqual(got["body"], "x\n\nCapabilities: identity-link")

    def test_form_works_without_the_catalog(self):
        got = node({"catalog": None, "text": "一覧がほしい"})
        self.assertTrue(got["pickerHidden"])
        self.assertEqual(request_field(got["opened"][0]), "一覧がほしい")

    def test_empty_request_is_not_sent(self):
        got = node({"catalog": CATALOG, "text": " \n　"})
        self.assertEqual(got["opened"], [])
        self.assertTrue(got["tooLongHidden"])

    def test_long_japanese_request_is_copied_instead_of_truncated(self):
        text = "あ" * build.MAX_REQUEST_CHARS
        got = node({"catalog": CATALOG, "text": text, "check": ["identity-link"], "copy": True})
        expected = text + "\n\nCapabilities: identity-link"
        self.assertEqual(got["opened"], [])
        self.assertFalse(got["tooLongHidden"])
        self.assertEqual(got["copied"], [expected])
        self.assertEqual(got["draft"], {"text": text, "capabilities": ["identity-link"]})

    def test_blocked_clipboard_shows_the_text_for_manual_copy(self):
        text = "い" * 1000
        got = node({"catalog": None, "text": text, "copy": True, "clipboardFails": True})
        self.assertEqual(got["copied"], [])
        self.assertEqual(got["copySource"], text)
        self.assertFalse(got["copySourceHidden"])
        self.assertTrue(got["copySourceSelected"])

    def test_url_budget_covers_the_signed_out_login_redirect(self):
        for count, mode in ((300, "open"), (400, "open"), (450, "copy")):
            got = node({"plan": {"text": "あ" * count, "selected": [], "catalogIds": []}})
            self.assertEqual(got["mode"], mode, count)
            if mode == "open":
                login = "https://github.com/login?return_to=" + quote(got["url"], safe="")
                self.assertLessEqual(len(login), build.MAX_URL_CHARS)
        ascii_max = node({"plan": {"text": "a" * build.MAX_REQUEST_CHARS, "selected": [], "catalogIds": []}})
        self.assertEqual(ascii_max["mode"], "open")

    def test_text_that_cannot_be_url_encoded_falls_back_to_copy(self):
        got = node({"plan": {"text": "x\ud800y", "selected": [], "catalogIds": []}})
        self.assertEqual(got["mode"], "copy")
        self.assertEqual(got["url"], build.issue_form_url())

    def test_restored_selection_is_not_dropped_while_the_catalog_loads(self):
        saved = {"factory-portal-draft-v1": json.dumps({"text": "下書き", "capabilities": ["resident-prefill"]})}
        got = node({"catalog": CATALOG, "catalogs": ["pending"], "storage": saved})
        self.assertTrue(got["whileLoading"]["submitDisabled"])
        self.assertEqual(got["whileLoading"]["opened"], [])
        self.assertEqual(got["whileLoading"]["summary"], "Capabilities (1)")
        self.assertFalse(got["settled"]["submitDisabled"])
        self.assertEqual(request_field(got["opened"][0]), "下書き\n\nCapabilities: resident-prefill")

    def test_nothing_selected_can_be_sent_while_the_catalog_loads(self):
        got = node({"catalog": CATALOG, "catalogs": ["pending"],
                    "storage": {"factory-portal-draft-v1": json.dumps({"text": "一覧がほしい", "capabilities": []})}})
        self.assertFalse(got["whileLoading"]["submitDisabled"])
        self.assertEqual(request_field(got["whileLoading"]["opened"][0]), "一覧がほしい")

    def test_restored_selection_with_an_unavailable_catalog_is_announced_and_kept(self):
        saved = {"factory-portal-draft-v1": json.dumps({"text": "下書き", "capabilities": ["resident-prefill"]})}
        for scenario in ({"catalogs": [None]}, {"catalogs": ["pending"], "timeoutFires": True}):
            got = node({"catalog": CATALOG, "storage": saved, **scenario})
            self.assertFalse(got["settled"]["noticeHidden"], scenario)
            self.assertFalse(got["settled"]["submitDisabled"], scenario)
            self.assertTrue(got["settled"]["pickerHidden"], scenario)
            self.assertEqual(request_field(got["opened"][0]), "下書き")
            self.assertEqual(got["draft"], {"text": "下書き", "capabilities": ["resident-prefill"]})
        retried = node({"catalogs": [None, CATALOG], "storage": saved, "retry": True})
        self.assertTrue(retried["final"]["noticeHidden"])
        self.assertEqual(retried["fetched"], ["/capabilities/catalog.json"] * 2)
        self.assertEqual(request_field(retried["opened"][0]), "下書き\n\nCapabilities: resident-prefill")

    def test_unavailable_catalog_without_a_selection_shows_no_notice(self):
        got = node({"catalog": None, "text": "一覧がほしい"})
        self.assertTrue(got["settled"]["noticeHidden"])
        self.assertTrue(got["pickerHidden"])
        self.assertEqual(request_field(got["opened"][0]), "一覧がほしい")

    def test_picker_is_folded_and_counts_the_selection(self):
        got = node({"catalog": CATALOG, "text": "x", "check": ["identity-link", "resident-prefill"]})
        self.assertFalse(got["pickerOpen"])
        self.assertEqual(got["settled"]["summary"], "Capabilities")
        self.assertEqual(got["final"]["summary"], "Capabilities (2)")

    def test_draft_is_restored_and_kept_after_sending(self):
        saved = json.dumps({"text": "下書き", "capabilities": ["resident-prefill"]})
        got = node({"catalog": CATALOG, "storage": {"factory-portal-draft-v1": saved}})
        self.assertEqual(got["restoredText"], "下書き")
        self.assertEqual(got["restoredChecked"], ["resident-prefill"])
        self.assertEqual(request_field(got["opened"][0]), "下書き\n\nCapabilities: resident-prefill")
        self.assertEqual(got["draft"], {"text": "下書き", "capabilities": ["resident-prefill"]})


if __name__ == "__main__":
    unittest.main()
