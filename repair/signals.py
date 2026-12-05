"""Read-only interpretation of what GitHub reports for one head SHA.

Everything here is pure: lists of dicts in, a decision out. Text taken from
logs, comments and reviews is untrusted and is only ever carried as data.
"""

import json
import re
from dataclasses import dataclass, field

CI_CHECK = "factory-ci"
ACTIONS_APP = "github-actions"
_FAILED = ("failure", "timed_out")
MAX_FINDINGS = 30

_SHA = r"[0-9a-f]{40}"
_CHECK_RESULT = re.compile(r"CHECK_RESULT (\{.*\})\s*$")
# CSI / OSC escape sequences first, then any control character that is left.
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_REVIEW_HEAD = re.compile(r"^factory-review:\s*(changes-requested|approved)$")
_REVIEW_SHA = re.compile(rf"^sha:\s*({_SHA})$")
_FIX = re.compile(rf"<!-- factory-repair pr=(\d+) sha=({_SHA}) origin=(\d+) -->")
_ATTEMPT = re.compile(rf"<!-- factory-repair-attempt n=(\d+) from=({_SHA}) to=({_SHA}|none) -->")
_SYNC = re.compile(rf"<!-- factory-repair-sync from=({_SHA}) to=({_SHA}) -->")
HANDOFF_MARKER = "<!-- factory-repair-handoff -->"


@dataclass
class CiStatus:
    state: str  # pass | fail | pending | inconclusive
    url: str = ""
    conclusion: str = ""
    failed: list = field(default_factory=list)  # [{"id", "name", "url"}]


def ci_status(check_runs):
    """Decide from the check runs of one commit. Only the newest run of each
    GitHub Actions job counts, and only `factory-ci` decides."""
    latest = {}
    for run in check_runs:
        if run.get("app") != ACTIONS_APP or not isinstance(run.get("id"), int):
            continue
        name = run.get("name")
        if name not in latest or run["id"] > latest[name]["id"]:
            latest[name] = run
    gate = latest.get(CI_CHECK)
    if gate is None or gate.get("status") != "completed":
        return CiStatus("pending", (gate or {}).get("url", ""))
    conclusion = gate.get("conclusion") or ""
    if conclusion == "success":
        return CiStatus("pass", gate.get("url", ""), conclusion)
    if conclusion not in _FAILED:
        return CiStatus("inconclusive", gate.get("url", ""), conclusion)
    failed = [
        {"id": r["id"], "name": str(r.get("name")), "url": r.get("url", "")}
        for name, r in sorted(latest.items(), key=lambda kv: str(kv[0]))
        if name != CI_CHECK and r.get("conclusion") in _FAILED
    ]
    return CiStatus("fail", gate.get("url", ""), conclusion, failed)


def parse_check_results(log_text):
    """Error findings from the CHECK_RESULT lines of a job log (untrusted)."""
    out = []
    for line in (log_text or "").split("\n"):
        m = _CHECK_RESULT.search(_ESCAPES.sub("", line))
        if not m:
            continue
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        items = data.get("findings") if isinstance(data, dict) else None
        for f in items if isinstance(items, list) else []:
            if not isinstance(f, dict) or f.get("level", "error") != "error":
                continue
            line_no = f.get("line")
            out.append({
                "check": str(f.get("check", ""))[:40],
                "rule": str(f.get("rule", ""))[:60],
                "path": str(f.get("path", ""))[:200],
                "line": line_no if isinstance(line_no, int) and not isinstance(line_no, bool) else 0,
                "message": str(f.get("message", ""))[:300],
            })
    return out[:MAX_FINDINGS]


def finding_text(f):
    where = f["path"] + (f":{f['line']}" if f["line"] else "")
    return f"{f['check']}/{f['rule']} {where} {f['message']}".strip()


@dataclass
class Verdict:
    kind: str  # changes | approved
    author: str
    url: str
    when: str
    instructions: str = ""


def parse_review_comment(body):
    """`factory-review: changes-requested|approved` + `sha: <40 hex>` + steps.
    Returns (kind, sha, instructions) or None."""
    lines = [ln.rstrip() for ln in (body or "").replace("\r\n", "\n").strip().split("\n")]
    if len(lines) < 2:
        return None
    head = _REVIEW_HEAD.match(lines[0].strip())
    sha = _REVIEW_SHA.match(lines[1].strip())
    if not head or not sha:
        return None
    kind = "changes" if head.group(1) == "changes-requested" else "approved"
    return kind, sha.group(1), "\n".join(lines[2:]).strip()


def review_verdict(head_sha, reviewers, comments, reviews):
    """Newest verdict a trusted reviewer gave for exactly this head SHA.

    A verdict is either a pull request review (changes requested / approved)
    on this commit, or a comment or review body in the explicit format above.
    Anything from other authors or about another SHA is ignored.
    """
    trusted = set(reviewers)
    found = []
    for c in comments:
        parsed = parse_review_comment(c.get("body"))
        if c.get("user") in trusted and parsed and parsed[1] == head_sha:
            found.append(Verdict(parsed[0], c["user"], c.get("url", ""), c.get("at") or "", parsed[2]))
    for r in reviews:
        if r.get("user") not in trusted:
            continue
        parsed = parse_review_comment(r.get("body"))
        if parsed:
            if parsed[1] == head_sha:
                found.append(Verdict(parsed[0], r["user"], r.get("url", ""), r.get("at") or "", parsed[2]))
        elif r.get("commit") == head_sha and r.get("state") in ("CHANGES_REQUESTED", "APPROVED"):
            kind = "changes" if r["state"] == "CHANGES_REQUESTED" else "approved"
            found.append(Verdict(kind, r["user"], r.get("url", ""), r.get("at") or "", (r.get("body") or "").strip()))
    return max(found, key=lambda v: v.when) if found else None


def fix_marker(pr_number, sha, origin_issue):
    return f"<!-- factory-repair pr={int(pr_number)} sha={sha} origin={int(origin_issue)} -->"


def parse_fix_marker(body):
    m = _FIX.search(body or "")
    return {"pr": int(m.group(1)), "sha": m.group(2), "origin": int(m.group(3))} if m else None


def attempt_marker(n, from_sha, to_sha):
    return f"<!-- factory-repair-attempt n={int(n)} from={from_sha} to={to_sha or 'none'} -->"


def parse_attempts(bodies):
    """[(n, from_sha, to_sha or None)] from our own comments on the fix issue."""
    out = []
    for body in bodies:
        for m in _ATTEMPT.finditer(body or ""):
            out.append((int(m.group(1)), m.group(2), None if m.group(3) == "none" else m.group(3)))
    return out


def sync_marker(from_sha, to_sha):
    """Recorded on the fix issue when the base branch is merged into the PR
    branch (factory/), so that the new head is not taken for a replaced one."""
    return f"<!-- factory-repair-sync from={from_sha} to={to_sha} -->"


def known_heads(first_sha, bodies):
    """Head SHAs our own comments on the fix issue account for, in order."""
    known = {first_sha}
    for body in bodies:
        known |= {to for _, _, to in parse_attempts([body]) if to}
        known |= {to for frm, to in _SYNC.findall(body or "") if frm in known}
    return known
