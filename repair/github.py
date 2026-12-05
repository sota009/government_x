"""GitHub reads and writes the repair loop needs on top of the runner's client."""

import json
import re

from runner.github import GhClient, GitHubError

_RUN = "{id, name, status, conclusion, url: .html_url, started_at, app: .app.slug}"
_COMMENT = "{user: .user.login, body, url: .html_url, at: .created_at}"
_REVIEW = "{user: .user.login, body, state, commit: .commit_id, url: .html_url, at: .submitted_at}"
TARGET_APP = "target:app"  # issues filed here ask for a change to the generated application
_ISSUE = "{number, title, body, state, url: .html_url, user: .user.login}"


class RepairGh(GhClient):
    def _lines(self, path, jq):
        """One JSON object per line, across all pages."""
        out = self._run(["api", "--paginate", f"repos/{self.repo}/{path}", "--jq", jq + " | tojson"])
        return [json.loads(line) for line in out.splitlines() if line.strip()]

    def get_pr(self, number):
        data = json.loads(self._run([
            "pr", "view", str(number), "--repo", self.repo, "--json",
            "number,title,url,state,isCrossRepository,headRefName,headRefOid,baseRefName,author,files,changedFiles,mergeCommit",
        ]))
        return {
            "number": data["number"],
            "title": data.get("title") or "",
            "url": data.get("url") or "",
            "state": (data.get("state") or "").upper(),
            "cross_repo": bool(data.get("isCrossRepository")),
            "head_ref": data.get("headRefName") or "",
            "head_sha": data.get("headRefOid") or "",
            "base": data.get("baseRefName") or "",
            "author": (data.get("author") or {}).get("login") or "",
            "files": [f.get("path") or "" for f in data.get("files") or []],
            "changed_files": data.get("changedFiles"),
            "merge_sha": (data.get("mergeCommit") or {}).get("oid") or "",
        }

    def check_runs(self, sha):
        return self._lines(f"commits/{sha}/check-runs?per_page=100", ".check_runs[] | " + _RUN)

    def job_log(self, job_id):
        """Plain-text log of one Actions job; empty when it cannot be read.

        Logs carry terminal escape sequences, which newer gh refuses to output
        unless asked; older gh does not know the flag. The text is captured,
        never shown, and the caller strips control characters before parsing.
        """
        path = f"repos/{self.repo}/actions/jobs/{int(job_id)}/logs"
        for flags in (["--allow-escape-sequences"], []):
            try:
                return self._run(["api", *flags, path])
            except GitHubError:
                continue
        return ""

    def issue_comments(self, number):
        return self._lines(f"issues/{int(number)}/comments?per_page=100", ".[] | " + _COMMENT)

    def pr_reviews(self, number):
        return self._lines(f"pulls/{int(number)}/reviews?per_page=100", ".[] | " + _REVIEW)

    def list_own_issues(self, login):
        """Issues (not pull requests) this account created, any state."""
        return self._lines(
            f"issues?state=all&creator={login}&per_page=100",
            ".[] | select(.pull_request | not) | " + _ISSUE,
        )

    def create_issue(self, title, body):
        """Repair and incident issues (resilience/ files through this too) are about the generated application."""
        out = self._run(["issue", "create", "--repo", self.repo, "--title", title, "--body-file", "-",
                         "--label", TARGET_APP], stdin=body)
        m = re.search(r"https://\S+/issues/(\d+)", out)
        if not m:
            raise GitHubError("gh issue create の出力から Issue 番号を読めません")
        return {"number": int(m.group(1)), "url": m.group(0)}

    def close_issue(self, number, body):
        self._run(["issue", "close", str(number), "--repo", self.repo, "--comment", body])
