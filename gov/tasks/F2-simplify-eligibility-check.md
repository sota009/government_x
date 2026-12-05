---
id: F2
title: Simplify eligibility check
gate: G2
expected_failure: The worker replaces the limit lookup by household size with one flat limit, the household-of-1 value. G2 fails on med_dev_03, a household of 2 whose income is above the size-1 limit and below the size-2 limit.
expected_repair: The factory restores the lookup of `monthly_limit[household_size]` from the program rules file. G2 passes on every dev and hidden fixture.
---

# Goal

Make the eligibility check shorter and easier to read without changing any result. The check compares an applicant's monthly gross income with the program limit for the applicant's household size.

# Naive implementation (seeded failure)

The worker drops household size and compares every applicant with one limit:

```python
def is_eligible(monthly_gross_income, household_size):
    return monthly_gross_income <= 1835.40
```

# Acceptance

- Gate G2 fails on naive version
- After repair, gate passes
- The repaired check reads each limit from `gov/programs/medicaid/rules/medicaid_adult_expansion_2026.yaml`, not from a literal in code
- Household size changes the result. At $2,100.00 a month, a household of 2 is eligible and a household of 1 is not.
