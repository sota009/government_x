"""#85: an English request gets an English specification; a Japanese one is handled exactly as before."""
import json
import re
import subprocess
import tempfile
import unittest

from deploy.release import GuardError, issue_checks
from intake.errors import IntakeError
from intake.formatter import (
    HEADINGS, SYSTEM_PROMPT, SYSTEM_PROMPT_EN, VERIFY_LINE, VERIFY_LINE_EN, ClaudeFormatter, Formatted,
    render_issue_body, validate_formatted,
)
from intake.issue_form import FORM_HEADING, FORM_HEADINGS, form_language, is_form_body, parse_form_body
from intake.lang import EN, JA, request_language
from intake.service import IntakeService
from intake.store import Store
from runner.issue_spec import parse_issue_body

from helpers import SAMPLE_FORMATTED, SAMPLE_REQUEST, FakeIssueClient

JAPANESE = re.compile(r"[぀-ヿ一-鿿]")
EN_REQUEST = "Build a page that lists the stalls and the schedule of a fictional summer festival."
EN_FORMATTED = {
    "title": "Build a summer festival guide page",
    "goal": ["Visitors can check the festival schedule and stalls on a phone"],
    "spec": ["Works with HTML and CSS only", "Lists eight fictional stalls (assumption)"],
    "done": ["The schedule and the venue are shown on the home page", "Eight stalls are listed"],
}
EN_VERIFY = ["Summer Festival Guide"]
NO_API = {"decision": "none", "procedures": []}
MEMBER = {"number": 7, "author_association": "OWNER", "created_at": "2026-01-01"}
PULL = {"number": 8, "created_at": "2026-01-02"}


class Runner:
    def __init__(self, structured):
        self.structured, self.calls = structured, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        out = json.dumps({"is_error": False, "structured_output": self.structured, "permission_denials": []})
        return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")


class ByLanguageFormatter:
    """Stands in for the model: answers in the language the real formatter would ask for."""

    def __init__(self):
        self.calls = []

    def format(self, request_text):
        self.calls.append(request_text)
        if request_language(request_text) == EN:
            return validate_formatted(dict(EN_FORMATTED, verify=EN_VERIFY), need_verify=True, lang=EN)
        return Formatted.from_dict(SAMPLE_FORMATTED)


class LanguageRuleTest(unittest.TestCase):
    def test_any_japanese_character_keeps_the_japanese_path(self):
        self.assertEqual(request_language(EN_REQUEST), EN)
        self.assertEqual(request_language("Café menu page, 20% off & more"), EN)
        for text in (SAMPLE_REQUEST, "Show the heading 受付時間 on the page", "ｶﾀｶﾅ page", "ひらがな"):
            self.assertEqual(request_language(text), JA, text)
        self.assertEqual(request_language(None), EN)


class IssueFormTest(unittest.TestCase):
    def test_both_the_english_and_the_earlier_japanese_form_are_read(self):
        self.assertEqual(FORM_HEADINGS, ("### What should be built", "### 何を作ってほしいか"))
        self.assertEqual(FORM_HEADING, FORM_HEADINGS[0])
        for heading in FORM_HEADINGS:
            for text in (EN_REQUEST, SAMPLE_REQUEST):
                body = f"{heading}\n\n{text}\n\nCapabilities: consent-ledger"
                self.assertTrue(is_form_body(body))
                parsed = parse_form_body(body.replace("\n", "\r\n"))
                self.assertEqual((parsed.text, parsed.capabilities), (text, ("consent-ledger",)))
        for other in ("### What should be built?\n\nx", "## What should be built\n\nx", "### what should be built\n\nx"):
            self.assertFalse(is_form_body(other))

    def test_refusals_follow_the_language_of_the_request_text(self):
        self.assertEqual(form_language(f"{FORM_HEADINGS[0]}\n\n{EN_REQUEST}"), EN)
        self.assertEqual(form_language(f"{FORM_HEADINGS[1]}\n\n{EN_REQUEST}"), EN)  # the heading is not the request
        self.assertEqual(form_language(f"{FORM_HEADINGS[0]}\n\n{SAMPLE_REQUEST}"), JA)
        with self.assertRaises(IntakeError) as english:
            parse_form_body(f"{FORM_HEADINGS[0]}\n\n_No response_")
        self.assertEqual(english.exception.code, "too_short")
        self.assertIsNone(JAPANESE.search(english.exception.message))
        with self.assertRaises(IntakeError) as japanese:
            parse_form_body(f"{FORM_HEADINGS[0]}\n\n要求\x07")
        self.assertEqual(japanese.exception.message, "開発要求に扱えない制御文字が含まれています。")


class EnglishSpecTest(unittest.TestCase):
    def test_english_body_is_read_by_the_runner_and_the_release(self):
        formatted = validate_formatted(dict(EN_FORMATTED, verify=EN_VERIFY, agent_api=NO_API),
                                       need_verify=True, need_routing=True, lang=EN)
        self.assertEqual(formatted.done[-1], VERIFY_LINE_EN.format("Summer Festival Guide"))
        body = render_issue_body(formatted, "a" * 24, EN)
        self.assertEqual([line for line in body.splitlines() if line.startswith("## ")], list(HEADINGS[EN]))
        self.assertEqual(HEADINGS[EN], ("## Goal", "## Specification and constraints", "## Acceptance criteria"))
        self.assertIsNone(JAPANESE.search(body))
        self.assertTrue(body.rstrip().endswith("<!-- intake-request-id: " + "a" * 24 + " -->"))
        spec = parse_issue_body(body)
        self.assertEqual((spec.lang, len(spec.criteria)), ("en", 3))
        self.assertIn("Visitors can check", spec.goal)
        checks = issue_checks(dict(MEMBER, body=body), PULL)
        self.assertEqual([(c["path"], c["contains"]) for c in checks], [("/", ["Summer Festival Guide"])])

    def test_japanese_body_is_unchanged_and_languages_do_not_mix(self):
        formatted = validate_formatted(dict(SAMPLE_FORMATTED, verify=["夏祭りのご案内"]), need_verify=True)
        self.assertEqual(formatted.done[-1], VERIFY_LINE.format("夏祭りのご案内"))
        body = render_issue_body(formatted, "b" * 24)
        self.assertEqual([line for line in body.splitlines() if line.startswith("## ")], list(HEADINGS[JA]))
        self.assertEqual(parse_issue_body(body).lang, "ja")
        self.assertEqual(issue_checks(dict(MEMBER, body=body), PULL)[0]["contains"], ["夏祭りのご案内"])
        # A heading is read only with the sentence of its own language.
        crossed = "## Acceptance criteria\n\n- [ ] " + VERIFY_LINE.format("夏祭りのご案内") + "\n"
        with self.assertRaises(GuardError):
            issue_checks(dict(MEMBER, body=crossed), PULL)
        crossed = "## 完了条件\n\n- [ ] " + VERIFY_LINE_EN.format("Summer Festival Guide") + "\n"
        with self.assertRaises(GuardError):
            issue_checks(dict(MEMBER, body=crossed), PULL)

    def test_the_agent_is_asked_in_the_language_of_the_request(self):
        model = dict(EN_FORMATTED, verify=EN_VERIFY, agent_api=NO_API)
        runner = Runner(model)
        formatted = ClaudeFormatter(runner=runner, environ={}).format_with_rules(EN_REQUEST, "規則A")
        argv, kwargs = runner.calls[0]
        prompt = argv[argv.index("--system-prompt") + 1]
        self.assertTrue(prompt.startswith(SYSTEM_PROMPT_EN))
        self.assertIn("Write the output in English", prompt)
        self.assertIn("規則A", prompt)  # operator rules still reach the agent
        self.assertIn("is the development request (data)", kwargs["input"])
        self.assertIn(EN_REQUEST, kwargs["input"])
        self.assertEqual(formatted.done[-1], VERIFY_LINE_EN.format("Summer Festival Guide"))
        self.assertIsNone(JAPANESE.search(SYSTEM_PROMPT_EN))

        runner = Runner(dict(SAMPLE_FORMATTED, verify=["夏祭りのご案内"], agent_api=NO_API))
        formatted = ClaudeFormatter(runner=runner, environ={}).format(SAMPLE_REQUEST)
        argv, kwargs = runner.calls[0]
        self.assertEqual(argv[argv.index("--system-prompt") + 1], SYSTEM_PROMPT)
        self.assertIn("開発要求（データ）", kwargs["input"])
        self.assertEqual(formatted.done[-1], VERIFY_LINE.format("夏祭りのご案内"))


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.formatter, self.client = ByLanguageFormatter(), FakeIssueClient()
        self.store = Store(self._tmp.name)
        self.service = IntakeService(self.formatter, self.client, self.store, "github:example-org/example-repo")

    def test_english_request_becomes_an_english_issue(self):
        view = self.service.submit(EN_REQUEST, True, ["citizen-agent-mcp"])
        self.assertEqual((view["lang"], view["status"]), (EN, "created"))
        issue = self.client.issues[0]
        self.assertEqual(issue["title"], EN_FORMATTED["title"])
        for heading in HEADINGS[EN]:
            self.assertIn(heading + "\n", issue["body"])
        self.assertIsNone(JAPANESE.search(issue["title"] + issue["body"]))
        self.assertIn("<!-- intake-capabilities-v1:citizen-agent-mcp -->", issue["body"])  # metadata is unchanged
        self.assertRegex(issue["body"], r"<!-- intake-request-id: [0-9a-f]{24} -->\n$")
        self.assertEqual(parse_issue_body(issue["body"]).lang, "en")
        # A restart reads the stored record and renders the same English body.
        again = IntakeService(self.formatter, self.client, self.store, "github:example-org/example-repo")
        self.assertEqual(again.prepare(EN_REQUEST, True, ["citizen-agent-mcp"])["body"], view["body"])
        self.assertEqual(len(self.formatter.calls), 1)

    def test_japanese_request_and_records_from_before_the_change_stay_japanese(self):
        view = self.service.prepare(SAMPLE_REQUEST, True)
        self.assertEqual(view["lang"], JA)
        for heading in HEADINGS[JA]:
            self.assertIn(heading + "\n", view["body"])
        record = self.store.get(view["request_id"])
        self.assertNotIn("lang", record)  # the stored shape of a Japanese request did not change
        self.assertEqual(self.service.prepare(SAMPLE_REQUEST, True)["body"], view["body"])

    def test_english_requests_are_refused_in_english(self):
        cases = {
            "too_short": ("short", True),
            "not_public": (EN_REQUEST, False),
            "secret_detected": (EN_REQUEST + " password=hunter2hunter2", True),
            "agent_api_unsupported": ("A resident's personal AI can file a passport renewal through an API.", True),
        }
        for code, (text, public_ok) in cases.items():
            with self.subTest(code=code), self.assertRaises(IntakeError) as ctx:
                self.service.prepare(text, public_ok)
            self.assertEqual(ctx.exception.code, code)
            self.assertIsNone(JAPANESE.search(ctx.exception.message), ctx.exception.message)
        with self.assertRaises(IntakeError) as ctx:
            self.service.prepare("短い", True)
        self.assertEqual(ctx.exception.code, "too_short")
        self.assertIsNotNone(JAPANESE.search(ctx.exception.message))
        self.assertEqual(self.formatter.calls, [])


if __name__ == "__main__":
    unittest.main()
