"""GitHub access through the `gh` CLI. Only this module holds the token.

The token of the expected account is read once from gh's own store and passed
to each `gh` call in the environment, so the active gh account is neither used
nor changed. The only write is `post_comment`.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from typing import Any

from .errors import GitHubError, PreconditionError

HEAD_BRANCH = re.compile(r"^factory/issue-([1-9]\d{0,6})$")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_REPO = re.compile(r"^[A-Za-z0-9][\w.-]*/[\w.-]+$")


def target_issue(pr: dict[str, Any], repo: str, base: str) -> int | None:
    """Issue number if this pull request is one we review, else None."""
    head = pr.get("head") or {}
    m = HEAD_BRANCH.match(str(head.get("ref") or ""))
    same_repo = ((head.get("repo") or {}).get("full_name") or "").lower() == repo.lower()
    ok = (m and same_repo and pr.get("state") == "open" and pr.get("draft") is False
          and (pr.get("base") or {}).get("ref") == base and _SHA.match(str(head.get("sha") or "")))
    return int(m.group(1)) if ok and m else None


class GhClient:
    def __init__(self, repo: str, login: str, gh_bin: str = "gh", timeout: int = 60):
        if not _REPO.match(repo):
            raise PreconditionError(f"--repo は owner/name の形で指定してください: {repo!r}")
        self.repo = repo
        self.login = login
        self.gh_bin = gh_bin
        self.timeout = timeout
        self._token: str | None = None

    # --- plumbing ---------------------------------------------------------
    def _exec(self, args: list[str], stdin: str | None = None, token: str | None = None) -> str:
        env = {k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN")}
        env["GH_PROMPT_DISABLED"] = "1"
        if token:
            env["GH_TOKEN"] = token
        try:
            # Without input, stdin is closed: gh must never wait on (or read) the terminal.
            proc = subprocess.run([self.gh_bin, *args], capture_output=True, text=True, timeout=self.timeout,
                                  env=env, **({"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}))
        except FileNotFoundError:
            raise PreconditionError(f"gh が見つかりません: {self.gh_bin}") from None
        except subprocess.TimeoutExpired:
            raise GitHubError(f"gh {' '.join(args[:2])} がタイムアウトしました") from None
        if proc.returncode != 0:
            raise GitHubError(f"gh {' '.join(args[:2])} が失敗しました: {proc.stderr.strip()[-300:]}")
        return proc.stdout

    def authenticate(self) -> None:
        """Use the expected account's token and nothing else; stop if it is not that account."""
        try:
            token = self._exec(["auth", "token", "--hostname", "github.com", "--user", self.login]).strip()
        except GitHubError as exc:
            raise PreconditionError(
                f"gh に {self.login} のログインがありません（gh auth login で {self.login} を追加してください）: {exc}"
            ) from None
        if not token:
            raise PreconditionError(f"gh から {self.login} のトークンを取得できませんでした")
        actual = self._exec(["api", "user", "--jq", ".login"], token=token).strip()
        if actual != self.login:
            raise PreconditionError(f"GitHub の認証が {actual!r} です。{self.login!r} 以外では動かしません")
        self._token = token

    def _api(self, path: str, accept: str = "application/vnd.github+json") -> str:
        if self._token is None:
            raise PreconditionError("authenticate() が済んでいません")
        return self._exec(["api", "--method", "GET", "-H", f"Accept: {accept}", path], token=self._token)

    def _json(self, path: str) -> Any:
        try:
            return json.loads(self._api(path))
        except ValueError:
            raise GitHubError(f"{path}: 応答を JSON として読めません") from None

    def _pages(self, path: str, max_pages: int = 10) -> list[Any]:
        items: list[Any] = []
        sep = "&" if "?" in path else "?"
        for page in range(1, max_pages + 1):
            chunk = self._json(f"{path}{sep}per_page=100&page={page}")
            if not isinstance(chunk, list):
                raise GitHubError(f"{path}: 一覧ではない応答です")
            items += chunk
            if len(chunk) < 100:
                return items
        raise GitHubError(f"{path}: 件数が多すぎます")

    # --- reads ------------------------------------------------------------
    def list_open_prs(self, base: str) -> list[dict[str, Any]]:
        return self._pages(f"repos/{self.repo}/pulls?state=open&base={base}&sort=created&direction=asc")

    def get_pr(self, number: int) -> dict[str, Any]:
        return self._json(f"repos/{self.repo}/pulls/{int(number)}")

    def get_issue(self, number: int) -> dict[str, Any]:
        return self._json(f"repos/{self.repo}/issues/{int(number)}")

    def comments(self, number: int) -> list[dict[str, Any]]:
        raw = self._pages(f"repos/{self.repo}/issues/{int(number)}/comments")
        return [{"user": (c.get("user") or {}).get("login"), "body": c.get("body") or "",
                 "url": c.get("html_url") or ""} for c in raw]

    def diff(self, base_sha: str, head_sha: str) -> str:
        """Unified diff of exactly these two commits (from their merge base)."""
        if not (_SHA.match(base_sha) and _SHA.match(head_sha)):
            raise GitHubError("diff には 40 桁の SHA が必要です")
        return self._api(f"repos/{self.repo}/compare/{base_sha}...{head_sha}", "application/vnd.github.diff")

    # --- the one write ----------------------------------------------------
    def post_comment(self, number: int, body: str) -> str:
        if self._token is None:
            raise PreconditionError("authenticate() が済んでいません")
        out = self._exec(["api", "--method", "POST", f"repos/{self.repo}/issues/{int(number)}/comments",
                          "--input", "-", "--jq", ".html_url"],
                         stdin=json.dumps({"body": body}), token=self._token)
        return out.strip()
