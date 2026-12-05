"""What the coordinator may act on. Pure: dicts in, a decision out.

Issue and pull request text is untrusted. It is only matched against fixed
shapes here and never interpreted as an instruction.
"""

import hashlib
import json
import re

from intake.issue_form import FORM_LABELS, is_form_body
from repair.signals import parse_fix_marker
from reviewer.github import target_issue
from runner.errors import RunnerError
from runner.issue_spec import parse_issue_body
from runner.safe_write import APP_DIR

# intake/ ends the body with its marker, alone on a line. The incident agent (resilience/) starts the body
# with its own; that one counts on the first line only, as agreed in resilience/README.md.
_INTAKE = re.compile(r"^<!-- intake-request-id: ([0-9a-f]{24}) -->\s*$", re.M)
_INCIDENT = re.compile(r"<!-- factory-incident v=1 key=[0-9a-f]{12} class=app workflow=[a-z0-9-]{1,40} "
                       r"run=\d{1,15} sha=[0-9a-f]{40} -->")
TARGET_FACTORY = "target:factory"  # work on the factory itself: never a request for the generated application
_RUNNER_MARKER = re.compile(r"^<!-- factory-runner (\{.*\}) -->\s*$", re.M)
# The official entry (#37): the issue form `.github/ISSUE_TEMPLATE/app-request.yml`. Whose request it is comes
# from the issue's creator as GitHub recorded it, never from anything written in the issue or its comments.
REQUESTERS = ("o-shina", "sota009")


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


def form_candidate(issue, requesters):
    """An open issue that carries the form's labels and was opened by an allowed requester.

    The public API does not say which template an issue came from, so this is the routing that can be had:
    the labels the template applies, the creator GitHub recorded, and (below) the exact body the form produces.
    An allowed requester who builds the same issue by hand is not told apart from the form, and need not be."""
    labels = issue.get("labels") or []
    return (not issue.get("is_pr") and str(issue.get("state")).lower() == "open"
            and issue.get("user") in requesters and all(name in labels for name in FORM_LABELS)
            and TARGET_FACTORY not in labels)


def form_request(issue, requesters):
    """True while a form issue still holds the request as it was submitted (not yet turned into a spec)."""
    return form_candidate(issue, requesters) and is_form_body(issue.get("body"))


def spec_digest(body):
    """Fingerprint of a spec as the operator wrote it. Line endings, trailing blanks and ticked
    completion boxes do not change it; any other edit does."""
    lines = [re.sub(r"^(\s*[-*+] )\[[xX]\] ", r"\1[ ] ", line.rstrip()) for line in
             (body or "").replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")]
    return digest("\n".join(lines))


def accepted_request_id(issue, requesters):
    """The request id in the body of a form issue that now has the spec's shape, else None.

    The id is only a claim: a marker in the body is text anybody allowed to edit the issue can write.
    The caller accepts it when the operator account recorded that same id together with the fingerprint
    of this exact body (`accept_marker`), so a spec edited after it was accepted is not implemented."""
    body = issue.get("body") or ""
    if not form_candidate(issue, requesters) or is_form_body(body) or parse_fix_marker(body):
        return None
    ids = _INTAKE.findall(body)
    if len(ids) != 1 or _INCIDENT.fullmatch(body.split("\n", 1)[0].strip()):
        return None
    try:
        parse_issue_body(body)
    except RunnerError:
        return None
    return ids[0]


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


def accept_marker(issue_number, request_id, spec):
    """`spec` is `spec_digest` of the body the operator wrote for this request."""
    return f"<!-- factory-form-accepted issue={int(issue_number)} request={request_id} spec={spec} -->"


def has_marker(comments, login, marker):
    """The operator account left a comment whose first line is exactly this marker."""
    return any(c.get("user") == login and (c.get("body") or "").split("\n", 1)[0].strip() == marker for c in comments)


def accept_comment(issue_number, request_id, spec, original):
    """The record that the operator turned this form request into a spec, with the request as it was submitted.

    The request is quoted line by line with mentions and comment delimiters defused; it is shown, never read back."""
    quoted = "\n".join("> " + line.replace("@", "@\u200b").replace("<!--", "<\u200b!--").replace("-->", "--\u200b>")
                       for line in original.split("\n"))
    return (
        f"{accept_marker(issue_number, request_id, spec)}\n"
        "🤖 factory: この開発要求を受け付け、Issue の本文を「達成したいこと」「仕様・制約」「完了条件」に仕様化しました。"
        "このあと実装の PR をこの Issue に対して自動で作ります。承認や再入力は要りません。\n\n"
        "送信された要求（原文）:\n\n" + quoted + "\n"
    )


def form_park_marker(issue_number, body_digest, reason):
    return f"<!-- factory-flow-parked issue={int(issue_number)} body={body_digest} reason=form-{reason} -->"


def form_parked(comments, login, issue_number, body_digest):
    """The operator account already refused this exact text. Only a comment that starts with the marker
    counts: the same characters further down (a quoted request, for one) are text, not a signal."""
    shape = re.compile(re.escape(form_park_marker(issue_number, body_digest, "REASON")).replace("REASON", "[a-z-]{1,40}"))
    return any(c.get("user") == login and shape.fullmatch((c.get("body") or "").split("\n", 1)[0].strip())
               for c in comments)


def form_park_comment(issue_number, body_digest, reason, message):
    """`message` is one of the intake's fixed sentences, never text from the issue."""
    return (
        f"{form_park_marker(issue_number, body_digest, reason)}\n"
        f"🤖 factory: この開発要求は仕様化できなかったため、自動処理を止めました。{message}"
        "Issue の本文（「何を作ってほしいか」の内容）を直すと、次の巡回でやり直します。"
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
