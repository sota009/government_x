"""gov_api/worker.mjs end to end: real HTTP, real SQLite file, the MCP wire protocol."""
from __future__ import annotations

import hashlib
import hmac
import http.server
import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import helpers as h
from gov_api import contract

MOVE_IN = {"new_address": "addr-mihon-1", "move_in_date": "2027-04-01"}
BIRTH = {"newborn": "newborn-01", "child_allowance": "apply"}
GRANTS = {
    "move-in": {"procedure_id": "move-in", "purpose": "move-in-registration", "scopes": ["identity", "address"]},
    "childbirth": {"procedure_id": "childbirth", "purpose": "childbirth-registration",
                   "scopes": ["identity", "address", "household"]},
}


class WorkerCase(unittest.TestCase):
    config = h.FULL_CONFIG

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_file = Path(self.tmp.name) / "gov.sqlite"
        self.w = self.worker()
        self.seen: list[str] = []

    def worker(self, **kwargs):
        kwargs.setdefault("config", self.config)
        w = h.LocalWorker(self.db_file, **kwargs).start()
        self.addCleanup(w.stop)
        return w

    def tool(self, token, name, args=None, *, w=None):
        ok, payload = h.call((w or self.w).url, token, name, args)
        self.seen.append(json.dumps(payload, ensure_ascii=False))
        return ok, payload

    def ok(self, token, name, args=None, *, w=None):
        ok, payload = self.tool(token, name, args, w=w)
        self.assertTrue(ok, payload)
        return payload

    def refused(self, code, token, name, args=None, *, w=None):
        ok, payload = self.tool(token, name, args, w=w)
        self.assertFalse(ok, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def grant(self, token, procedure="move-in", **extra):
        return self.ok(token, "grant_consent", {**GRANTS[procedure], "resident_confirmed": True, **extra})["consent"]

    def prepare(self, token, key, procedure="move-in", selections=None, *, w=None):
        selections = selections or (MOVE_IN if procedure == "move-in" else BIRTH)
        return self.ok(token, "prepare_submission",
                       {"procedure_id": procedure, "selections": selections, "idempotency_key": key}, w=w)

    def submit(self, token, key, code, *, w=None):
        return self.ok(token, "submit_application",
                       {"idempotency_key": key, "confirmation_code": code, "resident_confirmed": True}, w=w)["receipt"]

    def file_move_in(self, token, key="first-move-in"):
        self.grant(token)
        return self.submit(token, key, self.prepare(token, key)["confirmation_code"])

    def rows(self, sql, *params):
        conn = sqlite3.connect(self.db_file)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()


class ConfigurationGuards(unittest.TestCase):
    """Nothing is served from built-in defaults when a binding is absent or wrong."""

    def probe(self, **kwargs):
        with tempfile.TemporaryDirectory() as tmp, h.LocalWorker(Path(tmp) / "gov.sqlite", **kwargs) as w:
            status, _, text = h.http(w.url + "/health")
            mcp_status, reply = h.rpc(w.url, w.token_a, "tools/list")
            for secret in (w.token_a, w.token_b):
                if secret:
                    self.assertNotIn(secret, text)
            return status, json.loads(text), mcp_status, reply

    def assert_blocked(self, check, **kwargs):
        status, health, mcp_status, reply = self.probe(**kwargs)
        self.assertEqual((status, health["ok"], health["checks"][check]), (503, False, False))
        self.assertEqual(mcp_status, 503)
        self.assertEqual(reply["error"], "service_not_configured")
        return health

    def test_healthy_reports_release_and_declaration(self):
        status, health, mcp_status, reply = self.probe()
        self.assertEqual((status, mcp_status), (200, 200))
        self.assertEqual(health["sha"], h.SHA)
        self.assertEqual(health["procedures"], ["move-in", "childbirth"])
        self.assertEqual((health["schema_version"], health["expected_schema_version"]), (1, 1))
        self.assertEqual(len(reply["result"]["tools"]), 10)

    def test_missing_declaration_serves_nothing(self):
        health = self.assert_blocked("service_config", config=h.UNSET)
        self.assertIsNone(health["procedures"])

    def test_declaration_rules_match_the_python_validator(self):
        cases = {
            '{"version":1,"procedures":["move-in","childbirth"]}': True,
            '{"procedures":["childbirth"],"version":1}': True,
            '{"version":1,"procedures":["childbirth","move-in"]}': True,
            '{\n  "version": 1,\n  "procedures": [\n\t"move-in"\r\n  ]\n}\n': True,
            '{"version":1.0,"procedures":["move-in"]}': False,
            '{"version":1e0,"procedures":["move-in"]}': False,
            '{"version":1,"version":1,"procedures":["move-in"]}': False,
            '{"version":2,"procedures":["passport"],"version":1,"procedures":["move-in"]}': False,
            '{"version":1,"procedures":["move\\u002din"]}': False,
            '{"version":1,"procedures":["move-in"," move-in"]}': False,
            '{"version":1,"procedures":["move-in",null]}': False,
            '{"version":1,"procedures":["move-in","childbirth","move-in"]}': False,
            '\ufeff{"version":1,"procedures":["move-in"]}': False,
            '{"version":1,"procedures":["move-in"]}' + " " * 4096: False,
            '{"version":1,"procedures":{"0":"move-in"}}': False,
            '{"version":2,"procedures":["move-in"]}': False,
            '{"version":"1","procedures":["move-in"]}': False,
            '{"version":true,"procedures":["move-in"]}': False,
            '{"version":1,"procedures":[]}': False,
            '{"version":1,"procedures":["move-in","move-in"]}': False,
            '{"version":1,"procedures":["passport"]}': False,
            '{"version":1,"procedures":"move-in"}': False,
            '{"version":1,"procedures":["move-in"],"fixtures":{"name":"x"}}': False,
            '{"version":1}': False,
            '["move-in"]': False,
            'null': False,
            '{"version":1,"procedures":["move-in"]': False,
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
                    self.assertEqual(health["procedures"], parsed["procedures"])
                    self.assertEqual(contract.contract_errors(json.loads(text)), [])

    def test_declaration_file_becomes_the_canonical_variable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "service.json"
            path.write_text('{\n  "procedures": ["childbirth", "move-in"],\n  "version": 1\n}\n', encoding="utf-8")
            text = contract.service_config_text(path)
            self.assertEqual(text, '{"version":1,"procedures":["childbirth","move-in"]}')
            self.assertEqual(self.probe(config=text)[1]["procedures"], ["childbirth", "move-in"])
            path.write_text('{"version": 1, "procedures": ["move-in"], "tools": []}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "unknown keys: tools"):
                contract.service_config_text(path)
        self.assertEqual(contract.contract_errors({"version": True, "procedures": ["move-in"]}), ["version must be 1"])
        self.assertEqual(contract.contract_errors({"version": 1.0, "procedures": ["move-in"]}), ["version must be 1"])
        self.assertEqual(len(contract.contract_errors({"procedures": "x", "extra": 1})), 3)

    def test_published_schema_states_the_same_rules(self):
        schema = json.loads((h.GOV_API / "service.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(schema["properties"]["version"]["const"], contract.CONTRACT_VERSION)
        self.assertEqual(tuple(schema["properties"]["procedures"]["items"]["enum"]), contract.PROCEDURE_IDS)
        self.assertEqual(sorted(schema["required"]), ["procedures", "version"])
        self.assertIs(schema["additionalProperties"], False)

    def test_release_sha_must_be_a_commit(self):
        for sha in (h.UNSET, "main", h.SHA[:39], h.SHA.upper()):
            with self.subTest(sha=sha):
                self.assertIsNone(self.assert_blocked("release_sha", sha=sha)["sha"])

    def test_tokens_must_be_strong_and_distinct(self):
        same = h.new_token()
        for a, b in ((h.UNSET, h.new_token()), (h.new_token(), h.UNSET), ("short-token", h.new_token()),
                     (same, same), (h.new_token() + " x", h.new_token())):
            with self.subTest(a=a is h.UNSET, b=b is h.UNSET):
                kwargs = {"token_a": "" if a is h.UNSET else a, "token_b": "" if b is h.UNSET else b}
                self.assert_blocked("agent_tokens", **kwargs)

    def test_unmigrated_database_is_unhealthy(self):
        status, health, _, _ = self.probe(migrate=False)
        self.assertEqual((status, health["checks"]["database"], health["schema_version"]), (503, False, None))


class Protocol(WorkerCase):
    def post(self, body, token="A", headers=None):
        token = {"A": self.w.token_a, None: None}.get(token, token)
        return h.http(self.w.url + "/mcp", method="POST", token=token, body=body, headers=headers)

    def test_credentials_are_required_and_never_echoed(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
        wrong = h.new_token()
        for token in (None, wrong, self.w.token_a[:-1], self.w.token_a + "x", "Bearer"):
            status, headers, text = self.post(body, token=token)
            self.assertEqual(status, 401)
            self.assertIn("Bearer", headers["www-authenticate"])
            self.assertEqual(json.loads(text), {"error": "unauthorized"})
        status, _, _ = h.http(self.w.url + "/mcp", method="POST", body=body,
                              headers={"authorization": f"Basic {self.w.token_a}"})
        self.assertEqual(status, 401)
        status, _, text = self.post(body)
        self.assertEqual(status, 200)
        self.assertNotIn(self.w.token_a, text)

    def test_initialize_negotiates_and_notifications_are_accepted(self):
        for wanted, got in (("2025-06-18", "2025-06-18"), ("2025-03-26", "2025-03-26"),
                            ("2024-11-05", "2024-11-05"), ("1999-01-01", "2025-06-18"), (None, "2025-06-18")):
            params = {"capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}
            if wanted:
                params["protocolVersion"] = wanted
            status, reply = h.rpc(self.w.url, self.w.token_a, "initialize", params, msg_id="init-1")
            self.assertEqual((status, reply["id"]), (200, "init-1"))
            result = reply["result"]
            self.assertEqual(result["protocolVersion"], got)
            self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
            self.assertEqual(result["serverInfo"]["version"], h.SHA)
        note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        status, headers, text = self.post(note, headers={"mcp-protocol-version": "2025-06-18"})
        self.assertEqual((status, text), (202, ""))
        self.assertNotIn("mcp-session-id", {k.lower() for k in headers})
        self.assertEqual(h.rpc(self.w.url, self.w.token_a, "ping"), (200, {"jsonrpc": "2.0", "id": 1, "result": {}}))

    def test_tools_list_is_a_usable_schema(self):
        _, reply = h.rpc(self.w.url, self.w.token_a, "tools/list")
        tools = {t["name"]: t for t in reply["result"]["tools"]}
        self.assertEqual(sorted(tools), ["get_consent_status", "get_receipt", "get_reusable_fields", "grant_consent",
                                         "list_procedures", "list_receipts", "prepare_submission", "reset_demo",
                                         "revoke_consent", "submit_application"])
        for tool in tools.values():
            schema = tool["inputSchema"]
            self.assertEqual((schema["type"], schema["additionalProperties"]), ("object", False))
            self.assertEqual(sorted(schema["required"]), sorted(schema["properties"]))
            self.assertTrue(tool["description"])
        self.assertEqual(tools["grant_consent"]["inputSchema"]["properties"]["procedure_id"]["enum"],
                         ["move-in", "childbirth"])
        self.assertTrue(tools["get_receipt"]["annotations"]["readOnlyHint"])
        self.assertFalse(tools["submit_application"]["annotations"]["readOnlyHint"])
        for name in ("grant_consent", "revoke_consent", "submit_application"):
            self.assertIn("resident_confirmed", tools[name]["inputSchema"]["properties"])

    def test_malformed_requests(self):
        def error(body, **kw):
            status, _, text = self.post(body, **kw)
            return status, json.loads(text)

        self.assertEqual(error(b"{not json")[1]["error"]["code"], -32700)
        self.assertEqual(error(b"[]")[1]["error"]["code"], -32600)
        batch = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}]).encode()
        self.assertEqual(error(batch), (400, {"jsonrpc": "2.0", "id": None, "error": {
            "code": -32600, "message": "expected a single JSON-RPC 2.0 message (batches are not supported)"}}))
        self.assertEqual(error(b'{"jsonrpc":"1.0","id":1,"method":"ping"}')[0], 400)
        self.assertEqual(error(b'{"jsonrpc":"2.0","id":null,"method":"ping"}')[1]["error"]["code"], -32600)
        self.assertEqual(error(b'{"jsonrpc":"2.0","id":1}')[1]["error"]["code"], -32600)
        self.assertEqual(h.rpc(self.w.url, self.w.token_a, "resources/list")[1]["error"]["code"], -32601)
        self.assertEqual(h.rpc(self.w.url, self.w.token_a, "tools/call", {"name": "delete_everything"})[1]["error"]["code"], -32602)
        self.assertEqual(h.rpc(self.w.url, self.w.token_a, "tools/call", ["list_procedures"])[1]["error"]["code"], -32602)
        ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        self.assertEqual(error(ping, headers={"mcp-protocol-version": "1999-01-01"})[0], 400)
        self.assertEqual(error(ping, headers={"content-type": "text/plain"})[0], 415)
        big = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"pad": "x" * 70000}}).encode()
        self.assertEqual(error(big), (413, {"error": "payload_too_large"}))

    def test_only_the_services_own_origin_is_accepted(self):
        ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
        self.assertEqual(self.post(ping, headers={"origin": self.w.url})[0], 200)
        for origin in ("https://evil.example", "null", self.w.url.replace("127.0.0.1", "localhost"), self.w.url + "0",
                       self.w.url.replace("http:", "https:")):
            status, _, text = self.post(ping, headers={"origin": origin})
            self.assertEqual((status, json.loads(text)), (403, {"error": "origin_not_allowed"}), origin)
        self.assertEqual(h.http(self.w.url + "/mcp", token=self.w.token_a, headers={"origin": "https://evil.example"})[0], 403)

    def test_routes_and_methods(self):
        self.assertEqual(h.http(self.w.url + "/mcp", token=self.w.token_a)[0], 405)
        self.assertEqual(h.http(self.w.url + "/mcp", method="DELETE", token=self.w.token_a)[0], 405)
        self.assertEqual(h.http(self.w.url + "/health", method="POST", body=b"{}")[0], 405)
        for path in ("/", "/mcp/", "/admin", "/health/x"):
            self.assertEqual(h.http(self.w.url + path, token=self.w.token_a)[0], 404)

    def test_arguments_are_strict(self):
        a = self.w.token_a
        self.refused("invalid_arguments", a, "list_procedures", {"persona_id": "p_x"})
        self.refused("invalid_arguments", a, "grant_consent", {"procedure_id": "move-in"})
        self.refused("unknown_procedure", a, "grant_consent", {**GRANTS["move-in"], "procedure_id": "passport",
                                                               "resident_confirmed": True})
        self.refused("invalid_scope", a, "grant_consent", {**GRANTS["move-in"], "scopes": ["identity", "address", "household"],
                                                           "resident_confirmed": True})
        self.refused("invalid_scope", a, "grant_consent", {**GRANTS["move-in"], "scopes": ["identity", "identity", "address"],
                                                           "resident_confirmed": True})
        self.refused("invalid_scope", a, "grant_consent", {**GRANTS["move-in"], "scopes": "identity", "resident_confirmed": True})
        self.refused("missing_required_scope", a, "grant_consent", {**GRANTS["move-in"], "scopes": ["identity"],
                                                                    "resident_confirmed": True})
        self.refused("purpose_mismatch", a, "grant_consent", {**GRANTS["move-in"], "purpose": "childbirth-registration",
                                                              "resident_confirmed": True})
        self.grant(a)
        base = {"procedure_id": "move-in", "idempotency_key": "strict-args-1"}
        for selections in ({**MOVE_IN, "new_address": "東京都千代田区1-1"}, {"new_address": "addr-mihon-1"},
                           {**MOVE_IN, "note": "free text"}, {**MOVE_IN, "move_in_date": 20270401}, "addr-mihon-1", None):
            code = "invalid_selection" if isinstance(selections, dict) and len(selections) == 2 else "invalid_arguments"
            self.refused(code, a, "prepare_submission", {**base, "selections": selections})
        for key in ("short", "has space in it", "x" * 129, 12345678):
            self.refused("invalid_arguments", a, "prepare_submission", {"procedure_id": "move-in", "selections": MOVE_IN,
                                                                        "idempotency_key": key})
        self.refused("invalid_arguments", a, "get_receipt", {"receipt_number": "GX-MI-' OR 1=1 --"})
        self.refused("invalid_arguments", a, "revoke_consent", {"consent_id": "cns_x", "resident_confirmed": True})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(0,)])


class DeclaredSubset(WorkerCase):
    config = '{"version":1,"procedures":["childbirth"]}'

    def test_only_declared_procedures_exist(self):
        a = self.w.token_a
        listed = self.ok(a, "list_procedures")["procedures"]
        self.assertEqual([p["procedure_id"] for p in listed], ["childbirth"])
        _, reply = h.rpc(self.w.url, a, "tools/list")
        enums = [t["inputSchema"]["properties"]["procedure_id"]["enum"] for t in reply["result"]["tools"]
                 if "procedure_id" in t["inputSchema"]["properties"]]
        self.assertEqual(enums, [["childbirth"]] * 3)
        self.refused("unknown_procedure", a, "grant_consent", {**GRANTS["move-in"], "resident_confirmed": True})
        self.refused("unknown_procedure", a, "get_reusable_fields", {"procedure_id": "move-in"})
        self.refused("unknown_procedure", a, "prepare_submission",
                     {"procedure_id": "move-in", "selections": MOVE_IN, "idempotency_key": "subset-key-1"})
        self.grant(a, "childbirth")
        receipt = self.submit(a, "subset-key-2", self.prepare(a, "subset-key-2", "childbirth")["confirmation_code"])
        self.assertEqual(receipt["result"]["related"], [{"procedure": "child-allowance", "status": "received"}])


class ResidentFlow(WorkerCase):
    def test_discovery_describes_both_procedures(self):
        listed = {p["procedure_id"]: p for p in self.ok(self.w.token_a, "list_procedures")["procedures"]}
        self.assertEqual(list(listed), ["move-in", "childbirth"])
        self.assertEqual(listed["move-in"]["consent"]["purpose"], "move-in-registration")
        self.assertEqual(listed["childbirth"]["consent"]["required_scopes"], ["identity", "address", "household"])
        self.assertEqual([o["id"] for o in listed["move-in"]["selections"]["new_address"]["options"]],
                         ["addr-mihon-1", "addr-mihon-2"])

    def test_consent_is_explicit_and_scoped(self):
        a = self.w.token_a
        self.refused("consent_required", a, "get_reusable_fields", {"procedure_id": "move-in"})
        self.refused("consent_required", a, "prepare_submission",
                     {"procedure_id": "move-in", "selections": MOVE_IN, "idempotency_key": "no-consent-1"})
        for confirmed in (False, "true", 1, None):
            self.refused("confirmation_required", a, "grant_consent", {**GRANTS["move-in"], "resident_confirmed": confirmed})
        self.assertEqual(self.rows("SELECT COUNT(*) FROM consents"), [(0,)])

        consent = self.grant(a)
        self.assertEqual((consent["status"], consent["purpose"], consent["scopes"]),
                         ("active", "move-in-registration", ["identity", "address"]))
        self.assertEqual(self.grant(a)["consent_id"], consent["consent_id"])
        conflict = self.refused("consent_conflict", a, "grant_consent",
                                {**GRANTS["move-in"], "scopes": ["identity", "address", "contact"], "resident_confirmed": True})
        self.assertEqual(conflict["data"]["consent_id"], consent["consent_id"])

        fields = self.ok(a, "get_reusable_fields", {"procedure_id": "move-in"})
        self.assertEqual([f["field"] for f in fields["fields"]], ["full_name", "birth_date", "current_address", "address_since"])
        self.assertEqual({f["source"] for f in fields["fields"]}, {"synthetic-resident-record"})
        # Consent for one purpose is not consent for another.
        self.refused("consent_required", a, "get_reusable_fields", {"procedure_id": "childbirth"})
        self.refused("consent_required", a, "prepare_submission",
                     {"procedure_id": "childbirth", "selections": BIRTH, "idempotency_key": "no-consent-2"})
        self.assertEqual(self.ok(a, "get_consent_status")["consents"], [consent])

    def test_confirm_before_write(self):
        a = self.w.token_a
        self.grant(a)
        draft = self.prepare(a, "confirm-key-1")
        self.assertEqual((draft["status"], draft["requires_resident_confirmation"]), ("prepared", True))
        preview = draft["preview"]
        self.assertEqual(preview["selections"]["new_address"]["label"], "架空市見本町1丁目1番1号（合成データ）")
        self.assertEqual([f["field"] for f in preview["fields_to_send"]],
                         ["full_name", "birth_date", "current_address", "address_since"])
        self.assertEqual([f["field"] for f in preview["will_record"]], ["current_address", "address_since"])
        send = {"idempotency_key": "confirm-key-1", "confirmation_code": draft["confirmation_code"]}
        for confirmed in (False, "yes", 1):
            self.refused("confirmation_required", a, "submit_application", {**send, "resident_confirmed": confirmed})
        self.refused("invalid_arguments", a, "submit_application", send)
        self.refused("invalid_confirmation_code", a, "submit_application",
                     {**send, "confirmation_code": "cnf_0000000000000000", "resident_confirmed": True})
        self.refused("not_prepared", a, "submit_application",
                     {**send, "idempotency_key": "never-prepared", "resident_confirmed": True})
        self.assertEqual(self.rows("SELECT status, receipt_number FROM submissions"), [("prepared", None)])
        self.assertEqual(self.ok(a, "list_receipts")["receipts"], [])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM resident_fields"), [(0,)])

        receipt = self.submit(a, "confirm-key-1", draft["confirmation_code"])
        self.assertRegex(receipt["receipt_number"], r"^GX-MI-[0-9A-Z]{12}$")
        self.assertEqual((receipt["result"]["status"], receipt["result"]["simulated"]), ("accepted", True))
        self.assertEqual(self.rows("SELECT event, tool, human_confirmation, ref FROM audit_events WHERE event <> 'data_used'"),
                         [("consent_granted", "grant_consent", 1, self.ok(a, "get_consent_status")["consents"][0]["consent_id"]),
                          ("application_submitted", "submit_application", 1, receipt["receipt_number"])])

    def test_submission_is_idempotent_per_resident(self):
        a, b = self.w.token_a, self.w.token_b
        self.grant(a)
        self.grant(b)
        draft = self.prepare(a, "shared-key-01")
        self.assertEqual(self.prepare(a, "shared-key-01")["confirmation_code"], draft["confirmation_code"])
        first = self.submit(a, "shared-key-01", draft["confirmation_code"])
        self.assertEqual(self.submit(a, "shared-key-01", draft["confirmation_code"]), first)
        again = self.prepare(a, "shared-key-01")
        self.assertEqual((again["status"], again["receipt"]), ("submitted", first))
        self.refused("idempotency_conflict", a, "prepare_submission",
                     {"procedure_id": "move-in", "selections": {**MOVE_IN, "new_address": "addr-mihon-2"},
                      "idempotency_key": "shared-key-01"})
        self.grant(a, "childbirth")
        self.refused("idempotency_conflict", a, "prepare_submission",
                     {"procedure_id": "childbirth", "selections": BIRTH, "idempotency_key": "shared-key-01"})
        # The same key belongs to each resident separately.
        self.refused("not_prepared", b, "submit_application",
                     {"idempotency_key": "shared-key-01", "confirmation_code": draft["confirmation_code"], "resident_confirmed": True})
        other = self.submit(b, "shared-key-01", self.prepare(b, "shared-key-01")["confirmation_code"])
        self.assertNotEqual(other["receipt_number"], first["receipt_number"])
        self.assertEqual(self.rows("SELECT COUNT(*), COUNT(DISTINCT receipt_number) FROM submissions"), [(2, 2)])
        self.assertEqual(self.submit(a, "another-key-1", self.prepare(a, "another-key-1")["confirmation_code"])["procedure_id"],
                         "move-in")
        self.assertEqual(len(self.ok(a, "list_receipts")["receipts"]), 2)

    def test_revocation_disables_reuse_and_pending_submissions(self):
        a = self.w.token_a
        receipt = self.file_move_in(a)
        consent = self.ok(a, "get_consent_status")["consents"][0]
        pending = self.prepare(a, "pending-key-1", selections={**MOVE_IN, "new_address": "addr-mihon-2"})
        self.refused("confirmation_required", a, "revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": False})
        self.assertEqual(self.ok(a, "get_reusable_fields", {"procedure_id": "move-in"})["consent_id"], consent["consent_id"])

        revoked = self.ok(a, "revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": True})["consent"]
        self.assertEqual(revoked["status"], "revoked")
        self.assertEqual(self.ok(a, "revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": True})["consent"],
                         revoked)
        self.refused("consent_required", a, "get_reusable_fields", {"procedure_id": "move-in"})
        self.refused("consent_required", a, "prepare_submission",
                     {"procedure_id": "move-in", "selections": MOVE_IN, "idempotency_key": "after-revoke-1"})
        self.refused("consent_revoked", a, "submit_application",
                     {"idempotency_key": "pending-key-1", "confirmation_code": pending["confirmation_code"], "resident_confirmed": True})
        self.assertEqual(self.rows("SELECT status FROM submissions WHERE idempotency_key = 'pending-key-1'"), [("prepared",)])
        # What was already filed stays on record; the stored address still names the first receipt.
        self.assertEqual(self.ok(a, "get_receipt", {"receipt_number": receipt["receipt_number"]})["receipt"], receipt)
        self.assertEqual(self.rows("SELECT DISTINCT source_receipt FROM resident_fields"), [(receipt["receipt_number"],)])

        renewed = self.grant(a)
        self.assertNotEqual(renewed["consent_id"], consent["consent_id"])
        again = self.prepare(a, "pending-key-1", selections={**MOVE_IN, "new_address": "addr-mihon-2"})
        self.assertEqual((again["confirmation_code"], again["preview"]["consent_id"]),
                         (pending["confirmation_code"], renewed["consent_id"]))
        second = self.submit(a, "pending-key-1", pending["confirmation_code"])
        self.assertNotEqual(second["receipt_number"], receipt["receipt_number"])
        self.assertEqual([c["status"] for c in self.ok(a, "get_consent_status")["consents"]].count("active"), 1)

    def test_a_draft_cannot_be_moved_onto_another_purposes_consent(self):
        a = self.w.token_a
        move_in = self.grant(a)
        pending = self.prepare(a, "cross-purpose-1")
        birth = self.grant(a, "childbirth")
        # Same key, other procedure / other content: refused, and the draft keeps its own consent.
        self.refused("idempotency_conflict", a, "prepare_submission",
                     {"procedure_id": "childbirth", "selections": BIRTH, "idempotency_key": "cross-purpose-1"})
        self.ok(a, "revoke_consent", {"consent_id": move_in["consent_id"], "resident_confirmed": True})
        self.refused("idempotency_conflict", a, "prepare_submission",
                     {"procedure_id": "childbirth", "selections": BIRTH, "idempotency_key": "cross-purpose-1"})
        self.assertEqual(self.rows("SELECT consent_id FROM submissions"), [(move_in["consent_id"],)])
        self.refused("consent_revoked", a, "submit_application",
                     {"idempotency_key": "cross-purpose-1", "confirmation_code": pending["confirmation_code"],
                      "resident_confirmed": True})
        # Even a row that somehow points at the other procedure's active consent is not sent.
        conn = sqlite3.connect(self.db_file)
        with conn:
            conn.execute("UPDATE submissions SET consent_id = ?", (birth["consent_id"],))
        conn.close()
        self.refused("consent_revoked", a, "submit_application",
                     {"idempotency_key": "cross-purpose-1", "confirmation_code": pending["confirmation_code"],
                      "resident_confirmed": True})
        self.assertEqual(self.ok(a, "list_receipts")["receipts"], [])
        self.assertEqual(self.rows("SELECT status FROM submissions"), [("prepared",)])

    def test_residents_are_isolated_and_identifiers_stay_internal(self):
        a, b = self.w.token_a, self.w.token_b
        receipt = self.file_move_in(a)
        consent = self.ok(a, "get_consent_status")["consents"][0]
        self.refused("not_found", b, "get_receipt", {"receipt_number": receipt["receipt_number"]})
        self.assertEqual(self.ok(b, "list_receipts")["receipts"], [])
        self.assertEqual(self.ok(b, "get_consent_status")["consents"], [])
        self.refused("not_found", b, "revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": True})
        self.refused("consent_required", b, "get_reusable_fields", {"procedure_id": "move-in"})
        self.grant(b)
        theirs = {f["field"]: f for f in self.ok(b, "get_reusable_fields", {"procedure_id": "move-in"})["fields"]}
        mine = {f["field"]: f for f in self.ok(a, "get_reusable_fields", {"procedure_id": "move-in"})["fields"]}
        self.assertEqual(theirs["current_address"]["source"], "synthetic-resident-record")
        self.assertEqual(mine["current_address"]["source_receipt"], receipt["receipt_number"])
        self.assertNotEqual(theirs["full_name"]["value"], mine["full_name"]["value"])
        self.assertEqual(self.ok(a, "get_consent_status")["consents"][0]["status"], "active")

        personas = {row[0] for row in self.rows("SELECT persona_id FROM consents")}
        self.assertEqual(personas, {"p_" + hashlib.sha256(f"government-x-gov-api/persona/v1/{s}".encode()).hexdigest()[:40]
                                    for s in "ab"})
        self.assertTrue(all(len(p) == 42 for p in personas))
        _, _, health = h.http(self.w.url + "/health")
        _, init = h.rpc(self.w.url, a, "initialize", {"protocolVersion": "2025-06-18"})
        _, tools = h.rpc(self.w.url, a, "tools/list")
        everything = "\n".join([*self.seen, health, json.dumps(init), json.dumps(tools)])
        for hidden in (*personas, self.w.token_a, self.w.token_b, "persona_id", "p_"):
            self.assertNotIn(hidden, everything)

    def test_receipts_and_reusable_fields_persist_across_a_new_process(self):
        a = self.w.token_a
        receipt = self.file_move_in(a)
        self.w.stop()
        # A new server process and database connection on the same file, as after a redeploy.
        w2 = self.worker(token_a=a, token_b=self.w.token_b)
        self.assertEqual(self.ok(a, "get_receipt", {"receipt_number": receipt["receipt_number"]}, w=w2)["receipt"], receipt)
        self.assertEqual(self.ok(a, "list_receipts", w=w2)["receipts"], [receipt])
        self.ok(a, "grant_consent", {**GRANTS["childbirth"], "resident_confirmed": True}, w=w2)
        fields = {f["field"]: f for f in self.ok(a, "get_reusable_fields", {"procedure_id": "childbirth"}, w=w2)["fields"]}
        self.assertEqual(fields["current_address"]["value"], "架空市見本町1丁目1番1号（合成データ）")
        self.assertEqual((fields["current_address"]["source"], fields["current_address"]["source_receipt"]),
                         ("receipt", receipt["receipt_number"]))
        self.assertEqual(fields["address_since"]["value"], "2027-04-01")
        self.assertEqual(fields["household_members"]["source"], "synthetic-resident-record")
        draft = self.ok(a, "prepare_submission", {"procedure_id": "childbirth", "selections": BIRTH,
                                                  "idempotency_key": "birth-key-01"}, w=w2)
        sent = {f["field"]: f["value"] for f in draft["preview"]["fields_to_send"]}
        self.assertEqual(sent["current_address"], "架空市見本町1丁目1番1号（合成データ）")
        birth = self.submit(a, "birth-key-01", draft["confirmation_code"], w=w2)
        self.assertRegex(birth["receipt_number"], r"^GX-CB-")
        household = {f["field"]: f for f in self.ok(a, "get_reusable_fields", {"procedure_id": "childbirth"}, w=w2)["fields"]}
        self.assertEqual(household["household_members"]["value"], ["見本 花子（架空）", "見本 あおい（架空・2027-03-20 生）"])
        self.assertEqual(self.submit(a, "first-move-in", self.prepare(a, "first-move-in", w=w2)["confirmation_code"], w=w2), receipt)


class Concurrency(WorkerCase):
    """Two server processes on one database file, hit from many threads at once."""

    def setUp(self):
        super().setUp()
        self.w2 = self.worker(token_a=self.w.token_a, token_b=self.w.token_b)
        self.urls = [self.w.url, self.w2.url]

    def fan_out(self, count, fn):
        with ThreadPoolExecutor(max_workers=count) as pool:
            return list(pool.map(fn, range(count)))

    def test_concurrent_submits_produce_one_receipt(self):
        a = self.w.token_a
        self.grant(a)
        code = self.prepare(a, "race-submit-1")["confirmation_code"]
        args = {"idempotency_key": "race-submit-1", "confirmation_code": code, "resident_confirmed": True}
        replies = self.fan_out(16, lambda i: h.call(self.urls[i % 2], a, "submit_application", args))
        self.assertTrue(all(ok for ok, _ in replies), replies)
        numbers = {payload["receipt"]["receipt_number"] for _, payload in replies}
        self.assertEqual(len(numbers), 1)
        self.assertEqual(sum(1 for _, payload in replies if not payload["replayed"]), 1)
        self.assertEqual(self.rows("SELECT status, receipt_number FROM submissions"), [("submitted", numbers.pop())])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_events WHERE event = 'application_submitted'"), [(1,)])
        stored = self.rows("SELECT DISTINCT source_receipt FROM resident_fields")
        self.assertEqual(stored, self.rows("SELECT receipt_number FROM submissions"))

    def test_concurrent_prepares_with_different_content_have_one_winner(self):
        a = self.w.token_a
        self.grant(a)
        options = [{"new_address": addr, "move_in_date": date}
                   for addr in ("addr-mihon-1", "addr-mihon-2") for date in ("2027-04-01", "2027-04-15")]
        replies = self.fan_out(12, lambda i: h.call(self.urls[i % 2], a, "prepare_submission", {
            "procedure_id": "move-in", "selections": options[i % 4], "idempotency_key": "race-prepare-1"}))
        winners = [payload for ok, payload in replies if ok]
        self.assertEqual(len(winners), 3)
        self.assertEqual({payload["code"] for ok, payload in replies if not ok}, {"idempotency_conflict"})
        self.assertEqual(len({payload["confirmation_code"] for payload in winners}), 1)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(1,)])

    def test_concurrent_grants_leave_one_active_consent(self):
        a, b = self.w.token_a, self.w.token_b
        scope_sets = (["identity", "address"], ["identity", "address", "contact"])
        replies = self.fan_out(12, lambda i: h.call(self.urls[i % 2], a if i % 3 else b, "grant_consent", {
            **GRANTS["move-in"], "scopes": scope_sets[i % 2], "resident_confirmed": True}))
        for token in (a, b):
            active = [c for c in self.ok(token, "get_consent_status")["consents"] if c["status"] == "active"]
            self.assertEqual(len(active), 1)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM consents WHERE revoked_at IS NULL"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM consents"), [(2,)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM audit_events WHERE event = 'consent_granted'"), [(2,)])
        self.assertLessEqual({payload["code"] for ok, payload in replies if not ok}, {"consent_conflict"})

    def test_revoke_racing_submit_never_files_without_consent(self):
        a = self.w.token_a
        for round_no in range(6):
            consent = self.grant(a)
            key = f"race-revoke-{round_no}"
            code = self.prepare(a, key)["confirmation_code"]
            calls = [("submit_application", {"idempotency_key": key, "confirmation_code": code, "resident_confirmed": True}),
                     ("revoke_consent", {"consent_id": consent["consent_id"], "resident_confirmed": True})]
            (sub_ok, sub), (rev_ok, rev) = self.fan_out(2, lambda i: h.call(self.urls[i], a, *calls[i]))
            self.assertTrue(rev_ok, rev)
            row = self.rows("SELECT status, submitted_at FROM submissions WHERE idempotency_key = ?", key)[0]
            if sub_ok:
                self.assertEqual(row[0], "submitted")
                self.assertLessEqual(row[1], rev["consent"]["revoked_at"])
            else:
                self.assertEqual((sub["code"], row), ("consent_revoked", ("prepared", None)))


class SmokeClient(WorkerCase):
    def smoke(self, url=None, **kwargs):
        kwargs.setdefault("token_a", self.w.token_a)
        kwargs.setdefault("token_b", self.w.token_b)
        done = h.run_smoke(url or self.w.url, **kwargs)
        for secret in (self.w.token_a, self.w.token_b):
            self.assertNotIn(secret, done.stdout + done.stderr)
        result = json.loads(done.stdout.strip().splitlines()[-1].removeprefix("SMOKE_RESULT "))
        self.assertEqual(done.returncode, 0 if result["ok"] else 1, done.stdout + done.stderr)
        return result

    def test_smoke_passes_and_can_be_repeated(self):
        first = self.smoke(config=h.FULL_CONFIG)
        self.assertEqual(first, {"ok": True, "sha": h.SHA, "procedures": ["move-in", "childbirth"], "steps": 17})
        receipts = self.rows("SELECT receipt_number FROM submissions ORDER BY 1")
        self.assertEqual(len(receipts), 2)
        self.assertEqual(self.smoke(), first)
        self.assertEqual(self.rows("SELECT receipt_number FROM submissions ORDER BY 1"), receipts)
        self.assertEqual(self.rows("SELECT COUNT(*) FROM consents WHERE revoked_at IS NULL"), [(0,)])

    def test_smoke_copes_with_state_left_by_interactive_use(self):
        self.assertTrue(self.smoke()["ok"])
        smoke_a = self.smoke_token(self.w.token_a)
        self.grant(smoke_a, scopes=["identity", "address", "contact"])
        self.prepare(smoke_a, "smoke-" + h.SHA[:12] + "-move-in")
        self.assertTrue(self.smoke()["ok"])

    def smoke_token(self, token):
        return "smoke_" + hmac.new(token.encode(), b"government-x-gov-api/smoke-token/v1", "sha256").hexdigest()

    def test_smoke_leaves_the_demo_residents_untouched(self):
        a, b = self.w.token_a, self.w.token_b
        self.grant(a, scopes=["identity", "address", "contact"])
        self.grant(a, "childbirth")
        self.grant(b)
        self.submit(a, "manual-demo-1", self.prepare(a, "manual-demo-1")["confirmation_code"])
        self.prepare(b, "manual-demo-2")

        def demo_state():
            personas = ["p_" + hashlib.sha256(f"government-x-gov-api/persona/v1/{s}".encode()).hexdigest()[:40] for s in "ab"]
            marks = ",".join("?" * len(personas))
            return [self.rows(f"SELECT * FROM {table} WHERE persona_id IN ({marks}) ORDER BY 1, 2", *personas)
                    for table in ("consents", "submissions", "resident_fields", "audit_events")]

        before = demo_state()
        self.assertEqual([len(part) for part in before], [3, 2, 2, 4])
        self.assertTrue(self.smoke()["ok"])
        self.assertTrue(self.smoke()["ok"])
        self.assertEqual(demo_state(), before)
        self.assertEqual(self.rows("SELECT COUNT(DISTINCT persona_id) FROM submissions"), [(3,)])
        # The smoke residents are separate people with their own credentials and fixed records.
        smoke_a = self.smoke_token(a)
        self.assertEqual(len(self.ok(smoke_a, "list_receipts")["receipts"]), 2)
        self.assertEqual(len(self.ok(a, "list_receipts")["receipts"]), 1)
        self.grant(smoke_a)
        name = self.ok(smoke_a, "get_reusable_fields", {"procedure_id": "move-in"})["fields"][0]["value"]
        self.assertIn("自動検査用", name)
        self.assertEqual(h.rpc(self.w.url, "smoke_" + "0" * 64, "ping")[0], 401)

    def test_smoke_follows_a_declared_subset(self):
        w = self.worker(config='{"version":1,"procedures":["move-in"]}', token_a=self.w.token_a, token_b=self.w.token_b)
        self.assertEqual(self.smoke(w.url, config='{"version":1,"procedures":["move-in"]}')["steps"], 11)

    def test_smoke_fails_on_the_wrong_release_declaration_or_tokens(self):
        self.assertIn("sha differs", self.smoke(sha="f" * 40)["error"])
        self.assertIn("procedures differ", self.smoke(config='{"version":1,"procedures":["move-in"]}')["error"])
        self.assertIn("RELEASE_SHA", self.smoke(sha="main")["error"])
        self.assertFalse(self.smoke(token_a=h.new_token())["ok"])
        self.assertFalse(self.smoke(token_b=self.w.token_a)["ok"])
        self.assertFalse(self.smoke(token_b=h.UNSET)["ok"])
        unconfigured = self.worker(config=h.UNSET, token_a=self.w.token_a, token_b=self.w.token_b)
        self.assertIn("unhealthy", self.smoke(unconfigured.url)["error"])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM submissions"), [(0,)])

    def test_smoke_refuses_unsafe_urls(self):
        for url in ("http://example.invalid", "https://user:pw@example.invalid", "https://example.invalid/mcp",
                    "https://example.invalid/?next=x", "ftp://127.0.0.1", "not a url"):
            self.assertIn("GOV_API_URL", self.smoke(url)["error"])

    def test_smoke_never_forwards_credentials_through_a_redirect(self):
        captured = []
        target = self.w.url
        healthy = h.http(target + "/health")[2].encode()

        class Capture(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append(dict(self.headers))
                self.send_response(200)
                self.end_headers()

            do_GET = do_POST

            def log_message(self, *args):
                pass

        class Redirector(Capture):
            def do_GET(self):
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.end_headers()
                self.wfile.write(healthy)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length", "0")))
                if "authorization" not in {k.lower() for k in self.headers}:
                    self.send_response(401)
                else:
                    self.send_response(307)
                    self.send_header("location", f"http://127.0.0.1:{sink.server_address[1]}/mcp")
                self.send_header("content-length", "0")
                self.end_headers()

        sink = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Capture)
        front = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        for server in (sink, front):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        result = self.smoke(f"http://127.0.0.1:{front.server_address[1]}")
        self.assertFalse(result["ok"])
        self.assertEqual(captured, [])


class LocalDatabase(unittest.TestCase):
    def test_migrations_apply_once_and_roll_back_as_a_whole(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("d1_sqlite", h.GOV_API / "local" / "d1_sqlite.py")
        d1 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(d1)
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "m.sqlite")
            self.assertEqual(d1.migrate(db, str(h.MIGRATIONS)), ["0001_init.sql"])
            self.assertEqual(d1.migrate(db, str(h.MIGRATIONS)), [])
            conn = d1.connect(db)
            self.addCleanup(conn.close)
            self.assertEqual(conn.execute("SELECT version FROM gov_api_schema").fetchall(), [(1,)])
            insert = {"sql": "INSERT INTO gov_api_schema (version) VALUES (?)", "params": [2]}
            with self.assertRaises(sqlite3.IntegrityError):
                d1.handle(conn, {"id": 1, "batch": True, "statements": [insert, insert]})
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM gov_api_schema").fetchall(), [(1,)])
            bad = Path(tmp) / "bad"
            bad.mkdir()
            (bad / "0002_bad.sql").write_text("CREATE TABLE t (x);\nINSERT INTO missing VALUES (1);\n", encoding="utf-8")
            with self.assertRaises(sqlite3.OperationalError):
                d1.migrate(db, str(bad))
            self.assertEqual(conn.execute("SELECT name FROM sqlite_master WHERE name = 't'").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
