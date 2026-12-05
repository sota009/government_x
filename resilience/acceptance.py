"""What a pull request must show on the dev site when no declaration file exists.

The automatic release (#34) derives these checks from the issue a pull request
closes: the fixed acceptance sentence that the intake writes under
"## 完了条件". This module resolves them the same way, so that a failed dev
verification can be turned into a repair request and a regression check even
though no file under deploy/release-checks/ names the expectation.

The rules are those of deploy/release.py (issue_checks / resolve_checks):
the issue must be written by a member of the repository, before the pull
request existed, and only the fixed sentence is read. On top of that the text
must pass the intake's own limits, because here it is stored and later shown
to the generating model.
"""
from __future__ import annotations

import re

TRUSTED_ASSOCIATIONS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
MAX_ISSUES_PER_PR = 5
MAX_CHECKS = 3
MIN_TEXT, MAX_TEXT = 4, 60

_HEADING = re.compile(r"(?m)^## 完了条件[ \t]*$")
_LINE = re.compile(
    r"^\s*(?:[-*+]\s+)?(?:\[[ xX]\]\s+)?(?:\d{1,3}[.)]\s+)?"
    r"トップページのHTMLに「([^「」]+)」がそのまま書かれ、画面に表示される。?\s*$"
)
_CLOSING = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b[:\s]+((?:#\d+)(?:\s*(?:,|and)?\s*#\d+)*)", re.IGNORECASE)
_UNSAFE = re.compile(r"[「」『』<>&\"'`\\@​]")
_PATH = re.compile(r"^/[A-Za-z0-9._~/-]{0,100}$")


def safe_text(text):
    return (isinstance(text, str) and MIN_TEXT <= len(text) <= MAX_TEXT and text == text.strip()
            and text.isprintable() and not _UNSAFE.search(text))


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


def closing_issues(pull):
    numbers = []
    for match in _CLOSING.finditer(f"{pull.get('title') or ''}\n{pull.get('body') or ''}"):
        for number in re.findall(r"#(\d+)", match.group(1)):
            if int(number) not in numbers:
                numbers.append(int(number))
    return numbers


def issue_texts(issue, pull):
    """Acceptance texts of one issue, or [] when it may not define the expectation."""
    if issue.get("is_pull") or issue.get("author_association") not in TRUSTED_ASSOCIATIONS:
        return []
    created, opened = str(issue.get("created_at") or ""), str(pull.get("created_at") or "")
    if not created or not opened or created >= opened:
        return []
    parts = _HEADING.split(issue.get("body") or "", maxsplit=1)
    section = re.split(r"(?m)^#{1,2}\s", parts[1])[0] if len(parts) == 2 else ""
    texts = []
    for line in section.splitlines():
        match = _LINE.match(line)
        if match and safe_text(match.group(1)) and match.group(1) not in texts:
            texts.append(match.group(1))
    return texts


def resolve(gh, number):
    """Issue-derived checks of one merged pull request of this repository, or [].
    Every closed issue must supply a line; a partial answer is no answer."""
    pull = gh.get_pull(number)
    if not pull.get("merged") or pull.get("repo") != gh.repo:
        return []
    issues = closing_issues(pull)
    if not issues or len(issues) > MAX_ISSUES_PER_PR:
        return []
    texts = []
    for issue_number in issues:
        found = issue_texts(gh.get_issue_record(issue_number), pull)
        if not found:
            return []
        texts += [t for t in found if t not in texts]
    return [{"name": f"完了条件「{t}」", "path": "/", "status": 200, "contains": [t]} for t in texts[:MAX_CHECKS]]
