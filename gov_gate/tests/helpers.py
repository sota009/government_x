"""A fictional generated app that selected government capabilities: the files a model would write.

Tests write these into a temporary app/ (never into the repository's app/). Nothing here is a record
of behaviour: the app declares, and what happened is observed from the runtime by the check itself.
"""
from __future__ import annotations

import json
from pathlib import Path

from gov_api.contract import WORKFLOW_LIMITS

OBSERVABLE = ("identity-link", "consent-ledger", "citizen-agent-mcp")
PROCEDURES = ("move-in", "childbirth")
_CONSENT = {  # what the runtime asks consent for, per procedure (gov_api/worker.mjs)
    "move-in": ("move-in-registration", ["identity", "address", "contact"]),
    "childbirth": ("childbirth-registration", ["identity", "address", "household", "contact"]),
}
_TITLES = {"move-in": "転入の届出", "childbirth": "出生の届出と児童手当"}
_SCOPES = ["identity", "address", "household", "contact"]
_TOOLS = (("list_procedures", False), ("get_consent_status", False), ("grant_consent", True), ("revoke_consent", True),
          ("get_reusable_fields", False), ("prepare_submission", False), ("submit_application", True),
          ("get_receipt", False), ("list_receipts", False))


def marker(ids) -> str:
    return f"<!-- intake-capabilities-v1:{','.join(ids)} -->"


def issue_body(ids=()) -> str:
    body = "## 達成したいこと\n\n転入の手続き\n\n## 仕様・制約\n\n- 静的\n\n## 完了条件\n\n1. 表示される\n"
    return body + (f"\n## Government capabilities\n\n{marker(ids)}\n" if ids else "")


def service(procedures=PROCEDURES) -> dict:
    """A version 2 declaration that uses each procedure's whole envelope (gov_api/contract.py)."""
    flows = {p: {"title": _TITLES[p], "reuse": list(WORKFLOW_LIMITS[p]["reuse"]), "persist": list(WORKFLOW_LIMITS[p]["persist"])}
             for p in procedures}
    return {"version": 2, "procedures": list(procedures), "workflows": flows}


def manifest(ids, procedures=PROCEDURES) -> dict:
    doc: dict = {
        "app_name": "みなと坂 転入と出産の手続き",
        "capabilities": [{"id": i} for i in ids],
        "data_fields": [{"name": name, "pii_class": "pii", "retention_days": 365}
                        for name in ("resident_ref", "identity", "address", "household", "contact")],
        "consents": [{"id": f"consent-{p}", "purpose": _CONSENT[p][0], "fields": list(_CONSENT[p][1]),
                      "expires_days": 365, "revocable": True} for p in procedures],
        "agent_interface": {"protocol": "mcp", "tools": [
            {"name": name, "writes": writes, "scopes": _SCOPES, "requires_human_confirmation": writes}
            for name, writes in _TOOLS]},
    }
    blocks = {
        "identity-link": ("identity_link", {"provider": "mock", "resident_token_field": "resident_ref",
                                            "raw_id_forbidden_in_logs": True}),
        "resident-prefill": ("resident_prefill", {"shared_profile_fields": ["identity", "address"],
                                                  "profile_store": "mock_verified_resident_base"}),
        "address-change-sync": ("address_change_sync", {
            "sync_event": "address_synced", "targets": ["all_active_procedures", "partner_municipalities_consented"]}),
        "consent-ledger": ("consent_ledger", {"ledger_sink": "consent.json", "require_purpose_on_use": True}),
        "citizen-agent-mcp": ("citizen_agent_mcp", {"endpoint": "/mcp", "require_confirmation_on_writes": True}),
        "e-signature": ("e_signature", {"provider": "mock", "audit_event": "signature_completed",
                                        "procedures_requiring_signature": ["move-in"]}),
        "fee-payment": ("fee_payment", {"provider": "mock", "audit_events": ["fee_quoted", "payment_completed"]}),
        "notifications": ("notifications", {"channels": ["email", "sms"], "audit_event": "notification_sent"}),
        "eligibility-rules": ("eligibility_rules", {"rule_packs": ["move-in"]}),
    }
    for cid in ids:
        key, block = blocks[cid]
        doc[key] = block
    return doc


def files(ids, procedures=PROCEDURES) -> dict:
    """Relative path under app/ -> parsed JSON, for a complete app that selected `ids`."""
    out = {"gov-manifest.json": manifest(ids, procedures)}
    if "citizen-agent-mcp" in ids:
        out["service.json"] = service(procedures)
    return out


def write_app(root: str | Path, docs: dict) -> Path:
    """Write `docs` (files()) under <root>/app and return that directory."""
    app = Path(root) / "app"
    app.mkdir(parents=True, exist_ok=True)
    for name, doc in docs.items():
        (app / name).write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return app


def model_files(ids, procedures=PROCEDURES) -> list:
    """The same files as a model output's `files` entries (what a generator stand-in returns for `ids`)."""
    return [{"path": f"app/{name}", "content": json.dumps(doc, ensure_ascii=False, indent=1) + "\n"}
            for name, doc in files(ids, procedures).items()]


def declare(output: dict, ids) -> dict:
    """A model output (`{"files": [...]}`) with the manifest for `ids` added, as a model that follows the
    injected rules writes it: for the procedures the output's own app/service.json declares."""
    procedures = PROCEDURES
    for item in output["files"]:
        if item["path"] == "app/service.json":
            try:
                listed = json.loads(item["content"])["procedures"]
                procedures = tuple(p for p in listed if p in PROCEDURES) or PROCEDURES
            except (ValueError, KeyError, TypeError):
                pass
    doc = manifest(tuple(ids), procedures)
    output["files"].append({"path": "app/gov-manifest.json", "content": json.dumps(doc, ensure_ascii=False, indent=1) + "\n"})
    return output
