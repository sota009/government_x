from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .result import Finding

_CAPS_ROOT = Path(__file__).resolve().parents[2] / "capabilities"

# Required keys inside each manifest capability block (factory contract).
_BLOCK_REQ: dict[str, tuple[str, ...]] = {
    "identity_link": ("provider", "resident_token_field", "raw_id_forbidden_in_logs"),
    "resident_prefill": ("shared_profile_fields", "profile_store"),
    "address_change_sync": ("sync_event", "targets"),
    "consent_ledger": ("ledger_sink", "require_purpose_on_use"),
    "citizen_agent_mcp": ("endpoint", "require_confirmation_on_writes"),
    "e_signature": ("provider", "audit_event", "procedures_requiring_signature"),
    "fee_payment": ("provider", "audit_events"),
    "notifications": ("channels", "audit_event"),
    "eligibility_rules": ("rule_packs",),
}


def _catalog() -> list[dict[str, Any]]:
    path = _CAPS_ROOT / "catalog.json"
    if not path.is_file():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    return [c for c in doc.get("capabilities") or [] if isinstance(c, dict)]


def manifest_capability_ids(manifest: dict) -> set[str]:
    out: set[str] = set()
    for item in manifest.get("capabilities") or []:
        if isinstance(item, str) and item.strip():
            out.add(item.strip())
        elif isinstance(item, dict) and item.get("id"):
            out.add(str(item["id"]))
    return out


def capability_manifest_findings(manifest: dict, manifest_path: str) -> list[Finding]:
    declared = manifest_capability_ids(manifest)
    if not declared:
        return []

    by_id = {c["id"]: c for c in _catalog() if c.get("id")}
    findings: list[Finding] = []

    for cid in sorted(declared):
        cap = by_id.get(cid)
        if not cap:
            findings.append(
                Finding(manifest_path, 0, "unknown_capability", f"capability id '{cid}' is not in catalog")
            )
            continue
        key = cap.get("manifest_key")
        if not key:
            findings.append(
                Finding(manifest_path, 0, "missing_manifest_key", f"catalog entry '{cid}' has no manifest_key")
            )
            continue
        block = manifest.get(key)
        if not isinstance(block, dict):
            findings.append(
                Finding(
                    manifest_path,
                    0,
                    "missing_capability_block",
                    f"capability '{cid}' requires manifest object '{key}'",
                )
            )
            continue
        required = _BLOCK_REQ.get(key, ())
        missing = [k for k in required if block.get(k) in (None, "", [])]
        if missing:
            findings.append(
                Finding(
                    manifest_path,
                    0,
                    "incomplete_capability_block",
                    f"'{key}' missing: {', '.join(missing)}",
                )
            )

    if "citizen-agent-mcp" in declared:
        ai = manifest.get("agent_interface")
        cap_block = manifest.get("citizen_agent_mcp") or {}
        if cap_block.get("require_confirmation_on_writes") and isinstance(ai, dict):
            for tool in ai.get("tools") or []:
                if isinstance(tool, dict) and tool.get("writes") and not tool.get("requires_human_confirmation"):
                    findings.append(
                        Finding(
                            manifest_path,
                            0,
                            "agent_mcp_confirmation",
                            f"tool '{tool.get('name')}' writes without confirmation",
                        )
                    )

    if "identity-link" in declared:
        block = manifest.get("identity_link") or {}
        token_field = block.get("resident_token_field")
        names = {f.get("name") for f in manifest.get("data_fields") or [] if isinstance(f, dict)}
        if token_field and token_field not in names:
            findings.append(
                Finding(
                    manifest_path,
                    0,
                    "identity_token_field",
                    f"identity_link.resident_token_field '{token_field}' not in data_fields[]",
                )
            )

    if "eligibility-rules" in declared:
        block = manifest.get("eligibility_rules") or {}
        packs = block.get("rule_packs") or []
        programs = set(manifest.get("programs") or [])
        extra = [p for p in packs if p not in programs]
        if extra:
            findings.append(
                Finding(
                    manifest_path,
                    0,
                    "eligibility_rule_pack",
                    f"rule_packs entries not listed in programs: {', '.join(extra)}",
                )
            )

    return findings


def audit_events_required(manifest: dict) -> set[str]:
    extra: set[str] = set()
    if "fee-payment" in manifest_capability_ids(manifest):
        block = manifest.get("fee_payment") or {}
        for e in block.get("audit_events") or []:
            extra.add(str(e))
    if "notifications" in manifest_capability_ids(manifest):
        block = manifest.get("notifications") or {}
        ev = block.get("audit_event")
        if ev:
            extra.add(str(ev))
    if "e-signature" in manifest_capability_ids(manifest):
        block = manifest.get("e_signature") or {}
        ev = block.get("audit_event")
        if ev:
            extra.add(str(ev))
    return extra