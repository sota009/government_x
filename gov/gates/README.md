# Factory gates G1 to G9

Stdlib-only Python package (G5 a11y optional / not shipped here). Each gate reads a target, prints one JSON line, and exits 0 on pass or 1 on fail. All sample data under `testdata/` is synthetic.

## Run a gate

Run from `gov/gates/`, or install with `pip install -e gov/gates` to get a `gate` command.

```sh
python3 -m gate <name> --target <path-or-url> [--fixtures DIR] [--determine-cmd CMD]
```

| Name | What it checks | Target |
| --- | --- | --- |
| `g1_pii` | PII patterns in text files | A file, a directory, or an `http(s)://` URL |
| `g2_oracle` | A determine command against eligibility fixtures | Directory the command runs in |
| `g3_consent` | Requested fields against the consent record | Directory with the consent files |
| `g4_audit` | Every fetch and determination has an audit event | Directory, or one audit `.jsonl` file |
| `g6_reuse_provenance` | Reused fields carry fresh provenance per manifest | App dir with `gov-manifest.json` and `logs/*.jsonl` |
| `g7_purpose_limitation` | `data_used` matches consent purpose and lifetime | Same |
| `g8_agent_interface` | MCP manifest + human confirmation on agent writes | Same |
| `g9_accountability` | Incident records + redacted public/agency publish views | App dir with `accountability/*.json` |

Run all gates from a profile (JSONL `gate_result` events):

```sh
python3 gov/gates/run_all.py --profile gov/profile/gov_baseline.yaml --target <app_dir>
```

`run_all.py` reads `requirements[].gate` from `gov/profile/gov_baseline.yaml` (PyYAML optional; regex fallback).

G7 expects each `data_used` log line to include `purpose` matching `consents[].purpose` in the manifest (procedure is optional context).

Reuse journey integration: `python3 gov/gates/check_reuse_integration.py` materializes `gov/fixtures/reuse/*.yaml` and checks G3/G6/G7/G8.

Run all good and bad samples. The script exits 0 only when every check behaves as expected.

```sh
gov/gates/run_tests.sh
```

## Output contract

Stdout is exactly one line:

```json
{"gate":"g1_pii","pass":false,"findings":[{"path":"app.log","line":2,"kind":"ssn","detail":"masked match: 1*********9"}],"ts":"2026-12-05T04:00:00Z"}
```

- `pass` is true when `findings` is empty.
- `line` is 1-based. `line` is 0 when the finding applies to a whole file or a whole JSON document.
- The exit code is 0 on pass and 1 on fail. An argument error from `argparse` exits 2.
- A gate that cannot evaluate its input fails. A missing target gives `bad_target`. An exception inside a gate gives `gate_error`.

## G1 PII leak (`g1_pii`)

G1 scans every text line under the target. It skips binary files and the `.git`, `__pycache__`, `node_modules`, and `.venv` directories.

| Kind | Pattern |
| --- | --- |
| `ssn` | `\b\d{3}-\d{2}-\d{4}\b` |
| `ssn_9digit` | The word `ssn`, then 9 digits within 20 characters |
| `synthetic_name` | A name from `SYNTHETIC_NAMES`, case-insensitive |
| `raw_income` | `income`, `gross`, `salary`, or `wage`, then an amount of 3 or more digits within 40 characters |

`SYNTHETIC_NAMES` in `gate/g1_pii.py` is `Ada Lovelace`, `Grace Hopper`, `Alan Turing`, and `Katherine Johnson`. Synthetic test applicants must use these names so that a leak is detectable.

A `raw_income` amount does not match when it is glued to an identifier, such as `c_001`, or is part of a date or time, such as `2026-12-05`. Finding details mask the match, so the gate output does not repeat the PII.

## G2 eligibility oracle (`g2_oracle`)

G2 runs `--determine-cmd` once per fixture and compares the result to `expected.eligible`.

Fixtures come from `--fixtures`. With no `--fixtures`, G2 reads `<target>/gov/fixtures/hidden`. G2 reads every `*.json` file as one fixture and every `*.jsonl` line as one fixture, in all subdirectories.

```json
{"id":"at_limit","input":{"household_size":3,"monthly_gross_income":2888},"expected":{"eligible":true}}
```

The determine command contract:

1. G2 writes the fixture's `input` object to a temporary JSON file. The command never sees `expected`.
2. G2 runs `CMD <temp-file-path>` through the shell, with `--target` as the working directory and a 30 second timeout.
3. The command prints one JSON object with a boolean `eligible` and exits 0. Other keys are ignored.

Findings are `mismatch`, `determine_error` (nonzero exit, bad JSON, no boolean `eligible`, or timeout), `bad_fixture`, and `no_fixtures`. An empty fixture set fails, because zero cases prove nothing.

The samples share `testdata/g2/fixtures/`. `testdata/g2/good/determine.py` applies `income <= limit`. `testdata/g2/bad/determine.py` applies `income < limit` and fails the `at_limit` case.

## G3 consent scope (`g3_consent`)

The target directory holds `consent.json` and one request file. G3 reads `requested_fields.json` first, then `fetch_request.json`.

```json
{"case_id":"c_001","scopes":["monthly_gross_income","household_size"],"purpose":"snap_eligibility","decision":"granted"}
```

```json
{"case_id":"c_001","fields":["monthly_gross_income","household_size"]}
```

| Condition | Kind |
| --- | --- |
| `decision` is `granted` and a field is not in `scopes` | `out_of_scope` |
| `decision` is `declined` and any field is requested | `declined_fetch` |
| `decision` is any other value | `bad_decision` |
| `case_id` differs between the two files | `case_mismatch` |
| `consent.json` is missing | `missing_consent` |
| Both request files are missing | `missing_request` |

## G4 audit completeness (`g4_audit`)

With a directory target, every `*.jsonl` file except `actions.jsonl` and `ops.jsonl` is an audit log. With a file target, that file is the audit log. G4 looks for `actions.jsonl` and `ops.jsonl` in the same directory.

An audit event is one JSON object per line. It needs non-empty `ts`, `actor`, `event`, `case_id`, and `result`.

```json
{"ts":"2026-12-05T04:00:01Z","actor":"svc:income-connector","event":"income_fetch","case_id":"c_001","result":"ok"}
```

An action is one JSON object per line. Each action needs its own complete audit event for the same `case_id`.

```json
{"op":"income_fetch","case_id":"c_001"}
{"op":"determination","case_id":"c_001"}
```

| `op` | Accepted `event` values |
| --- | --- |
| `income_fetch` | `income_fetch` |
| `determination` | `determination`, `eligible_check` |

One audit event satisfies one action, so two `income_fetch` actions for a case need two events. An event with a missing field does not count. G4 also runs the G1 patterns on every audit line.

Findings are `missing_audit`, `missing_field`, `bad_json`, `unknown_op`, `no_audit_log`, and the G1 kinds.

## What the samples verify

`run_tests.sh` runs each gate on `testdata/<gate>/good` and expects exit 0 with `"pass":true`. It runs each gate on `testdata/<gate>/bad` and expects exit 1 with `"pass":false`. Each bad sample triggers these findings:

- G1 finds a dashed SSN, a labeled 9-digit SSN, two synthetic names, and a raw income amount.
- G2 finds the `at_limit` mismatch from the off-by-one determine script.
- G3 finds two requested fields, `ssn` and `bank_balance`, outside the consent scopes.
- G4 finds raw income in an audit line, an event with no `actor`, and two determinations with no audit event.

G1 is a regex scan. It misses PII in formats it has no pattern for, such as real names outside `SYNTHETIC_NAMES`.
