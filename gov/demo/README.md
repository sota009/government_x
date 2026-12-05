# Gov pack demo kit

Synthetic **factory monitor** for the government pack: injected requirements, `gov-manifest.json`, gates G1–G8, seeded failures F1–F5. Generated apps (once-only benefits, certificate request) are examples only. No real PII.

## Files

| File | Role |
| --- | --- |
| `script.md` | ~2 min English demo script + shot list |
| `pitch.md` | Who pays + judge Q&A |
| `sample-log.jsonl` | Synthetic factory events for the dashboard |
| `dashboard.html` | Gov factory monitor (runs, pipeline, compliance matrix, journey, MCP, manifest, evidence) |
| `dashboard-app.js` | Dashboard logic · loads `data/*` + `sample-log.jsonl` |
| `screenshots/` | Headless UI captures |

## Factory JSONL schema

Main had no log contract when this pack landed. Each line is one JSON object:

```json
{
  "ts": "ISO-8601",
  "run_id": "run_…",
  "task_id": "task_…",
  "event": "task_created|attempt_started|attempt_finished|gate_result|deploy",
  "actor": "factory|worker:w_01|repair:mask_pii",
  "status": "ok|pass|fail",
  "detail": "short human string",
  "attempt": 1,
  "gate": null
}
```

Rules:

- `gate` is `"G1"`…`"G8"` only when `event` is `gate_result`. Otherwise `null`.
- One JSONL file may contain **multiple** `run_id` values (e.g. once-only benefits vs certificate request). The dashboard filters by active run.
- `attempt` is an integer on `attempt_*` and `gate_result`. Otherwise `null`.
- Logs must not contain SSN-like strings, full names, or raw income. Use `[REDACTED]` when referring to a caught leak.

## Run the dashboard

No build step.

```bash
cd gov/demo
python3 -m http.server 8765
```

Open `http://127.0.0.1:8765/dashboard.html`.

`dashboard.html` fetches `./sample-log.jsonl`. If fetch fails, it falls back to an embedded copy of the same events.

Validate the log and keep the fallback in sync:

```bash
python3 check_log.py
python3 check_log.py --embed   # rewrite EMBEDDED_LOG in dashboard.html
```

## UI rules for workers

See [`../design/UI.md`](../design/UI.md) for Motion component picks and the unslop pass.
