"""Text the repair loop posts. Untrusted text (log findings, review steps,
model summaries) only appears inside code spans or fences; commit messages
contain none of it."""

from runner.render import fenced, inline

from . import __version__
from .signals import CI_CHECK, HANDOFF_MARKER, attempt_marker, finding_text, fix_marker

LOCK_PREFIX = "factory/repair-lock/pr-"


def lock_branch(pr_number):
    return f"{LOCK_PREFIX}{int(pr_number)}"


def lock_message(pr_number, run_id):
    return f"factory: repair lock for PR #{pr_number}\n\nrun: {run_id}\n"


def commit_message(pr_number, fix_number, attempt):
    return (
        f"factory: repair PR #{pr_number} (attempt {attempt})\n\n"
        f"Refs #{fix_number}\nrepair: {__version__}\n"
    )


def _source_lines(trigger):
    lines = []
    for s in trigger["sources"]:
        if s["kind"] == "ci":
            lines.append(f"- 失敗した CI {inline(s['name'], 60)}: {s['url']}")
        else:
            lines.append(f"- 修正を求めたレビュー（{inline(s['author'])}）: {s['url']}")
    return lines


def fix_issue_title(pr_number):
    return f"[factory-repair] PR #{int(pr_number)} の修正"


def fix_issue_body(pr, trigger, max_attempts):
    """Same three sections as a development issue, so the runner's parser
    and prompt builder take it unchanged."""
    n, origin, sha = pr["number"], pr["origin_issue"], trigger["sha"]
    lines = [
        fix_marker(n, sha, origin),
        "🤖 factory repair が起票した修正依頼です。担当はローカルの repair が受け取ります。",
        "",
        "## 達成したいこと",
        "",
        f"PR #{n} の下記コミットで見つかった問題を直し、同じ PR ブランチで `{CI_CHECK}` を成功させる。",
        "",
        f"- 元の Issue: #{origin}",
        f"- 対象の PR: #{n} — {pr['url']}",
        f"- 対象の SHA: `{sha}`",
    ]
    lines += _source_lines(trigger)
    lines += [
        "",
        "## 仕様・制約",
        "",
        f"- 変更は `app/` の中だけ。元の Issue #{origin} の完了条件は満たしたままにする。",
        "- 指摘に関係のない箇所は変えない（最小の差分）。",
        f"- 自動の修復は最大 {max_attempts} 回。超えたら人に引き継ぐ。",
    ]
    if trigger["instructions"]:
        lines += ["", "レビューの修正手順（レビュー本文をそのまま表示）:", fenced(trigger["instructions"], 3000)]
    lines += ["", "## 完了条件", ""]
    k = 0
    for f in trigger["findings"]:
        k += 1
        lines.append(f"{k}. {inline(finding_text(f), 400)}")
    for s in trigger["sources"]:
        if s["kind"] == "ci" and not trigger["findings"] and s["name"] != CI_CHECK:
            k += 1
            lines.append(f"{k}. 失敗したチェック {inline(s['name'])} が成功する")
        elif s["kind"] == "review":
            k += 1
            lines.append(f"{k}. レビューの修正手順にすべて対応する")
    lines.append(f"{k + 1}. PR #{n} の最新の SHA で `{CI_CHECK}` が成功する")
    return "\n".join(lines) + "\n"


def pr_note(fix, sha):
    return (
        f"🤖 factory repair: 修正 Issue #{fix['number']} を起票しました（対象 SHA `{sha}`）。"
        "修正はこの PR のブランチに push します。"
    )


def attempt_comment(n, max_attempts, trigger, new_sha, summary="", failure=None):
    lines = [
        attempt_marker(n, trigger["sha"], new_sha),
        f"🤖 factory repair: 修復 {n}/{max_attempts} 回目。",
        "",
        f"- 対象の SHA: `{trigger['sha']}`",
    ]
    lines += _source_lines(trigger)
    if new_sha:
        lines += [f"- 修正コミット: `{new_sha}`（`app/` のみ。push 後、この SHA の `{CI_CHECK}` を待ちます）"]
        if summary:
            lines += ["", "変更の要約（モデルの申告・未検証）:", fenced(summary, 800)]
    else:
        lines += ["- 結果: 修正を push できませんでした", f"- 失敗した段階: `{failure.phase}`",
                  f"- 理由: {inline(str(failure))}"]
        if failure.findings:
            lines += ["", fenced("\n".join(failure.findings[:20]))]
    return "\n".join(lines)


def handoff_comment(attempts, max_attempts, sha):
    return (
        f"{HANDOFF_MARKER}\n🤖 factory repair: 自動の修復は上限（{max_attempts} 回、実施 {attempts} 回）に達しました。"
        f"SHA `{sha}` にまだ問題が残っています。ここからは人が引き継いでください。自動ではこれ以上 push しません。"
    )


def green_comment(sha, ci_url):
    return (
        f"<!-- factory-repair-green sha={sha} -->\n"
        f"🤖 factory repair: SHA `{sha}` で `{CI_CHECK}` が成功しました（{ci_url}）。"
        "この SHA を実装者とは別の担当がレビューし、マージ後にこの Issue を閉じてください。"
    )


def close_comment(pr):
    return f"🤖 factory repair: PR #{pr['number']} がマージされたため閉じます（merge commit `{pr['merge_sha']}`）。"
