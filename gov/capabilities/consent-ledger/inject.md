# Factory inject: consent-ledger

## Spec

- Declare `consent-ledger` and full `consents[]` per procedure purpose.
- Map `consent_ledger.ledger_sink` to where consent state is stored.

## Develop

- Enforce field ⊆ consent before fetch/reuse.
- Tag each `data_used` event with consent purpose id.

## Review

- Cross-check fetch requests against active consents.
- Confirm no analytics purpose uses eligibility-only consent.
