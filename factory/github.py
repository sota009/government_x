"""GitHub reads and the two writes (merge, close) the coordinator adds to the
runner's and the repair loop's client."""

import os

from intake.issue_form import FORM_LABELS
from repair.github import RepairGh
from reviewer.github import GhClient as AccountCheck

_ITEM = ("{number, title, body, state, url: .html_url, user: .user.login, is_pr: has(\"pull_request\"), "
         "labels: [(.labels // [])[].name]}")
_PR = ("{number, state, draft, body, user: .user.login, base: {ref: .base.ref, sha: .base.sha}, "
       "head: {ref: .head.ref, sha: .head.sha, repo: {full_name: .head.repo.full_name}}}")


def use_account(repo, login, gh_bin="gh"):
    """Make this process (and the gh / git it starts) act as `login` and as
    nobody else: the token comes from gh's own store, is checked against the
    API, and lives only in this process's environment. gh's active account
    and its stored credentials are not changed."""
    check = AccountCheck(repo, login, gh_bin)
    check.authenticate()  # raises unless the token belongs to `login`
    os.environ["GH_TOKEN"] = check._token or ""


class FlowGh(RepairGh):
    def __init__(self, repo, login, gh_bin="gh"):
        super().__init__(repo, gh_bin)
        self.login = login

    def find_pr(self, branch):
        """As the runner's, but only pull requests whose head is this repository's own branch,
        opened by the trusted account. GitHub filters by head owner and every page is read, so
        pull requests from forks can neither occupy `factory/issue-N` nor crowd ours out of the result."""
        owner = self.repo.split("/")[0]
        prs = self._lines(
            f"pulls?head={owner}:{branch}&state=all&per_page=100",
            ".[] | {number, url: .html_url, state, merged: (.merged_at != null), user: .user.login, "
            "repo: .head.repo.full_name}",
        )
        ours = [p for p in prs if p.get("user") == self.login and str(p.get("repo")).lower() == self.repo.lower()]
        for state in ("OPEN", "MERGED", "CLOSED"):
            for pr in ours:
                now = "MERGED" if pr.get("merged") else str(pr.get("state")).upper()
                if now == state:
                    return {"number": pr["number"], "url": pr["url"], "state": state}
        return None

    def open_items(self, login):
        """Open issues and pull requests this account created."""
        return self._lines(f"issues?state=open&creator={login}&per_page=100", ".[] | " + _ITEM)

    def open_form_items(self):
        """Open issues carrying the labels the request form applies, whoever opened them."""
        return self._lines(f"issues?state=open&labels={','.join(FORM_LABELS)}&per_page=100", ".[] | " + _ITEM)

    def edit_issue(self, number, title, body):
        """Replace an issue's title and body. The number, the creator and the labels stay as they are."""
        self._run(["api", "--method", "PATCH", f"repos/{self.repo}/issues/{int(number)}", "--silent",
                   "-f", f"title={title}", "-F", "body=@-"], stdin=body)

    def open_prs(self, base):
        return self._lines(f"pulls?state=open&base={base}&sort=created&direction=asc&per_page=100", ".[] | " + _PR)

    def behind_by(self, base, sha):
        """Commits on the base branch that `sha` does not contain."""
        return int(self._run(["api", f"repos/{self.repo}/compare/{base}...{sha}", "--jq", ".behind_by"]).strip())

    def merge_pr(self, number, sha):
        """Merge commit, only if the head is still exactly `sha` (GitHub refuses otherwise)."""
        return self._run([
            "api", "--method", "PUT", f"repos/{self.repo}/pulls/{int(number)}/merge",
            "-f", f"sha={sha}", "-f", "merge_method=merge", "--jq", ".sha",
        ]).strip()
