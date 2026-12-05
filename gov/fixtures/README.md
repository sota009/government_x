# ClearPath fixtures and rules contracts

Synthetic data only. No real PII.

## Rules file

`gov/rules/snap_fy2026.yaml` holds SNAP FY2026 monthly **gross** income limits
(130% FPL) for the 48 contiguous states + DC. Source URL and retrieval date are
in the file header.

Limit lookup:

- sizes 1–8: `monthly_gross_limits[size]`
- size > 8: `monthly_gross_limits[8] + (size - 8) * each_additional_member`

Gross test (v0): `eligible` iff `monthly_gross_income <= limit`.

## Fixture schema

Each `*.yaml` under `dev/` or `hidden/`:

```yaml
id: string
scenario: string
input:
  household_size: int          # size used for determination (after any change)
  household_size_at_create: int # optional; when set, differs from determination size
  monthly_gross_income: int|null
  consent_decision: granted|declined
expected:
  status: awaiting_consent|verified|eligible|ineligible|declined
  eligible: bool|null          # null when no determination (e.g. declined)
  limit: int|null
  reason: string|null
  rule_citation: string|null
  fetch_performed: bool
  notice_includes_appeal: bool # true when ineligible notice must mention appeal
```

## Validate

```bash
python3 gov/fixtures/validate.py
```

Exits 0 and prints counts when every fixture's expected determination matches
the rules file. Exits non-zero on mismatch or missing fields.

## Reuse journeys

Once-only / cross-office citizen journeys live under `gov/fixtures/reuse/`
(`dev/` and `hidden/`). Validate with:

```bash
python3 gov/fixtures/reuse/validate.py
```
