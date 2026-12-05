"""One pass over GitHub: move every factory item one step forward.

  form request (#37)       -> the intake's checks and formatter turn the issue itself into a spec (same number)
  source issue, no PR      -> runner (claim, generate, checks, PR)
  factory PR, head H       -> factory-ci and the reviewer's verdict for H
      either one failed    -> repair (fix issue, same PR, new head)
      both passed          -> H contains the base tip? merge H : merge the base into the branch
      anything else        -> wait
  PR merged                -> close the source issue and the PR's fix issues

GitHub is the record. Every pass starts from what GitHub shows, so a restart,
a lost state file or a second coordinator repeats nothing: the runner's claim
branch, the repair lock branch, the markers in issues and comments, and the
merge's head-SHA condition each allow one winner. The local state only keeps
retry timing and "nothing to do here until this changes", so a stuck item is
not retried in a loop and never holds up the others.
"""

import contextlib
import fcntl
import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from functools import partial

from ci import gate
from intake.errors import IntakeError
from intake.issue_form import form_language, parse_form_body
from intake.lang import localized
from repair import render as repair_render
from repair.loop import CiNotReady, HandoffNeeded, Repairer
from repair.loop import Config as RepairConfig
from repair.signals import ci_status, parse_fix_marker, review_verdict, sync_marker
from runner.errors import FactoryFailure, PreconditionError, RunnerError
from runner.gitops import Git
from runner.pipeline import Config as RunnerConfig
from runner.pipeline import Runner
from runner.render import branch_name

from . import rules

MAX_BACKOFF_SECONDS = 1800


@dataclass
class Settings:
    repo: str
    login: str  # the one trusted account: author of source issues and factory PRs, and the reviewer
    remote_url: str
    runner_state_dir: str  # shared with `python3 -m runner` / `repair`, so their claims and locks resume
    base: str = "main"
    use_gh_credentials: bool = False
    max_runner_attempts: int = 2
    max_repair_attempts: int = 2
    retry_seconds: int = 120
    dry_run: bool = False  # read and decide, write nothing
    lessons_file: str = ""  # recurrence prevention learned by resilience/, handed to the runner when it takes one
    node: str = "auto"
    # who may ask through the issue form; the creator GitHub recorded is the only thing compared with this
    requesters: tuple = rules.REQUESTERS
    max_form_attempts: int = 3


# What the intake refuses for good: the same text would be refused again, so the issue is told once and left.
FORM_REFUSALS = ("too_short", "too_long", "secret_detected", "bad_capabilities", "bad_characters", "bad_request",
                 "agent_api_unclear", "agent_api_unsupported")


@dataclass
class Outcome:
    kind: str  # issue | pr | fix
    number: int
    status: str
    detail: str = ""

    def line(self):
        return f"{self.kind} #{self.number} {self.status} {self.detail}".rstrip()


class State:
    """{"<kind>:<number>": {key, parked, next_try, errors, fails, checked, gate}}.

    `key` is what the entry is about (issue body digest, PR head SHA). When it
    changes, the entry starts over: an edited issue or a new commit is retried."""

    def __init__(self, directory):
        self.dir = str(directory)
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "state.json")
        self.data = {}
        try:
            with open(self.path, encoding="utf-8") as fh:
                loaded = json.load(fh)
            self.data = {k: v for k, v in loaded.items() if isinstance(v, dict)} if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            pass  # missing or damaged state costs a few repeated reads, never a repeated write

    def entry(self, kind, number, key):
        name = f"{kind}:{number}"
        if self.data.get(name, {}).get("key") != key:
            self.data[name] = {"key": key}
        return self.data[name]

    def save(self, keep=None):
        if keep is not None:
            self.data = {k: v for k, v in self.data.items() if k in keep}
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    @contextlib.contextmanager
    def lock(self):
        """One coordinator per repository on this machine."""
        fh = open(os.path.join(self.dir, "lock"), "w")
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise PreconditionError(f"別の coordinator が動いています（{self.dir}）") from None
            yield
        finally:
            fh.close()

    def heartbeat(self, summary):
        tmp = os.path.join(self.dir, "heartbeat.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False)
        os.replace(tmp, os.path.join(self.dir, "heartbeat.json"))


class Coordinator:
    def __init__(self, cfg, gh, generator, state, log=print, clock=time.time, sleep=time.sleep, form_intake=None,
                 gate_revision=None):
        self.cfg, self.gh, self.generator, self.state = cfg, gh, generator, state
        # Which local checks this process judges candidates with: read once, like the code itself.
        self.gate_revision = gate.revision() if gate_revision is None else gate_revision
        self.log, self.clock, self.sleep = log, clock, sleep
        # issue number -> the intake service for that one form request (intake.issue_form.form_service).
        # Only called when a request is actually turned into a spec: never in a dry run.
        self.form_intake = form_intake

    # --- one pass ----------------------------------------------------------
    def tick(self):
        cfg, gh = self.cfg, self.gh
        issues = [i for i in gh.open_items(cfg.login) if not i.get("is_pr")]
        # The request form: found by its labels, whoever opened it; kept only for the allowed requesters.
        forms = {i["number"]: i for i in gh.open_form_items() if rules.form_candidate(i, cfg.requesters)}
        requests = {n: i for n, i in forms.items() if rules.form_request(i, cfg.requesters)}
        # An issue of the form never passes as a legacy source, whoever opened it: its body can be edited by
        # the requester and by collaborators, so it counts only as the spec the operator recorded (below).
        sources = {i["number"]: i for i in issues
                   if i["number"] not in forms and rules.source_kind(i, cfg.login)}
        accepted = set()  # form issues whose spec the operator recorded: implemented like any source issue
        for n, i in forms.items():
            if n not in requests and self._form_accepted(i):
                sources[n] = i
                accepted.add(f"form:{n}")
        fixes = {}  # PR number -> its open fix issues
        for i in issues:
            marker = parse_fix_marker(i.get("body")) if i.get("user") == cfg.login else None
            if marker:
                fixes.setdefault(marker["pr"], []).append(i["number"])
        open_prs = gh.open_prs(cfg.base)
        prs = {}  # source issue number -> its factory PR
        for pr in open_prs:
            n = rules.factory_pr(pr, cfg.repo, cfg.base, cfg.login)
            if n in sources:
                prs.setdefault(n, pr)

        steps = [("pr", pr["number"], partial(self._pr, pr, n, sorted(fixes.get(pr["number"], []))))
                 for n, pr in sorted(prs.items())]
        steps += [("issue", n, partial(self._issue, i)) for n, i in sorted(sources.items()) if n not in prs]
        steps += [("issue", n, partial(self._form, i)) for n, i in sorted(requests.items())]
        still_open = {pr["number"] for pr in open_prs}
        steps += [("fix", n, partial(self._fixes_of_finished_pr, n, sorted(fixes[n])))
                  for n in sorted(fixes) if n not in still_open]

        outcomes = []
        for kind, number, step in steps:
            try:
                status, detail = step()
            except Exception as exc:  # one item must never stop the others; it is retried later
                status, detail = "error", f"{type(exc).__name__}: {exc}"
                entry = self.state.data.get(f"{kind}:{number}")
                if entry is not None:
                    self._later(entry)
            outcomes.append(Outcome(kind, number, status, detail))
            self.log(outcomes[-1].line())
        if not cfg.dry_run:
            self.state.save(keep={f"{kind}:{number}" for kind, number, _ in steps} | accepted)
        return outcomes

    def _later(self, entry):
        entry["errors"] = entry.get("errors", 0) + 1
        delay = min(self.cfg.retry_seconds * 2 ** (entry["errors"] - 1), MAX_BACKOFF_SECONDS)
        entry["next_try"] = self.clock() + delay

    def _held(self, entry):
        """(status, detail) when this item is not to be touched in this pass."""
        if entry.get("parked"):
            return "parked", entry["parked"]
        if entry.get("next_try", 0) > self.clock():
            return "waiting", f"再試行まで {int(entry['next_try'] - self.clock())} 秒"
        return None

    def _git(self, workroot, name):
        c = self.cfg
        return Git(os.path.join(workroot, "repo"), c.remote_url, name, f"{name}@users.noreply.github.com",
                   c.use_gh_credentials)

    # --- request from the issue form ---------------------------------------
    def _form_accepted(self, issue):
        """This form issue holds a spec, and the operator account recorded that it wrote it.

        The marker in the body alone proves nothing (the requester can type one). What counts is the
        operator's own comment naming the same id and the fingerprint of this very body: a spec that was
        edited after the operator wrote it has no such record and is left alone.
        Unreadable comments mean "not this pass", never "yes"."""
        n, request_id = issue["number"], rules.accepted_request_id(issue, self.cfg.requesters)
        if request_id is None:
            return False
        spec = rules.spec_digest(issue.get("body"))
        entry = self.state.entry("form", n, f"{request_id}:{spec}")
        if not entry.get("accepted"):
            try:
                comments = self.gh.issue_comments(n)
            except Exception as exc:
                self.log(f"issue #{n} の受付の記録を読めませんでした（次の巡回で見直します）: {type(exc).__name__}")
                return False
            entry["accepted"] = rules.has_marker(comments, self.cfg.login, rules.accept_marker(n, request_id, spec))
        return entry["accepted"]

    def _form(self, issue):
        """Turn one submitted request into a spec, in the issue it was submitted as.

        Order of the two writes: first the operator's record (which request id this issue was accepted
        under, with the request as submitted), then the new title and body. Stopping between them leaves
        the request as it was and the next pass finishes it; the id depends only on the issue and its text and
        the formatted result is kept locally, so the record is written once. After the body is replaced the issue is a source issue, not a request."""
        cfg, n, body = self.cfg, issue["number"], issue.get("body") or ""
        key = rules.digest(body)
        entry = self.state.entry("issue", n, key)
        held = self._held(entry)
        if held:
            return held
        comments = None
        if not entry.get("checked"):  # after a restart, GitHub tells whether this text was already refused
            entry["checked"] = True
            comments = self.gh.issue_comments(n)
            if rules.form_parked(comments, cfg.login, n, key):
                entry["parked"] = "form-refused"
                return "parked", entry["parked"]
        if cfg.dry_run or self.form_intake is None:
            return ("would-normalize" if cfg.dry_run else "skipped"), ""
        lang = form_language(body)  # an English request is answered in English (#85)
        try:
            request = parse_form_body(body)
            view = self.form_intake(n).prepare(request.text, True, list(request.capabilities))
        except IntakeError as exc:
            reason = exc.code if exc.code in FORM_REFUSALS else ""
            if not reason:  # the formatter or the catalog did not answer: try again, a limited number of times
                entry["fails"] = entry.get("fails", 0) + 1
                if entry["fails"] < cfg.max_form_attempts:
                    self._later(entry)
                    return "retry", f"{entry['fails']}/{cfg.max_form_attempts} 回目の失敗: {exc.code}"
                reason = "formatter"
                exc = localized(IntakeError(exc.code, "整形を繰り返し試みましたが完了しませんでした。"), lang, "formatter")
            self.gh.comment(n, rules.form_park_comment(n, key, reason.replace("_", "-"), exc.message, lang))
            entry["parked"] = "form-refused"
            return "parked", f"受け付けられない要求です: {exc.code}"
        # The formatter took a while. Look again before writing: the text may have been edited, the issue closed,
        # a form label removed or `target:factory` added. Any of these leaves the issue as it is.
        now = self.gh.get_issue(n)
        still = dict(issue, state=now["state"], body=now["body"], labels=now["labels"])
        if (now["body"] or "").strip() != body.strip() or not rules.form_request(still, cfg.requesters):
            return "changed", "整形のあいだに Issue が変わりました。次の巡回で見直します"
        spec = rules.spec_digest(view["body"])
        marker = rules.accept_marker(n, view["request_id"], spec)
        if not rules.has_marker(self.gh.issue_comments(n) if comments is None else comments, cfg.login, marker):
            self.gh.comment(n, rules.accept_comment(n, view["request_id"], spec, request.text, view.get("lang", "ja")))
        self.gh.edit_issue(n, view["title"], view["body"])  # title and body only: labels and creator are not sent
        return "normalized", view["request_id"]

    # --- source issue without an open factory PR ---------------------------
    def _issue(self, issue):
        cfg, n = self.cfg, issue["number"]
        entry = self.state.entry("issue", n, rules.digest(issue.get("body")))
        if entry.get("parked") == "runner-exhausted" and entry.get("gate") != self.gate_revision:
            # Given up on under other local checks than these: GitHub's record decides again, once per revision.
            entry.update(gate=self.gate_revision, fails=0, checked=False)
            del entry["parked"]
        held = self._held(entry)
        if held:
            return held
        branch = branch_name(n)
        pr = self.gh.find_pr(branch)
        if pr and pr["state"] == "MERGED":
            full = self.gh.get_pr(pr["number"])
            if full["cross_repo"] or full["base"] != cfg.base or full["author"] != cfg.login:
                entry["parked"] = "merged-elsewhere"
                return "parked", f"PR #{pr['number']} はファクトリーの PR ではありません"
            return self._settle(full, n, [])  # its fix issues are closed by the `fix` step of this pass
        if pr and pr["state"] == "OPEN":
            self._later(entry)
            return "skipped", f"PR #{pr['number']} がブランチ {branch} を使っていますが、ファクトリーの PR の条件を満たしません"
        if pr and self._branch_exists(branch):
            entry["parked"] = "pr-closed"
            return "parked", f"PR #{pr['number']} はマージされずに閉じられています（ブランチを消すとやり直します）"
        if not entry.get("checked"):  # after a restart, GitHub tells whether this body was already given up on
            entry["checked"] = True
            verdict = rules.runner_park(self.gh.issue_comments(n), cfg.login, n, entry["key"], self.gate_revision)
            if verdict == "retry" and cfg.dry_run:
                return "would-retry", f"ローカル検査が変わりました（版 {self.gate_revision}）"
            if verdict == "retry":  # said on the issue first, so the same revision never reopens it a second time
                self.gh.comment(n, rules.gate_retry_comment(n, entry["key"], self.gate_revision,
                                                            cfg.max_runner_attempts))
            elif verdict:
                entry["parked"], entry["gate"] = "runner-exhausted", self.gate_revision
                return "parked", entry["parked"]
        if cfg.dry_run:
            return "would-implement", branch
        rc = RunnerConfig(repo=cfg.repo, issue_number=n, remote_url=cfg.remote_url, state_dir=cfg.runner_state_dir,
                          base=cfg.base, use_gh_credentials=cfg.use_gh_credentials, assume_yes=True, node=cfg.node)
        if cfg.lessons_file and hasattr(rc, "lessons_file"):
            rc.lessons_file = cfg.lessons_file
        try:
            result = Runner(rc, self.gh, self.generator, log=self.log).run()
        except FactoryFailure as exc:  # the runner released its claim and said why on the issue
            entry["fails"] = entry.get("fails", 0) + 1
            if entry["fails"] >= cfg.max_runner_attempts:
                by_checks = self.gate_revision if exc.phase == "test" else ""
                self.gh.comment(n, rules.park_comment(n, entry["key"], entry["fails"], by_checks))
                entry["parked"], entry["gate"] = "runner-exhausted", self.gate_revision
                return "parked", f"実装の試行が上限に達しました: {exc}"
            self._later(entry)
            return "retry", f"{entry['fails']}/{cfg.max_runner_attempts} 回目の失敗: {exc}"
        except RunnerError as exc:  # held by someone else, or GitHub did not answer: nothing was changed
            self._later(entry)
            return "blocked", str(exc)
        return result["status"], result.get("pr_url") or ""

    def _branch_exists(self, branch):
        workroot = tempfile.mkdtemp(prefix="factory-flow-")
        try:
            return self._git(workroot, "factory-flow").ls_remote(branch) is not None
        finally:
            shutil.rmtree(workroot, ignore_errors=True)

    # --- open factory PR ---------------------------------------------------
    def _pr(self, pr, issue_number, fix_numbers):
        cfg, number, head = self.cfg, pr["number"], pr["head"]["sha"]
        entry = self.state.entry("pr", number, head)
        held = self._held(entry)
        if held:
            return held
        full = self.gh.get_pr(number)
        if full["state"] != "OPEN" or full["head_sha"] != head or full["head_ref"] != pr["head"]["ref"]:
            return "changed", "一覧のあとで PR が変わりました。次の巡回で見直します"
        if full["cross_repo"] or full["base"] != cfg.base or full["author"] != cfg.login or not rules.app_only(full):
            entry["parked"] = "not-a-factory-change"
            return "skipped", "app/ 以外の変更を含むなど、ファクトリーの PR の条件を満たしません"
        # Both verdicts are read for exactly this head; results for an older commit do not exist here.
        ci = ci_status(self.gh.check_runs(head))
        comments = self.gh.issue_comments(number)
        verdict = review_verdict(head, (cfg.login,), comments, self.gh.pr_reviews(number))
        review = verdict.kind if verdict else None
        if ci.state == "fail" or (ci.state == "pass" and review == "changes"):
            return self._repair(entry, number)
        if ci.state == "pass" and review == "approved":
            return self._merge(entry, full, issue_number, fix_numbers, comments)
        return "waiting", f"factory-ci={ci.state} review={review or 'なし'} @ {head[:12]}"

    def _repair(self, entry, number):
        cfg = self.cfg
        if cfg.dry_run:
            return "would-repair", ""
        rc = RepairConfig(
            repo=cfg.repo, pr_number=number, remote_url=cfg.remote_url, state_dir=cfg.runner_state_dir,
            base=cfg.base, use_gh_credentials=cfg.use_gh_credentials, reviewers=(cfg.login,),
            trusted_authors=(cfg.login,), max_attempts=cfg.max_repair_attempts,
            wait_seconds=0, poll_seconds=5,  # never sit waiting for CI here: the next pass reads the new head
            assume_yes=True, node=cfg.node,
        )
        repairer = Repairer(rc, self.gh, self.generator, log=self.log, sleep=self.sleep)
        try:
            result = repairer.run()
        except CiNotReady as exc:
            if not repairer.pushed:
                return "waiting", str(exc)
            result = {"status": "repaired"}
        except HandoffNeeded as exc:  # said once on the fix issue and the PR; a new head starts over
            entry["parked"] = "repair-handoff"
            return "parked", str(exc)
        except RunnerError as exc:
            self._later(entry)
            return "blocked", str(exc)
        if repairer.pushed:  # a new head: CI and the reviewer take it from here, the next pass reads them
            return "repair-pushed", repairer.pushed[-1][:12]
        return result["status"], ""

    def _merge(self, entry, full, issue_number, fix_numbers, comments):
        cfg, number, head = self.cfg, full["number"], full["head_sha"]
        if self.gh.behind_by(cfg.base, head) > 0:
            # CI and the review saw this head against an older base. Bring the base in; both run again on the result.
            return self._sync(entry, full, fix_numbers, comments)
        if cfg.dry_run:
            return "would-merge", head[:12]
        merged = self.gh.merge_pr(number, head)  # GitHub merges only if the head is still this SHA
        _, closed = self._settle(dict(full, merge_sha=merged), issue_number, fix_numbers)
        return "merged", f"{head[:12]} -> {merged[:12]} {closed}"

    def _sync(self, entry, full, fix_numbers, comments):
        cfg, number, head, branch = self.cfg, full["number"], full["head_sha"], full["head_ref"]
        if cfg.dry_run:
            return "would-sync", f"{cfg.base} が進んでいます"
        workroot = tempfile.mkdtemp(prefix="factory-flow-sync-")
        try:
            git = self._git(workroot, "factory-flow")
            git.init_empty()
            base_tip = git.fetch_sha(cfg.base)
            if git.fetch_sha(branch) != head:
                return "changed", "取り込みの前に PR の head が変わりました"
            git.checkout(branch, head)
            merge = git.run("merge", "-q", "--no-ff", "-m", rules.sync_message(number, cfg.base), base_tip, check=False)
            if merge.returncode != 0:
                entry["parked"] = "base-conflict"
                if not any(rules.conflict_marker(number, head) in (c.get("body") or "") for c in comments):
                    self.gh.comment(number, rules.conflict_comment(number, head, cfg.base))
                return "parked", f"{cfg.base} と競合しています"
            new = git.out("rev-parse", "HEAD")
            if any(not p.startswith("app/") for p in git.out("diff", "--name-only", base_tip, new).splitlines()):
                entry["parked"] = "not-a-factory-change"
                return "skipped", "取り込み後の差分が app/ の外に及びます"
            for fix in fix_numbers:  # recorded first, so the repair loop does not take the new head for a replaced one
                self.gh.comment(fix, rules.sync_comment(sync_marker(head, new), cfg.base))
            git.push_update(branch, head, new)  # only if the branch is still at `head`
            return "synced", f"{head[:12]} -> {new[:12]}"
        finally:
            shutil.rmtree(workroot, ignore_errors=True)

    # --- after the merge ---------------------------------------------------
    def _settle(self, pr, issue_number, fix_numbers):
        if self.cfg.dry_run:
            return "would-close", ""
        closed = []
        if issue_number is not None and self.gh.get_issue(issue_number)["state"] == "OPEN":  # GitHub may have closed it
            self.gh.close_issue(issue_number, rules.close_comment(pr))
            closed.append(issue_number)
        for fix in fix_numbers:
            self.gh.close_issue(fix, repair_render.close_comment(pr))
            closed.append(fix)
        return "closed", " ".join(f"#{n}" for n in closed)

    def _fixes_of_finished_pr(self, number, fix_numbers):
        entry = self.state.entry("fix", number, "")
        held = self._held(entry)
        if held:
            return held
        pr = self.gh.get_pr(number)
        if pr["state"] == "MERGED" and not pr["cross_repo"]:
            return self._settle(pr, None, fix_numbers)
        if pr["state"] == "CLOSED":
            entry["parked"] = "pr-closed"
            return "parked", f"PR #{number} はマージされずに閉じられています。修正 Issue はそのままにします"
        return "skipped", f"PR #{number} は {pr['state']}"
