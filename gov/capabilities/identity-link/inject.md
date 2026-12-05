# Factory inject: identity-link

## Spec

- Declare `capabilities[]` entry `identity-link` and an `identity_link` object per manifest contract.
- Add `resident_token_field` to `data_fields[]` with `pii_class` appropriate for a token.
- Document the mock sign-in UX; state clearly that no real My Number or SSN integration exists.

## Develop

- Implement mock sign-in that hashes or tokenizes the ID before persistence.
- Never write raw 12-digit or SSN-shaped values to logs or audit events.
- Link verified sessions to `resident_token_field` only.

## Review

- Confirm logs contain tokens, not raw national IDs.
- Confirm manifest `identity_link` matches the implemented token field.
