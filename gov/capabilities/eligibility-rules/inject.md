# Factory inject: eligibility-rules

## Spec

- Declare `eligibility-rules` only when the app includes rules-driven programs.
- List `rule_packs` that match `programs[]` entries.
- Point to rule file paths under `gov/rules/` or app-local copies.

## Develop

- Implement determination using the published rules; run against hidden fixtures in CI.

## Review

- Oracle tests pass for each listed rule pack.
- Ineligible flows show plain-language appeal info when `notices.appeal_info` is true.
