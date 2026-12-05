"""Decide what kind of failure one finished workflow run is. Pure functions.

The decision uses the names of the failed jobs and steps (they come from the
workflow files on main) and fixed patterns matched against the job logs. Log
text is untrusted: it is only matched, and the only things taken out of it are
CHECK_RESULT findings (bounded by repair.signals) and pull request numbers.

Kinds:
  external   something outside the repository is missing or not set up
             (repository variables, Cloudflare project, Access). Waiting is
             the only fix the factory has; see issue #9.
  app        the static app is at fault and a change under app/ can fix it.
  transient  infrastructure hiccup; the same run is retried.
  unknown    none of the above; retried once, then parked.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from repair.signals import _ESCAPES, parse_check_results

EXTERNAL, APP, TRANSIENT, UNKNOWN = "external", "app", "transient", "unknown"
FAILED = ("failure", "timed_out", "startup_failure")
MAX_LOG_CHARS = 400_000
MAX_PRS = 10

_EXTERNAL = (
    ("repo-variables", re.compile(
        r"repository variables not set|a release was requested but is not possible yet"
        r"|must be the 32-character hex account id|must look like <team>\.cloudflareaccess\.com"
        r"|must be an existing Pages project name|(?:DEV|PROD)_URL: site URL")),
    ("access", re.compile(
        r"is NOT behind\s+Cloudflare Access|could not confirm Cloudflare Access"
        r"|Access service token of dev is not set")),
    ("cloudflare-credentials", re.compile(
        r"Authentication error|Invalid API Token|Unable to authenticate request|\[code: 1000[01]\]"
        r"|CLOUDFLARE_API_TOKEN (?:is|was) not (?:set|provided)")),
    ("pages-project", re.compile(r"Project not found|\[code: 8000007\]")),
)
_TRANSIENT = re.compile(
    r"ETIMEDOUT|ECONNRESET|ECONNREFUSED|EAI_AGAIN|ENOTFOUND|socket hang up|fetch failed"
    r"|\b50[234] (?:Bad Gateway|Service Unavailable|Gateway Time-?out)|HTTP 50[234]\b|HTTP 429\b"
    r"|rate limit exceeded|request failed: \w+"
    r"|The runner has received a shutdown signal|lost communication with the server"
    r"|Failed to download action|The operation was canceled"
    r"|dev changed during the verification"
)
# "selected": pull requests typed in by a person; "collected": found by the automatic release.
_VERIFY_STEPS = ("Verify every selected pull request", "Verify every collected pull request")
_STAGE_STEP = "Stage app/"
_NO_CHECK = re.compile(r"no behaviour check")
_IDLE = re.compile(r"(?im)^(waiting|skipped), nothing is deployed:")
_NOT_VERIFIED = re.compile(r"not every pull request was verified: ([#\d a-z,-]{1,400})")
_PR_STATUS = re.compile(r"#(\d{1,6}) failed\b")


@dataclass
class Diagnosis:
    kind: str
    reason: str  # fixed vocabulary, never log text
    findings: list = field(default_factory=list)  # parse_check_results() dicts under app/
    prs: list = field(default_factory=list)  # PRs whose released behaviour failed on dev
    jobs: list = field(default_factory=list)  # failed job names

    @property
    def key(self):
        """Stable across runs and commits: the same failure has the same key."""
        rules = sorted({f"{f['check']}/{f['rule']}" for f in self.findings})
        text = "|".join([self.kind, self.reason, ",".join(sorted(self.jobs)), ",".join(rules),
                         ",".join(str(n) for n in sorted(self.prs))])
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def workflow_name(path):
    return path.rsplit("/", 1)[-1].rsplit(".", 1)[0]


def diagnose(run, jobs, logs):
    """`jobs`: [{id, name, conclusion, steps: [failed step names]}], `logs`: {job id: text}."""
    failed = [j for j in jobs if j.get("conclusion") in FAILED]
    names = [str(j.get("name")) for j in failed]
    steps = [str(s) for j in failed for s in j.get("steps") or []]
    text = "\n".join(_ESCAPES.sub("", (logs.get(j.get("id")) or "")[-MAX_LOG_CHARS:]) for j in failed)

    # Only the release workflow touches anything outside the repository.
    if workflow_name(str(run.get("path", ""))) == "release":
        for reason, pattern in _EXTERNAL:
            if pattern.search(text):
                return Diagnosis(EXTERNAL, reason, jobs=names)

    findings = [f for f in parse_check_results(text) if f["path"] == "app" or f["path"].startswith("app/")]
    if findings:
        return Diagnosis(APP, "ci-findings", findings=findings, jobs=names)
    if any(s.startswith(_VERIFY_STEPS) for s in steps):
        m = _NOT_VERIFIED.search(text)
        prs = sorted({int(n) for n in _PR_STATUS.findall(m.group(1))})[:MAX_PRS] if m else []
        if prs:
            return Diagnosis(APP, "dev-verification", prs=prs, jobs=names)
    if any(s.startswith(_STAGE_STEP) for s in steps):
        return Diagnosis(APP, "stage", jobs=names)

    if (run.get("conclusion") == "timed_out" or any(j.get("conclusion") == "timed_out" for j in failed)
            or _TRANSIENT.search(text)):
        return Diagnosis(TRANSIENT, "infrastructure", jobs=names)
    # A failed setup action (checkout, artifacts, node) with no other evidence is infrastructure.
    if steps and all(s.startswith("Run actions/") for s in steps):
        return Diagnosis(TRANSIENT, "setup-action", jobs=names)
    # A pull request without a declared or issue-derived check: no app change can supply one.
    return Diagnosis(UNKNOWN, "no-behaviour-check" if _NO_CHECK.search(text) else "unclassified", jobs=names)


def idle_mode(log):
    """'waiting' / 'skipped' when a green release run said it deployed nothing, else ''."""
    m = _IDLE.search(_ESCAPES.sub("", (log or "")[-MAX_LOG_CHARS:]))
    return m.group(1).lower() if m else ""


def reach(jobs):
    """How far a successful release run really got: 2 = production deployed,
    1 = verified on dev, 0 = nothing (a green run whose deploy jobs were skipped)."""
    done = {str(j.get("name")) for j in jobs if j.get("conclusion") == "success"}
    return 2 if "production" in done else 1 if "dev" in done else 0
