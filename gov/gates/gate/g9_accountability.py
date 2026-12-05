from __future__ import annotations

import json
import sys
from pathlib import Path
from .result import Finding

ACCOUNTABILITY_DIR = Path(__file__).resolve().parents[2] / "accountability"
if str(ACCOUNTABILITY_DIR) not in sys.path:
    sys.path.insert(0, str(ACCOUNTABILITY_DIR))

from redact_lib import load_policy, redact_record, scan_leaks  # noqa: E402

GOV_ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = GOV_ROOT / "contracts" / "accountability-record.schema.json"
POLICY_PATH = GOV_ROOT / "profile" / "disclosure_policy.yaml"
RESOLVED_STATUSES = {"resolved", "monitoring"}
HARMFUL = {"delayed", "wrong_decision", "data_exposure"}


def _validate_schema(doc: dict, path: str) -> list[Finding]:
    if not SCHEMA_PATH.is_file():
        return [Finding(str(SCHEMA_PATH), 0, "missing_schema", "accountability-record.schema.json not found")]
    schema_path = SCHEMA_PATH
    try:
        import jsonschema
    except ImportError:
        return _minimal_validate(doc, path)
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    try:
        jsonschema.validate(doc, schema)
    except jsonschema.ValidationError as e:
        return [Finding(path, 0, "schema_invalid", e.message)]
    return []


def _minimal_validate(doc: dict, path: str) -> list[Finding]:
    required = [
        "id",
        "title",
        "trigger",
        "detected",
        "status",
        "impact",
        "timeline",
        "root_cause",
        "fix",
        "verification",
        "remediation",
        "improvement",
        "classification",
        "approvals",
    ]
    findings = []
    for key in required:
        if key not in doc:
            findings.append(Finding(path, 0, "schema_invalid", f"missing required field {key!r}"))
    return findings


def _timeline_covers_lifecycle(doc: dict, path: str) -> list[Finding]:
    findings = []
    timeline = doc.get("timeline") or []
    if len(timeline) < 2:
        findings.append(Finding(path, 0, "thin_timeline", "timeline must include detection through resolution"))
    detected_at = (doc.get("detected") or {}).get("at")
    if not detected_at:
        findings.append(Finding(path, 0, "missing_detected_at", "detected.at required"))
    if doc.get("status") not in RESOLVED_STATUSES:
        findings.append(Finding(path, 0, "unresolved", f"status must be resolved|monitoring, got {doc.get('status')!r}"))
    actions = " ".join((e.get("action") or "") for e in timeline if isinstance(e, dict))
    if detected_at and detected_at not in json.dumps(timeline):
        findings.append(Finding(path, 0, "timeline_gap", "timeline must reference detection time"))
    if "resolv" not in actions.lower() and "verif" not in actions.lower():
        findings.append(Finding(path, 0, "timeline_gap", "timeline must document verification/resolution"))
    return findings


def _verification_ok(doc: dict, path: str) -> list[Finding]:
    findings = []
    ver = doc.get("verification") or {}
    gates = ver.get("gates") or []
    if not gates:
        findings.append(Finding(path, 0, "missing_verification", "verification.gates required"))
    for g in gates:
        if str(g.get("status", "")).lower() != "pass":
            findings.append(Finding(path, 0, "gate_not_passed", f"verification gate {g.get('gate')} not pass"))
    rerun = ver.get("regression_cases_rerun")
    if not isinstance(rerun, int) or rerun < 1:
        findings.append(Finding(path, 0, "no_regression_rerun", "verification.regression_cases_rerun must be >= 1"))
    return findings


def _remediation_ok(doc: dict, path: str) -> list[Finding]:
    harm = (doc.get("impact") or {}).get("citizen_harm", "none")
    if harm not in HARMFUL and harm != "none":
        return []
    if harm == "none":
        return []
    findings = []
    rem = doc.get("remediation") or {}
    if not rem:
        findings.append(Finding(path, 0, "missing_remediation", "remediation required when citizen_harm != none"))
        return findings
    ctr = rem.get("cases_to_reprocess")
    if not isinstance(ctr, int) or ctr < 1:
        findings.append(Finding(path, 0, "missing_remediation", "cases_to_reprocess must be >= 1"))
    if not rem.get("notices_required"):
        findings.append(Finding(path, 0, "missing_remediation", "notices_required must be true"))
    if harm == "wrong_decision" and not rem.get("appeal_rights_notice"):
        findings.append(Finding(path, 0, "missing_remediation", "appeal_rights_notice required for wrong_decision"))
    return findings


def _published_ok(root: Path, record: dict, rid: str) -> list[Finding]:
    findings = []
    if not POLICY_PATH.is_file():
        return [Finding(str(POLICY_PATH), 0, "missing_policy", "disclosure_policy.yaml not found")]
    policy = load_policy(POLICY_PATH)
    for audience in ("public", "agency"):
        pub = root / "published" / audience / f"{rid}.json"
        if pub.is_file():
            text = pub.read_text(encoding="utf-8")
            for kind in scan_leaks(text, audience):
                findings.append(Finding(str(pub), 0, f"leak_{kind}", f"{audience} publish contains {kind}"))
        else:
            auto = redact_record(record, audience, policy)
            text = json.dumps(auto)
            for kind in scan_leaks(text, audience):
                findings.append(
                    Finding(str(root), 0, f"leak_{kind}", f"redacted {audience} view would leak {kind}")
                )
    return findings


def run(args):
    target = Path(args.target)
    root = target / "accountability"
    if not root.is_dir():
        return [Finding(str(root), 0, "no_accountability", "accountability/ directory not found")]

    records = sorted(p for p in root.glob("*.json") if p.is_file())
    if not records:
        return [Finding(str(root), 0, "no_records", "no accountability/*.json incidents")]

    findings = []
    for path in records:
        rel = str(path)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            findings.append(Finding(rel, 0, "bad_json", str(e)))
            continue
        if not isinstance(doc, dict):
            findings.append(Finding(rel, 0, "bad_json", "record must be object"))
            continue
        rid = doc.get("id") or path.stem
        findings += _validate_schema(doc, rel)
        findings += _timeline_covers_lifecycle(doc, rel)
        findings += _verification_ok(doc, rel)
        findings += _remediation_ok(doc, rel)
        findings += _published_ok(root, doc, rid)
    return findings