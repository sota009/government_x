"""The observation runs the factory's real runtime (gov_api/, Node.js) on loopback: nothing is stubbed."""
import json
import os
import unittest
from unittest import mock

from gov_gate import observe
from gov_gate.tests import helpers as h


class ObserveTest(unittest.TestCase):
    def test_runtime_records_the_calls_of_its_smoke_test_for_the_declared_procedures(self):
        seen = observe.observe(h.service(("move-in",)))
        self.assertEqual(seen.smoke.get("ok"), True)
        self.assertEqual(seen.smoke.get("sha"), seen.release)
        self.assertEqual([p["procedure_id"] for p in seen.procedures], ["move-in"])
        self.assertEqual(seen.procedures[0]["scopes"], ["identity", "address", "contact"])
        self.assertEqual({row["procedure_id"] for row in seen.audit}, {"move-in"})
        self.assertEqual([row["event"] for row in seen.audit],
                         ["consent_granted", "data_used", "application_submitted", "data_used", "consent_revoked"])
        self.assertEqual(json.loads(seen.consents[0]["scopes"]), ["identity", "address", "contact"])
        confirms = {t["name"] for t in seen.tools if t["confirms"]}
        self.assertEqual(confirms, {"grant_consent", "revoke_consent", "submit_application", "reset_demo"})
        self.assertFalse(any(t["confirms"] and t["read_only"] for t in seen.tools))

    def test_other_declaration_is_another_observation(self):
        both = observe.observe(h.service())
        self.assertEqual({row["procedure_id"] for row in both.audit}, {"move-in", "childbirth"})
        self.assertNotEqual(both.release, observe.observe(h.service(("move-in",))).release)

    def test_events_are_the_rows_and_only_the_rows(self):
        seen = observe.observe(h.service(("move-in",)))
        audit, everything = observe.events(seen, h.manifest(h.OBSERVABLE, ("move-in",)))
        self.assertEqual(len(audit), len(seen.audit))
        self.assertEqual([e["event"] for e in audit], [row["event"] for row in seen.audit])
        calls = [e for e in everything if e["event"] == "agent_tool_call"]
        confirmed = [e for e in everything if e["event"] == "human_confirmation"]
        self.assertEqual(len(calls), len(seen.audit))
        self.assertEqual(len(confirmed), sum(1 for row in seen.audit if row["human_confirmation"]))
        used = [e for e in audit if e["event"] == "data_used"]
        self.assertEqual({e["consent_id"] for e in used}, {"consent-move-in"})
        self.assertEqual(used[0]["fields"], ["identity", "address", "contact"])

    def test_consent_the_manifest_does_not_declare_keeps_a_name_no_manifest_has(self):
        seen = observe.observe(h.service(("move-in",)))
        audit, _ = observe.events(seen, {})
        self.assertEqual({e["consent_id"] for e in audit if "consent_id" in e}, {"purpose:move-in-registration"})

    def test_runtime_gets_no_environment_of_the_caller(self):
        with mock.patch.dict(os.environ, {"GH_TOKEN": "t", "ANTHROPIC_API_KEY": "k", "CLOUDFLARE_API_TOKEN": "c"}):
            env = observe._env("/nonexistent", SERVICE_CONFIG="{}")
        self.assertEqual(sorted(k for k in env if "TOKEN" in k or "KEY" in k), [])
        self.assertEqual(env["HOME"], "/nonexistent")

    def test_without_node_there_is_no_observation(self):
        observe._cached.cache_clear()
        self.addCleanup(observe._cached.cache_clear)
        with mock.patch.object(observe.shutil, "which", return_value=None), self.assertRaises(observe.ObservationFailed):
            observe.observe(h.service(("childbirth",)))

    def test_runtime_that_fails_its_own_smoke_test_is_not_an_observation(self):
        observe._cached.cache_clear()
        self.addCleanup(observe._cached.cache_clear)
        with self.assertRaises(observe.ObservationFailed):
            observe.observe({"version": 1, "procedures": ["no-such-procedure"]})


if __name__ == "__main__":
    unittest.main()
