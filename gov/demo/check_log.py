#!/usr/bin/env python3
"""Check sample-log.jsonl against the demo schema in README.md.

    python3 check_log.py          check the log and the copy embedded in dashboard.html
    python3 check_log.py --embed  check the log, then write it into dashboard.html
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOG = HERE / "sample-log.jsonl"
DASHBOARD = HERE / "dashboard.html"
EMBED_MARK = "const EMBEDDED_LOG = String.raw`"

REQUIRED_KEYS = {"ts", "run_id", "task_id", "event", "actor", "status", "detail", "attempt", "gate"}
OPTIONAL_KEYS = {"stage", "pipeline_loop"}
STAGES = {
    "request",
    "plan",
    "design",
    "design_check",
    "build",
    "gov_check",
    "ci",
    "merge",
    "deploy_dev",
    "production",
}
LOOPS = {"design_repair", "ci_repair"}
STATUSES = {
    "task_created": {"ok", "fail"},
    "attempt_started": {"ok", "fail"},
    "attempt_finished": {"ok", "fail"},
    "gate_result": {"pass", "fail"},
    "design_review": {"pass", "fail"},
    "ci_result": {"pass", "fail"},
    "deploy": {"ok", "fail"},
    "incident_opened": {"ok"},
    "incident_status": {"ok"},
    "report_published": {"ok", "fail", "blocked"},
}
GATES = {"G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"}
ACTOR = re.compile(
    r"^(factory|worker:[a-z0-9_]+|repair:[a-z0-9_]+|reviewer:[a-z0-9_]+|"
    r"ci:[a-z0-9_]+|vendor:[a-z0-9_]+|monitor:[a-z0-9_]+)$"
)
NO_ATTEMPT = frozenset(
    {"task_created", "deploy", "incident_opened", "incident_status", "report_published", "design_review", "ci_result"}
)
PII = [
    (re.compile(r"\b\d{3}-?\d{2}-?\d{4}\b"), "an SSN-like number"),
    (re.compile(r"\$\s?\d"), "a dollar amount"),
    (re.compile(r"income\s*[=:]\s*\d", re.I), "a raw income value"),
]


def check_event(e: dict) -> str | None:
    keys = set(e)
    if not REQUIRED_KEYS.issubset(keys):
        return "keys must include: " + ", ".join(sorted(REQUIRED_KEYS))
    extra = keys - REQUIRED_KEYS - OPTIONAL_KEYS
    if extra:
        return "unknown keys: " + ", ".join(sorted(extra))
    for key in ("ts", "run_id", "task_id", "event", "actor", "status", "detail"):
        if not isinstance(e[key], str) or not e[key]:
            return f"{key} must be a non-empty string"
    try:
        datetime.fromisoformat(e["ts"].replace("Z", "+00:00"))
    except ValueError:
        return "ts must be ISO-8601"
    if not e["run_id"].startswith("run_") or not e["task_id"].startswith("task_"):
        return "run_id starts with run_ and task_id starts with task_"
    if e["event"] not in STATUSES:
        return f"unknown event {e['event']}"
    if e["status"] not in STATUSES[e["event"]]:
        return f"status {e['status']} is not allowed on {e['event']}"
    if not ACTOR.match(e["actor"]):
        return f"actor {e['actor']} is not an allowed actor pattern"
    if e["event"] == "gate_result":
        if e["gate"] not in GATES:
            return "gate_result needs gate G1 to G9"
    elif e["gate"] is not None:
        return "gate must be null unless event is gate_result"
    if e["event"] in NO_ATTEMPT:
        if e["attempt"] is not None:
            return f"attempt must be null on {e['event']}"
    elif type(e["attempt"]) is not int or e["attempt"] < 1:
        return f"{e['event']} needs an integer attempt of 1 or more"
    if e["event"] == "report_published" and "audience=" not in e["detail"]:
        return "report_published detail must include audience="
    if "stage" in e and e["stage"] not in STAGES:
        return f"stage {e['stage']} is not a known pipeline stage"
    if "pipeline_loop" in e and e["pipeline_loop"] not in LOOPS:
        return f"pipeline_loop {e['pipeline_loop']} is not a known loop id"
    for pattern, what in PII:
        if pattern.search(e["detail"]):
            return f"detail contains {what}; write [REDACTED]"
    return None


def check_log(text: str) -> list[dict]:
    events, errors = [], []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            errors.append(f"line {n}: not valid JSON")
            continue
        problem = check_event(e) if isinstance(e, dict) else "not a JSON object"
        if problem:
            errors.append(f"line {n}: {problem}")
        else:
            events.append((n, e))

    started: dict[str, int] = {}
    created: dict[str, set[str]] = {}
    last_ts_by_run: dict[str, datetime] = {}
    for n, e in events:
        ts = datetime.fromisoformat(e["ts"].replace("Z", "+00:00"))
        run = e["run_id"]
        if run in last_ts_by_run and ts < last_ts_by_run[run]:
            errors.append(f"line {n}: ts goes back in time within {run}")
        last_ts_by_run[run] = ts
        task = e["task_id"]
        created.setdefault(run, set())
        if e["event"] == "task_created":
            created[run].add(task)
        elif task not in created[run]:
            errors.append(f"line {n}: {task} has an event before task_created in {run}")
        key = f"{run}:{task}"
        if e["event"] == "attempt_started":
            started[key] = e["attempt"]
        elif e["attempt"] is not None and e["attempt"] > started.get(key, 0):
            errors.append(f"line {n}: attempt {e['attempt']} of {task} never started")

    if errors:
        print("\n".join(f"FAIL {LOG.name} {err}" for err in errors), file=sys.stderr)
        sys.exit(1)
    return [e for _, e in events]


def extract_embedded(html: str) -> str:
    start = html.index(EMBED_MARK) + len(EMBED_MARK)
    end = html.index("`;", start)
    return html[start:end]


def write_embedded(html: str, log_text: str) -> str:
    start = html.index(EMBED_MARK) + len(EMBED_MARK)
    end = html.index("`;", start)
    body = log_text.rstrip("\n") + "\n"
    return html[:start] + body + html[end:]


def main() -> None:
    text = LOG.read_text(encoding="utf-8")
    events = check_log(text)
    live = HERE / "runs" / "run_ward_office_live.jsonl"
    if live.is_file():
        live_events = check_log(live.read_text(encoding="utf-8"))
        print(f"ok live run log: {len(live_events)} events in {live.name}")
    html = DASHBOARD.read_text(encoding="utf-8")
    embedded = extract_embedded(html)
    if "--embed" in sys.argv[1:]:
        DASHBOARD.write_text(write_embedded(html, text), encoding="utf-8")
    elif embedded.strip() != text.strip():
        print(f"FAIL {DASHBOARD.name} embedded log differs; run: python3 check_log.py --embed", file=sys.stderr)
        sys.exit(1)

    gates = [e for e in events if e["event"] == "gate_result"]
    fails = sum(e["status"] == "fail" for e in gates)
    deploys = sum(e["event"] == "deploy" and e["status"] == "ok" for e in events)
    tasks = len({e["task_id"] for e in events})
    print(
        f"ok {len(events)} events, {tasks} tasks, {len(gates)} gate results "
        f"({fails} fail), {deploys} deploys; dashboard copy matches"
    )


if __name__ == "__main__":
    main()
