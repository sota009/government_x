"""GitHub access for the controller, through the `gh` CLI.

Only this module uses GitHub credentials. Untrusted text is passed on stdin
or as a single argv element, never through a shell.
"""

import json
import subprocess

from .errors import PreconditionError, RunnerError


class GitHubError(RunnerError):
    pass


class GhClient:
    def __init__(self, repo, gh_bin="gh"):
        self.repo = repo
        self.gh_bin = gh_bin

    def _run(self, args, stdin=None):
        try:
            proc = subprocess.run(
                [self.gh_bin] + args, input=stdin, capture_output=True, text=True, timeout=120
            )
        except FileNotFoundError:
            raise PreconditionError(f"gh が見つかりません: {self.gh_bin}") from None
        except subprocess.TimeoutExpired:
            raise GitHubError(f"gh {args[0]} がタイムアウトしました") from None
        if proc.returncode != 0:
            raise GitHubError(f"gh {' '.join(args[:2])} failed: {proc.stderr.strip()[-400:]}")
        return proc.stdout

    def viewer_login(self):
        return self._run(["api", "user", "--jq", ".login"]).strip()

    def get_issue(self, number):
        data = json.loads(
            self._run([
                "issue", "view", str(number), "--repo", self.repo,
                "--json", "number,title,body,state,assignees,labels,url",
            ])
        )
        return {
            "number": data["number"],
            "title": data.get("title") or "",
            "body": data.get("body") or "",
            "state": (data.get("state") or "").upper(),
            "assignees": [a["login"] for a in data.get("assignees") or []],
            "labels": [l["name"] for l in data.get("labels") or []],
            "url": data.get("url") or "",
        }

    def add_assignee(self, number, login):
        self._run(["issue", "edit", str(number), "--repo", self.repo, "--add-assignee", login])

    def remove_assignee(self, number, login):
        self._run(["issue", "edit", str(number), "--repo", self.repo, "--remove-assignee", login])

    def comment(self, number, body):
        self._run(["issue", "comment", str(number), "--repo", self.repo, "--body-file", "-"], stdin=body)

    def find_pr(self, branch):
        """Most relevant PR for the head branch: open, else merged, else closed."""
        prs = json.loads(
            self._run([
                "pr", "list", "--repo", self.repo, "--head", branch, "--state", "all",
                "--json", "number,url,state", "--limit", "20",
            ])
        )
        for state in ("OPEN", "MERGED", "CLOSED"):
            for pr in prs:
                if (pr.get("state") or "").upper() == state:
                    return {"number": pr["number"], "url": pr["url"], "state": state}
        return None

    def create_pr(self, branch, base, title, body):
        out = self._run(
            [
                "pr", "create", "--repo", self.repo, "--head", branch, "--base", base,
                "--title", title, "--body-file", "-",
            ],
            stdin=body,
        )
        lines = [l.strip() for l in out.splitlines() if l.strip().startswith("https://")]
        return lines[-1] if lines else out.strip()


class OfflineGitHub:
    """Stand-in for demos and tests: the issue comes from a local file and
    every write is only recorded. Nothing leaves the machine."""

    def __init__(self, issue, login="local-operator"):
        self.issue = issue
        self.login = login
        self.comments = []
        self.prs = {}
        self.calls = []

    def viewer_login(self):
        return self.login

    def get_issue(self, number):
        if number != self.issue["number"]:
            raise GitHubError(f"issue #{number} not found")
        return dict(self.issue, assignees=list(self.issue["assignees"]))

    def add_assignee(self, number, login):
        self.calls.append(("add_assignee", login))
        if login not in self.issue["assignees"]:
            self.issue["assignees"].append(login)

    def remove_assignee(self, number, login):
        self.calls.append(("remove_assignee", login))
        if login in self.issue["assignees"]:
            self.issue["assignees"].remove(login)

    def comment(self, number, body):
        self.calls.append(("comment", body))
        self.comments.append(body)

    def find_pr(self, branch):
        return self.prs.get(branch)

    def create_pr(self, branch, base, title, body):
        self.calls.append(("create_pr", branch))
        url = f"offline://pull/{branch}"
        self.prs[branch] = {"number": 0, "url": url, "state": "OPEN", "title": title, "body": body, "base": base}
        return url


def offline_issue(number, path):
    """Build an issue dict from a local Markdown file (first `# ` line = title)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    title = f"Issue {number}"
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        title = lines[0][2:].strip()
        text = "\n".join(lines[1:])
    return {
        "number": number, "title": title, "body": text, "state": "OPEN",
        "assignees": [], "labels": [], "url": f"offline://issues/{number}",
    }
