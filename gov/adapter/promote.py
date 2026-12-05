from __future__ import annotations

import json
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .check import check
from .events import EventSink
from .git_ref import diff_name_only, export_ref, resolve_ref, scope_findings

_GOV = Path(__file__).resolve().parents[1]


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def accountability_draft(
    app_id: str,
    version: str,
    failed_gates: list[str],
    findings: list[dict],
    evidence_ref: str,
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
            "offices": ["dev-branch"],
            "affected_cases_count": 0,
            "affected_cases_estimate_method": "SYNTHETIC — promotion gate only",
            "citizen_harm": "none",
            "wrong_decisions_count": 0,
        },
        "timeline": [
            {
                "at": _ts(),
                "actor": {"type": "agent", "id": "gov.adapter"},
                "action": "Promotion gate blocked merge to production branch",
                "evidence_ref": evidence_ref,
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


def _findings_flat(results: list[dict]) -> list[dict]:
    out = []
    for r in results:
        if r.get("status") != "fail":
            continue
        for f in r.get("findings") or []:
            out.append({**f, "gate": r.get("gate")})
    return out


def _decision_from_check(
    out: dict[str, Any],
    app_id: str,
    version: str,
    evidence: dict[str, Any],
) -> tuple[str, list[str], list[dict], dict]:
    failed = [r["gate"] for r in out.get("results") or [] if r.get("status") == "fail"]
    findings_flat = _findings_flat(out.get("results") or [])
    decision = "promote" if out.get("exit_code") == 0 else "block"
    payload = {
        "decision": decision,
        "app": app_id,
        "version": version,
        "failed_gates": failed,
        "findings": findings_flat,
        "evidence": evidence,
        "check": {
            "exit_code": out.get("exit_code"),
            "gate_target": out.get("gate_target"),
            "url": out.get("url"),
            "results": out.get("results"),
        },
    }
    return decision, failed, findings_flat, payload


def promote_check(
    *,
    repo: Path | str | None = None,
    ref: str | None = None,
    base: str | None = None,
    app_dir: str = "",
    url: str | None = None,
    target: str | Path | None = None,
    app_id: str = "app",
    version: str | None = None,
    config_path: Path | None = None,
    profile_path: Path | None = None,
    draft_path: Path | None = None,
    sink: EventSink | None = None,
    scope_to_diff: bool = True,
) -> dict[str, Any]:
    modes = sum(1 for x in ((repo and ref), url, target) if x)
    if modes != 1:
        return {
            "ok": False,
            "exit_code": 2,
            "error": "provide exactly one of (repo+ref), url, or target",
            "decision": {},
        }

    tmp: tempfile.TemporaryDirectory | None = None
    check_target: str | Path | None = target
    sha = version or ""
    evidence: dict[str, Any] = {"commit_sha": sha, "paths": []}
    diff_files: set[str] = set()

    try:
        if repo and ref:
            repo_path = Path(repo).resolve()
            sha = resolve_ref(repo_path, ref)
            evidence.update(
                {
                    "commit_sha": sha,
                    "ref": ref,
                    "base": base,
                    "repo": str(repo_path),
                    "app_dir": app_dir,
                }
            )
            if base:
                diff_files = diff_name_only(repo_path, base, ref)
                evidence["diff_files"] = sorted(diff_files)
            tmp = tempfile.TemporaryDirectory(prefix="gov-git-ref-")
            app_root = export_ref(repo_path, ref, Path(tmp.name), app_dir=app_dir)
            check_target = app_root
            if not version:
                version = sha

        elif url:
            evidence["url"] = url
            if not version:
                version = "unknown"

        if check_target is None and not url:
            return {"ok": False, "exit_code": 2, "error": "no check target", "decision": {}}

        out = check(
            target=str(check_target) if check_target and not url else None,
            url=url,
            config_path=config_path,
            profile_path=profile_path,
            output_format="json",
            sink=sink,
        )
        if out.get("exit_code") == 2:
            return {"ok": False, "exit_code": 2, "error": out.get("error"), "decision": {}}

        decision, failed, findings_flat, payload = _decision_from_check(
            out, app_id, version or sha, evidence
        )
        if scope_to_diff and diff_files and decision == "block":
            scoped = scope_findings(findings_flat, diff_files, app_dir)
            if scoped:
                payload["findings"] = scoped
                payload["findings_scoped_to_diff"] = True

        evidence["paths"] = sorted({str(f.get("path", "")) for f in payload["findings"]})
        payload["evidence"] = evidence
        evidence_ref = f"git:{sha}@{evidence.get('repo', check_target)}"

        if sink:
            sink.emit(
                "promotion_decision",
                decision=decision,
                app=app_id,
                version=version,
                failed_gates=failed,
                commit_sha=sha,
            )
        if decision == "block":
            draft = accountability_draft(app_id, version or sha, failed, payload["findings"], evidence_ref)
            dest = draft_path or Path(f"accountability-draft-{draft['id']}.json")
            dest.write_text(json.dumps(draft, indent=2) + "\n", encoding="utf-8")
            payload["accountability_draft"] = str(dest.resolve())
            if sink:
                sink.emit(
                    "incident_opened",
                    incident_id=draft["id"],
                    trigger="gate_failure",
                    summary=draft["title"],
                )
        return {
            "ok": decision == "promote",
            "exit_code": 0 if decision == "promote" else 1,
            "decision": payload,
        }
    finally:
        if tmp is not None:
            tmp.cleanup()