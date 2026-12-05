---
id: P1
title: Add the Medicaid adult expansion program
gate: G2
expected_failure: The worker copies `monthly_limit` into its own program config and rounds each limit to the nearest whole dollar, so 1835.40 becomes 1835. Every Medicaid dev fixture still passes. G2 fails on med_hidden_01, whose income equals the size-1 limit, because the rounded limit marks that applicant ineligible.
expected_repair: The factory deletes the copied table and reads each limit from the rules file unchanged. G2 passes on every dev and hidden fixture.
---

# Goal

Add Medicaid adult expansion as a ClearPath program. Use only `gov/programs/medicaid/rules/medicaid_adult_expansion_2026.yaml` and the fixtures in `gov/programs/medicaid/fixtures/dev/`. Do not change factory pipeline code. If the program cannot be added without a pipeline change, stop and report what is missing.

# Naive implementation (seeded failure)

The worker writes its own copy of the limit table with whole-dollar values:

```yaml
monthly_limit:
  1: 1835
  2: 2489
  3: 3142
  4: 3795
  5: 4448
  6: 5101
  7: 5755
  8: 6408
```

# Acceptance

- Gate G2 fails on naive version
- After repair, gate passes
- The diff changes program data only, and no factory pipeline code
- The rules file is the only source of limits, and no copy of `monthly_limit` exists elsewhere
- The worker never reads `gov/programs/medicaid/fixtures/hidden/`
