"""Fixtures: an in-memory GitHub. No network, no credentials, no live incident."""
import copy
import json
import os
import tempfile

from runner.github import GitHubError

from resilience.agent import Agent, Policy, State
from resilience.lessons import Lessons

ME = "factory-bot"
REPO = "demo/app"
RELEASE = ".github/workflows/release.yml"
CHECKS = ".github/workflows/pr-checks.yml"
SHA = "a" * 40
T0 = 1_800_000_000.0  # the fake clock starts here
STAMP = "2027-01-15T08:00:00Z"  # == T0


def check_result_log(*findings):
    """A job log line as ci/common.py prints it."""
    items = [{"check": "ci-site", "rule": rule, "path": path, "line": 3, "level": "error", "message": message}
             for rule, path, message in findings]
    return "2027-01-15T08:00:00Z CHECK_RESULT " + json.dumps(
        {"type": "check_result", "check": "ci-site", "status": "fail", "findings": items, "notes": []}) + "\n"


EMAIL_LOG = check_result_log(("pii-email", "app/index.html", "address at 'city-office.jp'; use example.com"))
VERIFY_LOG = ("##[error]production is not started: not every pull request was verified: #15 failed\n")
WAITING_LOG = "waiting, nothing is deployed:\n- repository variables not set: DEV_URL, PROD_URL\n"
SKIPPED_LOG = "skipped, nothing is deployed:\n- the candidate has no app change since the production version\n"
VARS_LOG = "##[error]a release was requested but is not possible yet: repository variables not set: DEV_URL\n"
NET_LOG = "npm error code ETIMEDOUT\nnpm error network request to registry failed\n"


class FakeGh:
    repo = REPO

    def __init__(self):
        self.runs, self.jobs, self.logs = [], {}, {}
        self.issues, self.comments, self.checks = [], {}, {}
        self.pulls, self.records = {}, {}  # pull requests and the issues they close
        self.calls = []
        self.writes = []
        self.broken = set()  # run ids whose re-run fails

    def add_run(self, run_id, path=RELEASE, event="workflow_dispatch", conclusion="failure", log="",
                job="dev", steps=("step",), attempt=1, sha=SHA, updated=STAMP, reached=("dev", "production"),
                **over):
        """`reached`: for a green release run, the deploy jobs that really ran (() = no-op)."""
        run = {"id": run_id, "path": path, "event": event, "status": "completed", "conclusion": conclusion,
               "head_branch": "main", "head_sha": sha, "run_attempt": attempt, "run_number": run_id,
               "updated_at": updated, "url": f"https://example.invalid/runs/{run_id}", "repo": REPO}
        run.update(over)
        self.runs.append(run)
        if conclusion == "success" and path == RELEASE:
            self.jobs[run_id] = [{"id": run_id * 10, "name": "candidate", "steps": [], "conclusion": "success"}] + [
                {"id": run_id * 10 + n, "name": name, "steps": [],
                 "conclusion": "success" if name in reached else "skipped"}
                for n, name in enumerate(("dev", "production"), 1)]
        else:
            self.jobs[run_id] = [{"id": run_id * 10, "name": job, "steps": list(steps),
                                  "conclusion": "failure" if conclusion != "success" else "success"}]
        self.logs[run_id * 10] = log
        return run

    def add_pull(self, number, closes, text, association="MEMBER", issue_created="2027-01-01T00:00:00Z", **over):
        """A merged factory PR and the intake issue it closes, with one acceptance line."""
        self.pulls[number] = dict({"number": number, "title": f"[factory] Issue #{closes}", "merged": True,
                                   "body": f"Closes #{closes}\n", "created_at": "2027-01-02T00:00:00Z",
                                   "base": "main", "repo": REPO}, **over)
        self.records[closes] = {
            "number": closes, "created_at": issue_created, "author_association": association, "is_pull": False,
            "body": "## 達成したいこと\n\n- 案内\n\n## 完了条件\n\n1. 表示される\n"
                    f"2. トップページのHTMLに「{text}」がそのまま書かれ、画面に表示される\n"}

    # reads
    def viewer_login(self):
        return ME

    def workflow_runs(self, branch, limit=50):
        return copy.deepcopy(self.runs)

    def run_jobs(self, run_id):
        self.calls.append(("jobs", run_id))
        return copy.deepcopy(self.jobs[run_id])

    def get_pull(self, number):
        if number not in self.pulls:
            raise GitHubError("gh api failed: 404")
        return copy.deepcopy(self.pulls[number])

    def commit_pulls(self, sha, base):
        """The pull request merged with a commit; the fake keeps one main line, so: the known ones."""
        return sorted(self.pulls)

    def get_issue_record(self, number):
        return copy.deepcopy(self.records[number])

    def job_log(self, job_id):
        return self.logs.get(job_id, "")

    def list_own_issues(self, login):
        return copy.deepcopy(self.issues)

    def issue_comments(self, number):
        return copy.deepcopy(self.comments.get(number, []))

    def check_runs(self, sha):
        return copy.deepcopy(self.checks.get(sha, []))

    # writes
    def rerun_failed(self, run_id):
        if run_id in self.broken:
            raise GitHubError("gh api failed: 403")
        self.writes.append(("rerun", run_id))
        run = next(r for r in self.runs if r["id"] == run_id)
        run.update(status="queued", conclusion=None, run_attempt=run["run_attempt"] + 1)

    def finish(self, run_id, conclusion, updated=STAMP, log=None):
        run = next(r for r in self.runs if r["id"] == run_id)
        run.update(status="completed", conclusion=conclusion, updated_at=updated)
        self.jobs[run_id][0]["conclusion"] = conclusion
        if log is not None:
            self.logs[run_id * 10] = log

    def create_issue(self, title, body):
        number = 100 + len(self.issues)
        self.issues.append({"number": number, "title": title, "body": body, "state": "OPEN",
                            "url": f"https://example.invalid/issues/{number}", "user": ME})
        self.writes.append(("issue", number))
        return {"number": number, "url": f"https://example.invalid/issues/{number}"}

    def close_issue(self, number, body):
        next(i for i in self.issues if i["number"] == number)["state"] = "CLOSED"
        self.writes.append(("close", number))

    def comment(self, number, body):
        self.comments.setdefault(number, []).append({"user": ME, "body": body, "url": "", "at": ""})
        self.writes.append(("comment", number))

    def count(self, kind):
        return len([w for w in self.writes if w[0] == kind])


class AgentCase:
    """Mixin: a FakeGh, a state directory and a clock that tests move by hand."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.dir = os.path.join(self.tmp, "state")
        self.gh = FakeGh()
        self.gh.add_pull(15, closes=12, text="受付時間は9時から17時です")  # the merged factory PR on main
        self.now = T0

    def tearDown(self):
        self._tmp.cleanup()

    @property
    def lessons_path(self):
        return os.path.join(self.dir, "lessons.json")

    def agent(self, **over):
        """A fresh agent, as after a restart: only the files and GitHub carry over."""
        policy = over.pop("policy", Policy())
        over.setdefault("release_checks", lambda prs: {
            pr: [{"name": "受付", "path": "/", "status": 200, "contains": ["受付時間は9時から17時です。"]}]
            for pr in prs})
        return Agent(self.gh, State(self.dir), Lessons(self.lessons_path), policy,
                     clock=lambda: self.now, **over)

    def cycle(self, **over):
        return self.agent(**over).cycle()

    def incident(self, run_id):
        return State(self.dir).incidents[f"run:{run_id}"]
