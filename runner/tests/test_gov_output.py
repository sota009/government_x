"""runner/gov_output.py: the output contract of a generated government app.

The "model outputs" here are built by `model_output` from a request's own name, capabilities and
procedures. They stand for what a generator returns; nothing is read from gov/'s demonstration and
nothing is written to this repository's app/. No network, no GitHub, no model."""
import contextlib
import io
import json
import os
import pathlib
import unittest

from gov.capabilities.loader import catalog_by_id
from intake.capabilities import load_catalog, render_capabilities_section
from runner import gov_output, gov_output_ui
from runner.generator import build_prompts
from runner.issue_spec import parse_issue_body
from runner.safe_write import audit_tree, validate_plan, write_plan
from runner.service_contract import declaration_findings, read_route, selected_capabilities
from runner.tests.helpers import ISSUE_BODY, TempDirMixin

GOV_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "gov")


def issue_body(capabilities, procedures=()):
    """A spec issue as the intake writes it: the three sections plus its own capability section and marker."""
    return ISSUE_BODY + "\n" + render_capabilities_section(capabilities, load_catalog(), procedures)


def manifest_for(name, capabilities, programs, **over):
    doc = {
        "app_name": name, "programs": list(programs), "data_fields": [], "consents": [],
        "audit": {"events": ["screen_used"], "sink": "none", "excludes_pii": True},
        "agent_interface": {"protocol": "mcp", "tools": []},
        "accessibility": {"wcag": "2.1-AA"}, "notices": {"plain_language": True, "appeal_info": False},
        "capabilities": [{"id": c} for c in capabilities],
    }
    for capability in capabilities:
        key, block = gov_output.capability_block(capability)
        text = json.dumps(block)
        for placeholder in gov_output.placeholders():
            text = text.replace(placeholder, programs[0])
        doc[key] = json.loads(text)
    doc.update(over)
    return doc


def screen_for(name, capabilities, programs, labels=None, result=""):
    labels = labels or {}
    caps = "".join(f'<li data-gov-capability="{c}">{c}</li>' for c in capabilities)
    options = "".join(f'<option value="{p}" data-gov-procedure="{p}">{labels.get(p, p)}</option>' for p in programs)
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}</title></head><body>
<h1>{name}</h1>
<ul>{caps}</ul>
<label for="procedure">手続き</label>
<select id="procedure" data-gov-action>{options}</select>
<button type="button" id="check" data-gov-action>確認する</button>
<p id="result" role="status" data-gov-result>{result}</p>
<script>
document.getElementById("check").addEventListener("click", function () {{
  var chosen = document.getElementById("procedure");
  document.getElementById("result").textContent = "選んだ手続き: " + chosen.options[chosen.selectedIndex].textContent;
}});
</script>
</body></html>
"""


def model_output(name, capabilities, programs, service=None, labels=None, **manifest_over):
    files = [
        {"path": "app/index.html", "content": screen_for(name, capabilities, programs, labels)},
        {"path": "app/gov-manifest.json",
         "content": json.dumps(manifest_for(name, capabilities, programs, **manifest_over), ensure_ascii=False, indent=1)},
    ]
    if service is not None:
        files.append({"path": "app/service.json", "content": json.dumps(service, ensure_ascii=False)})
    return {"summary": "s", "files": files, "criteria": []}


# Two requests with different names, capabilities and procedures.
NURSERY = dict(name="保育園の入園申込の確認", capabilities=["consent-ledger", "notifications"],
               programs=["nursery-enrollment"])
AGENT = dict(name="公的支援の手続き窓口", capabilities=["citizen-agent-mcp"], programs=["move-in", "childbirth"],
             labels={"move-in": "転入の届出", "childbirth": "出産の届出"},
             service={"version": 2, "procedures": ["move-in", "childbirth"], "workflows": {
                 "move-in": {"title": "転入の届出", "reuse": ["identity", "address"], "persist": ["current_address"]},
                 "childbirth": {"title": "出産の届出", "reuse": ["identity", "address", "household"], "persist": []}}})


class Case(TempDirMixin, unittest.TestCase):
    def write(self, output, root=None):
        """What the runner does with a model output: validate it, write it below app/, audit the tree."""
        root = root or self.tmp
        plan = validate_plan(output["files"])
        write_plan(root, plan)
        audit_tree(root)
        return os.path.join(root, "app")

    def edit(self, app, rel, change):
        path = os.path.join(app, rel)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(change(text))

    def edit_manifest(self, app, change):
        def apply(text):
            doc = json.loads(text)
            change(doc)
            return json.dumps(doc, ensure_ascii=False)
        self.edit(app, "gov-manifest.json", apply)

    def assertFinding(self, found, *parts):
        self.assertTrue(any(all(p in f for p in parts) for f in found), f"{parts} not in {found}")
        self.assertTrue(all(f.startswith("[gov-output] ") for f in found), found)


class TwoRequestsTest(Case):
    """Two differently named requests for different capabilities give different, each valid, artifacts."""

    def build(self, request, number):
        body = issue_body(request["capabilities"], request["programs"] if "service" in request else ())
        selected = selected_capabilities(body)  # the marker the intake wrote, as the runner reads it; not free text
        rules = gov_output.rules(selected, read_route(body).procedures)
        system, user = build_prompts(number, request["name"], parse_issue_body(body), [], rules)
        root = os.path.join(self.tmp, f"issue-{number}")
        os.makedirs(root)
        app = self.write(model_output(**request), root)
        return selected, system, user, app

    def read(self, app, rel):
        with open(os.path.join(app, rel), "rb") as fh:
            return fh.read()

    def test_each_request_gets_its_own_rules_files_and_values(self):
        sel_a, system_a, user_a, app_a = self.build(NURSERY, 101)
        sel_b, system_b, user_b, app_b = self.build(AGENT, 102)

        # the runner's input: the request's name as data, its selection as trusted rules
        self.assertIn(NURSERY["name"], user_a)
        self.assertIn(AGENT["name"], user_b)
        self.assertIn('[{"id": "consent-ledger"}, {"id": "notifications"}]', system_a)
        self.assertIn('[{"id": "citizen-agent-mcp"}]', system_b)
        self.assertNotIn("citizen_agent_mcp", system_a)
        self.assertNotIn("consent_ledger", system_b)
        self.assertNotIn(NURSERY["name"], system_a)  # issue text never becomes a rule

        # each output satisfies its own request
        self.assertEqual(gov_output.findings(app_a, sel_a, base_manifest=None), [])
        self.assertEqual(gov_output.findings(app_b, sel_b, AGENT["programs"], base_manifest=None), [])
        self.assertEqual(gov_output.tree_findings(app_a), [])
        self.assertEqual(gov_output.tree_findings(app_b), [])

        # ...and not the other's
        self.assertFinding(gov_output.findings(app_a, sel_b, base_manifest=None), "citizen-agent-mcp")
        self.assertFinding(gov_output.findings(app_b, sel_a, base_manifest=None), "consent-ledger")

        # name, capabilities, procedures and the settings file differ, read from the files themselves
        shown = [gov_output.provenance(sel, {p: self.read(app, p[4:]) for p in (gov_output.MANIFEST_PATH, gov_output.SCREEN_PATH)})
                 for sel, app in ((sel_a, app_a), (sel_b, app_b))]
        for key in ("app_name", "programs", "capabilities", "settings", "sha256"):
            self.assertNotEqual(shown[0]["manifest"][key], shown[1]["manifest"][key], key)
        self.assertEqual(shown[0]["manifest"]["app_name"], NURSERY["name"])
        self.assertEqual(shown[1]["manifest"]["programs"], ["move-in", "childbirth"])
        self.assertEqual(shown[0]["screen"]["procedures"], ["nursery-enrollment"])
        self.assertEqual(shown[1]["screen"]["capabilities"], ["citizen-agent-mcp"])
        self.assertTrue(shown[0]["matches_selection"] and shown[1]["matches_selection"])

    def test_the_first_result_cannot_be_left_in_the_second(self):
        app = self.write(model_output(**NURSERY))
        first = self.read_bytes(app)
        # the second request only replaced the screen: the first request's settings are still there
        self.write({"summary": "s", "files": [f for f in model_output(**AGENT)["files"] if f["path"] != "app/gov-manifest.json"],
                    "criteria": []})
        found = gov_output.findings(app, AGENT["capabilities"], AGENT["programs"], base_manifest=first)
        self.assertFinding(found, "Issue が選択した機能が capabilities にありません", "citizen-agent-mcp")
        self.assertFinding(found, "programs が Issue の求める手続き")
        self.assertFinding(found, "data-gov-procedure")

    def read_bytes(self, app):
        with open(os.path.join(app, "gov-manifest.json"), "rb") as fh:
            return fh.read()


class SelectionTest(Case):
    def test_no_selection_needs_nothing_and_no_extra_screen(self):
        self.assertEqual(gov_output.rules([]), "")
        os.makedirs(os.path.join(self.tmp, "app"))
        with open(os.path.join(self.tmp, "app", "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><title>t</title><p>static</p>")
        self.assertEqual(gov_output.findings(os.path.join(self.tmp, "app"), [], base_manifest=None), [])
        self.assertEqual(gov_output.tree_findings(os.path.join(self.tmp, "app")), [])

    def test_selected_request_without_a_manifest_is_refused(self):
        app = self.write({"summary": "s", "files": model_output(**NURSERY)["files"][:1], "criteria": []})
        self.assertFinding(gov_output.findings(app, NURSERY["capabilities"]), "設定ファイルがありません")

    def test_a_change_cannot_switch_on_what_its_request_did_not_select(self):
        app = self.write(model_output(**NURSERY))
        self.assertFinding(gov_output.findings(app, [], base_manifest=None), "選択していない機能", "consent-ledger")
        self.assertFinding(gov_output.findings(app, ["notifications"], base_manifest=None), "選択していない機能", "consent-ledger")
        self.assertEqual(gov_output.findings(app, ["notifications"]), [])  # base not looked up: that half is not judged

    def test_a_later_request_can_keep_updating_a_generated_app(self):
        app = self.write(model_output(**NURSERY))
        with open(os.path.join(app, "gov-manifest.json"), "rb") as fh:
            base = fh.read()
        self.edit(app, "index.html", lambda t: t.replace("確認する", "内容を確かめる"))
        self.assertEqual(gov_output.findings(app, [], base_manifest=base), [])  # a wording change, no selection
        self.write(model_output(NURSERY["name"], ["consent-ledger", "notifications", "fee-payment"], NURSERY["programs"]))
        self.assertEqual(gov_output.findings(app, ["fee-payment"], base_manifest=base), [])  # adds one, keeps two

    def test_unknown_or_repeated_ids_are_an_error_not_a_guess(self):
        app = self.write(model_output(**NURSERY))
        self.assertFinding(gov_output.findings(app, ["no-such-capability"]), "カタログにない")
        with self.assertRaises(gov_output.OutputContractError):
            gov_output.rules(["consent-ledger", "consent-ledger"])

    def test_sharing_a_name_or_a_procedure_with_a_sample_is_allowed(self):
        with open(os.path.join(GOV_DIR, "contracts", "examples", "ward-office-app.gov-manifest.json"), encoding="utf-8") as fh:
            sample = json.load(fh)
        app = self.write(model_output(sample["app_name"], NURSERY["capabilities"], sample["programs"]))
        self.assertEqual(gov_output.findings(app, NURSERY["capabilities"], base_manifest=None), [])

    def test_a_whole_copy_of_a_checked_in_sample_is_refused(self):
        path = os.path.join(GOV_DIR, "contracts", "examples", "ward-office-app.gov-manifest.json")
        with open(path, encoding="utf-8") as fh:
            sample = json.load(fh)
        capabilities = [c["id"] for c in sample["capabilities"]]
        output = model_output(sample["app_name"], capabilities, sample["programs"])
        output["files"][1]["content"] = json.dumps(sample, indent=4)  # same settings, another spelling
        app = self.write(output)
        self.assertFinding(gov_output.findings(app, capabilities), "見本の設定と同じ内容")
        with open(path, encoding="utf-8") as fh:
            output["files"].append({"path": "app/sample.json", "content": fh.read()})
        self.assertFinding(gov_output.findings(self.write(output), capabilities), "app/sample.json", "見本と同じ内容")


class ManifestTest(Case):
    def test_checked_in_schema_is_fully_understood(self):
        for name in ("ward-office-app", "once-only-app"):
            with open(os.path.join(GOV_DIR, "contracts", "examples", f"{name}.gov-manifest.json"), encoding="utf-8") as fh:
                self.assertEqual(gov_output.schema_errors(json.load(fh), gov_output.manifest_schema()), [], name)
        with self.assertRaises(gov_output.OutputContractError):  # a keyword it cannot check is never skipped
            gov_output.schema_errors({}, {"type": "object", "patternProperties": {}})
        self.assertEqual(set(gov_output.capability_block(c)[0] for c in catalog_by_id()),
                         {c["manifest_key"] for c in catalog_by_id().values()})

    def test_schema_violations_including_nested_unknown_keys(self):
        app = self.write(model_output(**NURSERY))
        cases = (
            (lambda d: d["consent_ledger"].update(storage="s3"), "consent_ledger にスキーマにないキー"),
            (lambda d: d.update(journey=[]), "スキーマにないキーがあります: journey"),
            (lambda d: d.pop("audit"), "audit がありません"),
            (lambda d: d.update(programs=[]), "programs の要素が足りません"),
            (lambda d: d["accessibility"].update(wcag="2.0"), "accessibility.wcag"),
            (lambda d: d["notifications"].update(channels="email"), "notifications.channels の型"),
            (lambda d: d["capabilities"].append({"id": "made-up"}), "capabilities[2].id"),
        )
        for change, message in cases:
            with self.subTest(message):
                self.write(model_output(**NURSERY))
                self.edit_manifest(app, change)
                self.assertFinding(gov_output.tree_findings(app), "スキーマ", message)

    def test_blocks_follow_the_listed_capabilities(self):
        app = self.write(model_output(**NURSERY))
        self.edit_manifest(app, lambda d: d.pop("notifications"))
        self.assertFinding(gov_output.tree_findings(app), "capability notifications の設定 notifications がありません")
        self.write(model_output(**NURSERY))
        self.edit_manifest(app, lambda d: d.update(fee_payment=gov_output.capability_block("fee-payment")[1]))
        self.assertFinding(gov_output.tree_findings(app), "fee_payment", "capabilities にない機能の設定")

    def test_placeholder_values_of_the_contracts_are_not_a_result(self):
        app = self.write(model_output("証明書の申請", ["e-signature"], ["certificate-request"]))
        self.assertEqual(gov_output.tree_findings(app), [])
        self.edit_manifest(app, lambda d: d["e_signature"].update(procedures_requiring_signature=["example_procedure_id"]))
        self.assertFinding(gov_output.tree_findings(app), "仮の値", "example_procedure_id")

    def test_unreadable_manifests(self):
        app = self.write(model_output(**NURSERY))
        for text, message in (("[]", "JSON オブジェクトではありません"), ("{", "JSON として読めません"),
                              ('{"app_name": "a", "app_name": "b"}', "同じキー")):
            with self.subTest(message):
                self.edit(app, "gov-manifest.json", lambda _t, text=text: text)
                self.assertFinding(gov_output.tree_findings(app), message)
        os.remove(os.path.join(app, "gov-manifest.json"))
        os.symlink(os.path.join(app, "index.html"), os.path.join(app, "gov-manifest.json"))
        self.assertFinding(gov_output.tree_findings(app), "通常ファイル")

    def test_tools_only_with_the_agent_capability(self):
        tool = {"name": "x", "scopes": ["a"], "writes": False, "requires_human_confirmation": False, "delegation": "user-consented"}
        app = self.write(model_output(**NURSERY, agent_interface={"protocol": "mcp", "tools": [tool]}))
        self.assertFinding(gov_output.tree_findings(app), "agent_interface.tools")


class ServiceTest(Case):
    def test_programs_are_the_procedures_the_app_declares_for_the_api(self):
        app = self.write(model_output(**AGENT))
        self.assertEqual(gov_output.findings(app, AGENT["capabilities"], ["move-in", "childbirth"], base_manifest=None), [])
        self.assertFinding(gov_output.findings(app, AGENT["capabilities"], ["move-in"]), "Issue の求める手続き")
        self.edit(app, "service.json", lambda _t: '{"version": 1, "procedures": ["childbirth"]}')  # version 1 is still read
        self.assertFinding(gov_output.tree_findings(app), "programs", "app/service.json の procedures（childbirth）")
        self.edit(app, "service.json", lambda _t: '{"version": 1, "procedures": ["passport"]}')
        self.assertFinding(gov_output.tree_findings(app), "app/service.json", "照合できません")

    def test_agrees_with_the_api_route_of_the_runner(self):
        # the same candidate satisfies both this contract and the route's own rule (runner/service_contract.py)
        body = issue_body(AGENT["capabilities"], AGENT["programs"])
        route = read_route(body)
        app = self.write(model_output(**AGENT))
        self.assertEqual(declaration_findings(app, route, ["app/service.json"]), [])
        self.assertEqual(gov_output.findings(app, selected_capabilities(body), route.procedures, base_manifest=None), [])
        self.assertIn('"move-in"、"childbirth"', gov_output.rules(selected_capabilities(body), route.procedures))

    def test_a_declaration_needs_the_capability(self):
        app = self.write(model_output(NURSERY["name"], NURSERY["capabilities"], ["move-in"],
                                      service={"version": 1, "procedures": ["move-in"]}))
        self.assertFinding(gov_output.tree_findings(app), "capabilities に citizen-agent-mcp がありません")

    def test_the_declaration_itself_is_not_required_here(self):
        # whether an API request must carry app/service.json is the route's rule (#52), not this module's
        app = self.write(model_output(AGENT["name"], AGENT["capabilities"], AGENT["programs"]))
        self.assertEqual(gov_output.tree_findings(app), [])

    def test_workflow_titles_of_version_2_are_shown_on_the_screen(self):
        service = {"version": 2, "procedures": ["move-in"],
                   "workflows": {"move-in": {"title": "転入の届出", "reuse": ["identity", "address"], "persist": []}}}
        app = self.write(model_output(AGENT["name"], AGENT["capabilities"], ["move-in"], service=service,
                                      labels={"move-in": "転入の届出"}))
        self.assertEqual(gov_output.tree_findings(app), [])
        self.write(model_output(AGENT["name"], AGENT["capabilities"], ["move-in"], service=service))
        self.assertFinding(gov_output.tree_findings(app), "題名が画面にありません", "転入の届出")


class ScreenTest(Case):
    def broken(self, change):
        app = self.write(model_output(**NURSERY))
        self.edit(app, "index.html", change)
        return gov_output.tree_findings(app)

    def test_screen_names_exactly_what_the_manifest_has(self):
        self.assertFinding(self.broken(lambda t: t.replace('<li data-gov-capability="notifications">notifications</li>', "")),
                           "data-gov-capability", "notifications")
        self.assertFinding(self.broken(lambda t: t.replace("</ul>", '<li data-gov-capability="fee-payment">x</li></ul>')),
                           "設定ファイル（app/gov-manifest.json）にない値", "fee-payment")
        self.assertFinding(self.broken(lambda t: t.replace('data-gov-procedure="nursery-enrollment"', 'data-gov-procedure="move-in"')),
                           "data-gov-procedure", "nursery-enrollment")
        self.assertFinding(self.broken(lambda t: t.replace(NURSERY["name"], "別の名前")), "app_name")

    def test_screen_must_be_operable_and_start_without_a_result(self):
        self.assertFinding(self.broken(lambda t: t.replace(" data-gov-action", "")), "住民が操作できる要素がありません")
        self.assertFinding(self.broken(lambda t: t.replace(" data-gov-action", " data-gov-action disabled")),
                           "住民が操作できる要素がありません")
        self.assertFinding(self.broken(lambda t: t[:t.index("<script>")] + "</body></html>"), "スクリプトがない")
        self.assertFinding(self.broken(lambda t: t.replace(' role="status"', "")), 'role="status"')
        self.assertFinding(self.broken(lambda t: t.replace(" data-gov-result", "")), "data-gov-result）がありません")
        for filled in ("受付番号 R-0001 で受け付けました", "<strong></strong>"):
            self.assertFinding(self.broken(lambda t, filled=filled: t.replace("data-gov-result>", "data-gov-result>" + filled)),
                               "操作の前は空")

    def test_no_screen(self):
        app = self.write(model_output(**NURSERY))
        os.remove(os.path.join(app, "index.html"))
        self.assertFinding(gov_output.tree_findings(app), "画面がありません")


class ProvenanceTest(Case):
    def test_missing_and_invalid_files_are_reported_not_filled_in(self):
        shown = gov_output.provenance(["consent-ledger"], {gov_output.MANIFEST_PATH: b"{", gov_output.SERVICE_PATH: None})
        self.assertEqual(shown["manifest"]["status"], "invalid")
        self.assertIsNone(shown["manifest"]["app_name"])
        self.assertIsNone(shown["manifest"]["capabilities"])
        self.assertEqual((shown["service"]["status"], shown["service"]["procedures"], shown["service"]["sha256"]),
                         ("missing", None, None))
        self.assertEqual(shown["screen"]["status"], "missing")
        self.assertIsNone(shown["matches_selection"])
        self.assertEqual(gov_output.provenance(None, {})["selected"], {
            "source": "issue: intake-capabilities-v1", "status": "unknown", "capabilities": None})
        self.assertEqual(gov_output.provenance(["nope"], {})["selected"]["status"], "invalid")

    def test_values_come_from_the_given_bytes(self):
        output = model_output(**AGENT)
        files = {f["path"]: f["content"].encode("utf-8") for f in output["files"]}
        shown = gov_output.provenance(["citizen-agent-mcp"], files)
        self.assertEqual(shown["service"]["procedures"], ["move-in", "childbirth"])
        self.assertEqual((shown["service"]["version"], shown["service"]["titles"]), (2, AGENT["labels"]))
        self.assertEqual(shown["manifest"]["settings"], {"citizen_agent_mcp": gov_output.capability_block("citizen-agent-mcp")[1]})
        self.assertEqual(shown["screen"]["controls"], 2)
        self.assertTrue(shown["matches_selection"])
        self.assertFalse(gov_output.provenance(["notifications"], files)["matches_selection"])
        json.dumps(shown)  # plain data


class UiProbeTest(Case):
    """runner/gov_output_ui.py. The browser run needs Chromium; where there is none it is skipped (not passed)."""

    def test_judging_what_the_probe_recorded(self):
        ok = {"before": [""], "after": ["選んだ手続き: a"], "operated": ["click:button"], "errors": []}
        self.assertEqual(gov_output_ui.judge(ok), [])
        self.assertTrue(gov_output_ui.judge(None))
        self.assertTrue(gov_output_ui.judge(dict(ok, after=[""])))
        self.assertTrue(gov_output_ui.judge(dict(ok, before=["受付済み"])))
        self.assertTrue(gov_output_ui.judge(dict(ok, operated=[])))
        self.assertTrue(gov_output_ui.judge(dict(ok, errors=["ReferenceError"])))
        self.assertTrue(gov_output_ui.judge(dict(ok, before=[], after=[])))
        dom = '<html lang="ja" data-gov-ui-probe="{&quot;operated&quot;: [&quot;x&quot;]}"><body></body></html>'
        self.assertEqual(gov_output_ui.read_probe(dom), {"operated": ["x"]})
        self.assertIsNone(gov_output_ui.read_probe("<html><body></body></html>"))

    def test_a_browser_that_cannot_start_says_why_and_the_next_one_is_tried(self):
        stderr = "[1:1:FATAL:zygote_host_impl_linux.cc(128)] No usable sandbox! see docs\n#0 0x55 base::debug\n  r8: 0000 r9: 0000\n"
        self.assertEqual(gov_output_ui.browser_said(stderr), "[1:1:FATAL:zygote_host_impl_linux.cc(128)] No usable sandbox! see docs")
        self.assertEqual(gov_output_ui.browser_said(""), "（出力なし）")
        broken = os.path.join(self.tmp, "broken-browser")
        with open(broken, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\necho 'FATAL: cannot start' >&2\nexit 134\n")
        os.chmod(broken, 0o755)
        app = self.write(model_output(**NURSERY))
        with self.assertRaises(gov_output_ui.BrowserUnavailable) as caught:
            gov_output_ui.run_any(app, [broken])
        self.assertIn("broken-browser が終了コード 134", str(caught.exception))
        self.assertIn("FATAL: cannot start", str(caught.exception))
        working = os.path.join(self.tmp, "working-browser")  # stands in for a browser: prints a DOM the probe finished in
        with open(working, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\ncat <<'DOM'\n<html data-gov-ui-probe='{\"before\":[\"\"],\"after\":[\"x\"],"
                     "\"operated\":[\"click:button\"],\"errors\":[]}'></html>\nDOM\n")
        os.chmod(working, 0o755)
        self.assertEqual(gov_output_ui.run_any(app, [broken, working])[0], [])
        with self.assertRaises(gov_output_ui.BrowserUnavailable) as none:
            gov_output_ui.run_any(app, [])
        self.assertIn("playwright", str(none.exception))  # says how to supply one
        self.assertEqual([bool(why) for _, why in gov_output_ui.doctor([broken, working])], [True, False])
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(gov_output_ui.main(["--doctor", "--browser", broken]), 2)
            self.assertEqual(gov_output_ui.main(["--doctor", "--browser", working]), 0)
        self.assertIn("NG   " + broken, out.getvalue())
        self.assertIn("OK   " + working, out.getvalue())
        self.assertIn("GOV_OUTPUT_UI_BROWSER", err.getvalue())

    def test_the_operators_browser_reaches_the_gate_and_the_service_but_no_token_does(self):
        # the gate's child and the installed service run with a clean HOME: the browser is bound by this one variable
        from ci import gate
        from factory import service
        chosen = os.path.join(self.tmp, "chrome-headless-shell")
        with open(chosen, "w", encoding="utf-8") as fh:
            fh.write("#!/bin/sh\n")
        os.chmod(chosen, 0o755)
        env = gate.child_env(self.tmp, {gov_output_ui.BROWSER_ENV: chosen, "PATH": self.tmp, "GH_TOKEN": "x", "HOME": "/elsewhere"})
        self.assertEqual(env[gov_output_ui.BROWSER_ENV], chosen)
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(gov_output_ui.find_browsers(environ=env, home=pathlib.Path(env["HOME"])), [chosen])
        self.assertIn(gov_output_ui.BROWSER_ENV, service.ENV_COPY)

    def test_no_browser_is_not_a_pass(self):
        self.assertIsNone(gov_output_ui.find_browser(environ={"PATH": self.tmp}, home=pathlib.Path(self.tmp)))
        self.assertIsNone(gov_output_ui.find_browser(os.path.join(self.tmp, "missing")))
        self.assertEqual(gov_output_ui.find_browsers(os.path.join(self.tmp, "missing")), [])  # an explicit choice is never replaced

    def test_nothing_is_executed_that_the_static_checks_refuse(self):
        app = self.write(model_output(**NURSERY))
        self.edit(app, "index.html", lambda t: t.replace("var chosen", 'fetch("x"); var chosen'))
        problems, probe = gov_output_ui.run(app, os.path.join(self.tmp, "no-such-browser"))  # never started
        self.assertIsNone(probe)
        self.assertTrue(any("fetch()" in p for p in problems), problems)
        self.assertTrue(gov_output_ui.declares_screen(app))

    def test_command_as_a_gate(self):
        missing = os.path.join(self.tmp, "no-such-browser")
        static = os.path.join(self.tmp, "static")
        os.makedirs(static)
        with open(os.path.join(static, "index.html"), "w", encoding="utf-8") as fh:
            fh.write("<!doctype html><title>t</title>")
        app = self.write(model_output(**NURSERY))
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            # an app that declares no government capability has no screen to operate, browser or not
            self.assertEqual(gov_output_ui.main(["--app", static, "--browser", missing, "--required"]), 0)
            self.assertIn('"not-declared"', out.getvalue())
            # a declared screen without a browser: not run, which a gate counts as failed
            self.assertEqual(gov_output_ui.main(["--app", app, "--browser", missing]), 2)
            self.assertEqual(gov_output_ui.main(["--app", app, "--browser", missing, "--required"]), 1)
            # a manifest that cannot be read is not waved through as "nothing declared"
            self.edit(app, "gov-manifest.json", lambda _t: "{")
            self.assertEqual(gov_output_ui.main(["--app", app, "--browser", missing, "--required"]), 1)
        self.assertIn(gov_output_ui.DEAD_PROXY, " ".join(gov_output_ui.browser_command("b", pathlib.Path(self.tmp), "file:///x")))
        self.assertNotIn("--no-sandbox", gov_output_ui.browser_command("b", pathlib.Path(self.tmp), "file:///x"))

    @unittest.skipUnless(gov_output_ui.find_browser(), "no Chromium on this machine: the interaction was NOT run")
    def test_a_resident_operates_each_generated_screen_once_and_sees_a_result(self):
        # A browser that is found but cannot start fails this test with what it said: it is not skipped.
        browsers = gov_output_ui.find_browsers()
        for number, request in enumerate((NURSERY, AGENT)):
            with self.subTest(request["name"]):
                root = os.path.join(self.tmp, str(number))
                os.makedirs(root)
                app = self.write(model_output(**request), root)
                with open(os.path.join(app, "index.html"), "rb") as fh:
                    before = fh.read()
                problems, probe = gov_output_ui.run_any(app, browsers)
                self.assertEqual(problems, [], probe)
                self.assertEqual(probe["before"], [""])
                first = request["programs"][0]
                self.assertEqual(probe["after"], ["選んだ手続き: " + request.get("labels", {}).get(first, first)])
                self.assertIn("click:button", probe["operated"])
                with open(os.path.join(app, "index.html"), "rb") as fh:
                    self.assertEqual(fh.read(), before)  # the files under test are not changed
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(gov_output_ui.main(["--app", app, "--required"]), 0)
                self.assertIn('"passed"', out.getvalue())
        # a screen whose control does nothing fails in the browser although its markup is complete
        app = self.write(model_output(**NURSERY))
        self.edit(app, "index.html", lambda t: t.replace('addEventListener("click"', 'addEventListener("dblclick"'))
        self.assertEqual(gov_output.tree_findings(app), [])
        problems, _ = gov_output_ui.run_any(app, browsers)
        self.assertTrue(any("空のまま" in p for p in problems), problems)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(gov_output_ui.main(["--app", app, "--required"]), 1)


if __name__ == "__main__":
    unittest.main()
