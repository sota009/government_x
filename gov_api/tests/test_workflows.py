"""Contract version 2: the declared workflows decide what the running service does.

The two declarations below are test fixtures, not product definitions: they exist to show that
the same reviewed runtime behaves differently when only app/service.json differs.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import helpers as h
from gov_api import contract
from test_runtime import MOVE_IN, ConfigurationGuards, SmokeClient, WorkerCase


def declaration(move_in=None, childbirth=None) -> str:
    workflows = {k: v for k, v in (("move-in", move_in), ("childbirth", childbirth)) if v}
    return json.dumps({"version": 2, "procedures": list(workflows), "workflows": workflows},
                      ensure_ascii=False, separators=(",", ":"))


def workflow(title, reuse, persist):
    return {"title": title, "reuse": reuse, "persist": persist}


# Wide: optional contact is offered, a move-in stores both address fields, a birth stores the household.
WIDE = declaration(workflow("検査用 転入手続き（広）", ["identity", "address", "contact"], ["current_address", "address_since"]),
                   workflow("検査用 出生手続き（広）", ["identity", "address", "household"], ["household_members"]))
# Narrow: no contact, a move-in stores only the address, a birth reuses no address and stores nothing.
NARROW = declaration(workflow("Check move-in (narrow)", ["identity", "address"], ["current_address"]),
                     workflow("Check birth (narrow)", ["identity", "household"], []))
PURPOSE = {"move-in": "move-in-registration", "childbirth": "childbirth-registration"}


class V2Case(WorkerCase):
    def grant_scopes(self, token, procedure, scopes, *, w=None):
        return self.ok(token, "grant_consent", {"procedure_id": procedure, "purpose": PURPOSE[procedure],
                                                "scopes": scopes, "resident_confirmed": True}, w=w)["consent"]

    def catalog(self, token, *, w=None):
        return {p["procedure_id"]: p for p in self.ok(token, "list_procedures", w=w)["procedures"]}

    def reusable(self, token, procedure, *, w=None):
        fields = self.ok(token, "get_reusable_fields", {"procedure_id": procedure}, w=w)["fields"]
        return {f["field"]: f for f in fields}

    def stored(self):
        return dict(self.rows("SELECT field, source_receipt FROM resident_fields ORDER BY field"))

    def file(self, token, procedure, key, *, w=None):
        draft = self.prepare(token, key, procedure, w=w)
        return draft, self.submit(token, key, draft["confirmation_code"], w=w)


class DeclarationRules(unittest.TestCase):
    """Version 2 text is accepted or refused identically by contract.py and the Worker."""

    probe = ConfigurationGuards.probe

    def test_declaration_rules_match_the_python_validator(self):
        ok = workflow("Sample", ["identity", "address"], ["current_address"])
        birth = workflow("Sample birth", ["identity", "household"], ["household_members"])

        def one(**changes):
            return declaration({**ok, **changes})

        def raw(move_in_json):
            return '{"version":2,"procedures":["move-in"],"workflows":{"move-in":' + move_in_json + "}}"

        cases = {
            WIDE: True,
            NARROW: True,
            one(): True,
            declaration(childbirth=birth): True,
            json.dumps(json.loads(WIDE), ensure_ascii=False, indent=2) + "\n": True,
            raw('{"persist":[],"reuse":["contact","identity"],"title":"Sample"}'): True,
            one(reuse=["identity"], persist=[]): True,
            one(title="転入届（模擬） ー・々"): True,
            one(title="A" * 40): True,
            declaration(childbirth=workflow("Birth", ["identity", "address", "household", "contact"], ["household_members"])): True,
            # shape
            '{"version":2,"procedures":["move-in"]}': False,
            '{"version":1,"procedures":["move-in"],"workflows":{"move-in":' + json.dumps(ok) + "}}": False,
            '{"version":3,"procedures":["move-in"],"workflows":{"move-in":' + json.dumps(ok) + "}}": False,
            '{"version":2,"procedures":["move-in"],"workflows":{}}': False,
            '{"version":2,"procedures":["move-in"],"workflows":[]}': False,
            '{"version":2,"procedures":["move-in"],"workflows":null}': False,
            json.dumps({"version": 2, "procedures": ["move-in"], "workflows": {"move-in": ok, "childbirth": birth}}): False,
            json.dumps({"version": 2, "procedures": ["move-in"], "workflows": {"childbirth": birth}}): False,
            json.dumps({"version": 2, "procedures": ["move-in"], "workflows": {"move-in": ok, "__proto__": ok}}): False,
            json.dumps({"version": 2, "procedures": ["move-in"], "workflows": {"move-in": ok}, "tools": []}): False,
            raw('"Sample"'): False,
            raw('{"title":"Sample","reuse":["identity"]}'): False,
            raw('{"title":"Sample","reuse":["identity"],"persist":[],"url":"x"}'): False,
            raw('{"title":"Sample","reuse":["identity"],"persist":[],"handler":"x"}'): False,
            raw('{"title":"Sample","title":"Sample","reuse":["identity"],"persist":[]}'): False,
            # title: a short plain name only
            one(title=""): False,
            one(title="A" * 41): False,
            one(title=" Sample"): False,
            one(title="Sample "): False,
            one(title="Two  spaces"): False,
            one(title="Line\nbreak"): False,
            one(title="Tab\tbed"): False,
            one(title="https://example.com"): False,
            one(title="example.com/path"): False,
            one(title="a@b"): False,
            one(title="Token abc123"): False,
            one(title="090-1234-5678"): False,
            one(title="<b>bold</b>"): False,
            one(title="${VAR}"): False,
            one(title="Sample​"): False,
            one(title="Ｓａｍｐｌｅ"): False,
            one(title="😀"): False,
            one(title=7): False,
            one(title=None): False,
            raw('{"title":"Sam\\u0070le","reuse":["identity"],"persist":[]}'): False,
            # reuse: inside the procedure's envelope, always with identity
            one(reuse=[]): False,
            one(reuse=["address"], persist=[]): False,
            one(reuse=["identity", "household"], persist=[]): False,
            one(reuse=["identity", "identity"], persist=[]): False,
            one(reuse=["identity", "full_name"], persist=[]): False,
            one(reuse=["identity", 1], persist=[]): False,
            one(reuse="identity", persist=[]): False,
            one(reuse={"identity": True}, persist=[]): False,
            # persist: only this procedure's derived fields, and only in a reused scope
            one(persist=["household_members"]): False,
            one(persist=["full_name"]): False,
            one(persist=["contact_channel"]): False,
            one(persist=["current_address", "current_address"]): False,
            one(persist=None): False,
            one(reuse=["identity", "contact"], persist=["current_address"]): False,
            declaration(childbirth=workflow("Birth", ["identity", "address"], ["household_members"])): False,
            declaration(childbirth=workflow("Birth", ["identity", "household"], ["current_address"])): False,
        }
        for text, valid in cases.items():
            with self.subTest(text=text):
                try:
                    parsed = contract.parse_service_config(text)
                except ValueError:
                    parsed = None
                self.assertEqual(parsed is not None, valid)
                status, health, mcp_status, _ = self.probe(config=text)
                self.assertEqual(health["checks"]["service_config"], valid)
                self.assertEqual((status, mcp_status), (200, 200) if valid else (503, 503))
                if parsed:
                    self.assertEqual((health["contract_version"], health["procedures"]), (2, parsed["procedures"]))
                    self.assertEqual(contract.contract_errors(json.loads(text)), [])

    def test_declaration_file_becomes_the_canonical_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "service.json"
            path.write_text(json.dumps({
                "workflows": {
                    "childbirth": {"persist": [], "reuse": ["household", "identity"], "title": "検査用 出生"},
                    "move-in": {"reuse": ["contact", "address", "identity"], "title": "検査用 転入",
                                "persist": ["address_since", "current_address"]},
                },
                "procedures": ["move-in", "childbirth"], "version": 2,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            text = contract.service_config_text(path)
            self.assertEqual(text, '{"version":2,"procedures":["move-in","childbirth"],"workflows":{'
                                   '"move-in":{"title":"検査用 転入","reuse":["identity","address","contact"],'
                                   '"persist":["current_address","address_since"]},'
                                   '"childbirth":{"title":"検査用 出生","reuse":["identity","household"],"persist":[]}}}')
            self.assertEqual(contract.parse_service_config(text), json.loads(text))
            status, health, mcp_status, _ = self.probe(config=text)
            self.assertEqual((status, mcp_status, health["contract_version"]), (200, 200, 2))
            path.write_text(declaration(workflow("Sample v2", ["contact"], ["address_since"])), encoding="utf-8")
            with self.assertRaises(ValueError) as caught:
                contract.service_config_text(path)
        message = str(caught.exception)
        self.assertIn("workflows.move-in.title", message)
        self.assertIn("workflows.move-in.reuse must be distinct scopes from [identity, address, contact] and include identity", message)
        doc = json.loads(declaration(workflow("Sample", ["identity", "contact"], ["address_since"])))
        self.assertEqual(contract.contract_errors(doc), ["workflows.move-in.persist: address_since needs scope address in reuse"])
        self.assertEqual(contract.contract_errors({"version": 2, "procedures": ["move-in"]}), ["version 2 needs workflows"])

    def test_published_schema_states_the_same_rules(self):
        v1 = json.loads((h.GOV_API / "service.schema.json").read_text(encoding="utf-8"))
        v2 = json.loads((h.GOV_API / "docs" / "service.v2.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(v2["properties"]["version"]["const"], contract.WORKFLOW_CONTRACT_VERSION)
        self.assertEqual(v2["properties"]["procedures"], v1["properties"]["procedures"])
        self.assertEqual(sorted(v2["required"]), ["procedures", "version", "workflows"])
        self.assertIs(v2["additionalProperties"], False)
        workflows = v2["properties"]["workflows"]
        self.assertIs(workflows["additionalProperties"], False)
        self.assertEqual(tuple(workflows["properties"]), contract.PROCEDURE_IDS)
        for procedure, limits in contract.WORKFLOW_LIMITS.items():
            schema = workflows["properties"][procedure]
            self.assertIs(schema["additionalProperties"], False)
            self.assertEqual(tuple(schema["required"]), contract.WORKFLOW_KEYS)
            self.assertEqual(schema["properties"]["title"]["pattern"], contract.TITLE_PATTERN)
            self.assertEqual(tuple(schema["properties"]["reuse"]["items"]["enum"]), limits["reuse"])
            self.assertEqual(schema["properties"]["reuse"]["contains"], {"const": contract.MANDATORY_SCOPE})
            self.assertEqual(schema["properties"]["persist"]["items"]["enum"], list(limits["persist"]))

    def test_python_limits_are_the_workers_envelope(self):
        # Version 1 serves each procedure's whole envelope, so its catalog shows what the Worker allows.
        with tempfile.TemporaryDirectory() as tmp, h.LocalWorker(Path(tmp) / "gov.sqlite") as w:
            _, listed = h.call(w.url, w.token_a, "list_procedures")
        for proc in listed["procedures"]:
            limits = contract.WORKFLOW_LIMITS[proc["procedure_id"]]
            consent = proc["consent"]
            self.assertEqual(tuple(consent["required_scopes"] + consent["optional_scopes"]), limits["reuse"])
            self.assertEqual(proc["records"], list(limits["persist"]))
            for field, scope in limits["persist"].items():
                self.assertIn(field, consent["scope_fields"][scope])
            self.assertIn(contract.MANDATORY_SCOPE, consent["required_scopes"])


class DeclaredBehaviour(V2Case):
    """The same calls against two declarations: what differs is what the declarations say."""

    def run_flow(self, config):
        w = self.worker(config=config, token_a=self.w.token_a, token_b=self.w.token_b) if config != self.config else self.w
        a = w.token_a
        seen = {"catalog": self.catalog(a, w=w)}
        _, reply = h.rpc(w.url, a, "tools/list")
        tools = {t["name"]: t for t in reply["result"]["tools"]}
        seen["scope_enum"] = tools["grant_consent"]["inputSchema"]["properties"]["scopes"]["items"]["enum"]
        seen["contact"] = self.tool(a, "grant_consent", {"procedure_id": "move-in", "purpose": PURPOSE["move-in"],
                                                           "scopes": ["identity", "address", "contact"],
                                                           "resident_confirmed": True}, w=w)
        if not seen["contact"][0]:
            self.grant_scopes(a, "move-in", ["identity", "address"], w=w)
        seen["before"] = self.reusable(a, "move-in", w=w)
        seen["draft"], seen["receipt"] = self.file(a, "move-in", "declared-move-in", w=w)
        seen["after"] = self.reusable(a, "move-in", w=w)
        return w, seen

    def test_two_declarations_two_behaviours(self):
        self.config = WIDE
        _, wide = self.run_flow(WIDE)
        self.db_file = Path(self.tmp.name) / "narrow.sqlite"
        _, narrow = self.run_flow(NARROW)

        # Titles reach the authenticated agent's catalog, the preview and the receipt.
        for seen, title in ((wide, "検査用 転入手続き（広）"), (narrow, "Check move-in (narrow)")):
            self.assertEqual(seen["catalog"]["move-in"]["title"], title)
            self.assertEqual(seen["draft"]["preview"]["title"], title)
            self.assertEqual(seen["receipt"]["title"], title)
        self.assertEqual(narrow["catalog"]["childbirth"]["title"], "Check birth (narrow)")

        # reuse: the scopes a consent can cover.
        self.assertEqual(wide["catalog"]["move-in"]["consent"]["optional_scopes"], ["contact"])
        self.assertEqual(narrow["catalog"]["move-in"]["consent"]["optional_scopes"], [])
        self.assertNotIn("contact", narrow["catalog"]["move-in"]["consent"]["scope_fields"])
        self.assertEqual(wide["catalog"]["childbirth"]["consent"]["required_scopes"], ["identity", "address", "household"])
        self.assertEqual(narrow["catalog"]["childbirth"]["consent"]["required_scopes"], ["identity", "household"])
        self.assertEqual(wide["scope_enum"], ["identity", "address", "household", "contact"])
        self.assertEqual(narrow["scope_enum"], ["identity", "address", "household"])
        self.assertTrue(wide["contact"][0])
        self.assertEqual((narrow["contact"][0], narrow["contact"][1]["code"]), (False, "invalid_scope"))
        self.assertEqual(narrow["contact"][1]["data"], {"allowed_scopes": ["identity", "address"]})

        # reuse: what get_reusable_fields and the preview hand out.
        self.assertEqual(list(wide["before"]), ["full_name", "birth_date", "current_address", "address_since", "contact_channel"])
        self.assertEqual(list(narrow["before"]), ["full_name", "birth_date", "current_address", "address_since"])
        self.assertIn("contact_channel", [f["field"] for f in wide["draft"]["preview"]["fields_to_send"]])
        self.assertNotIn("contact_channel", [f["field"] for f in narrow["draft"]["preview"]["fields_to_send"]])

        # persist: what the accepted submission stored.
        self.assertEqual(wide["catalog"]["move-in"]["records"], ["current_address", "address_since"])
        self.assertEqual(narrow["catalog"]["move-in"]["records"], ["current_address"])
        self.assertEqual([f["field"] for f in wide["draft"]["preview"]["will_record"]], ["current_address", "address_since"])
        self.assertEqual([f["field"] for f in narrow["draft"]["preview"]["will_record"]], ["current_address"])
        for seen in (wide, narrow):
            self.assertEqual(seen["after"]["current_address"]["source_receipt"], seen["receipt"]["receipt_number"])
            self.assertIn("見本町1丁目", seen["after"]["current_address"]["value"])
        self.assertEqual((wide["after"]["address_since"]["source"], wide["after"]["address_since"]["value"]),
                         ("receipt", "2027-04-01"))
        self.assertEqual((narrow["after"]["address_since"]["source"], narrow["after"]["address_since"]["value"]),
                         ("synthetic-resident-record", "2020-04-01"))
        self.assertEqual(self.rows("SELECT field FROM resident_fields ORDER BY 1"), [("current_address",)])
        self.db_file = Path(self.tmp.name) / "gov.sqlite"
        self.assertEqual(self.rows("SELECT field FROM resident_fields ORDER BY 1"), [("address_since",), ("current_address",)])

    def test_a_workflow_that_persists_nothing_stores_nothing(self):
        for config, scopes, stored in ((WIDE, ["identity", "address", "household"], ["household_members"]),
                                       (NARROW, ["identity", "household"], [])):
            with self.subTest(config=config):
                self.db_file = Path(self.tmp.name) / f"birth-{len(stored)}.sqlite"
                w = self.worker(config=config)
                a = w.token_a
                self.refused("missing_required_scope", a, "grant_consent",
                             {"procedure_id": "childbirth", "purpose": PURPOSE["childbirth"], "scopes": ["identity"],
                              "resident_confirmed": True}, w=w)
                self.grant_scopes(a, "childbirth", scopes, w=w)
                draft, receipt = self.file(a, "childbirth", "declared-birth-1", w=w)
                self.assertEqual([f["field"] for f in draft["preview"]["will_record"]], stored)
                self.assertEqual(sorted({f["scope"] for f in draft["preview"]["fields_to_send"]}), sorted(scopes))
                self.assertEqual(receipt["result"]["status"], "accepted")
                self.assertEqual(list(self.stored()), stored)
                household = self.reusable(a, "childbirth", w=w)["household_members"]
                self.assertEqual(household["source"], "receipt" if stored else "synthetic-resident-record")
                self.assertEqual(len(household["value"]), 2 if stored else 1)
                self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_events WHERE event = 'application_submitted'"), [(1,)])

    def test_a_narrower_declaration_limits_consents_and_fields_stored_under_a_wider_one(self):
        self.w.stop()
        wide = self.worker(config=WIDE)
        a, tokens = wide.token_a, {"token_a": wide.token_a, "token_b": wide.token_b}
        consent = self.grant_scopes(a, "move-in", ["identity", "address", "contact"], w=wide)
        pending = self.prepare(a, "narrowed-pending-1", w=wide)
        _, first = self.file(a, "move-in", "narrowed-sent-1", w=wide)
        wide.stop()

        narrow = self.worker(config=NARROW, **tokens)
        # The stored consent still lists contact; the declaration in force no longer reuses it.
        self.assertEqual(self.ok(a, "get_consent_status", w=narrow)["consents"][0]["scopes"], ["identity", "address", "contact"])
        fields = self.reusable(a, "move-in", w=narrow)
        self.assertNotIn("contact_channel", fields)
        self.assertEqual(fields["address_since"]["source_receipt"], first["receipt_number"])
        self.assertEqual(self.ok(a, "get_receipt", {"receipt_number": first["receipt_number"]}, w=narrow)["receipt"]["title"],
                         "Check move-in (narrow)")
        # A draft prepared under the wide declaration is sent under the narrow one's rules.
        other = {"new_address": "addr-mihon-2", "move_in_date": "2027-04-15"}
        draft = self.prepare(a, "narrowed-pending-2", selections=other, w=narrow)
        self.assertNotIn("contact_channel", [f["field"] for f in draft["preview"]["fields_to_send"]])
        second = self.submit(a, "narrowed-pending-2", draft["confirmation_code"], w=narrow)
        self.assertEqual(self.stored(), {"address_since": first["receipt_number"], "current_address": second["receipt_number"]})
        third = self.submit(a, "narrowed-pending-1", pending["confirmation_code"], w=narrow)
        self.assertEqual(self.stored(), {"address_since": first["receipt_number"], "current_address": third["receipt_number"]})
        self.assertEqual(self.reusable(a, "move-in", w=narrow)["address_since"]["value"], "2027-04-01")
        self.assertEqual(consent["consent_id"], self.ok(a, "get_consent_status", w=narrow)["consents"][0]["consent_id"])

    def test_a_consent_that_misses_a_newly_required_scope_cannot_be_used(self):
        self.w.stop()
        identity_only = declaration(workflow("Identity only", ["identity"], []))
        first = self.worker(config=identity_only)
        a, tokens = first.token_a, {"token_a": first.token_a, "token_b": first.token_b}
        consent = self.grant_scopes(a, "move-in", ["identity"], w=first)
        self.assertEqual(list(self.reusable(a, "move-in", w=first)), ["full_name", "birth_date"])
        pending = self.prepare(a, "widened-pending-1", w=first)
        self.assertEqual(pending["preview"]["will_record"], [])
        first.stop()

        wide = self.worker(config=WIDE, **tokens)
        send = {"idempotency_key": "widened-pending-1", "confirmation_code": pending["confirmation_code"], "resident_confirmed": True}
        for tool, args in (("get_reusable_fields", {"procedure_id": "move-in"}),
                           ("prepare_submission", {"procedure_id": "move-in", "selections": MOVE_IN, "idempotency_key": "widened-pending-1"}),
                           ("submit_application", send)):
            error = self.refused("missing_required_scope", a, tool, args, w=wide)
            self.assertEqual(error["data"], {"missing_scopes": ["address"], "consent_id": consent["consent_id"]})
        self.assertEqual(self.rows("SELECT status FROM submissions"), [("prepared",)])
        self.assertEqual(self.stored(), {})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_events WHERE event <> 'consent_granted'"), [(1,)])
        # The resident grants again under the declaration in force; then it goes through.
        self.ok(a, "revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": True}, w=wide)
        self.grant_scopes(a, "move-in", ["identity", "address"], w=wide)
        draft = self.prepare(a, "widened-pending-1", w=wide)
        receipt = self.submit(a, "widened-pending-1", draft["confirmation_code"], w=wide)
        self.assertEqual(self.stored(), {"address_since": receipt["receipt_number"], "current_address": receipt["receipt_number"]})

    def test_version_one_runs_the_whole_envelope_under_the_fixed_titles(self):
        self.w.stop()
        w = self.worker(config=h.FULL_CONFIG)
        listed = self.catalog(w.token_a, w=w)
        self.assertEqual(listed["move-in"]["title"], "転入届（模擬）")
        self.assertEqual(listed["move-in"]["consent"]["optional_scopes"], ["contact"])
        self.assertEqual(listed["move-in"]["records"], ["current_address", "address_since"])
        self.assertEqual(listed["childbirth"]["records"], ["household_members"])
        status, _, text = h.http(w.url + "/health")
        self.assertEqual((status, json.loads(text)["contract_version"]), (200, 1))


DeclaredBehaviour.config = WIDE


class DeclaredSmoke(V2Case):
    """The external smoke test reads the deployed version 2 declaration and proves it is in force."""

    config = WIDE
    smoke = SmokeClient.smoke

    def test_smoke_passes_and_can_be_repeated(self):
        first = self.smoke(config=WIDE)
        self.assertEqual(first, {"ok": True, "sha": h.SHA, "procedures": ["move-in", "childbirth"], "steps": 17})
        self.assertEqual(self.smoke(config=WIDE), first)
        self.assertEqual(self.smoke(), first)
        self.assertEqual(self.rows("SELECT field FROM resident_fields ORDER BY 1"),
                         [("address_since",), ("current_address",), ("household_members",)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(2,)])

    def test_smoke_proves_the_other_declaration_too(self):
        narrow = self.worker(config=NARROW, token_a=self.w.token_a, token_b=self.w.token_b)
        self.db_file = narrow.db_file
        result = self.smoke(narrow.url, config=NARROW)
        self.assertEqual(result, {"ok": True, "sha": h.SHA, "procedures": ["move-in", "childbirth"], "steps": 17})
        self.assertEqual(self.rows("SELECT field FROM resident_fields ORDER BY 1"), [("current_address",)])
        self.assertEqual(self.rows("SELECT DISTINCT scopes FROM consents ORDER BY 1"),
                         [('["identity","address"]',), ('["identity","household"]',)])

    def test_smoke_follows_a_release_that_changes_the_declaration(self):
        self.assertTrue(self.smoke(config=WIDE)["ok"])
        later = "9" * 40
        narrow = self.worker(config=NARROW, sha=later, token_a=self.w.token_a, token_b=self.w.token_b)
        self.assertTrue(self.smoke(narrow.url, sha=later, config=NARROW)["ok"])
        self.assertTrue(self.smoke(narrow.url, sha=later, config=NARROW)["ok"])
        # Rolling back to the earlier release replays its receipts; its checks still hold.
        back = self.smoke(config=WIDE)
        self.assertTrue(back["ok"], back)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(4,)])

    def test_smoke_fails_when_the_service_does_not_run_the_declaration(self):
        def changed(procedure="move-in", **changes):
            doc = json.loads(WIDE)
            doc["workflows"][procedure].update(changes)
            return json.dumps(doc, ensure_ascii=False)

        self.assertIn("title differs", self.smoke(config=changed(title="Another title"))["error"])
        self.assertIn("offered scopes differ", self.smoke(config=changed(reuse=["identity", "address"]))["error"])
        self.assertIn("recorded fields differ", self.smoke(config=changed(persist=["current_address"]))["error"])
        self.assertIn("recorded fields differ", self.smoke(config=changed("childbirth", persist=[]))["error"])
        self.assertIn("contract version differs", self.smoke(config=h.FULL_CONFIG)["error"])
        self.assertIn("procedures differ", self.smoke(config=NARROW.replace('["move-in","childbirth"]', '["childbirth","move-in"]'))["error"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(0,)])


del ConfigurationGuards, SmokeClient, WorkerCase  # imported as bases only; run once, from test_runtime
