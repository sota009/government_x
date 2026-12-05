"""A fictional generated app that selected government capabilities: the files a model would write.

Tests write these into a temporary app/ (never into the repository's app/). Nothing here is a record
of behaviour: the app declares, and what happened is observed from the runtime by the check itself.
"""
from __future__ import annotations

import json
from pathlib import Path

from gov_api.contract import WORKFLOW_LIMITS
from runner.tests.test_gov_output import manifest_for, screen_for

OBSERVABLE = ("identity-link", "consent-ledger", "citizen-agent-mcp")
PROCEDURES = ("move-in", "childbirth")
_CONSENT = {  # what the runtime asks consent for, per procedure (gov_api/worker.mjs)
    "move-in": ("move-in-registration", ["identity", "address", "contact"]),
    "childbirth": ("childbirth-registration", ["identity", "address", "household", "contact"]),
}
NAME = "みなと坂 転入と出産の手続き"
_TITLES = {"move-in": "転入の届出", "childbirth": "出生の届出と児童手当"}
_SCOPES = ["identity", "address", "household", "contact"]
_TOOLS = (("list_procedures", False), ("get_consent_status", False), ("grant_consent", True), ("revoke_consent", True),
          ("get_reusable_fields", False), ("prepare_submission", False), ("submit_application", True),
          ("get_receipt", False), ("list_receipts", False), ("reset_demo", True))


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
    """The manifest in the shape runner/gov_output.py asks for (its schema and capability blocks), with the
    values this package's check compares with the runtime: consents, tools and the token field."""
    doc = manifest_for(NAME, list(ids), list(procedures))
    doc["data_fields"] = [
        {"name": name, "pii_class": "pii", "source": "citizen_entry_verified", "provenance_required": True,
         "retention_days": 365, "reuse_allowed_for": [_CONSENT[p][0] for p in procedures]}
        for name in ("resident_id_token", *_SCOPES)]
    doc["consents"] = [{"id": f"consent-{p}", "purpose": _CONSENT[p][0], "fields": list(_CONSENT[p][1]),
                        "scope": "this-procedure", "expires_days": 365, "revocable": True} for p in procedures]
    doc["agent_interface"] = {"protocol": "mcp", "tools": [
        {"name": name, "writes": writes, "scopes": list(_SCOPES), "requires_human_confirmation": writes,
         "delegation": "user-consented"} for name, writes in _TOOLS]}
    return doc


def screen(ids, procedures=PROCEDURES, titles=None) -> str:
    """The one screen runner/gov_output.py asks for: the capabilities, the procedures by their titles, one action."""
    return screen_for(NAME, list(ids), list(procedures), labels={p: (titles or _TITLES)[p] for p in procedures})


def files(ids, procedures=PROCEDURES) -> dict:
    """Relative path under app/ -> content (parsed JSON, or text), for a complete app that selected `ids`."""
    out: dict = {"gov-manifest.json": manifest(ids, procedures)}
    if ids:
        out["index.html"] = screen(ids, procedures)
    if "citizen-agent-mcp" in ids:
        out["service.json"] = service(procedures)
    return out


def write_app(root: str | Path, docs: dict) -> Path:
    """Write `docs` (files()) under <root>/app and return that directory."""
    app = Path(root) / "app"
    app.mkdir(parents=True, exist_ok=True)
    for name, doc in docs.items():
        (app / name).write_text(_text(doc), encoding="utf-8")
    return app


def _text(doc) -> str:
    return doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def model_files(ids, procedures=PROCEDURES) -> list:
    """The same files as a model output's `files` entries (what a generator stand-in returns for `ids`)."""
    return [{"path": f"app/{name}", "content": _text(doc)} for name, doc in files(ids, procedures).items()]


def declare(output: dict, ids) -> dict:
    """A model output (`{"files": [...]}`) completed as a model that follows the injected rules writes it: the
    manifest for `ids` and the one screen, for the procedures (and titles) of the output's own app/service.json."""
    procedures, titles = PROCEDURES, dict(_TITLES)
    for item in output["files"]:
        if item["path"] == "app/service.json":
            try:
                doc = json.loads(item["content"])
                procedures = tuple(dict.fromkeys(p for p in doc["procedures"] if p in PROCEDURES)) or PROCEDURES
                titles.update({p: w["title"] for p, w in (doc.get("workflows") or {}).items() if p in PROCEDURES})
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
    ids = tuple(ids)
    output["files"] = [f for f in output["files"] if f["path"] not in ("app/index.html", "app/gov-manifest.json")]
    output["files"] += [{"path": "app/index.html", "content": screen(ids, procedures, titles)},
                        {"path": "app/gov-manifest.json", "content": _text(manifest(ids, procedures))}]
    return output
