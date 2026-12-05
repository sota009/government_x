"""GitHub reads and writes of the incident agent, on top of the repair client.

Nothing here talks to Cloudflare or to the deployed sites: the agent learns
about deployments only from what GitHub Actions recorded.
"""
from __future__ import annotations

import json

from repair.github import RepairGh
from runner.github import GitHubError

_WORKFLOW_RUN = (
    "{id, path, event, status, conclusion, head_branch, head_sha, run_attempt, run_number, "
    "updated_at, url: .html_url, repo: .head_repository.full_name}"
)
_JOB = (
    '{id, name, conclusion, steps: [.steps[]? | select(.conclusion == "failure" or '
    '.conclusion == "timed_out") | .name]}'
)


class ResilienceGh(RepairGh):
    def workflow_runs(self, branch, limit=50):
        """Newest runs on one branch (one page; the agent only acts on recent history)."""
        out = self._run([
            "api", f"repos/{self.repo}/actions/runs?branch={branch}&per_page={int(limit)}",
            "--jq", ".workflow_runs[] | " + _WORKFLOW_RUN + " | tojson",
        ])
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def run_jobs(self, run_id):
        return self._lines(f"actions/runs/{int(run_id)}/jobs?filter=latest&per_page=100", ".jobs[] | " + _JOB)

    def rerun_failed(self, run_id):
        """Queue the failed jobs of one run again: same commit, same workflow, same gates."""
        self._run(["api", "-X", "POST", f"repos/{self.repo}/actions/runs/{int(run_id)}/rerun-failed-jobs"])

    def get_pull(self, number):
        """One pull request, with what is needed to find the issues it closes."""
        return json.loads(self._run([
            "api", f"repos/{self.repo}/pulls/{int(number)}", "--jq",
            "{number, title, body, created_at, merged, base: .base.ref, repo: .base.repo.full_name}",
        ]))

    def commit_pulls(self, sha, base):
        """Numbers of the pull requests of this repository that were merged into `base` with this commit."""
        out = self._run([
            "api", f"repos/{self.repo}/commits/{sha}/pulls", "--jq",
            f'.[] | select(.merged_at != null and .merge_commit_sha == "{sha}" and .base.ref == "{base}" '
            f'and .base.repo.full_name == "{self.repo}") | .number',
        ])
        return sorted(int(line) for line in out.split() if line.isdigit())

    def get_issue_record(self, number):
        return json.loads(self._run([
            "api", f"repos/{self.repo}/issues/{int(number)}", "--jq",
            "{number, body, created_at, author_association, is_pull: (.pull_request != null)}",
        ]))

    # ------------------------------------------------- shared lessons (promotion.py)

    def _optional(self, args, stdin=None):
        """Output of one call, or None when GitHub says the thing does not exist."""
        try:
            return self._run(args, stdin)
        except GitHubError as exc:
            if "HTTP 404" in str(exc):
                return None
            raise

    def _post(self, path, payload, jq, method="POST"):
        return self._run(["api", "--method", method, f"repos/{self.repo}/{path}", "--input", "-", "--jq", jq],
                         stdin=json.dumps(payload))

    def get_run(self, run_id):
        """One workflow run as workflow_runs() lists it, or None."""
        out = self._optional(["api", f"repos/{self.repo}/actions/runs/{int(run_id)}", "--jq", _WORKFLOW_RUN])
        return json.loads(out) if out else None

    def branch_sha(self, branch):
        """Head commit of a branch of this repository, '' when there is no such branch."""
        out = self._optional(["api", f"repos/{self.repo}/git/ref/heads/{branch}", "--jq", ".object.sha"])
        return (out or "").strip()

    def file_text(self, path, ref):
        """Content of one file at a commit, None when it is not there."""
        return self._optional(["api", "-H", "Accept: application/vnd.github.raw+json",
                               f"repos/{self.repo}/contents/{path}?ref={ref}"])

    def lesson_pulls(self, base):
        """Open pull requests into `base`, with what decides whether one is a promotion."""
        return self._lines(
            f"pulls?state=open&base={base}&sort=created&direction=asc&per_page=100",
            ".[] | {number, draft, user: .user.login, base: .base.ref, ref: .head.ref, sha: .head.sha, "
            "repo: .head.repo.full_name}")

    def branch_pull(self, branch, login):
        """{"number", "state"} of this account's pull request from a branch of this repository
        (OPEN before MERGED before CLOSED), or None. Pull requests from forks never count."""
        owner = self.repo.split("/")[0]
        found = self._lines(
            f"pulls?head={owner}:{branch}&state=all&per_page=100",
            ".[] | {number, state, merged: (.merged_at != null), user: .user.login, repo: .head.repo.full_name}")
        ours = [p for p in found if p.get("user") == login and str(p.get("repo")).lower() == self.repo.lower()]
        for state in ("OPEN", "MERGED", "CLOSED"):
            for pull in ours:
                if ("MERGED" if pull.get("merged") else str(pull.get("state")).upper()) == state:
                    return {"number": pull["number"], "state": state}
        return None

    def compare(self, base_sha, head_sha):
        """What `head_sha` changes since it left the base, and how far the base has moved on."""
        return json.loads(self._run([
            "api", f"repos/{self.repo}/compare/{base_sha}...{head_sha}", "--jq",
            "{behind_by, files: [(.files // [])[] | {path: .filename, status}]}"]))

    def publish_file(self, branch, base_sha, path, text, message):
        """One commit on top of `base_sha` that adds one file, as a new branch. Nothing is
        overwritten: GitHub refuses to create a branch that exists, so one caller wins."""
        base_tree = self._run(["api", f"repos/{self.repo}/git/commits/{base_sha}", "--jq", ".tree.sha"]).strip()
        tree = self._post("git/trees", {"base_tree": base_tree, "tree": [
            {"path": path, "mode": "100644", "type": "blob", "content": text}]}, ".sha").strip()
        commit = self._post("git/commits", {"message": message, "tree": tree, "parents": [base_sha]}, ".sha").strip()
        self._post("git/refs", {"ref": f"refs/heads/{branch}", "sha": commit}, ".ref")
        return commit

    def open_pull(self, branch, base, title, body):
        return int(self._post("pulls", {"head": branch, "base": base, "title": title, "body": body},
                              ".number").strip())

    def update_branch(self, number, head_sha):
        """Merge the base into the pull request branch, only if its head is still `head_sha`."""
        self._post(f"pulls/{int(number)}/update-branch", {"expected_head_sha": head_sha}, ".message", "PUT")

    def merge_pull(self, number, head_sha):
        """Merge, only if the head is still exactly `head_sha` (GitHub refuses otherwise)."""
        return self._post(f"pulls/{int(number)}/merge", {"sha": head_sha, "merge_method": "merge"},
                          ".sha", "PUT").strip()

    def close_pull(self, number, body):
        self._run(["pr", "close", str(int(number)), "--repo", self.repo, "--comment", body])
