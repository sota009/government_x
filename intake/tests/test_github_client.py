import io
import json
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path

from intake.errors import IntakeError
from intake.formatter import marker_for
from intake.github_client import (
    MAX_LOOKUP_PAGES,
    PAGE_SIZE,
    DryRunClient,
    GhCliClient,
    GitHubApiClient,
    issue_ref_from_url,
)

from helpers import FAKE_TOKEN

REPO = "example-org/example-repo"
MARKER = marker_for("a" * 24)
SINCE = 1_800_000_000.0


def issue(number, body="", pr=False):
    item = {"number": number, "html_url": f"https://github.com/{REPO}/issues/{number}", "body": body}
    if pr:
        item["pull_request"] = {}
    return item


def pages_with_target_on(page_no, total_pages):
    """対象の Issue が page_no ページ目にある、PAGE_SIZE 件ずつの一覧。"""
    pages = {}
    n = 10_000
    for page in range(1, total_pages + 1):
        size = PAGE_SIZE if page < total_pages else 3
        items = [issue(n - i) for i in range(size)]
        n -= size
        if page == page_no:
            items[-1] = issue(4242, body="本文\n" + MARKER)
        pages[page] = items
    return pages


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self, pages=None, post=None, error=None):
        self.pages, self.post, self.error = pages or {}, post, error
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        if self.error:
            raise self.error
        if request.get_method() == "POST":
            return FakeResponse(json.dumps(self.post).encode())
        page = int(request.full_url.split("&page=")[1])
        return FakeResponse(json.dumps(self.pages.get(page, [])).encode())


class UrlValidationTest(unittest.TestCase):
    def test_accepts_only_github_issue_urls(self):
        self.assertEqual(issue_ref_from_url(f"https://github.com/{REPO}/issues/12").number, 12)
        for bad in (None, "", "http://github.com/a/b/issues/1", "https://evil.example/a/b/issues/1",
                    "https://github.com/a/b/pull/1", "javascript:alert(1)", "https://github.com/a/b/issues/1?x=<script>",
                    "https://github.com.evil.example/a/b/issues/1"):
            with self.assertRaises(IntakeError):
                issue_ref_from_url(bad)


class ApiClientTest(unittest.TestCase):
    def test_create_sends_token_only_in_header(self):
        opener = FakeOpener(post=issue(7))
        ref = GitHubApiClient(REPO, FAKE_TOKEN, labels=("intake",), opener=opener).create_issue("題", "本文")
        self.assertEqual((ref.number, ref.url), (7, f"https://github.com/{REPO}/issues/7"))
        request = opener.requests[0]
        self.assertEqual(request.full_url, f"https://api.github.com/repos/{REPO}/issues")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {FAKE_TOKEN}")
        self.assertEqual(json.loads(request.data), {"title": "題", "body": "本文", "labels": ["target:app", "intake"]})
        self.assertNotIn(FAKE_TOKEN, json.dumps(ref.to_dict()))

    def test_target_app_is_always_the_only_target_label(self):
        # 設定なしでも付く。設定の追加ラベルは併用でき、別の対象ラベルと重複は入らない。
        for extra, want in (((), ["target:app"]),
                            (("role:intake", "target:factory", "Target:App", "target:app", "role:intake"),
                             ["target:app", "role:intake"])):
            opener = FakeOpener(post=issue(7))
            GitHubApiClient(REPO, FAKE_TOKEN, labels=extra, opener=opener).create_issue("題", "本文")
            self.assertEqual(json.loads(opener.requests[0].data)["labels"], want)
            gh = FakeGh(create_stdout=f"https://github.com/{REPO}/issues/31\n")
            GhCliClient(REPO, labels=extra, runner=gh).create_issue("題", "本文")
            self.assertEqual([a for a in gh.calls[0][0] if a.startswith("--label=")], [f"--label={x}" for x in want])

    def test_errors_do_not_leak_token(self):
        error = urllib.error.HTTPError("u", 401, f"bad {FAKE_TOKEN}", {}, io.BytesIO())
        with self.assertRaises(IntakeError) as ctx:
            GitHubApiClient(REPO, FAKE_TOKEN, opener=FakeOpener(error=error)).create_issue("t", "b")
        self.assertNotIn(FAKE_TOKEN, ctx.exception.message + ctx.exception.detail)

    def test_rejects_bad_repo(self):
        for bad in ("", "norepo", "a/b/c", "../x", "a/b?x=1"):
            with self.assertRaises(ValueError):
                GitHubApiClient(bad, "t")

    def test_find_on_first_page_skips_pull_requests(self):
        opener = FakeOpener(pages={1: [issue(9, MARKER, pr=True), issue(8, "x " + MARKER)]})
        ref = GitHubApiClient(REPO, FAKE_TOKEN, opener=opener).find_issue_by_marker(MARKER, SINCE)
        self.assertEqual(ref.number, 8)
        url = opener.requests[0].full_url
        self.assertIn("state=all", url)
        self.assertIn("since=2027-01-15T07:50:00Z", url)  # 試行時刻 - 時計のずれの見込み

    def test_find_follows_later_pages(self):
        # 回帰: 対象が最初の100件より後ろにあっても「未作成」と誤認しない。
        opener = FakeOpener(pages=pages_with_target_on(3, 4))
        ref = GitHubApiClient(REPO, FAKE_TOKEN, opener=opener).find_issue_by_marker(MARKER, SINCE)
        self.assertEqual(ref.number, 4242)
        self.assertEqual(len(opener.requests), 3)

    def test_find_returns_none_only_after_last_page(self):
        opener = FakeOpener(pages=pages_with_target_on(99, 3))
        self.assertIsNone(GitHubApiClient(REPO, FAKE_TOKEN, opener=opener).find_issue_by_marker(MARKER, SINCE))
        self.assertEqual(len(opener.requests), 3)

    def test_find_refuses_to_answer_when_it_cannot_reach_the_end(self):
        opener = FakeOpener(pages=pages_with_target_on(99, MAX_LOOKUP_PAGES + 2))
        with self.assertRaises(IntakeError) as ctx:
            GitHubApiClient(REPO, FAKE_TOKEN, opener=opener).find_issue_by_marker(MARKER, SINCE)
        self.assertEqual(ctx.exception.code, "github_uncertain")
        self.assertEqual(len(opener.requests), MAX_LOOKUP_PAGES)

    def test_find_error_is_not_treated_as_absent(self):
        opener = FakeOpener(error=urllib.error.URLError("down"))
        with self.assertRaises(IntakeError):
            GitHubApiClient(REPO, FAKE_TOKEN, opener=opener).find_issue_by_marker(MARKER, SINCE)


class FakeGh:
    def __init__(self, pages=None, create_stdout="", returncode=0, stderr=""):
        self.pages, self.create_stdout, self.returncode, self.stderr = pages or {}, create_stdout, returncode, stderr
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        out = self.create_stdout
        if argv[1] == "api":
            out = json.dumps(self.pages.get(int(argv[-1].split("&page=")[1]), []))
        return subprocess.CompletedProcess(argv, self.returncode, stdout=out, stderr=self.stderr)


class GhClientTest(unittest.TestCase):
    def test_create_passes_body_on_stdin(self):
        gh = FakeGh(create_stdout=f"Creating issue in {REPO}\n\nhttps://github.com/{REPO}/issues/31\n")
        ref = GhCliClient(REPO, labels=("intake",), runner=gh).create_issue("--title-like", "本文")
        self.assertEqual(ref.number, 31)
        argv, kwargs = gh.calls[0]
        self.assertEqual(argv[:5], ["gh", "issue", "create", "--repo", REPO])
        self.assertIn("--title=--title-like", argv)  # 題名がオプションとして解釈されない
        self.assertEqual([a for a in argv if a.startswith("--label=")], ["--label=target:app", "--label=intake"])
        self.assertEqual(kwargs["input"], "本文")
        self.assertNotIn("本文", argv)
        self.assertNotIn("shell", kwargs)

    def test_failure_and_bad_output(self):
        with self.assertRaises(IntakeError):
            GhCliClient(REPO, runner=FakeGh(returncode=1, stderr="auth")).create_issue("t", "b")
        with self.assertRaises(IntakeError):
            GhCliClient(REPO, runner=FakeGh(create_stdout="https://evil.example/x\n")).create_issue("t", "b")

    def test_find_follows_later_pages(self):
        gh = FakeGh(pages=pages_with_target_on(2, 3))
        ref = GhCliClient(REPO, runner=gh).find_issue_by_marker(MARKER, SINCE)
        self.assertEqual(ref.number, 4242)
        self.assertEqual(len(gh.calls), 2)
        argv = gh.calls[0][0]
        self.assertEqual(argv[:4], ["gh", "api", "--method", "GET"])
        self.assertTrue(argv[4].startswith(f"repos/{REPO}/issues?state=all"))
        self.assertIn("since=", argv[4])

    def test_find_refuses_when_too_many_pages(self):
        gh = FakeGh(pages=pages_with_target_on(99, MAX_LOOKUP_PAGES + 1))
        with self.assertRaises(IntakeError) as ctx:
            GhCliClient(REPO, runner=gh).find_issue_by_marker(MARKER, SINCE)
        self.assertEqual(ctx.exception.code, "github_uncertain")


class DryRunTest(unittest.TestCase):
    def test_writes_locally_and_returns_no_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = DryRunClient(Path(tmp) / "outbox")
            self.assertIsNone(client.find_issue_by_marker(MARKER, SINCE))
            ref = client.create_issue("題", "## 達成したいこと\n\n" + MARKER + "\n")
            self.assertEqual((ref.number, ref.url, ref.dry_run), (None, None, True))
            files = list((Path(tmp) / "outbox").iterdir())
            self.assertEqual([f.name for f in files], ["a" * 24 + ".md"])
            self.assertIsNotNone(client.find_issue_by_marker(MARKER, SINCE))


if __name__ == "__main__":
    unittest.main()
