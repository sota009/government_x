# Gov pack demo kit

Synthetic **factory monitor** for the government pack: injected requirements, an app settings file, nine automated compliance checks, and built-in demo failures. Generated apps (once-only benefits, certificate request) are examples only. No real personal data.

## Files

| File | Role |
| --- | --- |
| `demo-copy.js` | Plain-English names for checks and demo failures (UI source of truth) |
| `script.md` | ~2 min English demo script + shot list |
| `pitch.md` | Who pays + judge Q&A |
| `sample-log.jsonl` | Synthetic factory events for the dashboard |
| `replay-data/gov_baseline.json` | English legal names for the published replay (`/demo/replay/`); the live monitor keeps `data/gov_baseline.json` |
| `dashboard.html` | Factory monitor (runs, pipeline, compliance matrix, journey, consent, settings file, evidence) |
| `dashboard-app.js` | Dashboard logic · loads `data/*` + `sample-log.jsonl` |
| `screenshots/` | Headless UI captures |

## Factory JSONL schema

Each line is one JSON object (required keys):

```json
{
  "ts": "ISO-8601",
  "run_id": "run_…",
  "task_id": "task_…",
  "event": "task_created|attempt_started|attempt_finished|gate_result|design_review|ci_result|deploy|…",
  "actor": "factory|worker:w_01|repair:mask_pii|reviewer:design|ci:runner",
  "status": "ok|pass|fail",
  "detail": "short human string",
  "attempt": 1,
  "gate": null,
  "stage": "design_check",
  "pipeline_loop": "design_repair"
}
```

Optional pipeline fields (for the animated diagram + replay):

| Field | Values | UI use |
| --- | --- | --- |
| `stage` | `request`, `plan`, `design`, `design_check`, `build`, `gov_check`, `ci`, `merge`, `deploy_dev`, `production` | Agent token position on the pipeline |
| `pipeline_loop` | `design_repair`, `ci_repair` | Highlights the partial repair loop (design↔design check, or CI fix↔re-run) |

Rules:

- The `gate` field stores an internal trace id only when `event` is `gate_result`. The dashboard never shows that id as the primary label.
- `design_review` and `ci_result` drive the design-check and CI repair loops in the **Development in progress** view.
- One JSONL file may contain **multiple** `run_id` values. The dashboard filters by active run.
- Logs must not contain SSN-like strings, full names, or raw income. Use `[REDACTED]` when referring to a caught leak.

### Mapping to real factory core (future)

| Demo event | Intended production source |
| --- | --- |
| `task_created`, `attempt_*`, `repair:*` | `runner` / `repair` agent attempt logs |
| `gate_result` | `gov/gates` gate runner output |
| `design_review` | `reviewer` design review step (when enabled) |
| `ci_result` | GitHub Actions / `ci.checks` job conclusion on the app branch |
| `deploy` | `deploy/release.py` promotion to dev / production |
| `stage` / `pipeline_loop` | Derived field written by the orchestrator (or this demo kit) for timeline replay |

## Run the dashboard

No build step.

```bash
cd gov/demo
python3 -m http.server 8765
```

Open `http://127.0.0.1:8765/dashboard.html`.

Validate the log and keep the fallback in sync:

```bash
python3 check_log.py
python3 check_log.py --embed
```

## UI rules for workers

See [`../design/UI.md`](../design/UI.md) for Motion component picks. User-visible copy avoids bare check codes; see `demo-copy.js`.