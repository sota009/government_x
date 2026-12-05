"""Issue -> PR pipeline with a consistent state after failure or retry.

Phases, in order, and what a rerun does from each:

  (none)     nothing on the remote            -> claim and start
  claimed    branch == our claim commit       -> generate again
  pushed     branch == our work commit        -> only create the PR
  pr_opened  an open or merged PR exists      -> report it, change nothing
  released   failure after claim, claim undone -> claim and start again

A branch that points anywhere else belongs to another runner and is never
touched.
"""

import fcntl
import json
import os
import secrets
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from typing import IO, Optional

from gov_gate import hooks as gov_hooks

from . import render
from .checks import verify_candidate
from .errors import (
    ClaimConflict,
    FactoryFailure,
    IssueFormatError,
    PreconditionError,
    ResumeNeeded,
    RunnerError,
)
from .generator import build_prompts
from .gitops import Git
from .issue_spec import parse_issue_body
from .service_contract import ContractError, declaration_findings, read_route, read_service, route_rules
from .safe_write import (
    ALLOWED_EXTENSIONS,
    APP_DIR,
    MAX_FILE_BYTES,
    audit_tree,
    validate_path,
    validate_plan,
    write_plan,
)

MAX_SNAPSHOT_BYTES = 400_000


@dataclass
class Config:
    repo: str
    issue_number: int
    remote_url: str
    state_dir: str
    base: str = "main"
    git_name: str = "factory-runner"
    git_email: str = "factory-runner@users.noreply.github.com"
    use_gh_credentials: bool = False
    assume_yes: bool = False
    require_label: str = ""
    extra_instructions: str = ""
    lessons_file: str = ""  # validated learning of the incident agent (resilience/); "" = none
    keep_workdir: bool = False
    node: str = "auto"

    @property
    def branch(self):
        return render.branch_name(self.issue_number)

    @property
    def repo_state_dir(self):
        return os.path.join(self.state_dir, self.repo.replace("/", "__"))

    @property
    def state_path(self):
        return os.path.join(self.repo_state_dir, f"issue-{self.issue_number}.json")


def _lessons(cfg):
    """Lessons learned from recurring incidents, or None. They can only add a
    prevention rule to the prompt and a read-only check before the PR."""
    if not cfg.lessons_file:
        return None
    from resilience.lessons import Lessons  # optional component; imported only when configured

    return Lessons(cfg.lessons_file)


def api_route(body):
    """The route of a spec issue (truthy when it selected the government API). A marker that is
    not in the fixed form stops the run before anything is claimed: the route is never guessed."""
    try:
        return read_route(body)
    except ContractError as exc:
        raise IssueFormatError(str(exc)) from None


def _stderr(message):
    print(message, file=sys.stderr, flush=True)


def load_state(cfg):
    try:
        with open(cfg.state_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(cfg, state):
    os.makedirs(cfg.repo_state_dir, exist_ok=True)
    tmp = cfg.state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, cfg.state_path)


class _LocalLock:
    """One process per issue on this machine."""

    def __init__(self, cfg):
        os.makedirs(cfg.repo_state_dir, exist_ok=True)
        self.path = cfg.state_path + ".lock"
        self.fh: Optional[IO[str]] = None

    def __enter__(self):
        fh = open(self.path, "w")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            fh.close()
            raise ClaimConflict("このマシンで同じ Issue の runner が実行中です") from None
        self.fh = fh
        return self

    def __exit__(self, *exc):
        if self.fh is not None:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()
            self.fh = None


def read_app_snapshot(root):
    """Current app/ text files as [(path, text)], regular files only."""
    base = os.path.join(root, APP_DIR)
    files = []
    total = 0
    if not os.path.isdir(base) or os.path.islink(base):
        return files
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            st = os.lstat(full)
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_FILE_BYTES:
                continue
            if not name.endswith(ALLOWED_EXTENSIONS):
                continue
            try:
                validate_path(rel)
                with open(full, "rb") as fh:
                    text = fh.read().decode("utf-8")
            except (RunnerError, UnicodeDecodeError):
                continue
            total += len(text.encode("utf-8"))
            if total > MAX_SNAPSHOT_BYTES:
                return files
            files.append((rel, text))
    return files


class Runner:
    def __init__(self, cfg, gh, generator, log=_stderr, confirm=None):
        self.cfg = cfg
        self.gh = gh
        self.generator = generator
        self.log = log
        self.confirm = confirm
        self.state = {}

    # --- helpers ---------------------------------------------------------
    def _save(self, **changes):
        self.state.update(changes)
        save_state(self.cfg, self.state)

    def _git(self, workroot):
        c = self.cfg
        return Git(os.path.join(workroot, "repo"), c.remote_url, c.git_name, c.git_email, c.use_gh_credentials)

    def _workroot(self):
        parent = os.path.join(self.cfg.state_dir, "work")
        os.makedirs(parent, exist_ok=True)
        return tempfile.mkdtemp(prefix=f"issue-{self.cfg.issue_number}-", dir=parent)

    def _result(self, status, **extra):
        s = self.state
        result = {
            "status": status,
            "repo": self.cfg.repo,
            "issue": self.cfg.issue_number,
            "branch": self.cfg.branch,
            "base": self.cfg.base,
            "run_id": s.get("run_id"),
            "base_sha": s.get("base_sha"),
            "claim_sha": s.get("claim_sha"),
            "work_sha": s.get("work_sha"),
            "pr_url": s.get("pr_url"),
            "changed_files": s.get("changed_files", []),
            "checks_run": s.get("checks_run", []),
            "generator": getattr(self.generator, "name", None),
        }
        result.update(extra)
        return result

    def _display(self, issue, spec, me):
        """Show who holds the issue before anything is claimed."""
        self.log(f"Issue #{issue['number']}: {render.clean_title(issue['title'])}")
        self.log(f"  URL      : {issue['url']}")
        self.log(f"  状態     : {issue['state']}  ラベル: {', '.join(issue['labels']) or '-'}")
        self.log(f"  現在の担当: {', '.join(issue['assignees']) or '（なし）'}")
        self.log(f"  着手する担当: {me}  ブランチ: {self.cfg.branch}")
        self.log(f"  完了条件 : {len(spec.criteria)} 件 " + " ".join(f"#{c.number}" for c in spec.criteria))

    def _confirm(self):
        if self.cfg.assume_yes:
            return
        if self.confirm is not None:
            ok = self.confirm()
        elif sys.stdin.isatty():
            ok = input(f"Issue #{self.cfg.issue_number} に着手しますか？ [y/N] ").strip().lower() in ("y", "yes")
        else:
            raise PreconditionError("確認できません。内容を確認したうえで --yes を付けてください")
        if not ok:
            raise PreconditionError("着手を取りやめました")

    # --- main flow -------------------------------------------------------
    def run(self):
        with _LocalLock(self.cfg):
            workroot = self._workroot()
            try:
                return self._run(workroot)
            finally:
                if self.cfg.keep_workdir:
                    self.log(f"作業ディレクトリを残しました: {workroot}")
                else:
                    shutil.rmtree(workroot, ignore_errors=True)

    def _run(self, workroot):
        cfg = self.cfg
        issue = self.gh.get_issue(cfg.issue_number)
        if "/pull/" in issue["url"]:
            raise PreconditionError(f"#{cfg.issue_number} は Pull Request です")
        if issue["state"] != "OPEN":
            raise PreconditionError(f"Issue #{cfg.issue_number} は OPEN ではありません（{issue['state']}）")
        if cfg.require_label and cfg.require_label not in issue["labels"]:
            raise PreconditionError(f"Issue にラベル {cfg.require_label} がありません")
        spec = parse_issue_body(issue["body"])
        api = api_route(issue["body"])
        gov = gov_hooks.route(issue["body"])
        me = self.gh.viewer_login()
        self._display(issue, spec, me)
        if gov:
            self.log("  行政機能: " + ", ".join(gov) + "（app/gov-manifest.json の宣言と ci-gov の検査が必須）")
        if api:
            self.log("  行政手続き API: 選択あり（app/service.json の宣言が必須"
                     + (f"、手続き: {', '.join(api.procedures)}）" if api.procedures else "）"))

        self.state = load_state(cfg)
        git = self._git(workroot)
        pr = self.gh.find_pr(cfg.branch)
        if pr and pr["state"] in ("OPEN", "MERGED"):
            self._save(phase="pr_opened", pr_url=pr["url"])
            self.log(f"すでに PR があります: {pr['url']}")
            return self._result("already_done")
        remote = git.ls_remote(cfg.branch)
        if remote is None:
            if pr is None and self.state.get("phase") == "pr_opened":
                self.state = {}
            others = [a for a in issue["assignees"] if a != me]
            if others:
                raise ClaimConflict(f"Issue はすでに {', '.join(others)} が担当しています")
            self._confirm()
            self._claim(git, issue, me)
        elif remote == self.state.get("work_sha") and self.state.get("pr_body"):
            self.log("push 済みの作業を見つけました。PR の作成だけを行います")
            self._save(phase="pushed")
        elif remote == self.state.get("claim_sha"):
            self.log("自分の claim が残っています。生成からやり直します")
            git.init_from(cfg.base)
            if git.fetch_sha(cfg.branch) != remote:
                raise ClaimConflict("claim が変更されました")
            self._save(phase="claimed")
        else:
            raise ClaimConflict(
                f"ブランチ {cfg.branch} は別の runner が保持しています（{remote[:12]}）。"
                "何も変更していません"
            )

        if self.state["phase"] != "pushed":
            self._build(git, issue, spec)
        return self._open_pr()

    def _claim(self, git, issue, me):
        cfg = self.cfg
        base_sha = git.init_from(cfg.base)
        run_id = secrets.token_hex(6)
        claim_sha = git.claim_commit(base_sha, render.claim_message(cfg.issue_number, run_id))
        added = me not in issue["assignees"]
        self.state = {}
        self._save(
            phase="claiming", run_id=run_id, base_sha=base_sha, claim_sha=claim_sha,
            login=me, added_assignee=added, issue=cfg.issue_number, branch=cfg.branch,
        )
        try:
            if added:
                self.gh.add_assignee(cfg.issue_number, me)  # visible "taken" marker
            won = git.push_create(cfg.branch, claim_sha)  # the atomic claim
        except BaseException:
            self._undo_assignee(me)
            self._save(phase="lost")
            raise
        if not won:
            self._undo_assignee(me, lost_race=True)
            self._save(phase="lost")
            raise ClaimConflict(f"Issue #{cfg.issue_number} は別の runner が先に着手しました")
        self._save(phase="claimed")
        self.log(f"claim しました: {cfg.branch} @ {claim_sha[:12]} (run {run_id})")
        self._best_effort(
            "着手コメント", self.gh.comment, cfg.issue_number,
            render.start_comment(me, cfg.branch, run_id),
        )

    def _undo_assignee(self, me, lost_race=False):
        """Remove the assignee we added. After a lost race, keep it when the
        winner uses the same account (we would be the only assignee)."""
        if not self.state.get("added_assignee"):
            return True
        try:
            if lost_race:
                now = self.gh.get_issue(self.cfg.issue_number)["assignees"]
                if not any(a != me for a in now):
                    return True
            self.gh.remove_assignee(self.cfg.issue_number, me)
            return True
        except RunnerError as exc:
            self.log(f"警告: 担当の解除に失敗しました: {exc}")
            return False

    def _best_effort(self, label, fn, *args):
        try:
            fn(*args)
            return True
        except RunnerError as exc:
            self.log(f"警告: {label}に失敗しました: {exc}")
            return False

    def _build(self, git, issue, spec):
        try:
            self._build_inner(git, issue, spec)
        except FactoryFailure as exc:
            self._release(git, exc)
            raise
        except RunnerError as exc:
            failure = FactoryFailure("internal", str(exc))
            self._release(git, failure)
            raise failure from exc
        except BaseException as exc:  # crash or Ctrl-C: still leave a clean state
            self._release(git, FactoryFailure("aborted", type(exc).__name__))
            raise

    def _build_inner(self, git, issue, spec):
        cfg = self.cfg
        root = git.workdir
        git.checkout(cfg.branch, self.state["claim_sha"])
        snapshot = read_app_snapshot(root)
        lessons = _lessons(cfg)
        learned = lessons.instructions(root) if lessons else ""
        api = api_route(issue["body"])
        gov = gov_hooks.route(issue["body"])
        gov_base = gov_hooks.base_manifest(root)
        system, user = build_prompts(
            cfg.issue_number, issue["title"], spec, snapshot,
            "\n".join(t.strip() for t in (cfg.extra_instructions, gov_hooks.stage_rules("build", gov, api), learned, route_rules(api)) if t.strip()),
        )
        self.log(f"生成中: {getattr(self.generator, 'name', 'generator')}")
        output = self.generator.generate(system, user)

        plan = validate_plan(output["files"])
        write_plan(root, plan)
        audit_tree(root)
        self.log(f"書き込み: {len(plan)} ファイル（app/ のみ）")

        findings, ran, not_run = verify_candidate(
            root, [p for p, _ in plan], node=cfg.node, extra=lessons.verify if lessons else None,
        )
        # The declaration decides whether an API is shipped: required when the issue selected it, untouchable otherwise.
        findings = [*findings, *declaration_findings(os.path.join(root, APP_DIR), api, [p for p, _ in plan])]
        # The government pack's gates for what the issue selected and what app/ declares (the same check as ci-gov).
        findings = list(dict.fromkeys([*findings, *gov_hooks.findings(root, gov, api, base_manifest=gov_base)]))
        if findings:
            raise FactoryFailure(
                "test", f"ローカル固定テストに {len(findings)} 件の指摘があります", findings,
            )
        self.log(f"ローカル固定テスト: 合格（{len(ran)} 項目）")
        for item in not_run:
            self.log(f"ローカル検査の未実行: {item}")

        work_sha, changed = git.commit_app(
            render.commit_message(cfg.issue_number, self.state["run_id"]), {p for p, _ in plan}
        )
        if work_sha is None:
            raise FactoryFailure("commit", "モデルの出力は現在の app/ と同じで、変更がありません")
        meta = {
            "run_id": self.state["run_id"], "base_sha": self.state["base_sha"],
            "branch": cfg.branch, "generator": getattr(self.generator, "name", "generator"),
            "not_run": not_run,
            "service": read_service(os.path.join(root, APP_DIR)) if api else None,
        }
        self._save(
            phase="pushing", work_sha=work_sha, changed_files=changed, checks_run=ran,
            pr_title=render.pr_title(cfg.issue_number, issue["title"]),
            pr_body=render.pr_body(issue, spec, output, plan, ran, meta),
        )
        git.push_update(cfg.branch, self.state["claim_sha"], work_sha)
        self._save(phase="pushed")
        self.log(f"push しました: {cfg.branch} @ {work_sha[:12]}")

    def _release(self, git, failure):
        """Undo the claim so the issue can be picked up again."""
        cfg = self.cfg
        s = self.state
        deleted = False
        try:
            deleted = git.delete_if(cfg.branch, s["claim_sha"])
        except RunnerError as exc:
            self.log(f"警告: claim ブランチの削除に失敗しました: {exc}")
        unassigned = self._undo_assignee(s.get("login")) if deleted else False
        released = deleted and unassigned
        self._best_effort(
            "失敗コメント", self.gh.comment, cfg.issue_number,
            render.failure_comment(
                cfg.branch, s.get("run_id"), failure.phase, str(failure), failure.findings, released
            ),
        )
        self._save(
            phase="released" if released else "release_incomplete",
            failure={"phase": failure.phase, "message": str(failure), "findings": failure.findings},
            work_sha=None, pr_body=None, pr_title=None,
        )
        self.log("claim を解除しました" if released else "警告: claim の解除が完了していません")

    def _open_pr(self):
        cfg = self.cfg
        s = self.state
        try:
            url = self.gh.create_pr(cfg.branch, cfg.base, s["pr_title"], s["pr_body"])
        except RunnerError as exc:
            pr = None
            try:
                pr = self.gh.find_pr(cfg.branch)
            except RunnerError:
                pass
            if not pr or pr["state"] == "CLOSED":
                raise ResumeNeeded(
                    f"push は済みましたが PR を作成できませんでした（{exc}）。"
                    "同じコマンドを再実行すると PR 作成から再開します"
                ) from exc
            url = pr["url"]
        self._save(phase="pr_opened", pr_url=url)
        self.log(f"PR を作成しました: {url}")
        return self._result("pr_opened")


def manual_release(cfg, gh, force_sha="", log=_stderr):
    """Operator command: drop a claim left behind by a crashed run."""
    with _LocalLock(cfg):
        state = load_state(cfg)
        workroot = tempfile.mkdtemp(prefix="factory-release-")
        try:
            c = cfg
            git = Git(os.path.join(workroot, "repo"), c.remote_url, c.git_name, c.git_email, c.use_gh_credentials)
            git.init_empty()
            remote = git.ls_remote(cfg.branch)
            if remote is None:
                log(f"{cfg.branch} はありません。解除するものはありません")
                return {"status": "nothing_to_release", "branch": cfg.branch}
            pr = gh.find_pr(cfg.branch)
            if pr and pr["state"] == "OPEN":
                raise ClaimConflict(f"OPEN の PR があります: {pr['url']}。先に PR を閉じてください")
            ours = remote in (state.get("claim_sha"), state.get("work_sha"))
            if not ours and remote != force_sha:
                raise ClaimConflict(
                    f"{cfg.branch} ({remote}) はこのマシンの claim ではありません。"
                    f"それでも解除するなら --force-sha {remote} を指定してください"
                )
            if not git.delete_if(cfg.branch, remote):
                raise ClaimConflict("ブランチが変更されたため解除しませんでした")
            if ours and state.get("added_assignee") and state.get("login"):
                try:
                    gh.remove_assignee(cfg.issue_number, state["login"])
                except RunnerError as exc:
                    log(f"警告: 担当の解除に失敗しました: {exc}")
            state.update(phase="released", work_sha=None, pr_body=None, pr_title=None)
            save_state(cfg, state)
            log(f"解除しました: {cfg.branch} ({remote[:12]})")
            return {"status": "released", "branch": cfg.branch, "sha": remote}
        finally:
            shutil.rmtree(workroot, ignore_errors=True)
