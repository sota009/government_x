import json
from pathlib import Path

from .result import Finding

REQUEST_FILES = ("requested_fields.json", "fetch_request.json")


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run(args):
    root = Path(args.target)
    consent_path = root / "consent.json"
    request_path = next((root / name for name in REQUEST_FILES if (root / name).is_file()), None)
    if not consent_path.is_file():
        return [Finding(str(consent_path), 0, "missing_consent", "consent.json not found")]
    if request_path is None:
        return [Finding(str(root), 0, "missing_request", f"none of {', '.join(REQUEST_FILES)} found")]

    consent, request = _load(consent_path), _load(request_path)
    req = str(request_path)
    fields = request.get("fields", [])
    findings = []
    if consent.get("case_id") != request.get("case_id"):
        findings.append(
            Finding(req, 0, "case_mismatch", f"consent {consent.get('case_id')} vs request {request.get('case_id')}")
        )

    decision = consent.get("decision")
    if decision == "granted":
        scopes = set(consent.get("scopes", []))
        findings += [Finding(req, 0, "out_of_scope", f"field '{f}' not in consent scopes") for f in fields if f not in scopes]
    elif decision == "declined":
        findings += [Finding(req, 0, "declined_fetch", f"field '{f}' requested but consent declined") for f in fields]
    else:
        findings.append(Finding(str(consent_path), 0, "bad_decision", f"decision must be granted|declined, got {decision!r}"))
    return findings
