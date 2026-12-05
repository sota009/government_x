# Medicaid fixtures

Same shape as `gov/fixtures/` (SNAP). Each `*.yaml` under `dev/` or `hidden/`:

```yaml
id: string
scenario: string
input:
  household_size: int
  monthly_gross_income: number|null
  consent_decision: granted|declined
expected:
  status: awaiting_consent|verified|eligible|ineligible|declined
  eligible: bool|null
  limit: number|null
  reason: string|null
  rule_citation: string|null
  fetch_performed: bool
  notice_includes_appeal: bool
```

Limits come from `../rules/medicaid_adult_expansion_2026.yaml` (`monthly_limit[household_size]`). Gross test: eligible iff `monthly_gross_income <= limit`.

Workers may read `dev/`. Only the factory reads `hidden/` for gate G2. Workers must not open, copy, or list `hidden/`.
