"""The incident agent: one cycle observes, classifies, acts and learns.

A cycle never sleeps and never waits for a run. Every decision is taken again
from what GitHub reports, so a restart, a lost state file or a second machine
cannot repeat an action:

  retry      bounded by the run's own `run_attempt`; the wait before the next
             retry is counted from the run's `updated_at`.
  repair     one open incident issue per failure key, found by its marker.
  resolve    a newer successful run of the same workflow and event.

Only the newest run of a workflow is ever re-run, and the agent never starts
a release. Production therefore stays on the last version that passed every
gate; a retry can only finish the release that was already requested.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from repair.signals import HANDOFF_MARKER, ci_status, parse_attempts, parse_check_results, parse_fix_marker
from runner.checks import _SECRETS
from runner.errors import PreconditionError
from runner.github import GitHubError

from . import render
from .classify import APP, EXTERNAL, FAILED, TRANSIENT, UNKNOWN, diagnose, workflow_name
from .lessons import lesson_ids, release_module

TRUSTED_WORKFLOWS = (".github/workflows/release.yml", ".github/workflows/pr-checks.yml")
TRUSTED_EVENTS = ("push", "workflow_dispatch")
FINAL = ("resolved", "superseded")
MAX_FAILED_JOBS = 3
MAX_FINDINGS = 12
MAX_INCIDENTS = 300
KEEP_SECONDS = 30 * 24 * 3600
RERUN_GRACE = 600  # seconds a requested re-run may take to show up in the API

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


@dataclass
class Policy:
    base: str = "main"
    max_retries: int = 2  # re-runs of one transient failure
    backoff: int = 60  # seconds before the first re-run; doubles each time
    backoff_cap: int = 900
    external_retries: int = 3  # re-runs while something outside the repository is missing
    external_backoff: int = 1800
    external_cap: int = 6 * 3600
    unknown_retries: int = 1
    max_issues_per_key: int = 2  # incident issues ever opened for one failure key
    max_new_issues: int = 2  # per cycle
    max_runs: int = 50
    max_diagnoses: int = 8  # failed runs read in detail per cycle
    max_repairs: int = 5  # repair issues read in detail per cycle


def redact(text):
    """Keep evidence short and free of credential- or address-shaped strings."""
    text = str(text)
    for pattern, _ in _SECRETS:
        text = pattern.sub("[redacted]", text)
    return _EMAIL.sub("[redacted]", text)[:300]


def _epoch(stamp):
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat(timespec="seconds")


def local_release_checks(prs):
    """{pr: checks} from this checkout's deploy/release-checks (trusted: merged through review)."""
    release = release_module()
    out = {}
    for pr in prs:
        try:
            out[pr] = release.load_checks(Path(release.__file__).resolve().parent / "release-checks", pr)
        except Exception:  # missing or invalid file: no evidence to put in an issue
            continue
    return out


class State:
    """Local memory: {incident id: incident}. Losing it only costs re-reading logs."""

    def __init__(self, directory):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "state.json"
        self.incidents = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("incidents"), dict):
                self.incidents = {k: v for k, v in data["incidents"].items() if isinstance(v, dict)}
        except (OSError, ValueError):
            pass

    def _write(self, name, data):
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.dir / name)

    def save(self, now):
        keep = {k: v for k, v in self.incidents.items()
                if v.get("status") not in FINAL or now - v.get("updated", now) < KEEP_SECONDS}
        newest = sorted(keep, key=lambda k: keep[k].get("updated", 0), reverse=True)[:MAX_INCIDENTS]
        self.incidents = {k: keep[k] for k in newest}
        self._write("state.json", {"incidents": self.incidents})

    def write_status(self, status):
        self._write("status.json", status)

    @contextlib.contextmanager
    def lock(self):
        """Only one agent per repository on this machine."""
        fh = open(self.dir / "lock", "w")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PreconditionError(f"別の resilience が動いています（{self.dir}）") from None
            yield
        finally:
            fh.close()


class Agent:
    def __init__(self, gh, state, lessons, policy=None, dry_run=False, clock=time.time, health=None,
                 release_checks=local_release_checks):
        self.gh, self.state, self.lessons = gh, state, lessons
        self.policy = policy or Policy()
        self.dry_run = dry_run
        self.clock = clock
        self.health = health
        self.release_checks = release_checks

    # ------------------------------------------------------------------ cycle

    def cycle(self):
        p = self.policy
        self.now = self.clock()
        self.actions, self.errors = [], []
        self.new_issues, self.budget, self._own = 0, p.max_diagnoses, None
        self.me = self.gh.viewer_login()

        streams, last_release = {}, None
        for run in self.gh.workflow_runs(p.base, p.max_runs):
            if self._trusted(run):
                streams.setdefault((run["path"], run["event"]), []).append(run)
        for key in sorted(streams):
            stream = sorted(streams[key], key=lambda r: r["id"], reverse=True)
            if key == (TRUSTED_WORKFLOWS[0], "workflow_dispatch"):
                good = next((r for r in stream if r["conclusion"] == "success"), None)
                last_release = good and {"sha": good["head_sha"], "url": good.get("url", "")}
            self._stream(stream)
        self._guarded("repair", self._repairs)
        self._guarded("health", self._health)

        status = self.status(last_release)
        if not self.dry_run:
            self.lessons.save()
            self.state.save(self.now)
            self.state.write_status(status)
        return status

    def status(self, last_release=None):
        fields = ("id", "status", "detail", "kind", "reason", "key", "repeated", "workflow", "run_id",
                  "sha", "url", "attempt", "next_try", "issue", "lessons")
        incidents = [{f: inc[f] for f in fields if inc.get(f) not in (None, "", [])}
                     for _, inc in sorted(self.state.incidents.items())]
        return {
            "at": _iso(self.clock()), "repo": self.gh.repo, "dry_run": self.dry_run,
            "open": [i for i in incidents if i["status"] not in FINAL],
            "closed": len([i for i in incidents if i["status"] in FINAL]),
            "lessons": self.lessons.to_dict()["lessons"],
            "last_good_release": last_release,  # production is never moved by this agent
            "actions": getattr(self, "actions", []), "errors": getattr(self, "errors", []),
        }

    def _trusted(self, run):
        """Runs of the factory's own workflows, for this repository's base branch."""
        return (
            run.get("path") in TRUSTED_WORKFLOWS and run.get("event") in TRUSTED_EVENTS
            and run.get("head_branch") == self.policy.base and run.get("repo") == self.gh.repo
            and isinstance(run.get("id"), int)
            and (run.get("status") != "completed" or run.get("conclusion") in ("success", *FAILED))
        )

    def _guarded(self, label, fn, *args):
        """One incident that cannot be handled must not stop the others."""
        try:
            fn(*args)
        except GitHubError as exc:
            self.errors.append({"at": label, "error": str(exc)[:200]})

    def _note(self, action, incident, **extra):
        self.actions.append({"action": action, "incident": incident["id"], **extra})

    def _set(self, incident, status, detail=""):
        if (incident.get("status"), incident.get("detail", "")) != (status, detail):
            self._note("status", incident, status=status, **({"detail": detail} if detail else {}))
        incident.update(status=status, detail=detail, updated=self.now)

    # ------------------------------------------------------------ workflow runs

    def _stream(self, stream):
        healed = None  # a newer successful run of the same workflow and event
        for index, run in enumerate(stream):
            incident = self.state.incidents.get(f"run:{run['id']}")
            if run["status"] != "completed":
                if incident and incident.get("status") not in FINAL:
                    self._set(incident, "retrying")
                continue
            if run["conclusion"] == "success":
                if incident and incident.get("status") not in FINAL:
                    self._resolve(incident, run)
                healed = healed or run
                continue
            self._guarded(f"run:{run['id']}", self._failed_run, run, incident, index == 0, healed)

    def _failed_run(self, run, incident, newest, healed):
        if incident and incident.get("attempt") == run["run_attempt"]:
            if incident.get("status") in FINAL:
                return
        else:
            if self.budget <= 0:
                return  # read it in a later cycle
            self.budget -= 1
            incident = self._diagnose(run, incident)
        if healed:
            self._resolve(incident, healed)
        elif not newest:
            self._set(incident, "superseded")  # a newer run decides; an old one is never re-run
        else:
            self._act(incident, run)

    def _diagnose(self, run, previous):
        jobs = self.gh.run_jobs(run["id"])
        failed = [j for j in jobs if j.get("conclusion") in FAILED][:MAX_FAILED_JOBS]
        logs = {j["id"]: self.gh.job_log(j["id"]) for j in failed}
        found = diagnose(run, jobs, logs)
        findings = [dict(f, message=redact(f["message"])) for f in found.findings[:MAX_FINDINGS]]
        incident = {
            "id": f"run:{run['id']}", "source": "run", "workflow": workflow_name(run["path"]),
            "event": run["event"], "run_id": run["id"], "sha": run["head_sha"], "url": run.get("url", ""),
            "attempt": run["run_attempt"], "kind": found.kind, "reason": found.reason, "key": found.key,
            "jobs": found.jobs[:MAX_FAILED_JOBS], "findings": findings, "prs": found.prs,
            "status": "detected", "detail": "", "updated": self.now,
            "issue": (previous or {}).get("issue"), "repeated": run["run_attempt"] > 1,
        }
        self.state.incidents[incident["id"]] = incident
        self._note("detected", incident, kind=found.kind, reason=found.reason)
        incident["lessons"] = self._learn(incident, [f"run:{run['id']}"])
        return incident

    def _learn(self, incident, evidence):
        ids = lesson_ids(incident["findings"], incident.get("prs", ()))
        for lesson_id in ids:
            for item in evidence:
                if self.lessons.observe(lesson_id, item, _iso(self.now)):
                    self._note("lesson", incident, lesson=lesson_id)
        return ids

    def _act(self, incident, run):
        p = self.policy
        kind = incident["kind"]
        if kind == APP:
            return self._request_repair(incident)
        limit, wait, cap = {
            TRANSIENT: (p.max_retries, p.backoff, p.backoff_cap),
            EXTERNAL: (p.external_retries, p.external_backoff, p.external_cap),
            UNKNOWN: (p.unknown_retries, p.backoff, p.backoff_cap),
        }[kind]
        external = kind == EXTERNAL
        attempt = run["run_attempt"]
        if attempt > limit:
            incident["repeated"] = True
            return self._set(incident, "waiting-external" if external else "parked", "retry-exhausted")
        if incident.get("rerun_from") == attempt and self.now - incident.get("rerun_at", 0) < RERUN_GRACE:
            return self._set(incident, "retrying")
        due = _epoch(run.get("updated_at")) + min(cap, wait * 2 ** (attempt - 1))
        if self.now < due:
            incident["next_try"] = _iso(due)
            return self._set(incident, "waiting-external" if external else "retry-wait")
        if not self.dry_run:
            self.gh.rerun_failed(run["id"])
        incident.update(rerun_from=attempt, rerun_at=self.now, next_try=None)
        self._note("rerun", incident, attempt=attempt + 1, of=limit + 1)
        return self._set(incident, "retrying")

    # ------------------------------------------------------------ repair issue

    def _own_issues(self):
        if self._own is None:
            self._own = self.gh.list_own_issues(self.me)
        return self._own

    def _request_repair(self, incident):
        p = self.policy
        same = []
        for issue in self._own_issues():
            marker = render.parse_incident_marker(issue.get("body"))
            if marker and marker["key"] == incident["key"]:
                same.append((issue, marker))
        for issue, _ in same:
            if (issue.get("state") or "").upper() == "OPEN":
                incident["issue"] = issue["number"]
                return self._set(incident, "repair-requested")
        incident["repeated"] = incident.get("repeated") or bool(same)
        if any(marker["sha"] == incident["sha"] for _, marker in same):
            return self._set(incident, "parked", "issue-closed")  # closed without a new commit
        if len(same) >= p.max_issues_per_key:
            return self._set(incident, "parked", "repair-limit")
        checks = self.release_checks(incident["prs"]) if incident["prs"] else {}
        if incident["reason"] == "dev-verification" and not checks:
            return self._set(incident, "parked", "no-evidence")
        if self.new_issues >= p.max_new_issues:
            return self._set(incident, "detected", "issue-budget")
        self.new_issues += 1
        title = render.incident_title(incident["workflow"], incident["reason"])
        body = render.incident_body(incident, checks)
        if not self.dry_run:
            created = self.gh.create_issue(title, body)
            incident["issue"] = created["number"]
            self._own_issues().append({"number": created["number"], "body": body, "state": "OPEN"})
        self._note("issue", incident, issue=incident.get("issue"))
        return self._set(incident, "repair-requested")

    def _resolve(self, incident, run):
        """Revalidation: a newer run of the same workflow passed."""
        incident["resolved_by"] = run.get("url", "")
        self._set(incident, "resolved")
        number = incident.get("issue")
        if not number or self.dry_run:
            return
        for issue in self._own_issues():
            if issue["number"] == number and (issue.get("state") or "").upper() == "OPEN":
                self._guarded(incident["id"], self.gh.close_issue, number, render.resolved_comment(run.get("url", "")))
                issue["state"] = "CLOSED"

    # ------------------------------------------------- exhausted repair loops

    def _repairs(self):
        """A repair that hit its limit is a repeated failure: learn from what kept failing."""
        read = 0
        for issue in list(self._own_issues()):
            marker = parse_fix_marker(issue.get("body"))
            rid = f"repair:{issue['number']}"
            if not marker or (issue.get("state") or "").upper() != "OPEN" or rid in self.state.incidents:
                continue
            if read >= self.policy.max_repairs:
                break
            read += 1
            mine = [c.get("body") or "" for c in self.gh.issue_comments(issue["number"]) if c.get("user") == self.me]
            if not any(HANDOFF_MARKER in body for body in mine):
                continue  # still being repaired
            attempts = parse_attempts(mine)
            pushed = [to for _, _, to in attempts if to]
            sha = pushed[-1] if pushed else marker["sha"]
            findings = []
            for job in ci_status(self.gh.check_runs(sha)).failed[:MAX_FAILED_JOBS]:
                findings += parse_check_results(self.gh.job_log(job["id"]))
            incident = {
                "id": rid, "source": "repair", "kind": APP, "reason": "repair-exhausted", "repeated": True,
                "issue": issue["number"], "sha": sha, "url": issue.get("url", ""), "prs": [],
                "findings": [dict(f, message=redact(f["message"])) for f in findings[:MAX_FINDINGS]],
                "status": "detected", "detail": "", "updated": self.now,
            }
            self.state.incidents[rid] = incident
            self._note("detected", incident, kind=APP, reason="repair-exhausted")
            evidence = [f"repair:{issue['number']}:{n}" for n in range(1, max(1, len(attempts)) + 1)]
            incident["lessons"] = self._learn(incident, evidence)
            active = [i for i in incident["lessons"] if self.lessons.is_active(i)]
            if active and not self.dry_run and not any(render.LEARNED_MARKER in body for body in mine):
                self._guarded(rid, self.gh.comment, issue["number"], render.learned_comment(active))
            self._set(incident, "learned" if active else "parked", "" if active else "no-lesson")

    # ------------------------------------------------------ post-deploy health

    def _health(self):
        """Optional probe results: [{"env", "ok", "reason"}]. Status only: the agent
        cannot deploy, so an unhealthy site is reported and production is left alone."""
        for result in self.health() if self.health else ():
            rid = f"health:{result['env']}"
            incident = self.state.incidents.get(rid)
            if result["ok"]:
                if incident and incident.get("status") not in FINAL:
                    self._set(incident, "resolved")
                continue
            if not incident or incident.get("status") in FINAL:
                incident = self.state.incidents[rid] = {
                    "id": rid, "source": "health", "failures": 0,
                    "kind": EXTERNAL if result["reason"] == "public" else TRANSIENT,
                }
            incident.update(reason=result["reason"], failures=incident.get("failures", 0) + 1)
            incident["repeated"] = incident["failures"] > 1
            self._set(incident, "unhealthy", f"{incident['failures']} 回連続")
