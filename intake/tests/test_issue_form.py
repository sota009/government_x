"""Issue フォームの本文の読み取り（形の照合、上限、末尾の Capabilities 行）。"""
from __future__ import annotations

import tempfile
import unittest

from intake.errors import IntakeError
from intake.issue_form import (
    FORM_HEADING,
    MAX_FORM_BODY_CHARS,
    form_scope,
    form_service,
    is_form_body,
    parse_form_body,
)
from intake.tests.helpers import SAMPLE_REQUEST, FakeFormatter


def body(text: str) -> str:
    return f"{FORM_HEADING}\n\n{text}"


class FormBodyTest(unittest.TestCase):
    def test_plain_request_has_no_capabilities(self):
        parsed = parse_form_body(body(SAMPLE_REQUEST))
        self.assertEqual((parsed.text, parsed.capabilities), (SAMPLE_REQUEST, ()))

    def test_crlf_and_trailing_blank_lines_are_the_same_request(self):
        parsed = parse_form_body(body("1行目\r\n2行目\r\n\r\n").replace("\n\n", "\r\n\r\n", 1))
        self.assertEqual(parsed.text, "1行目\n2行目")

    def test_only_the_exact_form_shape_is_a_form(self):
        for other in (None, 3, "", SAMPLE_REQUEST, "## 何を作ってほしいか\n\nx", " " + body("x"),
                      "前置き\n" + body("x"), FORM_HEADING + "\nx", FORM_HEADING + " \n\nx", "### 何を作ってほしいですか\n\nx"):
            with self.subTest(other=other):
                self.assertFalse(is_form_body(other))
                with self.assertRaises(ValueError):
                    parse_form_body(other)

    def test_last_line_selects_capabilities(self):
        for line, expected in (("Capabilities: identity-link,consent-ledger", ("identity-link", "consent-ledger")),
                               ("Capabilities:identity-link , fee-payment  ", ("identity-link", "fee-payment")),
                               ("Capabilities:", ()), ("Capabilities: unknown-id", ("unknown-id",))):
            with self.subTest(line=line):
                parsed = parse_form_body(body(f"{SAMPLE_REQUEST}\n\n{line}\n"))
                self.assertEqual((parsed.text, parsed.capabilities), (SAMPLE_REQUEST, expected))

    def test_lines_that_are_not_the_capabilities_line_stay_in_the_request(self):
        for text in (f"Capabilities: identity-link\n{SAMPLE_REQUEST}",  # not the last line
                     f"{SAMPLE_REQUEST}\ncapabilities: identity-link", f"{SAMPLE_REQUEST}\nCapabilities: Identity_Link",
                     f"{SAMPLE_REQUEST}\nCapabilities: a b", f"{SAMPLE_REQUEST}\nCapabilities: a,,b",
                     f"{SAMPLE_REQUEST}\nCapabilities: <!-- x -->", f"{SAMPLE_REQUEST} Capabilities: identity-link"):
            with self.subTest(text=text):
                parsed = parse_form_body(body(text))
                self.assertEqual((parsed.text, parsed.capabilities), (text, ()))

    def test_capabilities_line_alone_is_not_a_request(self):
        self.assertEqual(parse_form_body(body("Capabilities: identity-link")).capabilities, ())

    def test_unacceptable_content_is_refused_with_a_fixed_message(self):
        cases = {"too_short": ["", "  \n ", "_No response_"], "too_long": ["あ" * MAX_FORM_BODY_CHARS],
                 "bad_characters": ["a\x00b", "a\x1b[0mb", "a‮b", "a\x85b"]}
        for code, texts in cases.items():
            for text in texts:
                with self.subTest(code=code, text=text[:10]):
                    with self.assertRaises(IntakeError) as caught:
                        parse_form_body(body(text))
                    self.assertEqual(caught.exception.code, code)
                    self.assertNotIn(text[:10] or "\x00", caught.exception.message)


class FormServiceTest(unittest.TestCase):
    def test_request_id_belongs_to_one_issue_and_survives_a_restart(self):
        self.assertNotEqual(form_scope("Owner/Repo", 1), form_scope("owner/repo", 2))
        self.assertEqual(form_scope("Owner/Repo", 1), form_scope("owner/repo", 1))
        with tempfile.TemporaryDirectory() as state:
            formatter = FakeFormatter()
            first = form_service(formatter, state, "owner/repo", 1).prepare(SAMPLE_REQUEST, True, ["identity-link"])
            again = form_service(formatter, state, "owner/repo", 1).prepare(SAMPLE_REQUEST, True, ["identity-link"])
            other = form_service(formatter, state, "owner/repo", 2).prepare(SAMPLE_REQUEST, True, ["identity-link"])
            self.assertEqual((first["request_id"], first["body"]), (again["request_id"], again["body"]))
            self.assertNotEqual(first["request_id"], other["request_id"])
            self.assertEqual(len(formatter.calls), 2)  # 同じ Issue の再試行は整形し直さない
            self.assertIn("## Government capabilities", first["body"])
            with self.assertRaises(IntakeError) as caught:
                form_service(formatter, state, "owner/repo", 3).prepare(SAMPLE_REQUEST, True, ["nope"])
            self.assertEqual(caught.exception.code, "bad_capabilities")
