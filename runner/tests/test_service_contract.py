"""The API declaration and its route: one shape everywhere, and no static page in place of a requested API.

Parity is shown against the three other places the shape exists: gov_api/contract.py (the definition this
package delegates to), gov_api/service.schema.json and the Worker itself (gov_api/worker.mjs, run on Node).
The route is shown against what the intake actually writes into an issue.
"""

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

from gov_api import contract
from gov_gate.tests.helpers import declare
from intake import capabilities as intake_capabilities

from runner import service_contract as sc
from runner.errors import FactoryFailure, IssueFormatError
from runner.generator import build_prompts
from runner.issue_spec import parse_issue_body
from runner.pipeline import Runner, load_state
from runner.tests.helpers import (
    ISSUE_BODY,
    StubGenerator,
    TempDirMixin,
    demo_output,
    git,
    make_config,
    make_issue,
    make_remote,
    offline,
    remote_files,
    remote_sha,
)

ROOT = Path(__file__).resolve().parents[2]
BRANCH = "factory/issue-7"
FULL = '{"version":1,"procedures":["move-in","childbirth"]}'
MARKER = "<!-- intake-capabilities-v1:{} -->"
# Fictional workflows of a generated app (version 2), inside the runtime's limits.
FLOWS = {
    "move-in": {"title": "転入の届出", "reuse": ["identity", "address"], "persist": ["current_address", "address_since"]},
    "childbirth": {"title": "出生の届出と児童手当", "reuse": ["identity", "address", "household"],
                   "persist": ["household_members"]},
}


def v2(*procedures, **changes):
    """A version 2 declaration as a generated app writes it; `move_in={...}` / `childbirth={...}` change a workflow."""
    flows = {p: {**FLOWS[p], **changes.get(p.replace("-", "_"), {})} for p in procedures}
    return json.dumps({"version": 2, "procedures": list(procedures), "workflows": flows}, ensure_ascii=False)


V2 = v2("move-in", "childbirth")
PROCEDURES = "<!-- intake-agent-procedures-v1:{} -->"

# (text, valid for the shared definition). Subsets, order, repeats, unknown ids and malformed input.
CASES = [
    (FULL, True),
    ('{"version": 1, "procedures": ["move-in"]}', True),
    ('{"version": 1, "procedures": ["childbirth"]}', True),
    ('{"procedures": ["childbirth", "move-in"], "version": 1}', True),
    ('{"version": 1, "procedures": []}', False),
    ('{"version": 1, "procedures": ["move-in", "move-in"]}', False),
    ('{"version": 1, "procedures": ["move-in", "passport"]}', False),
    ('{"version": 1, "procedures": ["Move-In"]}', False),
    ('{"version": 1, "procedures": "move-in"}', False),
    ('{"version": 1, "procedures": [1]}', False),
    ('{"version": 1, "procedures": [["move-in"]]}', False),
    ('{"version": 2, "procedures": ["move-in"]}', False),
    ('{"version": "1", "procedures": ["move-in"]}', False),
    ('{"version": true, "procedures": ["move-in"]}', False),
    ('{"version": null, "procedures": ["move-in"]}', False),
    ('{"version": 1}', False),
    ('{"procedures": ["move-in"]}', False),
    ('{"version": 1, "procedures": ["move-in"], "endpoint": "/mcp"}', False),
    ('{"version": 1, "procedures": ["move-in"], "token": "x"}', False),
    ('[{"version": 1, "procedures": ["move-in"]}]', False),
    ('"move-in"', False),
    ("null", False),
    ("{}", False),
    ("", False),
    ('{"version": 1, "procedures": ["move-in"]', False),
    ("not json", False),
    ('{"version": 1, "procedures": ["move-in"], "pad": "' + "x" * 5000 + '"}', False),
    # version 2: the app defines one workflow per procedure, within the runtime's limits
    (V2, True),
    (v2("childbirth"), True),
    (v2("move-in", move_in={"reuse": ["identity"], "persist": []}), True),
    (v2("move-in").replace('"version": 2', '"version": 1'), False),
    ('{"version": 2, "procedures": ["move-in", "childbirth"], "workflows": ' + json.dumps(
        {"move-in": FLOWS["move-in"]}, ensure_ascii=False) + "}", False),  # a procedure without its workflow
    (v2("move-in", move_in={"reuse": ["address"]}), False),  # identity is always reused
    (v2("move-in", move_in={"reuse": ["identity"]}), False),  # stores a field of a scope it does not reuse
    (v2("move-in", move_in={"reuse": ["identity", "household"], "persist": []}), False),  # not a scope of move-in
    (v2("move-in", move_in={"persist": ["household_members"]}), False),
    (v2("move-in", move_in={"title": "転入 2026"}), False),
    (v2("move-in", move_in={"title": "https://example.invalid"}), False),
    (v2("move-in", move_in={"endpoint": "/mcp"}), False),
]
V2_MALFORMED = [text for text, valid in CASES if not valid and '"workflows"' in text]
# Accepted by JSON parsers (the last value wins) but refused here: a generated file must say one thing.
REPEATED_KEYS = [
    '{"version": 1, "version": 1, "procedures": ["move-in"]}',
    '{"version": 1, "procedures": ["passport"], "procedures": ["move-in"]}',
]


def accepted(text):
    try:
        return sc.parse_service(text.encode("utf-8"))
    except sc.ContractError:
        return None


def schema_accepts(schema, doc):
    """The published JSON Schema, evaluated for exactly the keywords it uses (no third-party validator)."""
    known = {"$schema", "$id", "title", "type", "additionalProperties", "required", "properties"}
    assert set(schema) <= known and schema["type"] == "object" and schema["additionalProperties"] is False
    if not isinstance(doc, dict) or set(doc) - set(schema["properties"]) or set(schema["required"]) - set(doc):
        return False
    version, procedures = schema["properties"]["version"], schema["properties"]["procedures"]
    assert set(version) == {"const"} and set(procedures) == {"type", "minItems", "maxItems", "uniqueItems", "items"}
    assert procedures["type"] == "array" and procedures["uniqueItems"] is True and set(procedures["items"]) == {"enum"}
    if isinstance(doc["version"], bool) or doc["version"] != version["const"]:
        return False
    items = doc["procedures"]
    return (isinstance(items, list) and procedures["minItems"] <= len(items) <= procedures["maxItems"]
            and all(isinstance(i, str) and i in procedures["items"]["enum"] for i in items)
            and len(set(items)) == len(items))


class DeclarationShapeTest(unittest.TestCase):
    def test_same_verdict_as_the_shared_definition_for_every_case(self):
        for text, valid in CASES:
            with self.subTest(text=text[:70]):
                try:
                    theirs = contract.parse_service_config(text)
                except ValueError:
                    theirs = None
                self.assertEqual(theirs is not None, valid)
                self.assertEqual(accepted(text), theirs)

    def test_nothing_is_reordered_defaulted_or_repaired(self):
        self.assertEqual(accepted('{"procedures": ["childbirth", "move-in"], "version": 1}'),
                         {"version": 1, "procedures": ["childbirth", "move-in"]})
        self.assertEqual(sc.KNOWN_PROCEDURES, contract.PROCEDURE_IDS)
        self.assertEqual((sc.SERVICE_VERSION, sc.MAX_SERVICE_BYTES),
                         (contract.WORKFLOW_CONTRACT_VERSION, contract.MAX_CONFIG_CHARS))
        self.assertEqual(accepted(V2), json.loads(V2))  # the workflows pass through whole, not cut down to the ids
        self.assertEqual(accepted(V2)["workflows"]["move-in"]["title"], "転入の届出")

    def test_only_file_level_strictness_is_added_on_top(self):
        for text in REPEATED_KEYS:
            self.assertIsNone(accepted(text), text)
        self.assertIsNone(accepted(FULL + "\x00"))
        with self.assertRaises(sc.ContractError):
            sc.parse_service(b'{"version": 1, "procedures": ["move-in"], "x": "\xff"}')
        with self.assertRaises(sc.ContractError):
            sc.parse_service(FULL)  # text, not the bytes of a file
        multibyte = '{"version": 1, "procedures": ["move-in"], "x": "' + "あ" * 1400 + '"}'
        self.assertLessEqual(len(multibyte), contract.MAX_CONFIG_CHARS)
        self.assertIsNone(accepted(multibyte))  # counted in bytes: never larger than what the runtime reads

    def test_published_json_schema_agrees(self):
        schema = json.loads((ROOT / "gov_api" / "service.schema.json").read_text(encoding="utf-8"))
        # version 1 is evaluated here; gov_api/tests keeps the version 2 schema in step with the validator
        workflows = json.loads((ROOT / "gov_api" / "docs" / "service.v2.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(workflows["properties"]["version"], {"const": sc.SERVICE_VERSION})
        self.assertIn("workflows", workflows["required"])
        self.assertEqual(tuple(schema["properties"]["procedures"]["items"]["enum"]), sc.KNOWN_PROCEDURES)
        for text, valid in CASES:
            try:
                doc = json.loads(text)
            except ValueError:
                continue
            if len(text) > contract.MAX_CONFIG_CHARS or (isinstance(doc, dict) and "workflows" in doc):
                continue  # a size limit is not expressible in the schema; version 2: see above
            with self.subTest(text=text[:70]):
                self.assertEqual(schema_accepts(schema, doc), valid)

    def test_the_worker_agrees_on_every_case(self):
        """The real Worker on Node: /health says whether it accepted SERVICE_CONFIG."""
        spec = importlib.util.spec_from_file_location("gov_api_test_helpers", ROOT / "gov_api" / "tests" / "helpers.py")
        helpers = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(helpers)
        with tempfile.TemporaryDirectory() as tmp:
            for index, (text, valid) in enumerate(CASES + [(t, False) for t in REPEATED_KEYS]):
                if not text:
                    continue  # an unset variable; the Worker's own tests cover it
                with self.subTest(text=text[:70]), helpers.LocalWorker(Path(tmp) / f"{index}.sqlite", config=text) as w:
                    status, _, body = helpers.http(w.url + "/health")
                    health = json.loads(body)
                    self.assertEqual(health["checks"]["service_config"], valid)
                    self.assertEqual(status, 200 if valid else 503)
                    if valid:
                        self.assertEqual(health["procedures"], accepted(text)["procedures"])

    def test_read_service_refuses_what_is_not_a_plain_small_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(sc.read_service(tmp))
            path = os.path.join(tmp, sc.SERVICE_FILE)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(FULL)
            self.assertEqual(sc.read_service(tmp), {"version": 1, "procedures": ["move-in", "childbirth"]})
            os.remove(path)
            os.symlink(os.path.join(tmp, "elsewhere.json"), path)
            with self.assertRaises(sc.ContractError):
                sc.read_service(tmp)
            os.remove(path)
            os.mkdir(path)
            with self.assertRaises(sc.ContractError):
                sc.read_service(tmp)


class RouteTest(unittest.TestCase):
    def body(self, ids):
        catalog = intake_capabilities.load_catalog()
        return intake_capabilities.append_capabilities_to_body(
            ISSUE_BODY + "\n<!-- intake-request-id: " + "ab" * 12 + " -->\n", ids, catalog)

    def test_reads_exactly_what_the_intake_writes(self):
        catalog = intake_capabilities.load_catalog()
        known = sorted(intake_capabilities.capability_index(catalog))
        self.assertIn(sc.API_CAPABILITY, known)
        for ids in ((), (sc.API_CAPABILITY,), ("consent-ledger",), ("consent-ledger", sc.API_CAPABILITY), tuple(known)):
            with self.subTest(ids=ids):
                body = self.body(ids)
                self.assertEqual(sorted(sc.selected_capabilities(body)),
                                 sorted(intake_capabilities.parse_capability_ids_from_body(body)))
                self.assertEqual(sc.api_selected(body), sc.API_CAPABILITY in ids)
                parse_issue_body(body)  # still the spec the runner implements
        self.assertIn(intake_capabilities.MARKER_PREFIX, MARKER)
        self.assertTrue(sc.api_selected(self.body((sc.API_CAPABILITY,)).replace("\n", "\r\n")))

    def test_free_text_never_selects_the_api(self):
        for text in ("個人AIから手続きできるAPIを付けてください", "Capabilities: citizen-agent-mcp", "citizen-agent-mcp",
                     "## Government capabilities\n\n- **Personal AI agent (MCP)** (ready)", "intake-capabilities-v2:x"):
            with self.subTest(text=text):
                self.assertFalse(sc.api_selected(ISSUE_BODY + "\n" + text + "\n"))
        self.assertFalse(sc.api_selected(None))
        self.assertFalse(sc.api_selected(ISSUE_BODY + MARKER.format("")))
        self.assertFalse(sc.api_selected(ISSUE_BODY + MARKER.format("citizen-agent-mcp-2,consent-ledger")))

    def test_a_marker_that_is_not_in_the_fixed_form_is_refused_not_guessed(self):
        one = MARKER.format(sc.API_CAPABILITY)
        for bad in ("text " + one, one + " trailing", one.replace("<!-- ", "<!--"), one + "\n" + one,
                    MARKER.format("Citizen-Agent-MCP"), MARKER.format("a b"), MARKER.format("x,x"),
                    MARKER.format(",".join(f"c{i}" for i in range(25))), "`" + one + "`",
                    one + "\n<!-- intake-capabilities-v1:consent-ledger"):
            with self.subTest(bad=bad[:60]), self.assertRaises(sc.ContractError):
                sc.selected_capabilities(ISSUE_BODY + "\n" + bad + "\n")

    def test_named_procedures_bind_the_declaration_to_the_request(self):
        selected = ISSUE_BODY + "\n" + MARKER.format(sc.API_CAPABILITY) + "\n"
        self.assertEqual(sc.read_route(selected), sc.Route(True, None))  # capability only: any valid declaration
        self.assertFalse(sc.read_route(ISSUE_BODY))
        for ids, want in (("move-in,childbirth", ("move-in", "childbirth")), ("childbirth,move-in", ("move-in", "childbirth")),
                          ("childbirth", ("childbirth",))):
            route = sc.read_route(selected + PROCEDURES.format(ids) + "\n")
            self.assertEqual((bool(route), route.procedures), (True, want))
        for bad in (PROCEDURES.format(""), PROCEDURES.format("passport"), PROCEDURES.format("move-in,move-in"),
                    PROCEDURES.format("move-in") + " x", PROCEDURES.format("move-in") + "\n" + PROCEDURES.format("childbirth")):
            with self.subTest(bad=bad), self.assertRaises(sc.ContractError):
                sc.read_route(selected + bad + "\n")
        with self.assertRaises(sc.ContractError):  # procedures named without the API being selected
            sc.read_route(ISSUE_BODY + "\n" + PROCEDURES.format("move-in") + "\n")
        rules = sc.route_rules(sc.Route(True, ("move-in", "childbirth")))
        self.assertIn('"move-in"、"childbirth"', rules)
        self.assertIn("増やさない・減らさない", rules)

    def test_the_procedures_marker_is_the_one_the_intake_renders(self):
        """Parity with intake/routing.py once it is in the tree; the literal form is pinned either way."""
        self.assertEqual(PROCEDURES.format("move-in,childbirth"), "<!-- intake-agent-procedures-v1:move-in,childbirth -->")
        if importlib.util.find_spec("intake.routing") is None:
            return
        from intake import routing

        self.assertEqual(routing.API_CAPABILITY, sc.API_CAPABILITY)
        self.assertEqual(tuple(routing.PROCEDURES), sc.KNOWN_PROCEDURES)
        for procedures in (("move-in",), ("childbirth",), ("childbirth", "move-in")):
            lines = routing.render_procedures(procedures)
            body = ISSUE_BODY + "\n" + MARKER.format(sc.API_CAPABILITY) + "\n" + "\n".join(lines) + "\n"
            self.assertEqual(set(sc.read_route(body).procedures), set(procedures))

    def test_rules_given_to_the_model_are_fixed_text(self):
        spec = parse_issue_body(self.body((sc.API_CAPABILITY,)))
        system, user = build_prompts(7, "t", spec, [], sc.route_rules(True))
        self.assertIn(sc.SERVICE_PATH, system)
        for procedure in sc.KNOWN_PROCEDURES:
            self.assertIn(f'"{procedure}"', system)
        for word in ('"workflows"', '"title"', '"reuse"', '"persist"', f"整数の {sc.SERVICE_VERSION}"):
            self.assertIn(word, system)
        for limits in contract.WORKFLOW_LIMITS.values():  # every scope and field the runtime allows, and nothing invented
            for name in (*limits["reuse"], *limits["persist"]):
                self.assertIn(f'"{name}"', system)
        self.assertNotIn("intake-capabilities", user)
        self.assertIn("作成も変更もしない", sc.route_rules(False))
        self.assertNotIn("必ず", sc.route_rules(False))


def with_service(text=V2, base=None):
    out = demo_output() if base is None else base
    out["files"].append({"path": sc.SERVICE_PATH, "content": text})
    return out


class PipelineRouteTest(TempDirMixin, unittest.TestCase):
    """The real runner: claim, generation (stub model), checks, pull request."""

    def setUp(self):
        super().setUp()
        self.bare = make_remote(self.tmp)
        self.cfg = make_config(self.tmp, self.bare)
        self.log = []

    def run_issue(self, body, output):
        try:
            selected = sc.selected_capabilities(body)
        except sc.ContractError:
            selected = ()
        if selected:  # an issue that selected capabilities also gets their manifest (gov_gate), like the declaration
            output = declare(output, selected)
        self.gh = offline(make_issue(body=body))
        self.gen = StubGenerator(output)
        return Runner(self.cfg, self.gh, self.gen, log=self.log.append).run()

    def refused(self, body, output):
        with self.assertRaises(FactoryFailure) as ctx:
            self.run_issue(body, output)
        self.assertEqual(ctx.exception.phase, "test")
        self.assertIsNone(remote_sha(self.bare, BRANCH))  # claim released, nothing pushed
        self.assertEqual((self.gh.prs, load_state(self.cfg)["phase"]), ({}, "released"))
        # nothing else is wrong; the shared pre-publish gate (ci/site_check.py) reports a malformed file as well,
        # and ci-gov says that the capabilities of the issue cannot be observed without a valid declaration
        # (and its output rules that the screen and the manifest follow the same procedures)
        self.assertTrue(all("service-contract" in f or "ci-gov/not-observed" in f or "ci-gov/observation" in f
                            or "ci-gov/output" in f
                            for f in ctx.exception.findings), ctx.exception.findings)
        return next(f for f in ctx.exception.findings if "[service-contract]" in f)

    API_BODY = ISSUE_BODY + "\n" + MARKER.format("consent-ledger," + sc.API_CAPABILITY) + "\n"

    def test_selected_api_ships_the_declaration_in_the_pull_request(self):
        result = self.run_issue(self.API_BODY, with_service(v2("childbirth")))
        self.assertEqual(result["status"], "pr_opened")
        self.assertIn(sc.SERVICE_PATH, remote_files(self.bare, BRANCH))
        self.assertTrue(all(path.startswith("app/") for path in result["changed_files"]))
        system, _ = self.gen.calls[0]
        self.assertIn(sc.API_CAPABILITY, system)
        self.assertIn("必ず", system)
        body = self.gh.prs[BRANCH]["body"]
        self.assertIn("## 行政手続き API の宣言", body)
        marker = json.loads(body.rsplit("<!-- factory-runner ", 1)[1].split(" -->")[0])
        self.assertEqual(marker["service"], json.loads(v2("childbirth")))  # what the app defined, whole
        self.assertIn("- `childbirth`: reuse `identity` `address` `household` / persist `household_members`", body)

    def test_a_list_of_procedure_ids_is_not_a_definition_of_the_app_s_procedures(self):
        for text in (FULL, '{"version": 1, "procedures": ["move-in"]}'):
            with self.subTest(text=text):  # valid for an earlier app at release, not for a newly generated one
                self.assertIsNotNone(accepted(text))
                self.assertIn("version 2", self.refused(self.API_BODY, with_service(text)))

    def test_a_static_page_cannot_stand_in_for_the_selected_api(self):
        finding = self.refused(self.API_BODY, demo_output())
        self.assertIn("静的な画面だけでは要求を満たしません", finding)
        self.assertIn("[service-contract]", self.gh.comments[1])

    def test_malformed_declarations_are_refused_for_a_selected_api(self):
        for text, _ in ([case for case in CASES if not case[1] and case[0]][:12] + [(REPEATED_KEYS[0], False)]
                        + [(text, False) for text in V2_MALFORMED]):
            with self.subTest(text=text[:60]):
                self.refused(self.API_BODY, with_service(text))

    def test_an_issue_that_did_not_select_the_api_cannot_switch_it_on(self):
        for body in (ISSUE_BODY, ISSUE_BODY + "\nCapabilities: citizen-agent-mcp\n"):
            with self.subTest(body=body[-50:]):
                finding = self.refused(body, with_service())
                self.assertIn("選択していない", finding)
        system, _ = self.gen.calls[0]
        self.assertIn("作成も変更もしない", system)

    def test_a_capability_that_needs_the_api_is_refused_without_it_before_anything_is_claimed(self):
        """consent-ledger is judged on what the API runtime records (gov_gate): alone it could never pass."""
        with self.assertRaises(IssueFormatError) as ctx:
            self.run_issue(ISSUE_BODY + "\n" + MARKER.format("consent-ledger") + "\n", with_service())
        self.assertIn(sc.API_CAPABILITY, str(ctx.exception))
        self.assertEqual((self.gen.calls, self.gh.comments, self.gh.issue["assignees"]), ([], [], []))
        self.assertIsNone(remote_sha(self.bare, BRANCH))

    def test_declaration_must_offer_exactly_the_procedures_the_request_names(self):
        both = self.API_BODY + PROCEDURES.format("move-in,childbirth") + "\n"
        for text in (v2("move-in"), v2("childbirth")):
            with self.subTest(text=text):
                self.assertIn("一致しません", self.refused(both, with_service(text)))
        only = self.API_BODY + PROCEDURES.format("childbirth") + "\n"
        self.assertIn("一致しません", self.refused(only, with_service(V2)))  # more than was asked is refused too
        self.assertIn("静的な画面だけでは", self.refused(both, demo_output()))
        result = self.run_issue(both, with_service(v2("childbirth", "move-in")))
        self.assertEqual(result["status"], "pr_opened")
        self.assertIn('"move-in"、"childbirth"', self.gen.calls[0][0])

    def test_malformed_route_stops_before_anything_is_claimed(self):
        body = ISSUE_BODY + "\n" + MARKER.format(sc.API_CAPABILITY) + " x\n"
        with self.assertRaises(IssueFormatError):
            self.run_issue(body, with_service())
        self.assertEqual((self.gen.calls, self.gh.comments, self.gh.issue["assignees"]), ([], [], []))
        self.assertIsNone(remote_sha(self.bare, BRANCH))

    def test_later_issues_keep_an_existing_declaration_and_cannot_break_it(self):
        self.assertEqual(self.run_issue(self.API_BODY, with_service())["status"], "pr_opened")
        seed = os.path.join(self.tmp, "merge")
        git(self.tmp, "clone", "-q", self.bare, seed)
        git(seed, "merge", "-q", "--ff-only", "origin/" + BRANCH)
        git(seed, "push", "-q", "origin", "HEAD:main", ":" + BRANCH)

        def next_issue(number, body, output):
            cfg = make_config(self.tmp, self.bare, number=number, state=f"state{number}")
            gh = offline(make_issue(number=number, body=body))
            return Runner(cfg, gh, StubGenerator(output), log=self.log.append).run, cfg

        # the app now lists capabilities, so a later change of the page keeps their one screen (runner/gov_output.py)
        screen = next(f["content"] for f in self.gen.output["files"] if f["path"] == "app/index.html")
        page = demo_output()
        page["files"] = [dict(page["files"][0], content=screen.replace("</h1>", "（改）</h1>", 1))]
        self.assertNotEqual(page["files"][0]["content"], screen)
        run, cfg = next_issue(8, ISSUE_BODY, page)  # a later change of the page only, no API selected
        self.assertEqual(run()["status"], "pr_opened")
        self.assertIn(sc.SERVICE_PATH, remote_files(self.bare, "factory/issue-8"))
        run, _ = next_issue(9, ISSUE_BODY, with_service(v2("move-in"), {**page, "files": list(page["files"])}))
        with self.assertRaises(FactoryFailure):
            run()  # narrowing the API without selecting it
        run, _ = next_issue(10, self.API_BODY, page)  # selected again, declaration already there: nothing to add
        self.assertEqual(run()["status"], "pr_opened")


if __name__ == "__main__":
    unittest.main()
