"""What the coordinator may act on. Pure: dicts in, a decision out.

Issue and pull request text is untrusted. It is only matched against fixed
shapes here and never interpreted as an instruction.
"""

import hashlib
import json
import re

from repair.signals import parse_fix_marker
from reviewer.github import target_issue
from runner.errors import RunnerError
from runner.issue_spec import parse_issue_body
from runner.safe_write import APP_DIR

# intake/ ends the body with its marker, alone on a line. The incident agent (resilience/) starts the body
# with its own; that one counts on the first line only, as agreed in resilience/README.md.
_INTAKE = re.compile(r"^<!-- intake-request-id: [0-9a-f]{24} -->\s*$", re.M)
_INCIDENT = re.compile(r"<!-- factory-incident v=1 key=[0-9a-f]{12} class=app workflow=[a-z0-9-]{1,40} "
                       r"run=\d{1,15} sha=[0-9a-f]{40} -->")
TARGET_FACTORY = "target:factory"  # work on the factory itself: never a request for the generated application
_RUNNER_MARKER = re.compile(r"^<!-- factory-runner (\{.*\}) -->\s*$", re.M)


def source_kind(issue, login):
    """`intake` / `incident` when this open issue is one the factory implements, else None.

    It must be written by the trusted account, carry exactly one source marker
    and have the three sections the runner needs. Operations issues, repair
    issues and anything from another author fail at least one of these.

    Labels only ever narrow this: `target:factory` takes an issue out, and no
    label (`target:app` included) lets one in. Issues from before the labels pass as they did."""
    body = issue.get("body") or ""
    if TARGET_FACTORY in (issue.get("labels") or []):
        return None
    if issue.get("is_pr") or str(issue.get("state")).lower() != "open" or issue.get("user") != login:
        return None
    incident = bool(_INCIDENT.fullmatch(body.split("\n", 1)[0].strip()))
    if len(_INTAKE.findall(body)) + incident != 1 or parse_fix_marker(body):
        return None
    try:
        parse_issue_body(body)
    except RunnerError:
        return None
    return "incident" if incident else "intake"


def factory_pr(pr, repo, base, login):
    """Source issue number when this open pull request was opened by the
    runner under the trusted account, from this repository, else None."""
    number = target_issue(pr, repo, base)
    if number is None or pr.get("user") != login:
        return None
    found = _RUNNER_MARKER.findall(pr.get("body") or "")
    try:
        meta = json.loads(found[-1]) if found else None
    except ValueError:
        return None
    if not isinstance(meta, dict) or meta.get("issue") != number or meta.get("branch") != pr["head"]["ref"]:
        return None
    return number


def app_only(pr):
    """The whole change is visible and stays inside app/ (the file list is capped upstream)."""
    files = pr.get("files") or []
    return pr.get("changed_files") == len(files) and bool(files) and all(p.startswith(APP_DIR + "/") for p in files)


def digest(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


# --- text the coordinator posts (no untrusted text in any of it) -----------
def park_marker(issue_number, body_digest):
    return f"<!-- factory-flow-parked issue={int(issue_number)} body={body_digest} reason=runner -->"


def park_comment(issue_number, body_digest, attempts):
    return (
        f"{park_marker(issue_number, body_digest)}\n"
        f"🤖 factory: 実装の自動試行が上限（{attempts} 回）に達したため、この Issue の自動処理を止めました。"
        "Issue の本文を直すと、次の巡回でやり直します。"
    )


def conflict_marker(pr_number, sha):
    return f"<!-- factory-flow-parked pr={int(pr_number)} sha={sha} reason=base-conflict -->"


def conflict_comment(pr_number, sha, base):
    return (
        f"{conflict_marker(pr_number, sha)}\n"
        f"🤖 factory: `{base}` の最新をこの PR（`{sha}`）に取り込めませんでした（競合）。"
        "自動ではマージしません。ブランチが更新されると、次の巡回で検査からやり直します。"
    )


def sync_message(pr_number, base):
    return f"factory: merge {base} into PR #{int(pr_number)}\n"


def sync_comment(marker, base):
    return f"{marker}\n🤖 factory: `{base}` の最新を PR ブランチに取り込みました。新しい SHA で検査とレビューをやり直します。"


def close_comment(pr):
    return f"🤖 factory: PR #{pr['number']} がマージされたため閉じます（merge commit `{pr['merge_sha']}`）。"
