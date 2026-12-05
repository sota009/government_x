from pathlib import Path

from .common import (
    DEFAULT_REUSE_MAX_AGE_DAYS,
    app_root,
    field_spec,
    load_manifest,
    parse_ts,
    read_jsonl_dir,
)
from .capability_contracts import capability_manifest_findings
from .result import Finding

PROVENANCE_KEYS = ("source_procedure", "verified_at", "verifier")


def run(args):
    root = app_root(Path(args.target))
    manifest, findings = load_manifest(root)
    if manifest is None:
        return findings

    mpath = str(root / "gov-manifest.json")
    findings.extend(capability_manifest_findings(manifest, mpath))

    logs = root / "logs"
    if not logs.is_dir():
        return findings + [Finding(str(logs), 0, "no_logs", "logs/ directory not found")]

    for path, n, event, _ in read_jsonl_dir(logs):
        if event is None:
            findings.append(Finding(path, n, "bad_json", "log line is not a JSON object"))
            continue
        if event.get("event") != "field_reused":
            continue

        field = event.get("field")
        if not field:
            findings.append(Finding(path, n, "missing_field", "field_reused missing field name"))
            continue

        spec = field_spec(manifest, field)
        if spec and not spec.get("provenance_required", False):
            continue

        prov = event.get("provenance")
        if not isinstance(prov, dict):
            findings.append(
                Finding(path, n, "missing_provenance", f"reuse of '{field}' has no provenance object")
            )
            continue

        missing = [k for k in PROVENANCE_KEYS if not prov.get(k)]
        if missing:
            findings.append(
                Finding(
                    path,
                    n,
                    "incomplete_provenance",
                    f"reuse of '{field}' missing provenance keys: {', '.join(missing)}",
                )
            )
            continue

        event_ts = parse_ts(event.get("ts"))
        verified_at = parse_ts(str(prov.get("verified_at")))
        if event_ts is None or verified_at is None:
            findings.append(
                Finding(path, n, "bad_timestamp", f"reuse of '{field}' has unparseable ts or verified_at")
            )
            continue

        if spec and spec.get("retention_days") is not None:
            max_age = int(spec["retention_days"])
        else:
            max_age = DEFAULT_REUSE_MAX_AGE_DAYS
        age_days = (event_ts - verified_at).total_seconds() / 86400
        if age_days > max_age:
            findings.append(
                Finding(
                    path,
                    n,
                    "stale_reuse",
                    f"reuse of '{field}' verified {int(age_days)}d ago exceeds max {max_age}d",
                )
            )

        procedure = event.get("procedure")
        allowed = spec.get("reuse_allowed_for") if spec else None
        if allowed and procedure and procedure not in allowed:
            findings.append(
                Finding(
                    path,
                    n,
                    "reuse_not_allowed",
                    f"procedure '{procedure}' not in reuse_allowed_for for '{field}'",
                )
            )

    return findings