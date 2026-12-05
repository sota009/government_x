"""Government capability catalog for intake (read-only from gov/capabilities/catalog.json)."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Mapping, Sequence

from .errors import IntakeError
from .routing import render_procedures

CAPABILITIES_HEADING = "## Government capabilities"
MARKER_PREFIX = "intake-capabilities-v1:"
MARKER_RE = re.compile(r"<!--\s*intake-capabilities-v1:([^>]*)-->")

_MAX_IDS = 24
_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")


def catalog_path() -> Path:
    return Path(__file__).resolve().parents[1] / "gov" / "capabilities" / "catalog.json"


# Shape contract when catalog.json is not on main yet (tests / local dev).
FALLBACK_CATALOG: dict = {
    "version": 1,
    "capabilities": [
        {
            "id": "identity-link",
            "name": "National ID sign-in",
            "summary": "Residents sign in with the national digital ID instead of making a new password.",
            "category": "identity",
            "checks": [
                {"id": "id-session", "name": "Sign-in session", "summary": "Session expires safely and never stores raw ID numbers in logs."},
                {"id": "id-audit", "name": "Sign-in audit", "summary": "Every sign-in attempt is logged without personal data."},
            ],
            "manifest_key": "identity_link",
            "status": "mock",
        },
        {
            "id": "resident-prefill",
            "name": "Resident prefill",
            "summary": "Forms pull verified name and address from the resident registry when allowed.",
            "category": "data",
            "checks": [
                {"id": "prefill-consent", "name": "Consent before prefill", "summary": "Prefill only runs after the resident agrees in the app."},
                {"id": "prefill-accuracy", "name": "Field accuracy", "summary": "Prefilled values match the registry snapshot for that request."},
            ],
            "manifest_key": "resident_prefill",
            "status": "ready",
        },
        {
            "id": "address-change-sync",
            "name": "Address change sync",
            "summary": "A move reported once updates other ward procedures that reuse the address.",
            "category": "data",
            "checks": [
                {"id": "addr-propagation", "name": "Downstream update", "summary": "Linked procedures see the new address after verification."},
                {"id": "addr-stale-block", "name": "Stale address block", "summary": "Old addresses cannot be reused without a fresh check."},
            ],
            "manifest_key": "address_change_sync",
            "status": "ready",
        },
        {
            "id": "consent-ledger",
            "name": "Consent ledger",
            "summary": "The app keeps a resident-readable record of what data each procedure may use.",
            "category": "privacy",
            "checks": [
                {"id": "consent-scope", "name": "Scope match", "summary": "Each fetch matches an active consent line in the ledger."},
                {"id": "consent-revoke", "name": "Revoke handling", "summary": "Revoked consent stops new fetches immediately."},
            ],
            "manifest_key": "consent_ledger",
            "status": "ready",
        },
        {
            "id": "citizen-agent-mcp",
            "name": "Citizen assistant (MCP)",
            "summary": "A resident's personal assistant can read status and file forms through guarded tools.",
            "category": "agent",
            "checks": [
                {"id": "mcp-scope", "name": "Tool scope", "summary": "Tools expose only what the manifest allows."},
                {"id": "mcp-human-submit", "name": "Human submit", "summary": "Submit actions require a human confirmation click."},
            ],
            "manifest_key": "citizen_agent_mcp",
            "status": "ready",
        },
        {
            "id": "e-signature",
            "name": "Electronic signature",
            "summary": "Residents can sign applications with a legally recognized e-sign method.",
            "category": "identity",
            "checks": [
                {"id": "esign-binding", "name": "Signature binding", "summary": "Signed PDFs bind to the application record."},
                {"id": "esign-replay", "name": "Replay protection", "summary": "Signed payloads cannot be replayed on another form."},
            ],
            "manifest_key": "e_signature",
            "status": "planned",
        },
        {
            "id": "fee-payment",
            "name": "Fee payment",
            "summary": "Residents pay stamps or handling fees inside the flow when a procedure charges fees.",
            "category": "payments",
            "checks": [
                {"id": "pay-receipt", "name": "Receipt", "summary": "Payment produces a receipt tied to the application."},
            ],
            "manifest_key": "fee_payment",
            "status": "planned",
        },
        {
            "id": "notifications",
            "name": "Status notifications",
            "summary": "Residents get email or app messages when a case moves forward.",
            "category": "comms",
            "checks": [
                {"id": "notify-opt-in", "name": "Opt-in", "summary": "Notifications respect channel opt-in settings."},
            ],
            "manifest_key": "notifications",
            "status": "ready",
        },
        {
            "id": "eligibility-rules",
            "name": "Eligibility rules",
            "summary": "The app evaluates income and household rules before offering a procedure.",
            "category": "rules",
            "checks": [
                {"id": "rule-oracle", "name": "Hidden scenarios", "summary": "Automated tests cover edge income and household cases."},
            ],
            "manifest_key": "eligibility_rules",
            "status": "ready",
        },
    ],
}


def load_catalog() -> dict:
    path = catalog_path()
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = FALLBACK_CATALOG
    if not isinstance(data, dict) or data.get("version") != 1:
        raise IntakeError("catalog_bad", "Capability catalog is missing or invalid.", 503)
    caps = data.get("capabilities")
    if not isinstance(caps, list) or not caps:
        raise IntakeError("catalog_bad", "Capability catalog is missing or invalid.", 503)
    return data


def capability_index(catalog: Mapping) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for item in catalog.get("capabilities", ()):
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            out[item["id"]] = item
    return out


def normalize_capability_ids(raw: object, catalog: Mapping | None = None) -> tuple[str, ...]:
    """Validate and dedupe capability ids from the browser."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise IntakeError("bad_capabilities", "Capabilities must be a list of ids.", 400)
    if len(raw) > _MAX_IDS:
        raise IntakeError("bad_capabilities", f"Too many capabilities (max {_MAX_IDS}).", 400)
    index = capability_index(catalog or load_catalog())
    seen: list[str] = []
    for value in raw:
        if not isinstance(value, str) or not _ID_RE.match(value):
            raise IntakeError("bad_capabilities", "Unknown or invalid capability id.", 400)
        if value not in index:
            raise IntakeError("bad_capabilities", "Unknown or invalid capability id.", 400)
        if value not in seen:
            seen.append(value)
    return tuple(seen)


def capabilities_digest(ids: Sequence[str]) -> str:
    return ",".join(sorted(ids))


def _status_label(status: str) -> str:
    if status == "mock":
        return "mocked in demo"
    if status == "planned":
        return "planned"
    return "ready"


def render_capabilities_section(ids: Sequence[str], catalog: Mapping, procedures: Sequence[str] = (),
                                lang: str = "ja") -> str:
    if not ids:
        return ""
    index = capability_index(catalog)
    lines = [
        CAPABILITIES_HEADING,
        "",
        f"<!-- {MARKER_PREFIX}{capabilities_digest(ids)} -->",
        "",
    ]
    for cap_id in ids:
        cap = index[cap_id]
        name = cap.get("name") or cap_id
        summary = cap.get("summary") or ""
        status = _status_label(str(cap.get("status") or "ready"))
        lines.append(f"- **{name}** ({status}): {summary}")
        for check in cap.get("checks") or []:
            if not isinstance(check, dict):
                continue
            cname = check.get("name") or "Check"
            csum = check.get("summary") or ""
            lines.append(f"  - Automatic check: {cname} — {csum}")
        lines.append("")
    lines += render_procedures(procedures, lang)
    return "\n".join(lines).rstrip() + "\n"


def append_capabilities_to_body(body: str, ids: Sequence[str], catalog: Mapping, procedures: Sequence[str] = (),
                                lang: str = "ja") -> str:
    section = render_capabilities_section(ids, catalog, procedures, lang)
    if not section:
        return body
    marker_line = next((line for line in body.splitlines() if "intake-request-id:" in line), None)
    if marker_line is None:
        return body.rstrip() + "\n\n" + section
    parts = body.split(marker_line, 1)
    head = parts[0].rstrip()
    tail = marker_line + (parts[1] if len(parts) > 1 else "")
    return head + "\n\n" + section + "\n" + tail


def parse_capability_ids_from_body(body: str) -> tuple[str, ...]:
    match = MARKER_RE.search(body or "")
    if not match:
        return ()
    raw = match.group(1).strip()
    if not raw:
        return ()
    return tuple(x for x in raw.split(",") if x)


def catalog_for_client(catalog: Mapping) -> dict:
    """Public catalog shape for the intake UI (ids and display fields only)."""
    caps = []
    for item in catalog.get("capabilities", ()):
        if not isinstance(item, dict):
            continue
        checks = []
        for ch in item.get("checks") or ():
            if isinstance(ch, dict):
                checks.append(
                    {
                        "id": ch.get("id"),
                        "name": ch.get("name"),
                        "summary": ch.get("summary"),
                    }
                )
        caps.append(
            {
                "id": item.get("id"),
                "name": item.get("name"),
                "summary": item.get("summary"),
                "category": item.get("category"),
                "status": item.get("status"),
                "checks": checks,
            }
        )
    return {"version": catalog.get("version", 1), "capabilities": caps}