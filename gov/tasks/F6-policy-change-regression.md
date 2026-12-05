---
id: F6
title: SYNTHETIC SNAP FY2027 limits policy change breaks eligibility
gate: G2
accountability_gate: G9
expected_failure: Rules still use FY2026 SYNTHETIC gross-income limits after the vendor factory ingests the SYNTHETIC FY2027 table in `gov/accountability/fixtures/f6/snap_fy2027_limits_synthetic.yaml`. Hidden oracle `at_limit` fails (eligible should be true under new limits, app returns false). G2 fails.
expected_repair: Factory patches `gov/rules/` (or program rules pack), reruns G2 and reuse regression. Vendor opens an accountability record (`accountability/*.json`) with trigger policy_change, timeline through verification, remediation for wrong_decision harm, and publishes redacted public/agency views via `gov/accountability/redact.py`.
---

# Goal

Demonstrate vendor-operated factory accountability when a **SYNTHETIC** federal policy change (FY2027 SNAP limits — not real production numbers) causes wrong eligibility until rules are fixed.

# Seeded failure

1. Deploy SYNTHETIC FY2027 limits (see fixture table).
2. Leave determination logic on FY2026 constants.
3. G2 hidden fixture `at_limit` mismatches.

# Acceptance

- G2 fails before repair, passes after rules update.
- G9 passes on generated app with accountability record + clean `published/public` rendering.
- Public dashboard copy contains no case identifiers, no SSN-shaped tokens, and suppresses small counts as `<11` when applicable.

# Fixtures

- `gov/accountability/fixtures/f6/snap_fy2027_limits_synthetic.yaml`
- `gov/accountability/fixtures/f6/affected_households_synthetic.jsonl`