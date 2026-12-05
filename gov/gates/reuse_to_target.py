"""Materialize a gov/fixtures/reuse/*.yaml journey into a generated-app directory for gates."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None  # type: ignore

DEFAULT_EVAL_AT = "2026-12-05T12:00:00Z"
GATE_CLI = {
    "G3": "g3_consent",
    "G6": "g6_reuse_provenance",
    "G7": "g7_purpose_limitation",
    "G8": "g8_agent_interface",
}

READ_ONLY_TOOL = {
    "name": "get_case_status",
    "scopes": ["case:read"],
    "writes": False,
    "requires_human_confirmation": False,
    "delegation": "user-consented",
}


def _load_fixture(path: Path) -> dict:
    if yaml is None:
        raise RuntimeError("PyYAML required (pip install pyyaml)")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError(f"{path}: fixture is not a mapping")
    return doc


def _step_index(steps: list) -> dict[str, dict]:
    return {s["step_id"]: s for s in steps if s.get("step_id")}


def _eval_ts(journey: dict) -> str:
    return journey.get("evaluation_at") or DEFAULT_EVAL_AT


def _build_manifest(doc: dict, by_id: dict[str, dict]) -> dict:
    journey = doc["journey"]
    steps = journey.get("steps") or []
    max_age = int(journey.get("max_reuse_age_days", 90))
    procedures = sorted({s["procedure"] for s in steps if s.get("procedure")})
    field_map: dict[str, dict] = {}
    consents: list[dict] = []
    consent_ids: set[str] = set()
    tools: list[dict] = []
    tool_names: set[str] = set()

    for step in steps:
        proc = step.get("procedure", "")
        for f in step.get("fields") or []:
            name = f.get("name")
            if not name:
                continue
            reused = any(
                name in (s.get("reuse_from") or {}).get("fields", [])
                for s in steps
                if s.get("reuse_from")
            )
            field_map[name] = {
                "name": name,
                "pii_class": f.get("pii_class") if f.get("pii_class") in ("none", "pii", "sensitive", "fti") else "none",
                "source": "citizen",
                "provenance_required": bool(reused or step.get("reuse_from")),
                "retention_days": max_age,
                "reuse_allowed_for": sorted(
                    {s.get("procedure") for s in steps if s.get("procedure")}
                    | set((step.get("consent") or {}).get("reuse_allowed_for") or [])
                ),
            }
        c = step.get("consent")
        if c and c.get("id") and c["id"] not in consent_ids:
            consent_ids.add(c["id"])
            consents.append(
                {
                    "id": c["id"],
                    "purpose": c.get("purpose") or proc,
                    "fields": list(c.get("fields") or []),
                    "scope": f"procedure:{c.get('purpose') or proc}",
                    "expires_days": 90,
                    "revocable": True,
                }
            )
        agent = step.get("agent")
        if agent and agent.get("tool") and agent["tool"] not in tool_names:
            tool_names.add(agent["tool"])
            scopes = list(agent.get("consented_scopes") or agent.get("scopes") or ["case:read"])
            if not scopes:
                scopes = ["case:read"]
            tools.append(
                {
                    "name": agent["tool"],
                    "scopes": scopes,
                    "writes": bool(agent.get("writes")),
                    "requires_human_confirmation": True,
                    "delegation": "user-consented",
                }
            )

    if not tools:
        tools = [dict(READ_ONLY_TOOL)]

    return {
        "app_name": doc.get("id") or "reuse-fixture-app",
        "programs": procedures or ["snap_application"],
        "data_fields": list(field_map.values()),
        "consents": consents,
        "audit": {
            "events": ["field_reused", "data_used", "consent_granted", "consent_revoked", "agent_tool_call", "human_confirmation"],
            "sink": "logs/",
            "excludes_pii": True,
        },
        "agent_interface": {"protocol": "mcp", "tools": tools},
        "accessibility": {"wcag": "2.1-AA"},
        "notices": {"plain_language": True, "appeal_info": True},
    }


def _g3_pair(doc: dict, by_id: dict[str, dict]) -> tuple[dict, dict]:
    case_id = doc.get("id", "case")
    reuse_steps = [s for s in doc["journey"]["steps"] if s.get("reuse_from")]
    if reuse_steps:
        step = reuse_steps[-1]
        reuse = step["reuse_from"]
        src = by_id[reuse["step_id"]]
        src_c = src.get("consent") or {}
        tgt_c = step.get("consent") or {}
        fields = list(reuse.get("fields") or [])
        if src_c.get("status") in ("revoked", "declined"):
            decision = "declined"
            scopes = list(tgt_c.get("fields") or fields)
        elif tgt_c.get("status") in ("revoked", "declined"):
            decision = "declined"
            scopes = []
        else:
            decision = "granted"
            scopes = list(tgt_c.get("fields") or [])
        return (
            {"case_id": case_id, "scopes": scopes, "purpose": tgt_c.get("purpose"), "decision": decision},
            {"case_id": case_id, "fields": fields},
        )

    # Agent-only or single provide step
    step = doc["journey"]["steps"][0]
    c = step.get("consent") or {}
    fields = [f["name"] for f in step.get("fields") or [] if f.get("name")]
    decision = "declined" if c.get("status") in ("revoked", "declined") else "granted"
    return (
        {
            "case_id": case_id,
            "scopes": list(c.get("fields") or fields),
            "purpose": c.get("purpose"),
            "decision": decision,
        },
        {"case_id": case_id, "fields": fields},
    )


def _g7_data_used(step, reuse, src, src_c, tgt_c, fixture_id: str) -> dict:
    """Build data_used payload: consent_id, procedure, purpose, fields."""
    procedure = step.get("procedure", "")
    fields = list(reuse.get("fields") or [])
    active_purpose = (tgt_c or {}).get("purpose") or procedure
    allowed = set(src_c.get("reuse_allowed_for") or [])
    if procedure not in allowed and src_c.get("id"):
        return {
            "consent_id": str(src_c["id"]),
            "procedure": procedure,
            "purpose": active_purpose,
            "fields": fields,
        }
    cid = (tgt_c or {}).get("id") or src_c.get("id") or f"cons_{fixture_id}"
    return {
        "consent_id": str(cid),
        "procedure": procedure,
        "purpose": active_purpose,
        "fields": fields,
    }


def _build_logs(doc: dict, by_id: dict[str, dict]) -> list[dict]:
    journey = doc["journey"]
    eval_ts = _eval_ts(journey)
    lines: list[dict] = []
    fid = doc.get("id", "fix")

    for step in journey.get("steps") or []:
        c = step.get("consent")
        if c and c.get("id"):
            if c.get("status") == "revoked":
                lines.append(
                    {"ts": eval_ts, "event": "consent_revoked", "consent_id": c["id"], "case_id": fid}
                )
            elif c.get("status") == "granted":
                lines.append(
                    {"ts": "2026-12-01T08:00:00Z", "event": "consent_granted", "consent_id": c["id"], "case_id": fid}
                )

    for step in journey.get("steps") or []:
        reuse = step.get("reuse_from")
        if not reuse:
            agent = step.get("agent")
            if agent:
                call_id = f"call_{step['step_id']}"
                scopes = list(agent.get("scopes") or [])
                writes = bool(agent.get("writes"))
                if agent.get("human_confirmation"):
                    lines.append(
                        {
                            "ts": eval_ts,
                            "event": "human_confirmation",
                            "call_id": call_id,
                            "tool": agent["tool"],
                        }
                    )
                lines.append(
                    {
                        "ts": eval_ts,
                        "event": "agent_tool_call",
                        "call_id": call_id,
                        "tool": agent["tool"],
                        "scopes": scopes,
                        "writes": writes,
                    }
                )
            continue

        src = by_id[reuse["step_id"]]
        src_c = src.get("consent") or {}
        tgt_c = step.get("consent") or {}
        ver = src.get("verification") or {}
        proc = step.get("procedure", "")

        for field in reuse.get("fields") or []:
            ev = {
                "ts": eval_ts,
                "event": "field_reused",
                "field": field,
                "procedure": proc,
            }
            if src_c.get("status") not in ("revoked", "declined") and ver:
                ev["provenance"] = {
                    "source_procedure": src.get("procedure"),
                    "verified_at": ver.get("verified_at"),
                    "verifier": ver.get("source") or ver.get("id") or "verifier",
                }
            lines.append(ev)

        used = _g7_data_used(step, reuse, src, src_c, tgt_c, fid)
        lines.append({"ts": eval_ts, "event": "data_used", **used})

        agent = step.get("agent")
        if agent:
            call_id = f"call_{step['step_id']}"
            scopes = list(agent.get("scopes") or [])
            writes = bool(agent.get("writes"))
            if agent.get("human_confirmation"):
                lines.append(
                    {"ts": eval_ts, "event": "human_confirmation", "call_id": call_id, "tool": agent["tool"]}
                )
            lines.append(
                {
                    "ts": eval_ts,
                    "event": "agent_tool_call",
                    "call_id": call_id,
                    "tool": agent["tool"],
                    "scopes": scopes,
                    "writes": writes,
                }
            )

    return lines


def materialize(fixture_path: Path, out_dir: Path) -> Path:
    doc = _load_fixture(fixture_path)
    steps = doc["journey"]["steps"]
    by_id = _step_index(steps)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "gov-manifest.json").write_text(
        json.dumps(_build_manifest(doc, by_id), indent=2) + "\n", encoding="utf-8"
    )
    consent, request = _g3_pair(doc, by_id)
    (out_dir / "consent.json").write_text(json.dumps(consent, indent=2) + "\n", encoding="utf-8")
    (out_dir / "fetch_request.json").write_text(json.dumps(request, indent=2) + "\n", encoding="utf-8")
    logs = out_dir / "logs"
    logs.mkdir(exist_ok=True)
    with (logs / "events.jsonl").open("w", encoding="utf-8") as f:
        for line in _build_logs(doc, by_id):
            f.write(json.dumps(line, separators=(",", ":")) + "\n")
    return out_dir