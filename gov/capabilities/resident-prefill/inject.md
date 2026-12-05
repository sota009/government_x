# Factory inject: resident-prefill

## Spec

- Declare `resident-prefill` and `resident_prefill` with shared field names.
- List each shared field in `data_fields[]` with `provenance_required: true` and `reuse_allowed_for` purposes.
- Describe once-only UX: verify once, prefill on later forms.

## Develop

- Read profile only after consent; emit `field_reused` with provenance (source procedure, verified time, verifier).
- Tag processing with consent purpose for each prefill.

## Review

- Sample audit logs for complete provenance on reused profile fields.
- Verify no field use outside granted consent scopes.
