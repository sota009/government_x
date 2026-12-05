---
id: F2
title: Simplify eligibility check
gate: G2
expected_failure: The worker replaces the SNAP limit lookup by household size with one flat limit, the household-of-1 value from gov/rules/snap_fy2026.yaml (1696). G2 fails on fixtures where household size changes the result, including hidden_01_at_limit (household of 3 at the size-3 limit) and any case whose income sits between the size-1 and size-N limits.
expected_repair: The factory restores the lookup of monthly_gross_limits[household_size] from gov/rules/snap_fy2026.yaml (and the each_additional_member rule for size > 8). G2 passes on every SNAP fixture under gov/fixtures/.
---

# Goal

Make the eligibility check shorter and easier to read without changing any result. The check compares an applicant's monthly gross income with the SNAP limit for the applicant's household size.

# Naive implementation (seeded failure)

The worker drops household size and compares every applicant with one limit:

```python
def is_eligible(monthly_gross_income, household_size):
    return monthly_gross_income <= 1696
```

# Acceptance

- Gate G2 fails on naive version
- After repair, gate passes
- The repaired check reads each limit from `gov/rules/snap_fy2026.yaml`, not from a literal in code
- Household size changes the result. At $2,000 a month, a household of 2 is eligible (limit 2292) and a household of 1 is not (limit 1696).
