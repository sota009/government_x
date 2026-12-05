"""GitHub Issue の作成。資格情報はサーバ側のこのモジュールだけが扱う。

3つの作成先:
- GitHubApiClient: サーバの環境変数のトークンで REST API を呼ぶ
- GhCliClient: サーバ側でログイン済みの gh CLI に任せる（トークンをこのプロセスで持たない）
- DryRunClient: GitHub へは送らず、本文をローカルのファイルに書き出す
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from .errors import IntakeError

REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
ISSUE_URL_RE = re.compile(r"^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/issues/(\d+)$")
API_ROOT = "https://api.github.com"
PAGE_SIZE = 100
MAX_LOOKUP_PAGES = 20
CLOCK_SKEW_SEC = 600  # サーバと GitHub の時計のずれを見込む
TARGET_PREFIX = "target:"
TARGET_APP = "target:app"  # このフォームから作る Issue は、生成されるアプリへの要求


def issue_labels(extra: Sequence[str] = ()) -> list[str]:
    """作成する Issue のラベル。対象は常に target:app の1つだけで、設定では変えられない。

    設定の追加ラベル（担当・進行用）は併用できる。target: で始まるものは捨て、重複は1つにする。
    ラベルは分類のためのもので、実装へ進めてよいかは投稿者とマーカーで決まる（factory/rules.py）。
    """
    labels = [TARGET_APP]
    for label in extra:
        if not label.lower().startswith(TARGET_PREFIX) and label not in labels:
            labels.append(label)
    return labels


@dataclass(frozen=True)
class IssueRef:
    number: Optional[int]
    url: Optional[str]
    dry_run: bool = False

    def to_dict(self) -> dict:
        return {"number": self.number, "url": self.url, "dry_run": self.dry_run}

    @classmethod
    def from_dict(cls, data: dict) -> "IssueRef":
        return cls(data.get("number"), data.get("url"), bool(data.get("dry_run")))


def issue_ref_from_url(url: object) -> IssueRef:
    """ブラウザへリンクとして返す前に、GitHub の Issue の URL であることを確かめる。"""
    text = url.strip() if isinstance(url, str) else ""
    match = ISSUE_URL_RE.match(text)
    if not match:
        raise IntakeError("github_bad_response", "GitHub から想定外の応答がありました。", 502, f"url={url!r}")
    return IssueRef(int(match.group(1)), text)


def _since_param(since_epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0, since_epoch - CLOCK_SKEW_SEC)))


def _lookup_path(since_epoch: float, page: int) -> str:
    # since は「この時刻以降に更新された Issue」。作成を試み始めた時刻を渡すので、
    # リポジトリに古い Issue がいくつあっても、対象は試行以降のものだけになる。
    return (f"/issues?state=all&sort=created&direction=desc&per_page={PAGE_SIZE}"
            f"&since={_since_param(since_epoch)}&page={page}")


def find_by_marker_paged(get_page: Callable[[str], object], marker: str, since_epoch: float) -> Optional[IssueRef]:
    """試行以降の Issue を最後のページまで辿ってマーカーを探す。

    辿り切れないとき・応答が想定外のときは「無い」とは答えず、エラーにする
    （呼び出し側は作成を止める。不確かなまま二重に作らない）。
    """
    for page in range(1, MAX_LOOKUP_PAGES + 1):
        items = get_page(_lookup_path(since_epoch, page))
        if not isinstance(items, list):
            raise _fail("issue lookup -> 配列ではない応答")
        for item in items:
            if isinstance(item, dict) and "pull_request" not in item and marker in (item.get("body") or ""):
                return issue_ref_from_url(item.get("html_url"))
        if len(items) < PAGE_SIZE:
            return None
    raise IntakeError(
        "github_uncertain",
        "前回の作成が成功したかどうかを確認しきれなかったため、重複を避けて作成を止めました。"
        "GitHub 側で Issue の有無を確認してください。",
        409,
        f"lookup exceeded {MAX_LOOKUP_PAGES} pages",
    )


def _fail(detail: str, status: int = 502) -> IntakeError:
    return IntakeError(
        "github_failed", "GitHub Issue を作成できませんでした。サーバ側の設定と権限を確認してください。", status, detail
    )


class GitHubApiClient:
    def __init__(self, repo: str, token: str, labels: Sequence[str] = (), opener: Callable = urllib.request.urlopen,
                 timeout_sec: int = 30):
        if not REPO_RE.match(repo):
            raise ValueError("リポジトリは owner/name の形で指定してください")
        self._repo, self._token, self._labels = repo, token, issue_labels(labels)
        self._opener, self._timeout = opener, timeout_sec

    def _call(self, method: str, path: str, payload: Optional[dict] = None):
        request = urllib.request.Request(
            f"{API_ROOT}/repos/{self._repo}{path}",
            data=json.dumps(payload).encode("utf-8") if payload is not None else None,
            method=method,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "intake-local",
            },
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise _fail(f"{method} {path} -> HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise _fail(f"{method} {path} -> {type(exc).__name__}") from exc

    def create_issue(self, title: str, body: str) -> IssueRef:
        payload = {"title": title, "body": body, "labels": self._labels}
        data = self._call("POST", "/issues", payload)
        return issue_ref_from_url(data.get("html_url") if isinstance(data, dict) else None)

    def find_issue_by_marker(self, marker: str, since_epoch: float) -> Optional[IssueRef]:
        return find_by_marker_paged(lambda path: self._call("GET", path), marker, since_epoch)


class GhCliClient:
    def __init__(self, repo: str, labels: Sequence[str] = (), gh_bin: str = "gh", runner: Callable = subprocess.run,
                 timeout_sec: int = 60):
        if not REPO_RE.match(repo):
            raise ValueError("リポジトリは owner/name の形で指定してください")
        self._repo, self._labels, self._gh, self._runner, self._timeout = (
            repo, issue_labels(labels), gh_bin, runner, timeout_sec)

    def _run(self, args: list[str], stdin: Optional[str] = None) -> str:
        try:
            proc = self._runner(
                [self._gh, *args], input=stdin, capture_output=True, text=True, encoding="utf-8",
                timeout=self._timeout, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise _fail(f"gh {args[:2]} -> {type(exc).__name__}") from exc
        if proc.returncode != 0:
            raise _fail(f"gh {args[:2]} exit={proc.returncode} stderr={proc.stderr[-500:]}")
        return proc.stdout

    def create_issue(self, title: str, body: str) -> IssueRef:
        args = ["issue", "create", "--repo", self._repo, f"--title={title}", "--body-file", "-"]
        for label in self._labels:
            args.append(f"--label={label}")
        lines = [line.strip() for line in self._run(args, stdin=body).splitlines() if line.strip()]
        return issue_ref_from_url(lines[-1] if lines else None)

    def _get_page(self, path: str) -> object:
        # 検索APIは反映が遅れることがあるので、一覧のREST APIを gh の認証で呼ぶ。
        out = self._run(["api", "--method", "GET", f"repos/{self._repo}{path}"])
        try:
            return json.loads(out)
        except ValueError as exc:
            raise _fail("gh api -> JSON ではない出力") from exc

    def find_issue_by_marker(self, marker: str, since_epoch: float) -> Optional[IssueRef]:
        return find_by_marker_paged(self._get_page, marker, since_epoch)


class DryRunClient:
    """GitHub へは何も送らない。本文を outbox に書き出して中身を確認できるようにする。"""

    def __init__(self, outbox: Path):
        self._outbox = Path(outbox)

    def _path(self, marker: str) -> Path:
        name = re.sub(r"[^0-9a-f]", "", marker.split(":")[-1])
        return self._outbox / f"{name}.md"

    def create_issue(self, title: str, body: str) -> IssueRef:
        self._outbox.mkdir(parents=True, exist_ok=True)
        marker = next((line for line in body.splitlines() if "intake-request-id:" in line), "x: 0")
        self._path(marker).write_text(f"# {title}\n\n{body}", encoding="utf-8")
        return IssueRef(None, None, dry_run=True)

    def find_issue_by_marker(self, marker: str, since_epoch: float = 0) -> Optional[IssueRef]:
        return IssueRef(None, None, dry_run=True) if self._path(marker).exists() else None
