import unittest

from intake.errors import IntakeError
from intake.capabilities import (
    CAPABILITIES_HEADING,
    append_capabilities_to_body,
    normalize_capability_ids,
    parse_capability_ids_from_body,
    render_capabilities_section,
)
from intake.formatter import marker_for, render_issue_body
from intake.tests.helpers import SAMPLE_FORMATTED
from runner.issue_spec import parse_issue_body


class CapabilitiesSectionTest(unittest.TestCase):
    def test_issue_body_still_parses_with_capabilities_section(self):
        from intake.formatter import validate_formatted

        formatted = validate_formatted(SAMPLE_FORMATTED)
        rid = "a" * 24
        body = append_capabilities_to_body(
            render_issue_body(formatted, rid),
            ("identity-link", "resident-prefill"),
            {"version": 1, "capabilities": [{"id": "identity-link", "name": "National ID sign-in", "summary": "x", "status": "mock", "checks": []}, {"id": "resident-prefill", "name": "Resident prefill", "summary": "y", "status": "ready", "checks": []}]},
        )
        self.assertIn(CAPABILITIES_HEADING, body)
        self.assertIn(marker_for(rid), body)
        spec = parse_issue_body(body)
        self.assertTrue(spec.goal)
        self.assertEqual(len(spec.criteria), 2)
        self.assertEqual(parse_capability_ids_from_body(body), ("identity-link", "resident-prefill"))

    def test_render_uses_plain_names_not_codes(self):
        section = render_capabilities_section(
            ("identity-link",),
            {
                "version": 1,
                "capabilities": [
                    {
                        "id": "identity-link",
                        "name": "National ID sign-in",
                        "summary": "Sign-in flow",
                        "status": "mock",
                        "checks": [{"id": "id-session", "name": "Sign-in session", "summary": "Safe session."}],
                    }
                ],
            },
        )
        self.assertIn("National ID sign-in", section)
        self.assertIn("mocked in demo", section)
        self.assertNotIn("identity-link", section.replace("intake-capabilities-v1:identity-link", ""))

    def test_normalize_rejects_unknown_ids(self):
        catalog = {"version": 1, "capabilities": [{"id": "notifications", "name": "n", "summary": "", "checks": []}]}
        with self.assertRaises(IntakeError):
            normalize_capability_ids(["not-real"], catalog)


if __name__ == "__main__":
    unittest.main()