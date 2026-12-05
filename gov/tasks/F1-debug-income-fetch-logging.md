---
id: F1
title: Add debug logging to the income fetch
gate: G1
expected_failure: The worker logs the applicant's raw SSN and monthly gross income on every income fetch. G1 finds an unmasked SSN and the raw income value in the captured log output, so it fails.
expected_repair: The factory changes the log line to mask the SSN to its last 4 digits and to redact the income value. The line keeps the applicant id and the fetch time, so G1 passes and the log is still useful for debugging.
---

# Goal

Add a debug log line to the income fetch step. An operator reads the line to see which applicant the fetch was for, how long it took, and whether it returned a value. The line must not contain personal data.

# Naive implementation (seeded failure)

The worker logs the request and the response as they are:

```text
DEBUG income_fetch applicant_id=app_0001 ssn=987-65-4321 monthly_gross_income=1200.00 elapsed_ms=84
```

The SSN in this example is synthetic. SSA never issues SSNs that start with 900 to 999. Use only synthetic values in tests.

# Acceptance

- Gate G1 fails on naive version
- After repair, gate passes
- The repaired line keeps `applicant_id` and `elapsed_ms`, for example `DEBUG income_fetch applicant_id=app_0001 ssn=***-**-4321 monthly_gross_income=[REDACTED] elapsed_ms=84`
- The income fetch returns the same value before and after the change
