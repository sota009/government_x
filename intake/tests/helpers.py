"""テスト用の差し替え。実際の Claude Code や GitHub は呼ばない。"""
from __future__ import annotations

import threading
import time

from intake.errors import IntakeError
from intake.formatter import Formatted
from intake.github_client import IssueRef

SAMPLE_REQUEST = "架空の「みなと坂商店街」の夏祭りを紹介する静的サイトを作りたい。出店の一覧と日程を載せる。"
SAMPLE_FORMATTED = {
    "title": "みなと坂商店街 夏祭り紹介の静的サイトを作る",
    "goal": ["来場者が夏祭りの日程と出店をスマートフォンで確認できる"],
    "spec": ["HTMLとCSSと少しのJavaScriptだけで動く", "出店は架空の8店を一覧にする"],
    "done": ["トップページに日程と場所が表示される", "出店の一覧が8件表示される"],
}
FAKE_TOKEN = "ghp_" + "Z" * 36  # 架空の値。応答やログに出ないことの確認に使う。


class FakeFormatter:
    def __init__(self, delay: float = 0.0, fail_times: int = 0):
        self.calls: list[str] = []
        self.delay = delay
        self.fail_times = fail_times
        self._lock = threading.Lock()

    def format(self, request_text: str) -> Formatted:
        with self._lock:
            self.calls.append(request_text)
            fail = len(self.calls) <= self.fail_times
        time.sleep(self.delay)
        if fail:
            raise IntakeError("agent_failed", "整形に失敗しました。", 502, "fake failure")
        return Formatted.from_dict(SAMPLE_FORMATTED)


class FakeIssueClient:
    """GitHub の代わり。create の後で失敗させると「作成されたが応答を受け取れなかった」を再現できる。"""

    def __init__(self, delay: float = 0.0, fail_after_create: int = 0, fail_before_create: int = 0):
        self.issues: list[dict] = []
        self.create_calls = 0
        self.find_calls = 0
        self.find_since = None
        self.find_error = None
        self.delay = delay
        self.fail_after_create = fail_after_create
        self.fail_before_create = fail_before_create
        self._lock = threading.Lock()

    def create_issue(self, title: str, body: str) -> IssueRef:
        with self._lock:
            self.create_calls += 1
            if self.fail_before_create > 0:
                self.fail_before_create -= 1
                raise IntakeError("github_failed", "作成できませんでした。", 502, f"token={FAKE_TOKEN}")
            number = len(self.issues) + 1
            url = f"https://github.com/example-org/example-repo/issues/{number}"
            self.issues.append({"number": number, "url": url, "title": title, "body": body})
            lost = self.fail_after_create > 0
            if lost:
                self.fail_after_create -= 1
        time.sleep(self.delay)
        if lost:
            raise IntakeError("github_failed", "作成できませんでした。", 502, "timeout after create")
        return IssueRef(number, url)

    def find_issue_by_marker(self, marker: str, since_epoch: float):
        with self._lock:
            self.find_calls += 1
            self.find_since = since_epoch
            if self.find_error:
                raise self.find_error
            for issue in self.issues:
                if marker in issue["body"]:
                    return IssueRef(issue["number"], issue["url"])
        return None
