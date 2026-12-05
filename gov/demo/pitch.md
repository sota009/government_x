# ClearPath pitch notes

## Who pays

State SNAP agencies and the vendors that build their eligibility systems, billed as per-verification SaaS.

## Likely judge questions

**1. Why will a state buy this instead of asking for more paystubs?**
Caseworkers need a result in minutes with consent, minimum data, and an audit trail. ClearPath returns a determination plus a plain-language notice. Agencies already pay for eligibility system work. A per-verification fee sits next to that spend.

**2. Is the income data real?**
Not in v0. The connector is synthetic. The product shape is consent scopes, fetch-only-consented-fields, gross income test, notice, and audit. Real payroll rails are out of scope until consent and gates hold.

**3. What stops an agent from shipping a leaky or wrong rule?**
Factory gates on every task. G1 fails on SSN-like strings and raw income in logs. G2 fails hidden eligibility fixtures. G3 fails out-of-scope connector fields. G4 fails missing audit events. Seeded F1 and F2 show red, repair, then green in the monitor.

## Claims to verify before pitching

- [UNVERIFIED] Recent federal changes tie state cost-share to SNAP payment error rates.
- [UNVERIFIED] Exact USDA FY2026 gross monthly income limits by household size. Copy from the official table into `rules/snap_fy2026.yaml` with a source link. The `2888` figure in early drafts is example data only.
- [METRIC: verification_time_minutes] Fill after the live demo timing.
- [METRIC: gate_pass_rate] Fill from factory runs, not from this sample log alone.
