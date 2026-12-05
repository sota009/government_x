from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .check import check
from .events import EventSink

_GOV = Path(__file__).resolve().parents[1]


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def accountability_draft(
    app_id: str,
    version: str,
    failed_gates: list[str],
    findings: list[dict],
    evidence_url: str,
) -> dict[str, Any]:
    today = date.today().isoformat()
    rid = f"inc_promote_{app_id}_{version[:12]}".replace("/", "_")
    signal = f"promotion blocked: {', '.join(failed_gates) or 'unknown'}"
    return {
        "id": rid,
        "title": f"Promotion blocked for {app_id} (gov gates)",
        "trigger": {
            "type": "data_issue",
            "source": "gate_failure",
            "effective_date": today,
            "legal_ref": "gov-pack promotion gate (synthetic)",
        },
        "detected": {
            "at": _ts(),
            "by": "gate_id",
            "signal": signal,
        },
        "status": "detected",
        "impact": {
            "programs": ["synthetic"],
            "procedures": [app_id],
            "offices": ["dev-environment"],
            "affected_cases_count": 0,
            "affected_cases_estimate_method": "SYNTHETIC — promotion gate only",
            "citizen_harm": "none",
            "wrong_decisions_count": 0,
        },
        "timeline": [
            {
                "at": _ts(),
                "actor": {"type": "agent", "id": "gov.adapter"},
                "action": "Promotion gate blocked deploy to production",
                "evidence_ref": evidence_url,
            }
        ],
        "root_cause": "Pending investigation — auto-draft from promotion gate.",
        "fix": {"commit": version, "rules_changed": [], "tests_added": []},
        "verification": {
            "gates": [{"gate": g, "status": "fail"} for g in failed_gates],
            "regression_cases_rerun": 0,
            "rerun_mismatches": 0,
        },
        "remediation": {
            "cases_to_reprocess": 0,
            "notices_required": False,
            "appeal_rights_notice": False,
        },
        "improvement": "Re-run develop/repair until gov.adapter promote-check returns promote.",
        "classification": "vendor_internal",
        "approvals": [],
        "findings_summary": findings[:20],
    }


def promote_check(
    url: str,
    app_id: str,
    version: str,
    config_path: Path | None = None,
    profile_path: Path | None = None,
    draft_path: Path | None = None,
    sink: EventSink | None = None,
) -> dict[str, Any]:
    evidence = f"{url.rstrip('/')}/.gov/evidence?app={app_id}&version={version}"
    out = check(
        url=url,
        config_path=config_path,
        profile_path=profile_path,
        output_format="json",
        sink=sink,
    )
    failed = [r["gate"] for r in out.get("results") or [] if r.get("status") == "fail"]
    findings_flat = []
    for r in out.get("results") or []:
        if r.get("status") != "fail":
            continue
        for f in r.get("findings") or []:
            findings_flat.append({**f, "gate": r.get("gate")})

    decision = "promote" if out.get("exit_code") == 0 else "block"
    payload = {
        "decision": decision,
        "app": app_id,
        "version": version,
        "failed_gates": failed,
        "findings": findings_flat,
        "evidence_links": [evidence, out.get("gate_target", "")],
        "check": out,
    }
    if sink:
        sink.emit("promotion_decision", **{k: payload[k] for k in ("decision", "app", "version", "failed_gates")})
    if decision == "block":
        draft = accountability_draft(app_id, version, failed, findings_flat, evidence)
        dest = draft_path or Path(f"accountability-draft-{draft['id']}.json")
        dest.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
        payload["accountability_draft"] = str(dest.resolve())
        if sink:
            sink.emit("incident_opened", incident_id=draft["id"], trigger="gate_failure", summary=draft["title"])
    return {
        "ok": decision == "promote",
        "exit_code": 0 if decision == "promote" else 1,
        "decision": payload,
    }