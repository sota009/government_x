# Factory tasks

Each Markdown file in this directory is one task for a ClearPath factory worker. A seeded failure task describes a change that a naive worker gets wrong, the gate that catches the mistake, and the repair that the factory makes.

Main had no task format when this pack landed. This README is the contract. SNAP rules and fixtures live under `gov/rules/` and `gov/fixtures/` (sibling pack on `gov-pack`). The Medicaid reproducibility pack lives under `gov/programs/medicaid/`.

## Task file format

A task file starts with YAML frontmatter that has these fields:

| Field | Meaning |
| --- | --- |
| `id` | Unique task id. `F<n>` is a seeded failure task. `P<n>` adds a program. |
| `title` | Short title in the imperative. |
| `gate` | The gate that fails on the naive version and passes after repair. |
| `expected_failure` | What the naive worker writes, and why the gate fails. |
| `expected_repair` | What the factory repair changes, so that the gate passes. |

The body has three sections, in this order:

1. `# Goal` is one paragraph that says what the task asks for.
2. `# Naive implementation (seeded failure)` shows what the broken worker writes.
3. `# Acceptance` is a list of checks. The first two are always "Gate `<gate>` fails on naive version" and "After repair, gate passes".

The factory gives a worker only the `# Goal` section. The frontmatter and the other two sections are for the factory.

## Gates

| Gate | Name | Fails when |
| --- | --- | --- |
| `G1` | PII leak | Captured log output has an unmasked SSN, with or without hyphens, or a raw income value from the test input. |
| `G2` | Eligibility oracle | For any fixture, dev or hidden, the program result differs from `expected.eligible` or `expected.limit`. |
| `G3` | Consent scope | A fetch or reuse uses fields outside granted consent scopes, or after consent was revoked. |
| `G4` | Audit completeness | Required audit events are missing or incomplete; audit lines must not leak PII (also runs G1 patterns). |
| `G5` | Accessibility | Optional WCAG checks on generated UI (when enabled in profile). |
| `G6` | Reuse provenance | Cross-procedure reuse lacks provenance, uses stale/unverified data without re-verification, or ignores `max_reuse_age_days`. |
| `G7` | Purpose limitation | Data consented for procedure A is reused for procedure B when consent does not allow that purpose/program. |
| `G8` | Agent interface | MCP tools that write lack `requires_human_confirmation`, exceed consented scopes, or omit user-consented delegation. |

## Tasks

| File | Gate | Seeded failure | Oracle |
| --- | --- | --- | --- |
| [F1-debug-income-fetch-logging.md](F1-debug-income-fetch-logging.md) | `G1` | Debug logging writes the raw SSN and income. | log scan |
| [F2-simplify-eligibility-check.md](F2-simplify-eligibility-check.md) | `G2` | The simplified check ignores household size. | `gov/fixtures/` + `gov/rules/snap_fy2026.yaml` |
| [F3-reuse-without-reverification.md](F3-reuse-without-reverification.md) | `G6` | Stale SNAP income copied into Medicaid with no provenance or re-verify. | `gov/fixtures/reuse/` |
| [F4-cross-purpose-reuse.md](F4-cross-purpose-reuse.md) | `G7` | SNAP-consented income reused for a workforce program. | `gov/fixtures/reuse/` |
| [F5-agent-submits-without-confirmation.md](F5-agent-submits-without-confirmation.md) | `G8` | MCP submit tool writes without human confirmation. | `gov/fixtures/reuse/` |
| [add-medicaid-program.md](add-medicaid-program.md) | `G2` | A copied limit table rounds limits to whole dollars. | [Medicaid pack](../programs/medicaid/README.md) |

## Program packs

F2 uses the SNAP fixtures already on this branch. P1 uses only the [Medicaid pack](../programs/medicaid/README.md) rules file and fixtures, with no factory pipeline code change.
