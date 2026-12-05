"""Fixtures: a local bare repository is the git side, FakeGitHub the API side.
No network, no real credentials. The git and model stand-ins are the runner's."""

import importlib.util
import os
import unittest

if importlib.util.find_spec("runner") is None:  # repair/ builds on the runner package
    raise unittest.SkipTest("runner/ is not in this tree; repair needs it (use PYTHONPATH until both are on main)")

from runner.tests.helpers import StubGenerator, TempDirMixin, git, make_remote, remote_sha  # noqa: E402

from repair.loop import Config, Repairer  # noqa: E402

__all__ = ["StubGenerator", "TempDirMixin", "git", "remote_sha", "Clock", "FakeGitHub", "RepairCase", "page", "runs"]

ME = "o-shina"
BRANCH = "factory/issue-12"
BROKEN_LINK = '<a href="missing-demo-page.html">デモ詳細</a>'
ORIGIN_BODY = "## 達成したいこと\n\n窓口の案内\n\n## 仕様・制約\n\n- 静的\n\n## 完了条件\n\n1. 表示される\n"


def page(extra=""):
    return (
        '<!doctype html>\n<html lang="ja">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>デモ</title>\n</head>\n'
        f"<body>\n<h1>架空のデモ</h1>\n{extra}\n</body>\n</html>\n"
    )


def output(extra="", path="app/index.html"):
    return {"summary": "リンクを直しました", "files": [{"path": path, "content": page(extra)}], "criteria": []}


def runs(ok, base=100):
    """Check runs as GitHub reports them for one commit."""
    def run(i, name, good):
        return {"id": base + i, "name": name, "status": "completed", "app": "github-actions",
                "conclusion": "success" if good else "failure", "url": f"https://example.invalid/runs/{base + i}"}
    return [run(1, "ci-static", True), run(2, "ci-site", ok), run(3, "factory-ci", ok)]


SITE_LOG = (
    '2026-01-01T00:00:00Z CHECK_RESULT {"type":"check_result","check":"ci-site","status":"fail","findings":'
    '[{"check":"ci-site","rule":"broken-link","path":"app/index.html","line":9,"level":"error",'
    '"message":"missing-demo-page.html does not exist"}],"notes":[]}\n'
)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeGitHub:
    """In-memory issues and comments; the PR head follows the bare repository."""

    def __init__(self, bare, login=ME):
        self.bare = bare
        self.login = login
        self.pr = {
            "number": 15, "title": "[factory] Issue #12", "url": "https://example.invalid/pull/15",
            "state": "OPEN", "cross_repo": False, "head_ref": BRANCH, "base": "main",
            "author": login, "files": ["app/index.html"], "merge_sha": "",
        }
        self.issues = {12: {"number": 12, "title": "窓口の案内", "body": ORIGIN_BODY, "state": "OPEN",
                            "assignees": [], "labels": [], "url": "https://example.invalid/issues/12", "user": login}}
        self.comments = {}
        self.reviews = []
        self.writes = []
        self.ci = self.ci_from_tree  # sha -> check runs
        self.next_issue = 40
        self.tick = 0

    def ci_from_tree(self, sha):
        return runs("missing-demo-page" not in git(self.bare, "show", f"{sha}:app/index.html"))

    def viewer_login(self):
        return self.login

    def get_pr(self, number):
        assert number == 15
        pr = dict(self.pr, head_sha=remote_sha(self.bare, self.pr["head_ref"]) or "")
        pr.setdefault("changed_files", len(pr["files"]))
        return pr

    def check_runs(self, sha):
        return self.ci(sha)

    def job_log(self, job_id):
        return SITE_LOG

    def get_issue(self, number):
        issue = self.issues[number]
        return dict(issue, assignees=list(issue["assignees"]))

    def list_own_issues(self, login):
        return [dict(i) for i in self.issues.values() if i["user"] == login]

    def issue_comments(self, number):
        return list(self.comments.get(number, []))

    def pr_reviews(self, number):
        return list(self.reviews)

    def comment(self, number, body, user=None):
        self.tick += 1
        self.writes.append(("comment", number))
        self.comments.setdefault(number, []).append({
            "user": user or self.login, "body": body, "at": f"2026-01-01T00:00:{self.tick:02d}Z",
            "url": f"https://example.invalid/comment/{self.tick}",
        })

    def add_assignee(self, number, login):
        self.writes.append(("assign", number))
        self.issues[number]["assignees"].append(login)

    def create_issue(self, title, body):
        number = self.next_issue
        self.next_issue += 1
        self.writes.append(("create_issue", number))
        self.issues[number] = {"number": number, "title": title, "body": body, "state": "OPEN", "assignees": [],
                               "labels": [], "url": f"https://example.invalid/issues/{number}", "user": self.login}
        return {"number": number, "url": self.issues[number]["url"]}

    def close_issue(self, number, body):
        self.writes.append(("close_issue", number))
        self.issues[number]["state"] = "CLOSED"

    def fix_issues(self):
        return [i for i in self.issues.values() if "factory-repair pr=15" in i["body"]]


class RepairCase(TempDirMixin, unittest.TestCase):
    """main has a good app/; the PR branch adds one broken local link."""

    def setUp(self):
        super().setUp()
        self.bare = make_remote(self.tmp, {"README.md": "# demo\n", "ci/x.py": "X = 1\n", "app/index.html": page()})
        self.seed = os.path.join(self.tmp, "seed")
        git(self.seed, "checkout", "-q", "-b", BRANCH)
        self.head = self.push_page(page(BROKEN_LINK))
        self.gh = FakeGitHub(self.bare)
        self.clock = Clock()
        self.logs = []

    def push_page(self, text, path="app/index.html"):
        full = os.path.join(self.seed, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
        git(self.seed, "add", "-A")
        git(self.seed, "commit", "-q", "-m", "change")
        git(self.seed, "push", "-q", self.bare, BRANCH)
        return git(self.seed, "rev-parse", "HEAD")

    def config(self, state="state", **over):
        over.setdefault("wait_seconds", 60)
        return Config(repo="demo/app", pr_number=15, remote_url=self.bare,
                      state_dir=os.path.join(self.tmp, state), assume_yes=True, node="", **over)

    def repairer(self, generator=None, state="state", **over):
        generator = generator or StubGenerator(output())
        return Repairer(self.config(state, **over), self.gh, generator, log=self.logs.append,
                        sleep=self.clock.sleep, clock=self.clock)

    def head_now(self):
        return remote_sha(self.bare, BRANCH)

    def branches(self):
        return sorted(git(self.bare, "for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines())
