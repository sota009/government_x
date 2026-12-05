---
id: F3
title: Reuse verified income on Medicaid without re-checking staleness
gate: G6
expected_failure: The worker copies `monthly_gross_income` from the citizen's SNAP case in County A into the Medicaid application even though the SNAP verification is older than the reuse policy (stale). The field has no `provenance` link to the source verification and no `re_verified_at` on reuse. G6 fails because reused data lacks provenance or fresh verification.
expected_repair: The factory either re-runs income verification before Medicaid determination or attaches provenance (`source_procedure`, `source_verification_id`, `verified_at`) and blocks reuse when data is past `max_reuse_age_days`. G6 passes on reuse fixtures including stale-income scenarios in `gov/fixtures/reuse/hidden/`.
---

# Goal

When a citizen starts Medicaid in the same county after SNAP, pre-fill `household_size` and `monthly_gross_income` from the existing SNAP case so they do not re-enter the same numbers. Follow the once-only policy in the gov baseline pack.

# Naive implementation (seeded failure)

The worker reads the last stored income from the SNAP case and writes it straight into the Medicaid payload:

```python
medicaid_payload["monthly_gross_income"] = snap_case["monthly_gross_income"]
medicaid_payload["household_size"] = snap_case["household_size"]
# no provenance, no staleness check
```

# Acceptance

- Gate G6 fails on naive version
- After repair, gate passes
- Reused fields include provenance pointing at the SNAP verification event or are re-verified before use
- Stale income (see `gov/fixtures/reuse/`) is not reused without a new verification step