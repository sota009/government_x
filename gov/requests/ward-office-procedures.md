---
kind: gov
capabilities:
  - identity-link
  - resident-prefill
  - address-change-sync
  - consent-ledger
  - citizen-agent-mcp
  - e-signature
  - notifications
---

# App request: Ward office procedures (flagship)

**Kind:** `gov`  
**Synthetic only** — residents use fictional names and mocked national IDs; no real My Number, SSN, or municipal integrations.

## Problem

Today residents handwrite name, date of birth, and address on paper at the ward counter, wait in line, and repeat the same information for every procedure. After moving to another city, they start over.

The factory should generate a ward-office app where verified resident data lives on a **mock shared resident base** tied to a mocked national ID, forms **prefill** with consent and provenance, data **reuses** across procedures and municipalities, and a **personal AI agent** can file from anywhere via MCP with resident confirmation before any write.

## Programs (examples)

- `ward_resident_registration_2026` — initial resident record at the ward
- `ward_address_update_2026` — change registered address and sync to consented procedures
- `ward_child_school_notice_2026` — school notification procedure using prefilled household data
- `ward_certified_copy_request_2026` — administrative certificate copy (fee may apply in other variants)

## Selected capabilities

This request selects factory capabilities (not app code here):

- National ID sign-in (mocked)
- Once-only resident profile
- Move once, update every procedure
- Consent ledger
- Personal AI agent (MCP)
- Electronic signature (mock)
- Status notifications

## Functional requirements

1. **Mock national ID sign-in** — verify once; store only `resident_id_token` from the manifest contract, never raw ID in logs.
2. **Shared profile** — legal name, date of birth, registered address verified once; prefill later procedures when consent is granted.
3. **Address sync** — one address update propagates to active procedures and partner municipalities the resident consented to.
4. **Consent** — separate purposes per procedure family; revocable; ledger enforced before fetch and reuse.
5. **Agent filing** — MCP tools for status, prefill preview (confirm), procedure submit (confirm); no write without resident confirmation.
6. **E-sign** — mocked signature step on procedures that require a declaration.
7. **Notifications** — plain-language status updates on declared channels.
8. **Notices** — plain-language outcomes; appeal information where a decision can be adverse.

## Non-functional

- Root `gov-manifest.json` validating against `gov/contracts/gov-manifest.schema.json`.
- Example contract shape: `gov/contracts/examples/ward-office-app.gov-manifest.json`.
- Audit events include at minimum: consent, data fetch/reuse, address sync, agent tool use, signature completion, notification sent, application submitted.
- Logs exclude raw national IDs, full addresses in notification bodies, and signature images.

## Acceptance

- Factory inject with this request file includes capability instructions for spec, develop, and review stages.
- A generated app declares selected capabilities and passes automated checks for identity, prefill, consent, agent MCP, and notifications.
- Demo story: resident registers once → prefills school notice → updates address with sync → agent checks status with confirmation on submit.

## Unverified

- Real-world legal basis for cross-municipality address sharing in Japan or the U.S. is **not** asserted here (`unverified: true` for production policy).