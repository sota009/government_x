"""Text the incident agent writes to GitHub.

Same rule as the runner: anything that came from a log or a page appears only
inside code spans. The marker line and the section headings are host-written.

The incident issue is the contract with the resident agent (#30):

  line 1   <!-- factory-incident v=1 key=<12 hex> class=app workflow=<name> run=<id> sha=<40 hex> -->
  author   the factory's own GitHub account
  body     the three sections every development issue has
           (## 達成したいこと / ## 仕様・制約 / ## 完了条件 with numbered criteria)
  line 2   <!-- factory-repairs prs=<n>[,<n>...] -->
           the pull requests whose behaviour the repair restores
  release  the criteria written as the fixed acceptance sentence are the real
           expectations of those pull requests (acceptance.py). The pull request
           that closes this issue is verified on dev against them, and the release
           accepts that it shares them because of line 2 (deploy/release.py
           repair_targets). Nothing internal is asked to appear in the app.
"""
from __future__ import annotations

import re

from repair.signals import finding_text
from runner.render import inline

from .acceptance import acceptance_line, texts

_SHA = r"[0-9a-f]{40}"
_MARKER = re.compile(
    rf"^<!-- factory-incident v=1 key=([0-9a-f]{{12}}) class=(app) workflow=([a-z0-9-]{{1,40}}) "
    rf"run=(\d{{1,15}}) sha=({_SHA}) -->$"
)
LEARNED_MARKER = "<!-- factory-incident-learned -->"
RESOLVED_MARKER = "<!-- factory-incident-resolved -->"
MAX_CRITERIA = 10  # findings and released texts listed; the runner accepts 30 criteria in all


def incident_marker(key, workflow, run_id, sha):
    return f"<!-- factory-incident v=1 key={key} class=app workflow={workflow} run={int(run_id)} sha={sha} -->"


def parse_incident_marker(body):
    """Marker dict when the body starts with a valid marker line, else None."""
    first = (body or "").split("\n", 1)[0].strip()
    m = _MARKER.match(first)
    if not m:
        return None
    return {"key": m.group(1), "class": m.group(2), "workflow": m.group(3),
            "run": int(m.group(4)), "sha": m.group(5)}


def incident_title(workflow, reason):
    what = {"ci-findings": "公開前検査の指摘", "dev-verification": "開発環境での動作確認",
            "stage": "配備物の構成"}.get(reason, "失敗")
    return f"[factory-incident] {workflow}: {what}を app/ の修正で解消する"


def repairs_line(prs):
    return "<!-- factory-repairs prs=" + ",".join(str(int(pr)) for pr in sorted(prs)) + " -->"


def incident_body(incident, release_checks):
    """`release_checks`: {pr: checks} of the pull requests this repair restores."""
    workflow, sha = incident["workflow"], incident["sha"]
    lines = [
        incident_marker(incident["key"], workflow, incident["run_id"], sha),
        repairs_line(release_checks),
        "🤖 factory resilience が起票した障害の修正依頼です。常駐エージェントが通常の開発 Issue と同じ流れで処理します。",
        "",
        "## 達成したいこと",
        "",
        f"`main` の `{workflow}` が下記のコミットで失敗しています。`app/` を直して、同じ検査が成功する状態に戻す。",
        "",
        f"- 失敗した実行: {incident['url']}",
        f"- 対象の SHA: `{sha}`",
        f"- 失敗したジョブ: {inline(', '.join(incident['jobs']) or '-', 120)}",
        f"- 分類: `{incident['kind']}` / `{incident['reason']}`（同じ障害の識別子 `{incident['key']}`）",
        "",
        "## 仕様・制約",
        "",
        "- 変更は `app/` の中だけ。",
        "- 指摘に関係のない箇所は変えない（最小の差分）。公開済みの画面の文言と動作は残す。",
        "- 本番環境は最後に成功した版のままです。この Issue の修正は通常の検査・レビュー・開発環境での確認を通ってから進みます。",
        "- 障害や修正についての文言（番号、記録、注記など）は画面にもファイルにも書かない。",
    ]
    lines += ["", "## 完了条件", ""]
    k = 0
    for f in incident["findings"][:MAX_CRITERIA]:
        k += 1
        lines.append(f"{k}. 次の指摘を解消する: {inline(finding_text(f), 400)}")
    # What the restored pull requests must show: the release verifies the repair against these.
    for text in texts(release_checks) or []:
        k += 1
        lines.append(f"{k}. {acceptance_line(text)}")
    if incident["reason"] == "stage":
        k += 1
        lines.append(f"{k}. `app/` が静的ファイルだけで構成され、`app/index.html` がある")
    lines.append(f"{k + 1}. マージ後の `main` で `{workflow}` が成功する（自動で再検証されます）")
    return "\n".join(lines) + "\n"


def learned_comment(lesson_ids):
    listed = "\n".join(f"- `{i}`" for i in lesson_ids)
    return (
        f"{LEARNED_MARKER}\n🤖 factory resilience: この修復が上限に達した原因を、再発防止として登録しました。\n\n{listed}\n\n"
        "次回以降の生成では、この規則が指示に加わり、PR を作る前の検査でも確認されます。"
    )


def resolved_comment(url):
    return f"{RESOLVED_MARKER}\n🤖 factory resilience: 後続の実行が成功したため、再検証を完了しました。\n\n- 成功した実行: {url}"
