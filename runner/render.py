"""Text the controller posts to GitHub.

Issue text and model text are untrusted. They only ever appear inside code
spans or code fences, where GitHub does not expand @mentions, #references or
closing keywords. Commit messages contain no untrusted text at all.
"""

import hashlib
import json
import re

from . import __version__


def inline(text, limit=240):
    flat = " ".join(str(text).split()).replace("`", "'")
    if len(flat) > limit:
        flat = flat[: limit - 1] + "…"
    return f"`{flat or '-'}`"


def fenced(text, limit=1500):
    body = str(text).replace("```", "'''").replace("~~~", "'''").strip()
    if len(body) > limit:
        body = body[: limit - 1] + "…"
    return "```text\n" + (body or "-") + "\n```"


def clean_title(title, limit=70):
    flat = " ".join(str(title).split())
    flat = re.sub(r"[^\w \-・、。（）()「」.,:/+]", "", flat)
    return flat[:limit].strip() or "untitled"


def branch_name(issue_number):
    return f"factory/issue-{int(issue_number)}"


def claim_message(issue_number, run_id):
    return f"factory: claim issue #{issue_number}\n\nrun: {run_id}\n"


def commit_message(issue_number, run_id):
    return (
        f"factory: implement issue #{issue_number}\n\n"
        f"Refs #{issue_number}\nrun: {run_id}\nrunner: {__version__}\n"
    )


FAILURE_HEADING = "🤖 factory runner は PR を作成できませんでした。"


def start_comment(login, branch, run_id):
    return (
        f"🤖 factory runner が着手しました。\n\n"
        f"- 担当: {inline(login)}\n- ブランチ: `{branch}`\n- run: `{run_id}`\n\n"
        "このブランチが存在する間、ほかの runner はこの Issue に着手しません。"
    )


def failure_comment(branch, run_id, phase, message, findings, released):
    lines = [
        FAILURE_HEADING,
        "",
        f"- run: `{run_id}`",
        f"- 失敗した段階: `{phase}`",
        f"- 理由: {inline(message)}",
    ]
    if findings:
        lines += ["", "指摘（モデル出力由来の文字列を含むため、コードとして表示）:", fenced("\n".join(findings[:20]))]
    lines.append("")
    if released:
        lines.append(f"着手の表示（ブランチ `{branch}` と担当）は解除しました。同じコマンドで再実行できます。")
    else:
        lines.append(f"⚠️ 着手の解除が完了していません。`python3 -m runner release` で `{branch}` を解除してください。")
    return "\n".join(lines)


def failure_phase(body):
    """The phase a failure comment (as written above) reports, else None. Model text comes only after that line."""
    lines = (body or "").split("\n")
    if len(lines) < 4 or lines[0] != FAILURE_HEADING:
        return None
    m = re.fullmatch(r"- 失敗した段階: `([a-z]+)`", lines[3])
    return m.group(1) if m else None


def pr_title(issue_number, title):
    return f"[factory] Issue #{issue_number}: {clean_title(title)}"


_PR_TEXT = {
    "ja": {
        "intro": "このPRは factory runner がローカルで作成しました。「モデルの申告」は未検証の出力です。完了条件はレビューで確認してください。",
        "issue": "## 実装Issue", "criteria": "## 完了条件（Issue #{n} の「完了条件」より）", "criterion": "完了条件",
        "refs": "参照", "claim": "モデルの申告", "no_claim": "申告なし", "summary": "## 変更の要約（モデルの申告）",
        "files": "## 変更ファイル（app/ のみ）", "service": "## 行政手続き API の宣言", "service_file": "`app/service.json`（version %d）: ",
        "none": "なし", "tests": "## ローカル固定テスト", "result": "結果: 合格（{count} 項目、生成コードは実行していません）",
        "not_run": "未実行（合格ではありません。同じ SHA の `factory-ci` が検査します）: ", "sep": "、", "run": "## 実行情報",
    },
    "en": {
        "intro": "This pull request was created locally by the factory runner. \"Model's claim\" is unverified output. "
                 "Check the acceptance criteria in review.",
        "issue": "## Implementation issue", "criteria": "## Acceptance criteria (from \"Acceptance criteria\" of issue #{n})",
        "criterion": "Acceptance criterion", "refs": "References", "claim": "Model's claim", "no_claim": "no claim",
        "summary": "## Summary of changes (model's claim)", "files": "## Changed files (app/ only)",
        "service": "## Administrative procedure API declaration", "service_file": "`app/service.json` (version %d): ",
        "none": "none", "tests": "## Local fixed tests", "result": "Result: passed ({count} checks; generated code was not executed)",
        "not_run": "Not run (not a pass; `factory-ci` checks them on the same SHA): ", "sep": ", ", "run": "## Run information",
    },
}


def pr_body(issue, spec, output, plan, checks_run, meta):
    """Text follows the language of the issue's headings (`spec.lang`); the markers and ids never change."""
    t = _PR_TEXT["en" if getattr(spec, "lang", "ja") == "en" else "ja"]
    n = issue["number"]
    url = issue["url"]
    how = {}
    for item in output.get("criteria", []):
        how.setdefault(item["number"], item["how"])
    lines = [
        f"Closes #{n}",
        "",
        t["intro"],
        "",
        t["issue"],
        f"- #{n} — {url}",
        "",
        t["criteria"].format(n=n),
    ]
    for c in spec.criteria:
        lines.append(f"- [ ] **{t['criterion']} {c.number}** ([#{n}]({url})): {inline(c.text)}")
        if c.links:
            lines.append(f"  - {t['refs']}: " + " ".join(inline(l, 120) for l in c.links[:5]))
        lines.append(f"  - {t['claim']}: {inline(how.get(c.number, t['no_claim']))}")
    lines += ["", t["summary"], fenced(output.get("summary", "")), ""]
    lines.append(t["files"])
    files = []
    for path, data in plan:
        digest = hashlib.sha256(data).hexdigest()
        files.append({"path": path, "bytes": len(data), "sha256": digest})
        lines.append(f"- `{path}` — {len(data)} bytes, sha256 `{digest[:12]}`")
    service = meta.get("service")
    if service:  # validated by the host (runner/service_contract.py), not model text
        lines += ["", t["service"], t["service_file"] % service["version"]
                  + " ".join(f"`{p}`" for p in service["procedures"])]
        for procedure, flow in (service.get("workflows") or {}).items():  # ids and enumerated names only; the title
            lines.append(f"- `{procedure}`: reuse " + " ".join(f"`{x}`" for x in flow["reuse"])  # is in the marker below
                         + " / persist " + (" ".join(f"`{x}`" for x in flow["persist"]) or t["none"]))
    lines += [
        "",
        t["tests"],
        t["result"].format(count=len(checks_run)),
        "",
        " ".join(f"`{c}`" for c in checks_run),
        "",
        *([(t["not_run"] + t["sep"].join(inline(item, 200) for item in meta["not_run"])), ""]
          if meta.get("not_run") else []),
        t["run"],
        f"- run: `{meta['run_id']}`",
        f"- base: `{meta['base_sha']}`",
        f"- branch: `{meta['branch']}`",
        f"- generator: `{meta['generator']}`",
        f"- runner: `{__version__}`",
        "",
    ]
    marker = {
        "issue": n,
        "run_id": meta["run_id"],
        "base_sha": meta["base_sha"],
        "branch": meta["branch"],
        "criteria": [c.number for c in spec.criteria],
        "files": files,
        "checks": list(checks_run),
    }
    if service:
        marker["service"] = service
    lines.append("<!-- factory-runner " + json.dumps(marker, ensure_ascii=True, sort_keys=True) + " -->")
    return "\n".join(lines) + "\n"
