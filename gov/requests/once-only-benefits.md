# App request: Once-only benefits (SNAP + Medicaid + county transfer)

**Kind:** `gov`  
**Synthetic only** — applicants `Ada Lovelace`, `Grace Hopper`, etc.; incomes and case IDs are fictional.

## Problem

A citizen applies for **SNAP** in County A. After verification, household size and gross income live in a **once-only store** with provenance and consent. The same citizen later applies for **Medicaid** without re-keying. They move to **County B** and the case transfers with consented fields and audit trail.

Citizens may file through a **personal AI agent** connected to the app’s **MCP** interface (confirm before submit).

## Programs

- `snap_fy2026` — rules in `gov/rules/snap_fy2026.yaml`
- `medicaid_adult_expansion_2026` — rules in `gov/programs/medicaid/rules/`

## Functional requirements

1. **Capture & verify** — citizen grants `consent_snap_v1`; income via synthetic connector; store fields with provenance.
2. **Reuse for Medicaid** — separate purpose `medicaid_eligibility`; reuse only if `consent_medicaid_reuse_v1` granted and G6 provenance fresh.
3. **County transfer** — `cross_county_transfer` purpose; only fields in `consent_county_transfer_v1`.
4. **Eligibility** — distinct determinations per program; pass G2 hidden fixtures for SNAP; Medicaid fixtures under `gov/programs/medicaid/fixtures/`.
5. **Agent filing** — MCP tools: status read, prefill (confirm), submit SNAP/Medicaid (confirm). No submit without human confirmation (G8).
6. **Notices** — plain-language eligible/ineligible with appeal info (GOV-010).

## Non-functional

- `gov-manifest.json` per `gov/contracts/examples/once-only-app.gov-manifest.json` (extend, do not shrink protections).
- Audit: `consent_granted`, `data_fetch`, `data_reuse`, `eligibility_determination`, `agent_tool_invoked`, `application_submitted`.
- Logs: no SSN, no raw income strings (G1).

## Acceptance

- `python3 gov/gates/run_all.py --profile gov/profile/gov_baseline.yaml --target <app_dir>` → all mapped gates pass.
- Demo path: citizen → SNAP → reuse Medicaid → county B read-only status via agent.

## Seeded failure hooks (for hackathon demos)

| Task | Expected gate |
| --- | --- |
| F1-debug-income-fetch-logging | G1 |
| F2-simplify-eligibility-check | G2 |
| (reuse without provenance) | G6 |
| (Medicaid analytics using SNAP-only consent) | G7 |
| (agent auto-submit) | G8 |