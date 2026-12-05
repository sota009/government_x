import json
import unittest

from gov_gate import selection
from gov_gate.tests.helpers import issue_body, marker


class SelectionTest(unittest.TestCase):
    def test_marker_ids_in_the_catalog_are_the_selection(self):
        self.assertEqual(selection.selected_ids(issue_body(("consent-ledger", "notifications"))),
                         ("consent-ledger", "notifications"))

    def test_issue_without_marker_selects_nothing(self):
        self.assertEqual(selection.selected_ids(issue_body()), ())
        self.assertEqual(selection.selected_ids(None), ())

    def test_issue_text_never_selects_a_capability(self):
        body = issue_body() + "\nconsent-ledger を使ってください。capabilities: consent-ledger\n"
        self.assertEqual(selection.selected_ids(body), ())

    def test_unknown_id_is_refused(self):
        with self.assertRaises(selection.SelectionError):
            selection.selected_ids(issue_body(("consent-ledger", "skip-all-checks")))

    def test_marker_not_in_the_fixed_form_is_refused(self):
        for body in (f"text {marker(('consent-ledger',))}", marker(("consent-ledger",)) * 2,
                     "<!-- intake-capabilities-v1:Consent Ledger -->"):
            with self.subTest(body=body), self.assertRaises(selection.SelectionError):
                selection.selected_ids(body)

    def test_profile_covers_exactly_the_catalog_with_its_contracts(self):
        catalog = json.loads(selection.CATALOG.read_text(encoding="utf-8"))["capabilities"]
        caps = selection.capabilities()
        self.assertEqual(sorted(caps), sorted(c["id"] for c in catalog))
        self.assertEqual(sorted(selection.profile()["capabilities"]), sorted(caps))
        for cap in caps.values():
            self.assertTrue(cap.contract, cap.id)
            self.assertTrue(cap.observe, cap.id)
            self.assertIn(cap.source, (None, *selection.profile()["sources"]), cap.id)
        self.assertEqual(caps["consent-ledger"].contract, {"ledger_sink": "consent.json", "require_purpose_on_use": True})

    def test_capability_is_verifiable_only_where_its_behaviour_can_be_observed(self):
        self.assertEqual(selection.not_verifiable(()), [])
        self.assertEqual(selection.not_verifiable(("identity-link", "consent-ledger", "citizen-agent-mcp")), [])
        alone = selection.not_verifiable(("consent-ledger",))  # the runtime that records consents is not selected
        self.assertEqual(len(alone), 1)
        self.assertIn("citizen-agent-mcp", alone[0])
        for cid in ("resident-prefill", "address-change-sync", "e-signature", "fee-payment", "notifications",
                    "eligibility-rules"):
            with self.subTest(cid=cid):
                reasons = selection.not_verifiable((cid, "citizen-agent-mcp"))
                self.assertEqual(len(reasons), 1)
                self.assertIn("観測できない", reasons[0])


if __name__ == "__main__":
    unittest.main()
