"""GitHub reads and writes of the incident agent, on top of the repair client.

Nothing here talks to Cloudflare or to the deployed sites: the agent learns
about deployments only from what GitHub Actions recorded.
"""
from __future__ import annotations

import json

from repair.github import RepairGh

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
