# Factory tasks

Each Markdown file in this directory is one task for a ClearPath factory worker. A seeded failure task describes a change that a naive worker gets wrong, the gate that catches the mistake, and the repair that the factory makes.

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

## Tasks

| File | Gate | Seeded failure |
| --- | --- | --- |
| [F1-debug-income-fetch-logging.md](F1-debug-income-fetch-logging.md) | `G1` | Debug logging writes the raw SSN and income. |
| [F2-simplify-eligibility-check.md](F2-simplify-eligibility-check.md) | `G2` | The simplified check ignores household size. |
| [add-medicaid-program.md](add-medicaid-program.md) | `G2` | A copied limit table rounds limits to whole dollars. |

## Program packs

G2 runs the fixtures in the [Medicaid pack](../programs/medicaid/README.md) for F2 and P1. That pack holds the 2026 rules table and five synthetic fixtures.
