"""What a pull request must show on the dev site, as the automatic release decides it.

The release (deploy/release.py) verifies every pull request on dev against the
fixed acceptance sentence that the issue it closes carries under "## 完了条件".
This module is the incident agent's side of that contract:

  resolve()       the checks a failed verification ran, for a pull request without
                  a declaration file. The decision who may define them and how the
                  sentence is read is the release script's own (issue_checks); on
                  top of that every text must pass the intake's limits, because
                  here it is stored and later shown to the generating model.
  texts()         what a repair is verified against. An incident issue is closed by a
                  generated pull request like any other issue, so it needs acceptance
                  lines the release can read. They are the real expectations of the
                  pull requests the repair restores, never a text invented for the
                  repair: nothing internal is asked to appear in the app. The release
                  accepts the shared expectation because the issue names those pull
                  requests (deploy/release.py repair_targets).
"""
from __future__ import annotations

import re

MAX_CHECKS = 3  # checks stored with one lesson
MIN_TEXT, MAX_TEXT = 4, 60
# The sentence of intake/formatter.py VERIFY_LINE, which deploy/release.py ACCEPTANCE_LINE reads.
ACCEPTANCE_SENTENCE = "トップページのHTMLに「{}」がそのまま書かれ、画面に表示される"

_UNSAFE = re.compile(r"[「」『』<>&\"'`\\@\u200b]")
_PATH = re.compile(r"^/[A-Za-z0-9._~/-]{0,100}$")


def _release():
    from .lessons import release_module  # lessons imports this module

    return release_module()


def safe_text(text):
    return (isinstance(text, str) and MIN_TEXT <= len(text) <= MAX_TEXT and text == text.strip()
            and text.isprintable() and not _UNSAFE.search(text))


def texts(checks):
    """Acceptance texts for {pr: checks}, or None if any of them cannot be written as the
    fixed sentence (another page, another status, a text outside the intake's limits)."""
    out = []
    for _, found in sorted(checks.items()):
        for check in found:
            if check.get("path") != "/" or check.get("status", 200) != 200:
                return None
            for text in check["contains"]:
                if not safe_text(text):
                    return None
                if text not in out:
                    out.append(text)
    return out


def acceptance_line(text):
    return ACCEPTANCE_SENTENCE.format(text)


def body_texts(body):
    """The acceptance texts the release would read from an issue body written by a member."""
    release = _release()
    try:
        checks = release.issue_checks(
            {"number": 0, "body": body, "author_association": "OWNER", "created_at": "1"}, {"created_at": "2"})
    except release.GuardError:
        return []
    return [text for check in checks for text in check["contains"]]


def clean_checks(checks):
    """The storable part of a check list: [{"path", "contains"}], bounded, or []."""
    out = []
    for check in checks if isinstance(checks, list) else []:
        if not isinstance(check, dict) or not isinstance(check.get("contains"), list):
            continue
        path, texts = check.get("path"), [t for t in check["contains"] if safe_text(t)][:MAX_CHECKS]
        if isinstance(path, str) and _PATH.match(path) and ".." not in path and "//" not in path and texts \
                and len(texts) == len(check["contains"]) and check.get("status", 200) == 200:
            out.append({"path": path, "contains": texts})
    return out[:MAX_CHECKS]


def resolve(gh, number):
    """Issue-derived checks of one merged pull request of this repository, or [].
    All or nothing: every closed issue must supply lines and every text must be storable."""
    release = _release()
    pull = gh.get_pull(number)
    if not pull.get("merged") or pull.get("repo") != gh.repo:
        return []
    issues = release.referenced_issues(f"{pull.get('title') or ''}\n{pull.get('body') or ''}", release.CLOSING_REF)
    if not issues or len(issues) > release.MAX_ISSUES_PER_PR:
        return []
    checks = []
    for issue_number in issues:
        record = gh.get_issue_record(issue_number)
        issue = {key: record.get(key) for key in ("number", "body", "created_at", "author_association")}
        if record.get("is_pull"):
            issue["pull_request"] = {}
        try:
            found = release.issue_checks(issue, pull)
        except release.GuardError:
            return []
        checks += [check for check in found if check not in checks]
    if len(checks) > release.MAX_CHECKS_PER_PR or not all(safe_text(t) for c in checks for t in c["contains"]):
        return []
    return checks
