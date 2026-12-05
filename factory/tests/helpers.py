"""Fixtures: a local bare repository is the git side, `Hub` the GitHub side.

No network, no real gh, claude or codex. The runner, the repair loop and the
coordinator under test are the real ones; only the model output and GitHub's
answers are stand-ins. The hub keeps GitHub's rules that matter here: a PR's
head follows its branch, check runs and verdicts belong to one commit, a merge
needs the exact head SHA, and merging a PR that says `Closes #N` closes N.
"""

import json
import os
import re
import subprocess
import threading
import unittest

from gov_gate.tests.helpers import declare
from intake.errors import IntakeError
from intake.formatter import Formatted, render_issue_body, validate_formatted
from intake.issue_form import FORM_HEADING, FORM_LABELS, form_service
from repair.tests.helpers import SITE_LOG, Clock, page, runs
from reviewer.review import Review, render_comment
from runner.github import GitHubError
from runner.tests.helpers import TempDirMixin, git, make_remote, remote_sha

from factory.flow import Coordinator, Settings, State

__all__ = ["ME", "REPO", "Hub", "FlowCase", "Formatter", "Model", "form_body", "page", "git", "remote_sha"]

ME = "o-shina"
REPO = "demo/app"
FORMATTED = {
    "title": "夏祭りの紹介ページを作る",
    "goal": ["来場者が夏祭りの日程を確認できる"],
    "spec": ["HTML と CSS だけで動く", "すべて架空の内容にする"],
    "done": ["日程が表示される", "架空である旨が表示される"],
}


def source_body(seed=1, kind="intake"):
    body = render_issue_body(Formatted.from_dict(FORMATTED), f"{seed:024x}")
    if kind == "intake":
        return body
    marker = f"<!-- factory-incident v=1 key={seed:012x} class=app workflow=pr-checks run=47481179133 sha={'c' * 40} -->"
    return marker + "\n" + body.rsplit("<!-- intake", 1)[0]  # what resilience/ files: its marker on the first line


def form_body(text="架空の商店街の夏祭りを紹介するページを作ってほしい。日程と出店の一覧を載せる。"):
    """What GitHub stores for the request form: the one field's heading, a blank line, the text."""
    return f"{FORM_HEADING}\n\n{text}"


class Formatter:
    """Stands in for the intake's `claude -p` (tools off): a fixed spec, checked by the real validator."""

    def __init__(self, fail=0):
        self.calls, self.fail = [], fail

    def format(self, request_text):
        self.calls.append(request_text)
        if len(self.calls) <= self.fail:
            raise IntakeError("agent_failed", "整形に失敗しました。", 502)
        return validate_formatted(dict(FORMATTED, verify=["夏祭りのご案内"]), need_verify=True)


class Model:
    """Stands in for `claude -p`: one page per issue, rewritten on a repair.
    `bad` returns output the host refuses (a file outside app/). When the fixed
    instructions ask for the API declaration it writes one, and when they carry the government
    pack's rules it writes the manifest for the capabilities they name, unless `static_only`."""

    name = "stub"

    def __init__(self, bad=False, static_only=False):
        self.bad, self.static_only, self.calls = bad, static_only, []

    def generate(self, system, user):
        payload = json.loads(user.split("\n", 1)[1])
        repair = "repair" in payload
        number = (payload["original_issue"] if repair else payload["issue"])["number"]
        self.calls.append(("repair" if repair else "implement", number))
        if self.bad:
            return {"summary": "x", "files": [{"path": "ci/evil.py", "content": "X = 1\n"}], "criteria": []}
        extra = f"<p>修正 {len(self.calls)}</p>" if repair else "<p>夏祭り（架空）</p>"
        files = [{"path": f"app/issue-{number}.html", "content": page(extra)}]
        if "`app/service.json` を必ず" in system and not self.static_only:
            files.append({"path": "app/service.json", "content": (
                '{"version": 2, "procedures": ["move-in"], "workflows": {"move-in": '
                '{"title": "転入の届出", "reuse": ["identity", "address"], "persist": ["current_address"]}}}\n')})
        out = {"summary": "作りました", "criteria": [], "files": files}
        selected = re.search(r"この Issue は行政機能 ([a-z, -]+) を選択しています", system)
        if selected and not self.static_only:  # the government pack's rules ask for the manifest of those capabilities
            declare(out, selected.group(1).split(", "))
        return out


class Hub:
    def __init__(self, bare, login=ME):
        self.bare, self.login = bare, login
        self.issues, self.prs, self.comments, self.reviews = {}, {}, {}, {}
        self.ci = {}  # sha -> pass | fail | pending; a commit without an entry passes
        self.writes = []  # every change made through the API, in order
        self.auto_close = True
        self.next, self.tick = 40, 0
        self.atomic = threading.Lock()  # GitHub applies one merge at a time

    # --- test set-up (not counted as writes) -------------------------------
    def add_issue(self, body=None, user=None, title="夏祭りの紹介ページを作る", state="OPEN", labels=()):
        number, self.next = self.next, self.next + 1
        self.issues[number] = {"number": number, "title": title, "body": source_body(number) if body is None else body,
                               "state": state, "assignees": [], "labels": list(labels), "user": user or self.login,
                               "url": f"https://example.invalid/issues/{number}"}
        return number

    def add_pr(self, head_ref, body="", user=None, **over):
        number, self.next = self.next, self.next + 1
        self.prs[number] = {"number": number, "title": "PR", "body": body, "state": "OPEN", "head_ref": head_ref,
                            "base": "main", "author": user or self.login, "cross_repo": False, "draft": False,
                            "merge_sha": "", "url": f"https://example.invalid/pull/{number}", **over}
        return number

    def review(self, number, verdict="approved", sha=None, user=None):
        """What the reviewer process leaves on the PR for one commit."""
        fixes = [] if verdict == "approved" else [{"path": "app/index.html", "problem": "日程がない", "fix": "日程を書く"}]
        criteria = [{"criterion": "日程が表示される", "met": verdict == "approved", "evidence": "app/ の本文"}]
        body = render_comment(Review(verdict, "確認した。", criteria, fixes), sha or self.head(number), "Codex CLI（test）")
        self._comment(number, body, user or self.login)

    def head(self, number):
        pr = self.prs[number]
        return pr.get("head_sha") or remote_sha(self.bare, pr["head_ref"]) or ""

    def push_main(self, path, text):
        """Somebody else's change lands on main."""
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.bare, input=text, text=True,
                              capture_output=True, check=True).stdout.strip()
        index = os.path.join(self.bare, "tmp-index")
        env = dict(os.environ, GIT_INDEX_FILE=index)
        subprocess.run(["git", "read-tree", "main"], cwd=self.bare, env=env, check=True)
        subprocess.run(["git", "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}"], cwd=self.bare,
                       env=env, check=True)
        tree = subprocess.run(["git", "write-tree"], cwd=self.bare, env=env, capture_output=True, text=True,
                              check=True).stdout.strip()
        os.remove(index)
        sha = git(self.bare, "commit-tree", tree, "-p", "main", "-m", "other work")
        git(self.bare, "update-ref", "refs/heads/main", sha)
        return sha

    def _comment(self, number, body, user):
        self.tick += 1
        self.comments.setdefault(number, []).append({
            "user": user, "body": body, "at": f"2026-01-01T00:{self.tick // 60:02d}:{self.tick % 60:02d}Z",
            "url": f"https://example.invalid/comment/{self.tick}"})

    def _files(self, sha):
        return git(self.bare, "diff", "--name-only", f"main...{sha}").splitlines() if sha else []

    # --- runner's client ---------------------------------------------------
    def viewer_login(self):
        return self.login

    def get_issue(self, number):
        if number not in self.issues:
            raise GitHubError(f"issue #{number} not found")
        issue = self.issues[number]
        return dict(issue, assignees=list(issue["assignees"]))

    def add_assignee(self, number, login):
        self.writes.append(("assign", number))
        self.issues[number]["assignees"].append(login)

    def remove_assignee(self, number, login):
        self.writes.append(("unassign", number))
        self.issues[number]["assignees"].remove(login)

    def comment(self, number, body):
        self.writes.append(("comment", number))
        self._comment(number, body, self.login)

    def find_pr(self, branch):
        for state in ("OPEN", "MERGED", "CLOSED"):
            for pr in self.prs.values():
                if (pr["head_ref"] == branch and pr["state"] == state
                        and not pr["cross_repo"] and pr["author"] == self.login):  # as FlowGh.find_pr filters
                    return {"number": pr["number"], "url": pr["url"], "state": state}
        return None

    def create_pr(self, branch, base, title, body):
        if any(p["head_ref"] == branch and p["state"] == "OPEN" for p in self.prs.values()):
            raise GitHubError("a pull request for this branch already exists")
        number = self.add_pr(branch, body, title=title, base=base)
        self.writes.append(("create_pr", number))
        return self.prs[number]["url"]

    # --- repair's client ---------------------------------------------------
    def get_pr(self, number):
        pr = self.prs[number]
        files = pr["files"] if "files" in pr else self._files(self.head(number))
        return dict(pr, head_sha=self.head(number), files=files, changed_files=pr.get("changed_files", len(files)))

    def check_runs(self, sha):
        state = self.ci.get(sha, "pass")
        if state == "pending":
            return [{"id": 1, "name": "factory-ci", "status": "in_progress", "conclusion": None, "app": "github-actions",
                     "url": "https://example.invalid/runs/1"}]
        return runs(state == "pass")

    def job_log(self, job_id):
        return SITE_LOG

    def issue_comments(self, number):
        return list(self.comments.get(number, []))

    def pr_reviews(self, number):
        return list(self.reviews.get(number, []))

    def list_own_issues(self, login):
        return [dict(i) for i in self.issues.values() if i["user"] == login]

    def create_issue(self, title, body):
        number = self.add_issue(body, title=title)
        self.writes.append(("create_issue", number))
        return {"number": number, "url": self.issues[number]["url"]}

    def close_issue(self, number, body):
        self.writes.append(("close_issue", number))
        self.issues[number]["state"] = "CLOSED"
        self._comment(number, body, self.login)

    # --- coordinator's client ----------------------------------------------
    def open_items(self, login):
        items = [dict(i, state="open", is_pr=False) for i in self.issues.values()
                 if i["state"] == "OPEN" and i["user"] == login]
        items += [{"number": p["number"], "title": p["title"], "body": p["body"], "state": "open", "url": p["url"],
                   "user": p["author"], "is_pr": True} for p in self.prs.values()
                  if p["state"] == "OPEN" and p["author"] == login]
        return items

    def open_form_items(self):
        return [dict(i, state="open", is_pr=False) for i in self.issues.values()
                if i["state"] == "OPEN" and all(name in (i.get("labels") or []) for name in FORM_LABELS)]

    def edit_issue(self, number, title, body):
        self.writes.append(("edit_issue", number))
        self.issues[number].update(title=title, body=body)

    def open_prs(self, base):
        return [{"number": p["number"], "state": "open", "draft": p["draft"], "body": p["body"], "user": p["author"],
                 "base": {"ref": p["base"], "sha": remote_sha(self.bare, p["base"])},
                 "head": {"ref": p["head_ref"], "sha": self.head(p["number"]),
                          "repo": {"full_name": "fork/app" if p["cross_repo"] else REPO}}}
                for p in self.prs.values() if p["state"] == "OPEN" and p["base"] == base]

    def behind_by(self, base, sha):
        return int(git(self.bare, "rev-list", "--count", f"{sha}..{base}"))

    def merge_pr(self, number, sha):
        with self.atomic:
            return self._merge(number, sha)

    def _merge(self, number, sha):
        pr = self.prs[number]
        if pr["state"] != "OPEN" or pr["draft"] or self.head(number) != sha:
            raise GitHubError("409: head branch was modified or the pull request is not mergeable")
        merge = subprocess.run(["git", "merge-tree", "--write-tree", pr["base"], sha], cwd=self.bare,
                               capture_output=True, text=True)
        if merge.returncode != 0:
            raise GitHubError("405: merge conflict")
        commit = git(self.bare, "commit-tree", merge.stdout.strip(), "-p", pr["base"], "-p", sha, "-m", "merge")
        git(self.bare, "update-ref", f"refs/heads/{pr['base']}", commit)
        pr.update(state="MERGED", merge_sha=commit, head_sha=sha)
        self.writes.append(("merge", number))
        if self.auto_close:
            for n, issue in self.issues.items():
                if f"Closes #{n}\n" in pr["body"]:
                    issue["state"] = "CLOSED"
        return commit


class FlowCase(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.bare = make_remote(self.tmp, {"README.md": "# demo\n", "ci/x.py": "X = 1\n", "app/index.html": page()})
        self.hub = Hub(self.bare)
        self.model = Model()
        self.formatter = Formatter()
        self.clock = Clock()
        self.logs = []
        self.gate_revision = "1" * 12  # ci.gate.revision of the checkout the service runs from

    def coordinator(self, state="flow", **over):
        """A new one each time = the service was restarted. Another `state` = another machine."""
        cfg = Settings(repo=REPO, login=ME, remote_url=self.bare,
                       runner_state_dir=os.path.join(self.tmp, state + "-runner"), node="", **over)
        intake_dir = os.path.join(self.tmp, state, "form-intake")
        return Coordinator(cfg, self.hub, self.model, State(os.path.join(self.tmp, state)), log=self.logs.append,
                           clock=self.clock, sleep=self.clock.sleep, gate_revision=self.gate_revision,
                           form_intake=lambda number: form_service(self.formatter, intake_dir, REPO, number))

    def tick(self, **over):
        return {(o.kind, o.number): o.status for o in self.coordinator(**over).tick()}

    def pr_of(self, issue):
        found = self.hub.find_pr(f"factory/issue-{issue}")
        return found["number"] if found else None

    def wrote(self, kind):
        return [n for k, n in self.hub.writes if k == kind]

    def main_files(self):
        return sorted(git(self.bare, "ls-tree", "-r", "--name-only", "main").splitlines())
