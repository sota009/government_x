# Medicaid fixtures

Each fixture is one JSON file that holds a synthetic applicant and the result gate G2 expects.

```json
{
  "fixture_id": "med_dev_01",
  "visibility": "dev",
  "household_size": 1,
  "monthly_gross_income": 1200.00,
  "expected": { "eligible": true, "limit": 1835.40 }
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `fixture_id` | string | Unique id. Equals the file name without `.json`. |
| `visibility` | `"dev"` or `"hidden"` | Equals the name of the directory that holds the file. |
| `household_size` | integer, 1 to 8 | Key into `monthly_limit` in the rules file. |
| `monthly_gross_income` | number, USD | Applicant income for one month. |
| `expected.eligible` | boolean | `true` when income is at or below the limit. |
| `expected.limit` | number, USD | `monthly_limit[household_size]` from the rules file. |

Workers may read `dev/`. Only the factory reads `hidden/`, when it runs gate G2. Workers must not open, copy, or list `hidden/`.
