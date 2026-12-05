"""git operations of the controller.

The claim is a branch created with a compare-and-swap push: the server only
accepts it if the branch does not exist yet, so exactly one runner wins.
Hooks are disabled for every command, and nothing from the generated files
is ever executed.
"""

import os
import subprocess
import tempfile

from .errors import RunnerError

GITHUB_CREDENTIAL_HELPER = "!gh auth git-credential"


class GitError(RunnerError):
    pass


class Git:
    def __init__(self, workdir, remote_url, user_name, user_email, use_gh_credentials=False):
        self.workdir = workdir
        self.remote_url = remote_url
        self.user_name = user_name
        self.user_email = user_email
        self.use_gh_credentials = use_gh_credentials

    def _base(self):
        cmd = [
            "git",
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "core.symlinks=false",
            "-c", "core.autocrlf=false",
            "-c", "commit.gpgsign=false",
            "-c", "gc.auto=0",
            "-c", "advice.detachedHead=false",
            "-c", f"user.name={self.user_name}",
            "-c", f"user.email={self.user_email}",
        ]
        if self.use_gh_credentials:
            cmd += ["-c", "credential.helper=", "-c", f"credential.helper={GITHUB_CREDENTIAL_HELPER}"]
        return cmd

    def run(self, *args, check=True, cwd=None):
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        proc = subprocess.run(
            self._base() + list(args),
            cwd=cwd or (self.workdir if os.path.isdir(self.workdir) else tempfile.gettempdir()),
            capture_output=True,
            text=True,
            env=env,
            timeout=300,
        )
        if check and proc.returncode != 0:
            raise GitError(f"git {args[0]} failed: {proc.stderr.strip()[-500:]}")
        return proc

    def out(self, *args):
        return self.run(*args).stdout.strip()

    # --- remote ---------------------------------------------------------
    def ls_remote(self, branch):
        """SHA of the remote branch, or None when it does not exist."""
        text = self.out("ls-remote", self.remote_url, f"refs/heads/{branch}")
        for line in text.splitlines():
            sha, _, ref = line.partition("\t")
            if ref == f"refs/heads/{branch}":
                return sha
        return None

    def init_from(self, base_branch):
        """Fresh repository holding only the base branch. Returns its SHA."""
        os.makedirs(self.workdir, exist_ok=True)
        self.run("init", "-q", "--template=", self.workdir, cwd=os.path.dirname(self.workdir))
        self.run("fetch", "-q", "--no-tags", self.remote_url, f"refs/heads/{base_branch}")
        return self.out("rev-parse", "FETCH_HEAD^{commit}")

    def init_empty(self):
        os.makedirs(self.workdir, exist_ok=True)
        self.run("init", "-q", "--template=", self.workdir, cwd=os.path.dirname(self.workdir))

    def fetch_sha(self, branch):
        self.run("fetch", "-q", "--no-tags", self.remote_url, f"refs/heads/{branch}")
        return self.out("rev-parse", "FETCH_HEAD^{commit}")

    def _cas_push(self, refspec, branch, expect):
        return self.run(
            "push", "-q", self.remote_url, refspec,
            f"--force-with-lease=refs/heads/{branch}:{expect}",
            check=False,
        )

    def push_create(self, branch, sha):
        """Create the branch only if it does not exist. True when we won."""
        proc = self._cas_push(f"{sha}:refs/heads/{branch}", branch, "")
        if proc.returncode == 0:
            return True
        remote = self.ls_remote(branch)  # raises on a real network failure
        if remote == sha:
            return True
        if remote is None:
            raise GitError(f"claim の push に失敗しました: {proc.stderr.strip()[-300:]}")
        return False

    def push_update(self, branch, old_sha, new_sha):
        """Move the branch from old to new only if it is still at old."""
        proc = self._cas_push(f"{new_sha}:refs/heads/{branch}", branch, old_sha)
        if proc.returncode != 0 and self.ls_remote(branch) != new_sha:
            raise GitError(f"push に失敗しました: {proc.stderr.strip()[-300:]}")

    def delete_if(self, branch, expect_sha):
        """Delete the branch only if it still points at expect_sha."""
        proc = self._cas_push(f":refs/heads/{branch}", branch, expect_sha)
        if proc.returncode == 0:
            return True
        return self.ls_remote(branch) is None

    # --- local ----------------------------------------------------------
    def claim_commit(self, base_sha, message):
        """Empty commit on top of base; its SHA identifies this run's claim."""
        tree = self.out("rev-parse", f"{base_sha}^{{tree}}")
        return self.out("commit-tree", tree, "-p", base_sha, "-m", message)

    def checkout(self, branch, sha):
        self.run("checkout", "-q", "-f", "-B", branch, sha)

    def commit_app(self, message, expected_paths):
        """Commit changes under app/ and prove nothing else changed."""
        self.run("add", "-A", "--", "app")
        status = self.run("status", "--porcelain", "-z", "--no-renames", "--untracked-files=all").stdout
        outside = [e[3:] for e in status.split("\0") if e and not e[3:].startswith("app/")]
        if outside:
            raise GitError("app/ の外に変更があります: " + ", ".join(outside[:5]))
        staged = self.run("diff", "--cached", "--no-renames", "--name-only", "-z").stdout
        changed = sorted(p for p in staged.split("\0") if p)
        if not changed:
            return None, []
        unexpected = [p for p in changed if p not in expected_paths]
        if unexpected:
            raise GitError("計画にないファイルが変更されています: " + ", ".join(unexpected[:5]))
        index = self.run("ls-files", "-s", "-z", "--", *changed).stdout
        for entry in index.split("\0"):
            if entry and not entry.startswith("100644 "):
                raise GitError("通常ファイル以外がステージされています: " + entry.split("\t")[-1])
        self.run("commit", "-q", "--no-verify", "-m", message)
        return self.out("rev-parse", "HEAD"), changed
