from pathlib import Path

from .common import app_root, consent_by_id, load_manifest, parse_ts, read_jsonl_dir
from .result import Finding


def _consent_active(consent_id: str, at_ts, granted_at, revoked_at, spec: dict) -> tuple[bool, str]:
    if revoked_at and at_ts >= revoked_at:
        return False, "revoked"
    if granted_at is None:
        return False, "never_granted"
    expires = int(spec.get("expires_days") or 0)
    if expires > 0:
        age_days = (at_ts - granted_at).total_seconds() / 86400
        if age_days > expires:
            return False, "expired"
    return True, ""


def run(args):
    root = app_root(Path(args.target))
    manifest, findings = load_manifest(root)
    if manifest is None:
        return findings

    consents = consent_by_id(manifest)
    logs = root / "logs"
    if not logs.is_dir():
        return findings + [Finding(str(logs), 0, "no_logs", "logs/ directory not found")]

    granted_at: dict[str, object] = {}
    revoked_at: dict[str, object] = {}

    events = read_jsonl_dir(logs)
    for path, n, event, _ in events:
        if event is None:
            findings.append(Finding(path, n, "bad_json", "log line is not a JSON object"))
            continue
        kind = event.get("event")
        cid = event.get("consent_id")
        ts = parse_ts(event.get("ts"))
        if kind == "consent_granted" and cid:
            if ts is None:
                findings.append(Finding(path, n, "bad_timestamp", "consent_granted missing ts"))
            else:
                granted_at[str(cid)] = ts
        elif kind == "consent_revoked" and cid:
            if ts is None:
                findings.append(Finding(path, n, "bad_timestamp", "consent_revoked missing ts"))
            else:
                revoked_at[str(cid)] = ts

    for path, n, event, _ in events:
        if not event or event.get("event") != "data_used":
            continue
        ts = parse_ts(event.get("ts"))
        procedure = event.get("procedure")
        active_purpose = event.get("purpose")
        cid = event.get("consent_id")
        fields = event.get("fields") or []

        if ts is None:
            findings.append(Finding(path, n, "bad_timestamp", "data_used missing ts"))
            continue
        if not active_purpose:
            findings.append(Finding(path, n, "missing_purpose", "data_used missing purpose"))
            continue
        if not cid:
            findings.append(Finding(path, n, "missing_consent_id", "data_used missing consent_id"))
            continue

        spec = consents.get(str(cid))
        if spec is None:
            findings.append(Finding(path, n, "unknown_consent", f"consent_id '{cid}' not in manifest"))
            continue

        consent_purpose = spec.get("purpose")
        if consent_purpose != active_purpose:
            findings.append(
                Finding(
                    path,
                    n,
                    "cross_purpose_use",
                    f"data used for purpose '{active_purpose}' but consent purpose is '{consent_purpose}'"
                    + (f" (procedure={procedure!r})" if procedure else ""),
                )
            )

        consent_fields = set(spec.get("fields") or [])
        for f in fields:
            if f not in consent_fields:
                findings.append(
                    Finding(path, n, "field_not_consented", f"field '{f}' not covered by consent '{cid}'")
                )

        ok, reason = _consent_active(
            str(cid),
            ts,
            granted_at.get(str(cid)),
            revoked_at.get(str(cid)),
            spec,
        )
        if not ok:
            findings.append(Finding(path, n, "consent_inactive", f"consent '{cid}' {reason} at use time"))

    return findings