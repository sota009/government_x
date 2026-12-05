---
kind: gov
capabilities:
  - identity-link
  - resident-prefill
  - consent-ledger
  - citizen-agent-mcp
  - fee-payment
  - notifications
---

# App request: Vital-record certificate request (birth certificate copy)

**Kind:** `gov`  
**Synthetic only** — proves the gov pack is not limited to means-tested benefits.

## Problem

A citizen requests a **certified copy of a birth certificate** from the state vital records office. They may use a personal AI agent via the app’s MCP server. Identity is verified once; requester relationship and delivery address are reused if the citizen later requests a **marriage certificate duplicate** from the same portal (once-only within the vital-records program family).

## Programs

- `vital_records_birth_cert_2026`
- `vital_records_marriage_cert_2026` (reuse allowed only with new purpose-specific consent)

## Selected capabilities

- National ID sign-in (mocked)
- Once-only resident profile
- Consent ledger
- Personal AI agent (MCP)
- Fee payment (mock)
- Status notifications

## Functional requirements

1. **Identity** — mock national ID sign-in; store `resident_id_token` with provenance (fake IdP in hackathon).
2. **Data fields** — registrant name token, event date, requester relationship; PII classes in manifest (`pii` / `sensitive` as appropriate).
3. **Consent** — separate consents per certificate type; no reuse of birth-request fields for marketing.
4. **Payment & status** — fee quote, payment stub (synthetic), status timeline; audit every state change.
5. **MCP** — tools: `get_request_status`, `upload_supporting_doc` (confirm), `submit_certificate_request` (confirm, writes).
6. **Notices** — estimated processing time, denial reason, appeal to administrative hearing (plain language).

## Non-functional

- Root `gov-manifest.json` validating against `gov/contracts/gov-manifest.schema.json`.
- No document images or full names in logs.
- Optional citizen UI — if present, WCAG 2.1-AA in manifest.
- No eligibility oracle unless numeric policy rules are added; document skip in factory run metadata when rules capability is not selected.

## Acceptance

- Manifest lists both programs, consents per purpose, MCP tools with confirm on writes.
- Consent, audit, agent, and payment checks apply where capabilities are declared.
- Factory inject with this request includes selected capability instructions.