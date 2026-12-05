"""The incident agent: one cycle observes, classifies, acts and learns.

A cycle never sleeps and never waits for a run. Every decision is taken again
from what GitHub reports, so a restart, a lost state file or a second machine
cannot repeat an action:

  retry      bounded by the run's own `run_attempt`; the wait before the next
             retry is counted from the run's `updated_at`.
  repair     one open incident issue per failure key, found by its marker.
  resolve    a newer run of the same workflow that really got as far as
             the failed one. A green release run whose deploy jobs were
             skipped ("waiting", "skipped") proves nothing and resolves nothing.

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
from runner.errors import PreconditionError, RunnerError
from runner.github import GitHubError
from runner.issue_spec import parse_issue_body

from factory_notifications.recovery import try_notify_handoff

from . import acceptance, render
from .classify import APP, EXTERNAL, FAILED, TRANSIENT, UNKNOWN, diagnose, idle_mode, reach, workflow_name
from .lessons import lesson_ids, release_module
from .promotion import Promoter

RELEASE, CI = ".github/workflows/release.yml", ".github/workflows/pr-checks.yml"
# The events each workflow may be started by on the base branch. A release run started by
# workflow_run or schedule executes main's own workflow file for main's own commit; what
# triggered it is checked by the release itself. CI counts only as the push build of main.
TRUSTED_EVENTS = {RELEASE: ("workflow_run", "schedule", "workflow_dispatch", "push"), CI: ("push",)}
DEV_ONLY_EVENTS = ("push",)  # before the automatic release, a merge only reached dev
# Closed for reporting. Only "resolved" is the end: a superseded incident takes no action,
# but it is looked at again, so a later success still resolves it and closes its issue.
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
    max_reach: int = 15  # green release runs whose jobs are read per cycle
    promote: bool = True  # share lessons through pull requests (promotion.py)
    max_promotions: int = 1  # new promotion pull requests per cycle
    max_promotion_reviews: int = 3  # open promotion pull requests validated per cycle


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
        self.runs = {}  # green release runs: {run id: {"attempt", "reach", "idle"}}
        self.promotions = {}  # {lesson id: "declined"}: a promotion that was closed; GitHub says so again
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("incidents"), dict):
                self.incidents = {k: v for k, v in data["incidents"].items() if isinstance(v, dict)}
            if isinstance(data, dict) and isinstance(data.get("runs"), dict):
                self.runs = {k: v for k, v in data["runs"].items() if isinstance(v, dict)}
            if isinstance(data, dict) and isinstance(data.get("promotions"), dict):
                self.promotions = {k: v for k, v in data["promotions"].items() if v == "declined"}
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
        self._write("state.json", {"incidents": self.incidents, "runs": self.runs,
                                   "promotions": self.promotions})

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
        self.reach_budget, self.last_release, self.promotions = p.max_reach, None, []
        self.me = self.gh.viewer_login()

        streams, seen = {}, set()
        for run in self.gh.workflow_runs(p.base, p.max_runs):
            if self._trusted(run):
                # Every release run that can reach production is one stream, whatever started it.
                dev_only = run["path"] == RELEASE and run["event"] in DEV_ONLY_EVENTS
                streams.setdefault((run["path"], dev_only), []).append(run)
                seen.add(str(run["id"]))
        for key in sorted(streams):
            self._stream(sorted(streams[key], key=lambda r: r["id"], reverse=True), *key)
        self.state.runs = {k: v for k, v in self.state.runs.items() if k in seen}
        self._guarded("repair", self._repairs)
        self._guarded("health", self._health)
        if p.promote:
            self._guarded("promotion", self._promote)

        status = self.status(self.last_release)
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
            # Enforced by every checkout, and what this cycle decided about sharing each local lesson.
            "shared": sorted(self.lessons.shared), "promotions": getattr(self, "promotions", []),
            "last_good_release": last_release,  # production is never moved by this agent
            "actions": getattr(self, "actions", []), "errors": getattr(self, "errors", []),
        }

    def _trusted(self, run):
        """Runs of the factory's own workflows, for this repository's base branch."""
        return (
            run.get("event") in TRUSTED_EVENTS.get(run.get("path"), ())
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

    def _stream(self, stream, path, dev_only):
        """Newest first. `greens`: newer successful runs with how far each really got."""
        release = path == RELEASE
        greens, blocked, waiting = [], False, None
        for index, run in enumerate(stream):
            incident = self.state.incidents.get(f"run:{run['id']}")
            if run["status"] != "completed":
                if incident and incident.get("status") != "resolved":
                    self._set(incident, "retrying")
                blocked = True
                continue
            if run["conclusion"] == "success":
                got = 2
                if release:
                    got, idle = self._green(run)
                    if got is None:
                        break  # not read yet: decide nothing about older runs in this cycle
                    if waiting is None and not blocked:
                        waiting = (run, idle) if got == 0 else False
                    if got == 2 and not dev_only and self.last_release is None:
                        self.last_release = {"sha": run["head_sha"], "url": run.get("url", "")}
                if incident and incident.get("status") != "resolved":
                    self._resolve(incident, run)  # its own re-run went through
                greens.append((got, run))
                blocked = blocked or got > 0
                continue
            waiting = waiting or False
            self._guarded(f"run:{run['id']}", self._failed_run, run, incident, index == 0, blocked, greens)
            blocked = True
        if release and not dev_only:
            self._waiting(waiting)

    def _green(self, run):
        """(reach, idle mode) of a successful release run; (None, '') when over this cycle's budget."""
        known = self.state.runs.get(str(run["id"]))
        if not known or known.get("attempt") != run["run_attempt"]:
            if self.reach_budget <= 0:
                return None, ""
            self.reach_budget -= 1
            try:
                jobs = self.gh.run_jobs(run["id"])
                got = reach(jobs)
                first = next((j for j in jobs if j.get("name") == "candidate"), None)
                idle = idle_mode(self.gh.job_log(first["id"])) if got == 0 and first else ""
            except GitHubError as exc:
                self.errors.append({"at": f"run:{run['id']}", "error": str(exc)[:200]})
                return None, ""
            known = self.state.runs[str(run["id"])] = {"attempt": run["run_attempt"], "reach": got, "idle": idle}
        return known["reach"], known.get("idle", "")

    def _waiting(self, waiting):
        """The newest release run ended green in "waiting": the environments are not set up
        yet (#9). Automatic runs do not fail for that, so it is reported from the green run.
        Nothing is re-run: the scheduled release picks the settings up by itself."""
        incident = self.state.incidents.get("release:waiting")
        if waiting and waiting[1] == "waiting":
            run = waiting[0]
            if not incident or incident.get("status") in FINAL:
                incident = self.state.incidents["release:waiting"] = {
                    "id": "release:waiting", "source": "release", "kind": EXTERNAL, "reason": "not-configured",
                    "workflow": "release"}
                self._note("detected", incident, kind=EXTERNAL, reason="not-configured")
            incident.update(run_id=run["id"], sha=run["head_sha"], url=run.get("url", ""))
            self._set(incident, "waiting-external")
        elif waiting is not None and incident and incident.get("status") not in FINAL:
            self._set(incident, "resolved")

    def _failed_run(self, run, incident, newest, blocked, greens):
        if incident and incident.get("attempt") == run["run_attempt"]:
            if incident.get("status") == "resolved":
                return
        else:
            if self.budget <= 0:
                return  # read it in a later cycle
            self.budget -= 1
            incident = self._diagnose(run, incident)
        healed = next((green for got, green in greens if got >= incident.get("needs", 0)), None)
        if healed:
            self._resolve(incident, healed)
        elif newest or (incident["kind"] == APP and not blocked):
            # Green no-op runs in between change nothing for an app fault; a re-run is
            # only ever asked for the newest run, so an old commit is never deployed late.
            self._act(incident, run)
        else:
            self._set(incident, "superseded")  # a newer run decides

    def _read(self, run):
        """The diagnosis of one finished run, from its jobs and logs as GitHub has them now."""
        jobs = self.gh.run_jobs(run["id"])
        failed = [j for j in jobs if j.get("conclusion") in FAILED][:MAX_FAILED_JOBS]
        logs = {j["id"]: self.gh.job_log(j["id"]) for j in failed}
        return diagnose(run, jobs, logs)

    def evidence(self, run_id):
        """What one run proves, read again from GitHub: {"run", "sha", "key", "lessons"}, or None
        unless it is a failed run of this repository's own workflows on the base branch. This is
        the same reading that made the incident, so a promotion can be checked on any machine."""
        run = self.gh.get_run(run_id)
        if not run or not self._trusted(run) or run.get("status") != "completed" \
                or run.get("conclusion") not in FAILED:
            return None
        found = self._read(run)
        return {"run": run["id"], "sha": run["head_sha"], "key": found.key,
                "lessons": lesson_ids(found.findings[:MAX_FINDINGS], found.prs)}

    def _promote(self):
        self.promotions = Promoter(self).step()

    def _diagnose(self, run, previous):
        found = self._read(run)
        findings = [dict(f, message=redact(f["message"])) for f in found.findings[:MAX_FINDINGS]]
        # The pull requests whose behaviour a repair would restore: those that failed on dev,
        # or the one that was merged with the commit that broke CI.
        repairs = found.prs or (self._merged(run["head_sha"]) if found.kind == APP else [])
        checks = self._checks(repairs)
        # What a newer green run must have reached to prove this failure is gone.
        needs = 2 if "production" in found.jobs else 1 if "dev" in found.jobs or found.kind == EXTERNAL else 0
        if run["path"] != RELEASE:
            needs = 0
        incident = {
            "id": f"run:{run['id']}", "source": "run", "workflow": workflow_name(run["path"]),
            "event": run["event"], "run_id": run["id"], "sha": run["head_sha"], "url": run.get("url", ""),
            "attempt": run["run_attempt"], "kind": found.kind, "reason": found.reason, "key": found.key,
            "jobs": found.jobs[:MAX_FAILED_JOBS], "findings": findings, "prs": found.prs,
            "repairs": repairs, "checks": {str(pr): value for pr, value in checks.items()}, "needs": needs,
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
            checks = incident.get("checks", {}).get(lesson_id.partition(":")[2])
            for item in evidence:
                if self.lessons.observe(lesson_id, item, _iso(self.now), checks):
                    self._note("lesson", incident, lesson=lesson_id)
        return ids

    def _merged(self, sha):
        try:
            return self.gh.commit_pulls(sha, self.policy.base)
        except GitHubError as exc:  # asked again while the incident is open
            self.errors.append({"at": f"commit:{sha[:12]}", "error": str(exc)[:200]})
            return []

    def _checks(self, prs):
        """{pr: checks} the failed verification ran: the declaration file of this checkout,
        else the acceptance lines of the issue the pull request closes (as the release does)."""
        out = dict(self.release_checks(prs)) if prs else {}
        for pr in prs:
            if pr not in out:
                try:
                    found = acceptance.resolve(self.gh, pr)
                except GitHubError as exc:  # asked again while the incident is open
                    self.errors.append({"at": f"pull:{pr}", "error": str(exc)[:200]})
                    continue
                if found:
                    out[pr] = found
        return out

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
        checks = {int(pr): value for pr, value in incident.get("checks", {}).items()}
        if not checks:
            incident["repairs"] = incident.get("repairs") or self._merged(incident["sha"])
            checks = self._checks(incident["repairs"])
            incident["checks"] = {str(pr): value for pr, value in checks.items()}
        # A repair is released only after it was verified on dev against a real expectation:
        # what the pull requests it restores must show. Without one, no issue is opened.
        wanted = acceptance.texts(checks)
        if not wanted or not hasattr(release_module(), "repair_targets"):
            return self._set(incident, "parked", "no-verifiable-check")
        title = render.incident_title(incident["workflow"], incident["reason"])
        body = render.incident_body(incident, checks)
        # The issue must read back exactly as intended, for the runner and for the release.
        try:
            parse_issue_body(body)
            own = acceptance.body_texts(body)
        except RunnerError:
            own = []
        if own != wanted:
            return self._set(incident, "parked", "no-verifiable-check")
        if self.new_issues >= p.max_new_issues:
            return self._set(incident, "detected", "issue-budget")
        self.new_issues += 1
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
            if not self.dry_run:
                with contextlib.suppress(Exception):
                    try_notify_handoff(repository=self.gh.repo, issue_number=issue["number"],
                                       pr_number=marker["pr"], commit_sha=sha, gh=self.gh,
                                       ledger=self.state.dir / "factory-notifications.sqlite")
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
