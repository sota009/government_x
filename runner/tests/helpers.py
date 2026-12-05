"""Shared test fixtures: a local bare repository stands in for GitHub's git
side, OfflineGitHub for its API side. No network, no real credentials."""

import copy
import json
import os
import subprocess
import tempfile

from runner.github import OfflineGitHub
from runner.pipeline import Config

EXAMPLES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")

ISSUE_BODY = """## 達成したいこと

給付金の事前確認の画面がほしい。

## 仕様・制約

- 静的ファイルだけで動くこと

## 完了条件

1. 入力して結果が表示される
2. 架空データである旨が表示される
"""


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
    return subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"] + list(args),
        cwd=cwd, check=True, capture_output=True, text=True, env=env,
    ).stdout.strip()


def make_remote(tmp, files=None):
    """Bare repo with a `main` branch. Returns its path."""
    seed = os.path.join(tmp, "seed")
    os.makedirs(seed)
    git(seed, "init", "-q", "-b", "main")
    for rel, text in (files or {"README.md": "# demo\n"}).items():
        full = os.path.join(seed, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "init")
    bare = os.path.join(tmp, "remote.git")
    git(tmp, "clone", "-q", "--bare", seed, bare)
    return bare


def remote_sha(bare, ref):
    try:
        return git(bare, "rev-parse", "--verify", "-q", f"refs/heads/{ref}")
    except subprocess.CalledProcessError:
        return None


def remote_files(bare, ref):
    return sorted(git(bare, "ls-tree", "-r", "--name-only", ref).splitlines())


def make_issue(number=7, body=ISSUE_BODY, **over):
    issue = {
        "number": number, "title": "事前確認の画面", "body": body, "state": "OPEN",
        "assignees": [], "labels": [], "url": f"https://example.invalid/issues/{number}",
    }
    issue.update(over)
    return issue


def make_config(tmp, bare, number=7, state="state", **over):
    return Config(
        repo="demo/app", issue_number=number, remote_url=bare,
        state_dir=os.path.join(tmp, state), assume_yes=True, node="", **over
    )


def demo_output():
    with open(os.path.join(EXAMPLES, "demo_model_output.json"), encoding="utf-8") as fh:
        return json.load(fh)


class StubGenerator:
    """Returns a prepared (untrusted) output, or raises a prepared error."""

    name = "stub"

    def __init__(self, output=None, error=None):
        self.output = demo_output() if output is None else output
        self.error = error
        self.calls = []

    def generate(self, system, user):
        self.calls.append((system, user))
        if self.error:
            raise self.error
        return copy.deepcopy(self.output)


class TempDirMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


def offline(issue, login="alice"):
    return OfflineGitHub(issue, login=login)
