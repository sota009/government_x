"""Test doubles. No network, no real gh, no real codex."""
from __future__ import annotations

import copy
import os
import stat
import textwrap
from pathlib import Path

from reviewer.errors import GitHubError, ModelError

REPO = "example-org/example-repo"
LOGIN = "o-shina"
SHA_A, SHA_B, SHA_C, BASE_SHA = "a" * 40, "b" * 40, "c" * 40, "0" * 40

ISSUE_BODY = "## 達成したいこと\n\n- 架空の商店街の夏祭りを紹介する\n\n## 完了条件\n\n- [ ] 日程が表示される\n"
DIFF = "diff --git a/app/index.html b/app/index.html\n+<h1>夏祭り（架空）</h1>\n"

APPROVED = {
    "verdict": "approved", "summary": "完了条件を満たしている。",
    "criteria": [{"criterion": "日程が表示される", "met": True, "evidence": "app/index.html の見出しの下に日程がある"}],
    "fixes": [],
}
CHANGES = {
    "verdict": "changes-requested", "summary": "日程が表示されていない。",
    "criteria": [{"criterion": "日程が表示される", "met": False, "evidence": "app/index.html に日程の記述がない"}],
    "fixes": [{"path": "app/index.html", "problem": "日程がない", "fix": "見出しの下に日程を書く"}],
}


def pr(number, sha, issue=None, **over):
    data = {
        "number": number, "state": "open", "draft": False, "title": f"PR {number}", "body": "説明",
        "head": {"ref": f"factory/issue-{issue or number}", "sha": sha, "repo": {"full_name": REPO}},
        "base": {"ref": "main", "sha": BASE_SHA},
    }
    data.update(over)
    return data


class FakeGh:
    """In-memory GitHub. It has no check-run API at all: the reviewer must not need CI."""

    def __init__(self, prs=()):
        self.repo, self.login = REPO, LOGIN
        self.prs = {p["number"]: p for p in prs}
        self.issue_bodies = {}
        self.posted = {}  # pr number -> [ {user, body, url} ]
        self.fail = {}  # method name -> remaining failures
        self.calls = []
        self.on_get_pr = None

    def _maybe_fail(self, name):
        self.calls.append(name)
        if self.fail.get(name, 0) > 0:
            self.fail[name] -= 1
            raise GitHubError(f"temporary failure in {name}")

    def list_open_prs(self, base):
        self._maybe_fail("list_open_prs")
        return [copy.deepcopy(p) for p in self.prs.values() if p["state"] == "open" and p["base"]["ref"] == base]

    def get_pr(self, number):
        self._maybe_fail("get_pr")
        if self.on_get_pr:
            self.on_get_pr(number)
        return copy.deepcopy(self.prs[number])

    def get_issue(self, number):
        self._maybe_fail("get_issue")
        return {"number": number, "title": f"Issue {number}", "body": self.issue_bodies.get(number, ISSUE_BODY)}

    def diff(self, base_sha, head_sha):
        self._maybe_fail("diff")
        return DIFF + f"+<!-- {head_sha} -->\n"

    def comments(self, number):
        self._maybe_fail("comments")
        return list(self.posted.get(number, []))

    def post_comment(self, number, body):
        self._maybe_fail("post_comment")
        url = f"https://github.com/{REPO}/pull/{number}#issuecomment-{len(self.posted.get(number, [])) + 1}"
        self.posted.setdefault(number, []).append({"user": self.login, "body": body, "url": url})
        return url

    def push(self, number, sha):
        self.prs[number]["head"]["sha"] = sha


class FakeModel:
    """Answers per head SHA found in the prompt; records every prompt it was given."""

    def __init__(self, default=None):
        self.default = default if default is not None else APPROVED
        self.by_sha = {}
        self.fail = {}  # sha -> remaining failures
        self.prompts = []
        self.before_answer = None

    def version(self):
        return "codex-cli 0.0.0-test"

    def review(self, prompt):
        self.prompts.append(prompt)
        sha = next((s for s in (SHA_A, SHA_B, SHA_C) if s in prompt), None)
        if self.fail.get(sha, 0) > 0:
            self.fail[sha] -= 1
            raise ModelError("model unavailable")
        if self.before_answer:
            self.before_answer(sha)
        return copy.deepcopy(self.by_sha.get(sha, self.default))


def write_script(directory: Path, name: str, source: str) -> str:
    path = Path(directory) / name
    path.write_text("#!/usr/bin/env python3\n" + textwrap.dedent(source), encoding="utf-8")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return str(path)
