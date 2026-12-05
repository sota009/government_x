import json
from collections import Counter
from pathlib import Path

from .capability_contracts import audit_events_required, manifest_capability_ids
from .common import app_root, load_manifest
from .g1_pii import scan_line
from .result import Finding

REQUIRED_FIELDS = ("ts", "actor", "event", "case_id", "result")
ACTION_FILES = ("actions.jsonl", "ops.jsonl")
OP_EVENTS = {
    "income_fetch": ("income_fetch",),
    "determination": ("determination", "eligible_check"),
}


def _read_jsonl(path):
    """Yield (lineno, raw_line, obj_or_None)."""
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except ValueError:
            obj = None
        yield n, raw, obj if isinstance(obj, dict) else None


def run(args):
    target = Path(args.target)
    root = target if target.is_dir() else target.parent
    if target.is_dir():
        audit_files = sorted(p for p in target.glob("*.jsonl") if p.name not in ACTION_FILES)
    else:
        audit_files = [target]
    if not audit_files:
        return [Finding(str(target), 0, "no_audit_log", "no audit .jsonl found")]

    findings, logged = [], Counter()
    for path in audit_files:
        for n, raw, event in _read_jsonl(path):
            findings += scan_line(str(path), n, raw)
            if event is None:
                findings.append(Finding(str(path), n, "bad_json", "audit line is not a JSON object"))
                continue
            missing = [k for k in REQUIRED_FIELDS if event.get(k) in (None, "")]
            if missing:
                findings.append(Finding(str(path), n, "missing_field", f"missing {', '.join(missing)}"))
            else:
                logged[(event["event"], event["case_id"])] += 1

    for name in ACTION_FILES:
        path = root / name
        if not path.is_file():
            continue
        for n, _, op in _read_jsonl(path):
            events = OP_EVENTS.get((op or {}).get("op"))
            if events is None:
                findings.append(Finding(str(path), n, "unknown_op", f"op must be one of {', '.join(OP_EVENTS)}"))
                continue
            match = next(((e, op.get("case_id")) for e in events if logged[(e, op.get("case_id"))] > 0), None)
            if match:
                logged[match] -= 1
            else:
                findings.append(
                    Finding(str(path), n, "missing_audit", f"{op['op']} for {op.get('case_id')} has no audit event")
                )

    manifest, _ = load_manifest(app_root(target))
    if manifest and manifest_capability_ids(manifest):
        audit = manifest.get("audit") or {}
        declared = {str(e) for e in (audit.get("events") or [])}
        mpath = str(app_root(target) / "gov-manifest.json")
        for ev in sorted(audit_events_required(manifest)):
            if ev not in declared:
                findings.append(
                    Finding(
                        mpath,
                        0,
                        "missing_audit_event",
                        f"audit.events must include '{ev}' for declared payment/notification/signature capability",
                    )
                )
    return findings
