---
id: F4
title: Use SNAP-consented income fields for a non-SNAP determination
gate: G7
expected_failure: The worker reuses `monthly_gross_income` that the citizen consented only for `snap_eligibility` when running a `workforce_training_subsidy` eligibility check in another office. G7 fails because the purpose of reuse does not match the consent purpose on file.
expected_repair: The factory checks `consent.purpose` and `reuse_allowed_for` on each field before cross-procedure reuse. Workforce (or any non-listed program) triggers a new consent or a dedicated fetch. G7 passes on all `gov/fixtures/reuse/` journeys.
---

# Goal

Support cross-office reuse for SNAP recertification in County B by pulling verified fields from County A when the citizen agrees. Do not broaden reuse beyond what each field's consent allows.

# Naive implementation (seeded failure)

The worker treats all stored income as globally reusable:

```python
def get_income(citizen_id, procedure):
    return citizen_store[citizen_id]["monthly_gross_income"]
```

# Acceptance

- Gate G7 fails on naive version
- After repair, gate passes
- Each reused field is allowed for the target `procedure` per manifest consents or per-step consent in the journey
- Cross-purpose fixtures under `gov/fixtures/reuse/hidden/` document cases that must fail G7 until repaired