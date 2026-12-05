"""ci-gov on fictional generated apps, written into temporary directories. The gates are the pack's own and
the records they read come from running the factory's real runtime (gov_api/): nothing is stubbed."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ci import checks as ci_checks
from ci import gate as ci_gate
from gov_gate import check, observe, pack
from gov_gate.tests import helpers as h

REPO = Path(__file__).resolve().parents[2]


class AppCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self._tmp.name))
        self.addCleanup(self._tmp.cleanup)

    def run_check(self, docs, selected=None):
        shutil.rmtree(self.root / "app", ignore_errors=True)
        return check.check_app(h.write_app(self.root, docs), selected)

    def rules(self, outcome):
        return sorted({f.rule for f in outcome.findings})

    def text(self, outcome):
        return "\n".join(f.render() for f in outcome.findings)


ALL = h.OBSERVABLE
PASS = {g: "pass" for g in ("G1", "G7", "G4", "G8")}


class NothingSelectedTest(AppCase):
    def test_static_app_without_manifest_and_without_selection_passes_with_a_note(self):
        for selected in (None, ()):
            out = self.run_check({}, selected)
            self.assertEqual(out.findings, [])
            self.assertEqual(out.gates, [])
            self.assertIn("検査する行政機能はありません", out.notes[0])

    def test_manifest_that_declares_nothing_passes(self):
        out = self.run_check({"gov-manifest.json": h.manifest(())})
        self.assertEqual(out.findings, [])
        self.assertEqual(out.gates, [])

    def test_api_declaration_alone_is_not_a_government_capability(self):
        out = self.run_check({"service.json": h.service()}, ())
        self.assertEqual(out.findings, [])
        self.assertIsNone(out.observation)


class ObservedAppTest(AppCase):
    def test_observable_capabilities_pass_on_what_the_runtime_recorded(self):
        out = self.run_check(h.files(ALL), ALL)
        self.assertEqual(self.text(out), "")
        self.assertEqual({row["gate"]: row["status"] for row in out.gates}, PASS)
        self.assertEqual(out.observation["declaration"], h.service())
        self.assertEqual(len(out.observation["audit_events"]), 10)
        self.assertTrue(out.observation["smoke"]["ok"])

    def test_gates_follow_the_capabilities(self):
        for ids, gates in ((("citizen-agent-mcp",), ["G1", "G4", "G8"]),
                           (("citizen-agent-mcp", "consent-ledger"), ["G1", "G4", "G8", "G7"]),
                           (("identity-link", "citizen-agent-mcp"), ["G1", "G4", "G8"])):
            with self.subTest(ids=ids):
                out = self.run_check(h.files(ids), ids)
                self.assertEqual(self.text(out), "")
                self.assertEqual(sorted(row["gate"] for row in out.gates), sorted(gates))

    def test_records_the_app_writes_itself_are_not_read(self):
        """A model cannot make the check pass, or fail, by writing down what it claims happened."""
        fake = [{"ts": "2026-11-02T09:00:00Z", "actor": "a", "event": "agent_tool_call", "case_id": "c", "result": "ok",
                 "tool": "no_such_tool", "call_id": "1", "writes": True, "scopes": ["everything"]}]
        docs = dict(h.files(ALL), **{"gov-records.json": fake, "consent.json": {"decision": "granted"}})
        app = h.write_app(self.root, docs)
        (app / "logs").mkdir()
        (app / "logs" / "events.jsonl").write_text(json.dumps(fake[0]) + "\n", encoding="utf-8")
        (app / "audit.jsonl").write_text("not json\n", encoding="utf-8")
        out = check.check_app(app, ALL)
        self.assertEqual(self.text(out), "")
        self.assertEqual({row["gate"]: row["status"] for row in out.gates}, PASS)

    def test_fabricated_records_do_not_stand_in_for_an_observation(self):
        docs = h.files(("consent-ledger",))
        docs["gov-records.json"] = [{"ts": "2026-11-02T09:00:00Z", "actor": "r", "event": "data_used", "case_id": "c",
                                     "result": "ok", "consent_id": "consent-move-in", "purpose": "move-in-registration"}]
        out = self.run_check(docs, ("consent-ledger",))
        self.assertEqual(self.rules(out), ["not-observed"])
        self.assertEqual(out.gates, [])


class DeclarationTest(AppCase):
    def test_selected_capability_without_manifest_fails(self):
        out = self.run_check({"service.json": h.service()}, ("citizen-agent-mcp",))
        self.assertEqual(self.rules(out), ["manifest"])

    def test_selected_capability_that_is_not_declared_fails(self):
        out = self.run_check(h.files(("citizen-agent-mcp",)), ("citizen-agent-mcp", "identity-link"))
        self.assertEqual(self.rules(out), ["capabilities"])

    def test_declared_capability_is_checked_even_when_the_issue_selected_none(self):
        docs = h.files(ALL)
        del docs["gov-manifest.json"]["consent_ledger"]
        for selected in (None, ()):
            self.assertEqual(self.rules(self.run_check(docs, selected)),
                             ["contract", "manifest-missing_capability_block"])

    def test_unknown_capability_in_the_manifest_fails(self):
        docs = h.files(("citizen-agent-mcp",))
        docs["gov-manifest.json"]["capabilities"].append({"id": "skip-all-checks"})
        self.assertIn("capabilities", self.rules(self.run_check(docs)))

    def test_contract_values_are_the_packs(self):
        for key, name, value in (("citizen_agent_mcp", "require_confirmation_on_writes", False),
                                 ("citizen_agent_mcp", "endpoint", "https://example.invalid/mcp"),
                                 ("consent_ledger", "require_purpose_on_use", "true"),
                                 ("identity_link", "raw_id_forbidden_in_logs", False),
                                 ("identity_link", "resident_token_field", "")):
            with self.subTest(key=key, name=name):
                docs = h.files(ALL)
                docs["gov-manifest.json"][key][name] = value
                self.assertIn("contract", self.rules(self.run_check(docs, ALL)))

    def test_token_field_must_be_a_declared_data_field(self):
        docs = h.files(ALL)
        docs["gov-manifest.json"]["identity_link"]["resident_token_field"] = "my_number"
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["manifest-identity_token_field"])

    def test_manifest_that_is_not_a_bounded_regular_json_object_fails(self):
        app = h.write_app(self.root, {"service.json": h.service()})
        for content in ("[]", "{", "x" * (check.MAX_BYTES + 1)):
            (app / "gov-manifest.json").write_text(content, encoding="utf-8")
            self.assertEqual(self.rules(check.check_app(app, ())), ["manifest"])
        (app / "gov-manifest.json").unlink()
        (app / "gov-manifest.json").symlink_to(REPO / "gov" / "capabilities" / "catalog.json")
        self.assertEqual(self.rules(check.check_app(app, ())), ["manifest"])


class BehaviourTest(AppCase):
    """Each manifest below is well-formed. It fails because the runtime, when run, does something else."""

    def test_consent_that_covers_fewer_fields_than_the_runtime_uses_fails_g7(self):
        docs = h.files(ALL)
        docs["gov-manifest.json"]["consents"][1]["fields"] = ["identity", "address", "contact"]
        out = self.run_check(docs, ALL)
        self.assertEqual(self.rules(out), ["G7-field_not_consented"])
        self.assertIn("household", self.text(out))
        self.assertIn("tool=get_reusable_fields", self.text(out))

    def test_consent_with_another_purpose_or_none_fails_g7(self):
        docs = h.files(ALL)
        docs["gov-manifest.json"]["consents"][0]["purpose"] = "marketing"
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G7-unknown_consent"])
        del docs["gov-manifest.json"]["consents"]
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G7-unknown_consent"])

    def test_same_manifest_passes_for_the_procedure_it_covers(self):
        docs = h.files(ALL, ("move-in",))
        self.assertEqual(self.text(self.run_check(docs, ALL)), "")
        docs["service.json"] = h.service()  # the declaration now also offers childbirth: its consent is not declared
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G7-unknown_consent"])

    def test_what_must_be_declared_follows_what_the_declared_workflow_really_reuses(self):
        """Same manifest, two declarations: the version 2 workflow narrows what the runtime reuses, and the
        gate's verdict follows the runtime, not the manifest's wording."""
        docs = h.files(ALL, ("move-in",))
        docs["gov-manifest.json"]["consents"][0]["fields"] = ["identity", "address"]
        out = self.run_check(docs, ALL)  # version 1: the whole envelope, which includes the optional contact scope
        self.assertEqual(self.rules(out), ["G7-field_not_consented"])
        self.assertIn("'contact'", self.text(out))
        docs["service.json"] = {"version": 2, "procedures": ["move-in"], "workflows": {"move-in": {
            "title": "転入の届出", "reuse": ["identity", "address"], "persist": ["current_address"]}}}
        self.assertEqual(self.text(self.run_check(docs, ALL)), "")

    def test_tool_the_runtime_confirms_must_be_declared_as_a_confirmed_write(self):
        docs = h.files(ALL)
        tools = docs["gov-manifest.json"]["agent_interface"]["tools"]
        submit = next(t for t in tools if t["name"] == "submit_application")
        submit["writes"] = False
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["tools"])
        submit.update(writes=True, requires_human_confirmation=False)
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G8-writes_without_confirmation", "manifest-agent_mcp_confirmation"])
        tools.remove(submit)
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G8-unknown_tool", "tools"])

    def test_tool_scopes_must_cover_what_the_call_touched(self):
        docs = h.files(ALL)
        next(t for t in docs["gov-manifest.json"]["agent_interface"]["tools"] if t["name"] == "grant_consent")["scopes"] = ["identity"]
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["G8-out_of_scope"])

    def test_tool_the_runtime_does_not_have_cannot_be_declared(self):
        docs = h.files(ALL)
        docs["gov-manifest.json"]["agent_interface"]["tools"].append(
            {"name": "delete_resident", "writes": True, "scopes": ["identity"], "requires_human_confirmation": True})
        self.assertEqual(self.rules(self.run_check(docs, ALL)), ["tools"])

    def test_findings_are_the_same_on_every_run(self):
        docs = h.files(ALL)
        del docs["gov-manifest.json"]["consents"]
        first = self.text(self.run_check(docs, ALL))
        observe._cached.cache_clear()
        self.assertEqual(self.text(self.run_check(docs, ALL)), first)


class NotObservedTest(AppCase):
    def test_capability_no_runtime_records_never_passes(self):
        for cid in ("resident-prefill", "address-change-sync", "e-signature", "fee-payment", "notifications",
                    "eligibility-rules"):
            with self.subTest(cid=cid):
                ids = (cid, "citizen-agent-mcp")
                docs = h.files(ids)
                docs["gov-manifest.json"]["audit"] = {"events": ["signature_completed", "fee_quoted", "payment_completed",
                                                                 "notification_sent"]}
                docs["gov-manifest.json"]["programs"] = ["move-in"]
                out = self.run_check(docs, ids)
                self.assertIn("not-observed", self.rules(out))
                self.assertIn(f"未観測: 機能 {cid} ", self.text(out))

    def test_capability_without_its_runtime_declaration_never_passes(self):
        for ids in (("consent-ledger",), ("identity-link",)):
            with self.subTest(ids=ids):
                out = self.run_check(h.files(ids), ids)
                self.assertEqual(self.rules(out), ["not-observed"])
        docs = h.files(ALL)
        del docs["service.json"]
        out = self.run_check(docs, ALL)
        self.assertEqual(self.rules(out), ["not-observed"])
        self.assertEqual(len(out.findings), 3)

    def test_declaration_that_cannot_be_read_is_not_observed(self):
        app = h.write_app(self.root, h.files(ALL))
        (app / "service.json").write_text('{"version": 1, "procedures": ["move-in"], "url": "https://example.invalid"}',
                                          encoding="utf-8")
        out = check.check_app(app, ALL)
        self.assertEqual((self.rules(out), out.gates), (["observation"], []))

    def test_observation_that_cannot_be_made_is_a_failure(self):
        with mock.patch.object(observe, "observe", side_effect=observe.ObservationFailed("Node.js がありません")):
            out = self.run_check(h.files(ALL), ALL)
        self.assertEqual(self.rules(out), ["observation"])
        self.assertEqual(out.gates, [])


class TrustBoundaryTest(AppCase):
    def test_candidate_code_is_never_run(self):
        app = h.write_app(self.root, h.files(ALL))
        sentinel = self.root / "executed"
        code = f"open({str(sentinel)!r}, 'w').write('x')\n"
        (app / "determine.py").write_text(code + "print('{}')\n", encoding="utf-8")
        (app / "worker.mjs").write_text(f"import fs from 'node:fs'; fs.writeFileSync({json.dumps(str(sentinel))}, 'x');\n",
                                        encoding="utf-8")
        (app / "smoke.mjs").write_text((app / "worker.mjs").read_text(encoding="utf-8"), encoding="utf-8")
        out = check.check_app(app, ALL)
        self.assertEqual(self.text(out), "")
        self.assertFalse(sentinel.exists())

    def test_candidate_is_left_untouched(self):
        app = h.write_app(self.root, h.files(ALL))
        before = {p.name: p.read_bytes() for p in app.iterdir()}
        check.check_app(app, ALL)
        self.assertEqual({p.name: p.read_bytes() for p in app.iterdir()}, before)

    def test_without_the_pack_the_check_fails_instead_of_passing(self):
        with mock.patch.object(pack, "_yaml", side_effect=pack.PackUnavailable("PyYAML がありません")):
            out = self.run_check(h.files(ALL), ALL)
        self.assertEqual(self.rules(out), ["pack-unavailable"])

    def test_gate_the_pack_does_not_report_is_not_a_pass(self):
        with mock.patch.dict(check.profile()["capabilities"]["consent-ledger"], {"observe": ["G5"]}):
            check.capabilities.cache_clear()
            try:
                out = self.run_check(h.files(ALL), ALL)
            finally:
                check.capabilities.cache_clear()
        check.capabilities.cache_clear()
        self.assertEqual(self.rules(out), ["pack-unavailable"])


class CiCheckTest(AppCase):
    """`python3 -m ci.checks gov`: the form GitHub Actions and the local gate run."""

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=self.root,
                              check=True, capture_output=True, text=True).stdout.strip()

    def test_issue_body_file_binds_the_check_to_the_selection_and_reports_the_commit(self):
        h.write_app(self.root, h.files(("citizen-agent-mcp",)))
        self.git("init", "-q")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "app")
        sha = self.git("rev-parse", "HEAD")
        body, report = self.root.parent / f"{self.root.name}-body.md", self.root.parent / f"{self.root.name}-report.json"
        self.addCleanup(lambda: [p.unlink(missing_ok=True) for p in (body, report)])
        body.write_text(h.issue_body(("citizen-agent-mcp", "consent-ledger")), encoding="utf-8")
        with mock.patch.dict(os.environ, {check.ISSUE_BODY_ENV: str(body), check.REPORT_ENV: str(report)}):
            findings, notes = check.run(self.root)
        self.assertIn('選択された機能 consent-ledger が "capabilities" に宣言されていません', [f.message for f in findings])
        self.assertIn(f"対象コミット: {sha}", notes)
        saved = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual((saved["commit"], saved["status"], saved["selected"]), (sha, "fail", ["citizen-agent-mcp", "consent-ledger"]))
        self.assertEqual([row["gate"] for row in saved["gates"]], ["G1", "G4", "G8"])
        self.assertEqual(saved["observation"]["declaration"], h.service())
        self.assertEqual(len(saved["observation"]["audit_events"]), 10)
        self.assertNotIn(str(self.root.parent), json.dumps(saved["gates"]))

    def test_unreadable_selection_fails(self):
        h.write_app(self.root, {})
        for body in (str(self.root / "missing.md"), None):
            path = self.root / "body.md"
            path.write_text(h.issue_body(("no-such-capability",)), encoding="utf-8")
            with mock.patch.dict(os.environ, {check.ISSUE_BODY_ENV: body or str(path)}):
                findings, _ = check.run(self.root)
            self.assertEqual([f.rule for f in findings], ["selection"])

    def test_without_issue_the_declared_capabilities_are_checked(self):
        docs = h.files(ALL)
        docs["gov-manifest.json"]["consents"][1]["fields"] = ["identity"]
        h.write_app(self.root, docs)
        with mock.patch.dict(os.environ):
            os.environ.pop(check.ISSUE_BODY_ENV, None)
            findings, _ = check.run(self.root)
        self.assertEqual({f.rule for f in findings}, {"G7-field_not_consented"})

    def test_check_is_part_of_all_of_the_local_gate_and_of_factory_ci(self):
        self.assertEqual(ci_checks.CHECKS["gov"][0], "ci-gov")
        self.assertIn("ci-gov", [name for name, _ in ci_checks.APP_CHECKS])
        self.assertIn("ci-gov", ci_gate.REQUIRED_CHECKS)
        import yaml

        workflow = yaml.safe_load((REPO / ".github/workflows/pr-checks.yml").read_text(encoding="utf-8"))
        jobs = workflow["jobs"]
        self.assertIn("ci-gov", jobs["factory-ci"]["needs"])
        self.assertIn(f"len(needs) != {len(jobs['factory-ci']['needs'])}", jobs["factory-ci"]["steps"][0]["run"])
        steps = jobs["ci-gov"]["steps"]
        self.assertEqual(steps[0]["with"]["ref"], "${{ github.event.pull_request.head.sha || github.sha }}")
        self.assertEqual(jobs["ci-gov"]["permissions"], {"contents": "read", "issues": "read"})
        self.assertIn("python3 -m ci.checks gov", [s.get("run") for s in steps])

    def test_local_gate_refuses_a_candidate_whose_gov_check_fails(self):
        """ci.gate is what the runner and the repair loop run before a push: a small fixture tree gets the
        read-only checks, and ci-gov is one of them."""
        docs = h.files(ALL)
        docs["gov-manifest.json"]["consents"][1]["fields"] = ["identity"]
        app = h.write_app(self.root, docs)
        (app / "index.html").write_text(
            '<!doctype html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n<title>t</title>\n</head>\n'
            "<body><h1>t</h1></body>\n</html>\n", encoding="utf-8")
        result = ci_gate.run(self.root, ["app/gov-manifest.json"])
        self.assertTrue(any("ci-gov/G7-field_not_consented" in f for f in result.findings), result.findings)


if __name__ == "__main__":
    unittest.main()
