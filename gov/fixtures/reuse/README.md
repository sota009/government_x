# Once-only reuse journey fixtures

Synthetic citizen journeys for multi-procedure reuse (SNAP, Medicaid, cross-county, agent filing).
No real PII. SSN-like values use the 900-999 range only.

## Layout

- `dev/` — journeys a factory worker may see while building; correct apps should match `expected_gates`.
- `hidden/` — held-out journeys for gate oracles (staleness, revoked consent, cross-purpose, unsafe agent).

## Fixture schema

```yaml
id: string
scenario: string
journey:
  citizen_id: string
  max_reuse_age_days: int
  steps:
    - step_id: string
      procedure: snap_application|medicaid_application|snap_recertification|workforce_training_subsidy
      jurisdiction: { county: string, state: string }
      fields:
        - name: string
          value: int|string
          pii_class: none|pii|sensitive
      verification:  # optional on provide steps
        id: string
        verified_at: ISO-8601
        source: string
        status: verified|stale|unverified
      consent:  # optional
        id: string
        status: granted|revoked|declined
        purpose: string
        fields: [string]
        reuse_allowed_for: [procedure names]
      reuse_from:  # optional
        step_id: string
        fields: [string]
        re_verified: bool
      agent:  # optional
        tool: string
        writes: bool
        human_confirmation: bool
        scopes: [string]
        consented_scopes: [string]
expected_gates:
  G3: pass|fail
  G6: pass|fail
  G7: pass|fail
  G8: pass|fail|skip
```

## Validate

```bash
python3 gov/fixtures/reuse/validate.py
```

Checks schema, gate ids (G1–G8), and that `expected_gates` match the pack oracle rules
(consent scope, provenance/staleness, purpose limitation, agent confirmation).