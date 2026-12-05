---
id: F7
title: Public accountability report leaks identifiers and skips remediation
gate: G9
expected_failure: Vendor publishes `accountability/published/public/*.json` containing a raw case id (`case_c_00991`), a citizen name, an SSN-shaped fragment, and a small affected count (`3`) without suppression. Record status stays `investigating` without verification gates passed, regression rerun, or remediation for `wrong_decision` harm.
expected_repair: Run `python3 gov/accountability/redact.py --audience public --in record.json --out published/public/record.json`, ensure verification block shows gates passed with regression rerun, remediation notices + appeal flags, and timeline through resolution before publish.
---

# Goal

Catch accountability publishing mistakes before agency citizens or contracting staff see them.

# Seeded failure

```text
Case case_c_00991 ... Ada Lovelace ... 900-12-3456 ... "affected_cases_count": 3
```

# Acceptance

- G9 fails on naive publish (F7 sample under `gov/gates/testdata/g9/bad/`).
- After repair, G9 passes and `redact.py` output for `public` has no SSN/name/case id patterns and uses `<11` for small counts when configured.