"""The live dashboard's reading of GitHub, run under Node against recorded-shape API answers: no browser, no network.

The fixtures follow what the repository really recorded for a finished request (issue #42, pull request #45,
merge aa3eea4, release run 47489375223 at d70bbaf) and the text the factory itself writes (factory.rules,
runner.render), so a change of those formats fails here instead of silently showing Unconfirmed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

from factory import cli as factory_cli
from factory import rules
from factory_portal import build
from repair import signals
from runner import render

HERE = Path(__file__).resolve().parent
ROOT = build.default_root()
DASHBOARD_JS = HERE.parent / "static" / "dashboard.js"
NODE = shutil.which("node")
REPO = build.REPO
OPERATOR = build.OPERATOR
API = f"https://api.github.com/repos/{REPO}"
RAW = f"https://raw.githubusercontent.com/{REPO}"
WEB = f"https://github.com/{REPO}"
CONFIG = {"repo": REPO, "operator": OPERATOR}
NOW = 1_796_457_600_000  # ms

HEAD = "ef59f846566e26347daaafcab213d6c783246db7"
MERGE = "aa3eea429c2eaff9d416ade13afcbc70778ef901"
BATCH = "d70bbaf94" + "0" * 31
OTHER = "0123456789abcdef0123456789abcdef01234567"
REQUEST_ID = "a" * 24
STAGE_IDS = ["intake", "spec", "pr", "review", "merge", "dev", "production"]

FORM_BODY = "### 何を作ってほしいか\n\n転入の手続きを個人のAIから申請できるようにしてください。"
SPEC_BODY = (
    "## 達成したいこと\n\n- 見出しだけを表示する。\n\n## 仕様・制約\n\n- 段落を削除する。\n\n"
    "## 完了条件\n\n- [ ] 1. 見出しだけが表示される\n\n"
    "## Government capabilities\n\n<!-- intake-capabilities-v1:citizen-agent-mcp,consent-ledger -->\n\n"
    "- **Citizen agent** (ready): s\n\n<!-- intake-agent-procedures-v1:move-in,childbirth -->\n"
    "- 個人のAIが API で申請する手続き: 転入、出産\n\n"
    f"<!-- intake-request-id: {REQUEST_ID} -->\n"
)


def run(sessions: list[dict], **extra) -> dict:
    proc = subprocess.run([NODE, str(HERE / "dashboard_harness.js"), str(DASHBOARD_JS)],
                          input=json.dumps({"config": CONFIG, "sessions": sessions, **extra}),
                          capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def comment(body: str, user: str = OPERATOR, at: str = "2026-12-05T06:10:00Z", number: int = 42, cid: int = 1) -> dict:
    return {"user": {"login": user}, "body": body, "created_at": at,
            "html_url": f"{WEB}/issues/{number}#issuecomment-{cid}"}


def job(name: str, conclusion: str | None, steps: dict[str, str] | None = None, status: str = "completed",
        run_id: int = 47489375223) -> dict:
    return {"name": name, "status": status, "conclusion": conclusion,
            "html_url": f"{WEB}/actions/runs/{run_id}/job/{abs(hash(name)) % 10**9}",
            "steps": [{"name": k, "conclusion": v} for k, v in (steps or {}).items()]}


VERIFY = "Verify every collected pull request on dev"
DEPLOY_PROD = "Deploy the verified artifact to production"
RELEASED_JOBS = [
    job("candidate", "success"),
    job("dev", "success", {"Deploy the staged artifact to dev": "success", VERIFY: "success"}),
    job("production", "success", {DEPLOY_PROD: "success"}),
    job("notify dev verification failure", "skipped"),
    job("notify production deployment", "success"),
]
SKIPPED_JOBS = [job("candidate", "success"), job("dev", "skipped"), job("production", "skipped")]


class Site:
    """The answers of the public API for one request, keyed by the exact URL the page asks for."""

    def __init__(self, number: int = 42, *, title: str = "受付デモのトップページを見出しのみの表示にする",
                 body: str = SPEC_BODY, labels: tuple[str, ...] = ("target:app",), user: str = OPERATOR,
                 state: str = "open"):
        self.n = number
        self.routes: dict[str, object] = {}
        self.issue = {"number": number, "title": title, "state": state, "state_reason": None, "body": body,
                      "user": {"login": user}, "labels": [{"name": name} for name in labels],
                      "html_url": f"{WEB}/issues/{number}", "created_at": "2026-12-05T06:00:00Z",
                      "updated_at": "2026-12-05T06:00:00Z"}
        self.comments: list[dict] = []
        self.pulls: list[dict] = []
        self.sync()

    def url(self, kind: str, *args) -> str:
        return {
            "issue": f"{API}/issues/{self.n}",
            "comments": f"{API}/issues/{self.n}/comments?per_page=100&page=1",
            "pulls": f"{API}/pulls?head=sota009:factory/issue-{self.n}&state=all&per_page=100&page=1",
            "pr_comments": f"{API}/issues/{args[0] if args else 45}/comments?per_page=100&page=1",
            "reviews": f"{API}/pulls/{args[0] if args else 45}/reviews?per_page=100&page=1",
            "checks": f"{API}/commits/{args[0] if args else HEAD}/check-runs?per_page=100",
            "deployments": f"{API}/deployments?environment=dev&per_page=100&page=1",
            "manifest": f"{RAW}/{args[0] if args else HEAD}/app/gov-manifest.json",
            "service": f"{RAW}/{args[0] if args else HEAD}/app/service.json",
        }[kind]

    def sync(self) -> "Site":
        self.routes[self.url("issue")] = {"body": self.issue}
        self.routes[self.url("comments")] = {"body": self.comments}
        self.routes[self.url("pulls")] = {"body": self.pulls}
        return self

    def touch(self) -> None:
        self.issue["updated_at"] = f"2026-12-05T06:{len(self.comments) + len(self.pulls) + 1:02d}:00Z"

    def say(self, body: str, **kwargs) -> "Site":
        self.comments.append(comment(body, number=self.n, cid=len(self.comments) + 1, **kwargs))
        self.touch()
        return self.sync()

    def accept(self, body: str | None = None) -> "Site":
        spec = rules.spec_digest(self.issue["body"] if body is None else body)
        return self.say(rules.accept_comment(self.n, REQUEST_ID, spec, "転入の手続き"))

    def pull(self, number: int = 45, *, head: str = HEAD, merged: bool = False, state: str | None = None,
             user: str = OPERATOR, base: str = "main", repo: str = REPO, marker: bool = True) -> "Site":
        branch = f"factory/issue-{self.n}"
        meta = json.dumps({"issue": self.n, "branch": branch, "run_id": "r", "base_sha": "b",
                           "criteria": [1], "files": [], "checks": []}, sort_keys=True)
        self.pulls[:] = [p for p in self.pulls if p["number"] != number] + [{
            "number": number, "title": render.pr_title(self.n, self.issue["title"]), "user": {"login": user},
            "state": state or ("closed" if merged else "open"), "draft": False,
            "body": f"Closes #{self.n}\n\n" + (f"<!-- factory-runner {meta} -->\n" if marker else ""),
            "head": {"ref": branch, "sha": head, "repo": {"full_name": repo}}, "base": {"ref": base},
            "merged_at": "2026-12-05T06:22:55Z" if merged else None,
            "merge_commit_sha": MERGE if merged else OTHER,  # GitHub fills a test merge commit while open
            "created_at": "2026-12-05T06:15:00Z", "updated_at": f"2026-12-05T06:2{len(self.routes) % 10}:00Z",
            "html_url": f"{WEB}/pull/{number}"}]
        for kind in ("pr_comments", "reviews"):
            self.routes.setdefault(self.url(kind, number), {"body": []})
        self.routes.setdefault(self.url("checks", head), {"body": {"check_runs": []}})
        return self.sync()

    def checks(self, *runs: tuple, head: str = HEAD) -> "Site":
        self.routes[self.url("checks", head)] = {"body": {"check_runs": [
            {"id": i, "name": name, "status": status, "conclusion": conclusion, "app": {"slug": app},
             "html_url": f"{WEB}/actions/runs/1/job/{i}"} for i, name, status, conclusion, app in runs]}}
        return self

    def passed(self, head: str = HEAD) -> "Site":
        return self.checks((5, signals.CI_CHECK, "completed", "success", signals.ACTIONS_APP),
                           (4, "ci-unit", "completed", "success", signals.ACTIONS_APP), head=head)

    def verdict(self, kind: str = "approved", *, sha: str = HEAD, user: str = OPERATOR, number: int = 45,
                at: str = "2026-12-05T06:20:00Z") -> "Site":
        items = self.routes[self.url("pr_comments", number)]["body"]
        items.append(comment(f"factory-review: {kind}\nsha: {sha}\n\n### 判定の根拠\n\nok", user=user, at=at,
                             number=number, cid=100 + len(items)))
        for pull in self.pulls:  # as on GitHub, a comment moves the pull request's own timestamp
            if pull["number"] == number:
                pull["updated_at"] = f"2026-12-05T06:3{len(items)}:00Z"
        return self.sync()

    def approved_and_merged(self) -> "Site":
        return self.pull(merged=True).passed().verdict()

    def deployed(self, *shas: str, at: str = "2026-12-05T06:31:42Z") -> "Site":
        items = self.routes.setdefault(self.url("deployments"), {"body": []})["body"]
        items[:0] = [{"sha": s, "environment": "dev", "created_at": at} for s in shas]
        return self

    def compare(self, sha: str, status: str) -> "Site":
        self.routes[f"{API}/compare/{MERGE}...{sha}?per_page=1"] = {"body": {"status": status}}
        return self

    def release(self, sha: str, run_id: int, jobs: list[dict], *, status: str = "completed",
                path: str = ".github/workflows/release.yml", branch: str = "main") -> "Site":
        url = f"{API}/actions/workflows/release.yml/runs?head_sha={sha}&per_page=20"
        runs = self.routes.setdefault(url, {"body": {"workflow_runs": []}})["body"]["workflow_runs"]
        runs.append({"id": run_id, "path": path, "head_sha": sha, "head_branch": branch, "status": status,
                     "conclusion": "success" if status == "completed" else None, "run_attempt": 1,
                     "html_url": f"{WEB}/actions/runs/{run_id}"})
        self.routes[f"{API}/actions/runs/{run_id}/jobs?per_page=50"] = {"body": {"jobs": jobs}}
        return self

    def round(self, now: int = NOW, **overrides) -> dict:
        routes = json.loads(json.dumps(self.routes))
        for kind, answer in overrides.items():
            routes[self.url(kind)] = answer
        return {"now": now, "routes": routes}


def view_of(site: Site) -> dict:
    return run([{"issue": site.n, "rounds": [site.round()]}])["sessions"][0]["rounds"][0]["view"]


def states(view: dict) -> dict[str, str]:
    return {stage["id"]: stage["state"] for stage in view["stages"]}


def stage(view: dict, stage_id: str) -> dict:
    return next(s for s in view["stages"] if s["id"] == stage_id)


@unittest.skipUnless(NODE, "node is not installed")
class DashboardTest(unittest.TestCase):
    def assertStates(self, view: dict, expected: str) -> None:
        """expected: one word per stage in order, e.g. 'done waiting waiting ...'."""
        self.assertEqual(states(view), dict(zip(STAGE_IDS, expected.split())), json.dumps(view["stages"], ensure_ascii=False, indent=1))

    # ------------------------------------------------------------ the request as it moves through the factory

    def test_a_submitted_form_request_is_received_and_everything_else_is_waiting(self):
        site = Site(57, title="[開発要求]", body=FORM_BODY, labels=("target:app", "intake:request"))
        view = view_of(site)
        self.assertStates(view, "done waiting waiting waiting waiting waiting waiting")
        # The title is kept as filed and shown in English; a title nobody has summarised gets a plain description.
        self.assertEqual((view["issue"]["title"], view["issue"]["originalTitle"]), ("Request #57 (title recorded in Japanese)", "[開発要求]"))
        self.assertEqual(view["summary"], "Current position: 2/7 Spec (Waiting)")
        self.assertFalse(view["final"])
        self.assertEqual(stage(view, "intake")["evidence"], [{"label": "Issue #57", "url": f"{WEB}/issues/57"}])
        self.assertEqual(view["content"]["spec"]["state"], "pending")
        for name in ("manifest", "service"):
            self.assertEqual(view["content"][name]["state"], "absent")
            self.assertIn("Not generated", view["content"][name]["text"])
        self.assertEqual([link["url"] for link in view["links"]], [
            f"{WEB}/issues/57", f"{WEB}/pulls?q=is%3Apr%20head%3Afactory%2Fissue-57",
            f"{WEB}/actions/workflows/release.yml"])

    def test_spec_is_confirmed_only_by_the_operators_record_of_this_exact_body(self):
        labels = ("target:app", "intake:request")
        site = Site(57, labels=labels, user="sota009").accept()
        view = view_of(site)
        self.assertEqual(states(view)["spec"], "done")
        self.assertIn(rules.spec_digest(SPEC_BODY), stage(view, "spec")["detail"])
        self.assertEqual(view["content"]["spec"], {
            "state": "recorded", "capabilities": ["citizen-agent-mcp", "consent-ledger"],
            "procedures": ["move-in", "childbirth"], "source": {"label": "Spec in Issue #57", "url": f"{WEB}/issues/57"}})
        # Ticking a completion box keeps the fingerprint (factory.rules.spec_digest); any other edit does not.
        ticked = Site(57, labels=labels, body=SPEC_BODY.replace("- [ ] 1.", "- [x] 1.").replace("\n", "\r\n")).accept(SPEC_BODY)
        self.assertEqual(states(view_of(ticked))["spec"], "done")
        edited = Site(57, labels=labels, body=SPEC_BODY.replace("段落を削除", "全部を削除")).accept(SPEC_BODY)
        view = view_of(edited)
        self.assertEqual(states(view)["spec"], "unknown")
        self.assertEqual(view["content"]["spec"]["state"], "unknown")
        self.assertEqual(view["content"]["spec"]["capabilities"], [])
        # The same words from anybody else, or about another issue, are not a record.
        stranger = Site(57, labels=labels).say(rules.accept_comment(57, REQUEST_ID, rules.spec_digest(SPEC_BODY), "x"), user="mallory")
        self.assertEqual(states(view_of(stranger))["spec"], "unknown")
        elsewhere = Site(57, labels=labels).say(rules.accept_comment(58, REQUEST_ID, rules.spec_digest(SPEC_BODY), "x"))
        self.assertEqual(states(view_of(elsewhere))["spec"], "unknown")
        refused = Site(57, body=FORM_BODY, labels=labels).say(rules.form_park_comment(57, "0" * 12, "too-short", "短すぎます。"))
        self.assertEqual(states(view_of(refused))["spec"], "failed")

    def test_spec_fingerprint_text_matches_the_factorys(self):
        bodies = [SPEC_BODY, "a  \r\n- [X] done\r\n\r\n  * [x] two \n\n", "\n\n## 見出し\t\n- [ ] x\n"]
        out = run([], specTexts=bodies)
        for body, text in zip(bodies, out["specTexts"]):
            self.assertEqual(rules.digest(text), rules.spec_digest(body), body)

    def test_runner_progress_before_a_pull_request_exists(self):
        site = Site().say(render.start_comment(OPERATOR, "factory/issue-42", "3a455e62db9b"))
        view = view_of(site)
        self.assertStates(view, "done done running waiting waiting waiting waiting")
        self.assertEqual(stage(view, "pr")["evidence"][0]["url"], f"{WEB}/issues/42#issuecomment-1")
        site.say(render.failure_comment("factory/issue-42", "r", "generate", "boom", [], True))
        self.assertEqual(states(view_of(site))["pr"], "failed")
        site.say(render.start_comment(OPERATOR, "factory/issue-42", "second"))
        self.assertEqual(states(view_of(site))["pr"], "running")
        site.say(rules.park_comment(42, "0" * 12, 3))
        self.assertEqual(states(view_of(site))["pr"], "failed")
        self.assertEqual(states(view_of(Site().say(render.start_comment("mallory", "factory/issue-42", "r"), user="mallory")))["pr"], "waiting")

    def test_a_stop_by_the_local_checks_and_its_retry(self):
        """#69: the stop may name the revision of the checks, and a retry is announced when they change."""
        gate, body = "0123456789ab", "f" * 12
        start = render.start_comment(OPERATOR, "factory/issue-42", "r")
        stop = (f"<!-- factory-flow-parked issue=42 body={body} reason=runner gate={gate} -->\n"
                "🤖 factory: 実装の自動試行が上限（2 回）に達したため、この Issue の自動処理を止めました。")
        retry = (f"<!-- factory-flow-gate-retry issue=42 body={body} gate={gate} -->\n"
                 "🤖 factory: 前回はローカル検査で止まりました。")
        if hasattr(rules, "gate_retry_comment"):  # the same text the factory writes, once #69 is in this tree
            stop, retry = rules.park_comment(42, body, 2, gate), rules.gate_retry_comment(42, body, gate, 2)
        site = Site().say(start).say(render.failure_comment("factory/issue-42", "r", "test", "4 件の指摘", [], True))
        self.assertEqual(states(view_of(site))["pr"], "failed")
        view = view_of(site.say(stop))
        self.assertEqual(states(view)["pr"], "failed")
        self.assertIn("when the checks are updated", stage(view, "pr")["detail"])
        self.assertEqual(stage(view, "pr")["evidence"], [{"label": "Failure record", "url": f"{WEB}/issues/42#issuecomment-3"}])
        self.assertNotIn("when the checks are updated", stage(view_of(Site().say(rules.park_comment(42, body, 2))), "pr")["detail"])
        # Announced retry: queued, not the earlier failure; then running once the runner starts; then the PR.
        view = view_of(site.say(retry))
        self.assertStates(view, "done done waiting waiting waiting waiting waiting")
        self.assertEqual(stage(view, "pr")["evidence"], [{"label": "Retry record", "url": f"{WEB}/issues/42#issuecomment-4"}])
        self.assertEqual(view["summary"], "Current position: 3/7 Implementation PR (Waiting)")
        self.assertEqual(states(view_of(site.say(start)))["pr"], "running")
        self.assertEqual(states(view_of(site.pull()))["pr"], "done")
        # Not a record: the same marker from somebody else, for another issue, or not on the first line.
        for other in (Site().say(stop).say(retry, user="mallory"), Site().say(stop).say(retry.replace("issue=42", "issue=43")),
                      Site().say(stop).say("x\n" + retry)):
            self.assertEqual(states(view_of(other))["pr"], "failed")

    def test_only_the_runners_own_pull_request_counts(self):
        for kwargs in ({"user": "mallory"}, {"repo": "mallory/government_x"}, {"marker": False}):
            view = view_of(Site().pull(**kwargs).passed().verdict())
            self.assertStates(view, "done done waiting waiting waiting waiting waiting")
        view = view_of(Site().pull(state="closed"))
        self.assertStates(view, "done done failed waiting failed waiting waiting")

    def test_review_and_ci_count_only_for_the_head_commit_and_from_the_trusted_sources(self):
        view = view_of(Site().pull())
        self.assertStates(view, "done done done waiting waiting waiting waiting")
        self.assertIn("not started yet", stage(view, "review")["detail"])
        running = Site().pull().checks((5, signals.CI_CHECK, "in_progress", None, signals.ACTIONS_APP))
        self.assertEqual(states(view_of(running))["review"], "running")
        self.assertEqual(states(view_of(Site().pull().passed()))["review"], "waiting")
        self.assertEqual(states(view_of(Site().pull().verdict()))["review"], "waiting")
        view = view_of(Site().pull().passed().verdict())
        self.assertStates(view, "done done done done waiting waiting waiting")
        self.assertEqual([e["url"] for e in stage(view, "review")["evidence"]],
                         [f"{WEB}/actions/runs/1/job/5", f"{WEB}/pull/45#issuecomment-100".replace("/pull/", "/issues/")])
        # Not evidence: a verdict for an older commit, a verdict by somebody else, a check of the same name by
        # another app, an older successful run of the gate that a newer failing one replaced.
        self.assertEqual(states(view_of(Site().pull().passed().verdict(sha=OTHER)))["review"], "waiting")
        self.assertEqual(states(view_of(Site().pull().passed().verdict(user="mallory")))["review"], "waiting")
        forged = Site().pull().verdict().checks((5, signals.CI_CHECK, "completed", "success", "some-app"))
        self.assertEqual(states(view_of(forged))["review"], "waiting")
        rerun = Site().pull().verdict().checks((5, signals.CI_CHECK, "completed", "success", signals.ACTIONS_APP),
                                              (9, signals.CI_CHECK, "completed", "failure", signals.ACTIONS_APP))
        self.assertEqual(states(view_of(rerun))["review"], "failed")
        changes = Site().pull().passed().verdict("approved", at="2026-12-05T06:19:00Z").verdict("changes-requested")
        self.assertEqual(states(view_of(changes))["review"], "failed")
        cancelled = Site().pull().verdict().checks((5, signals.CI_CHECK, "completed", "cancelled", signals.ACTIONS_APP))
        self.assertEqual(states(view_of(cancelled))["review"], "unknown")
        review = Site().pull().passed()
        review.routes[review.url("reviews")] = {"body": [{"user": {"login": OPERATOR}, "state": "APPROVED", "body": "",
                                                          "commit_id": HEAD, "submitted_at": "2026-12-05T06:20:00Z",
                                                          "html_url": f"{WEB}/pull/45#pullrequestreview-1"}]}
        self.assertEqual(states(view_of(review))["review"], "done")

    def test_child_jobs_show_actions_at_work_before_the_gate_job_exists(self):
        """#68 / PR #77: ci-static, ci-unit, ci-e2e and ci-site were running, `factory-ci` had not appeared yet."""
        app = signals.ACTIONS_APP
        early = Site().pull().verdict().checks((1, "ci-static", "completed", "success", app), (2, "ci-unit", "in_progress", None, app),
                                                (3, "ci-e2e", "queued", None, app))
        view = view_of(early)
        found = stage(view, "review")
        self.assertEqual(found["state"], "running")
        self.assertIn("GitHub Actions is checking (ci-e2e, ci-static, ci-unit; the result comes from factory-ci afterwards)", found["detail"])
        self.assertIn("independent review: approved", found["detail"])  # the accepted verdict is reported on its own
        self.assertEqual(found["evidence"][0], {"label": "GitHub Actions checks", "url": f"{WEB}/actions/runs/1/job/3"})
        self.assertEqual(found["evidence"][1]["label"], "Review verdict")
        # Every child green and the review approved is still not a pass: only factory-ci decides.
        green = Site().pull().verdict().checks(*[(i, name, "completed", "success", app) for i, name in enumerate(
            ["ci-static", "ci-unit", "ci-e2e", "ci-site"], 1)])
        self.assertStates(view_of(green), "done done done running waiting waiting waiting")
        red = Site().pull().verdict().checks((1, "ci-unit", "completed", "failure", app))
        self.assertEqual(states(view_of(red))["review"], "running")
        # Once the gate exists it alone is read.
        gated = Site().pull().verdict().checks((1, "ci-unit", "in_progress", None, app), (5, signals.CI_CHECK, "completed", "failure", app))
        self.assertEqual(states(view_of(gated))["review"], "failed")
        # Not progress: the same job name from another app, another job, or runs on a commit that is not the head.
        for forged in (Site().pull().verdict().checks((1, "ci-unit", "in_progress", None, "some-app")),
                       Site().pull().verdict().checks((1, "deploy", "in_progress", None, app)),
                       Site().pull().verdict().checks((1, "ci-unit", "in_progress", None, app), head=OTHER)):
            view = view_of(forged)
            self.assertEqual(states(view)["review"], "waiting")
            self.assertIn("not started yet", stage(view, "review")["detail"])
        out = run([])
        workflow = (ROOT / ".github/workflows/pr-checks.yml").read_text(encoding="utf-8")
        jobs = re.findall(r"^  ([a-z0-9-]+):\n    name: \1\n", workflow, re.M)
        self.assertEqual(sorted(jobs), sorted([*out["ciChildren"], out["ciCheck"]]))
        # The build hands the page the workflow's own list, so a job added to pr-checks.yml is shown without an edit here.
        self.assertEqual(sorted([*build.ci_children(), out["ciCheck"]]), sorted(jobs))
        self.assertEqual(build.portal_config()["ciChildren"], build.ci_children())
        self.assertEqual(build.ci_children(HERE), [])  # no workflow in that tree: the page keeps its own list
        newer = {**CONFIG, "ciChildren": ["ci-static", "ci-gov"]}
        added = Site().pull().verdict().checks((1, "ci-gov", "in_progress", None, app))
        dropped = Site().pull().verdict().checks((1, "ci-unit", "in_progress", None, app))
        for site, state in ((added, "running"), (dropped, "waiting")):
            view = run([{"issue": 42, "rounds": [site.round()]}], config=newer)["sessions"][0]["rounds"][0]["view"]
            self.assertEqual(states(view)["review"], state)
        self.assertIn("ci-gov; the result comes from factory-ci afterwards", stage(run([{"issue": 42, "rounds": [added.round()]}], config=newer)["sessions"][0]["rounds"][0]["view"], "review")["detail"])
        # A list that is not a list of job names is ignored, never trusted.
        for bad in ("ci-unit", [], ["<b>"], [1]):
            view = run([{"issue": 42, "rounds": [dropped.round()]}], config={**CONFIG, "ciChildren": bad})["sessions"][0]["rounds"][0]["view"]
            self.assertEqual(states(view)["review"], "running")

    # ------------------------------------------------------------ release: no false "verified"

    def test_finished_request_is_proven_by_the_batch_release_that_contains_its_merge(self):
        """#42: the release at the merge commit skipped dev and production; the batch at d70bbaf ran them."""
        site = (Site(state="closed").approved_and_merged().deployed(BATCH).compare(BATCH, "ahead")
                .release(MERGE, 47488698937, SKIPPED_JOBS).release(BATCH, 47489375223, RELEASED_JOBS))
        out = run([{"issue": 42, "rounds": [site.round(), site.round(NOW + 60_000)]}])["sessions"][0]["rounds"]
        view = out[0]["view"]
        self.assertStates(view, "done done done done done done done")
        self.assertTrue(view["final"])
        self.assertEqual(view["summary"], "Confirmed through production verification.")
        self.assertEqual(stage(view, "merge")["evidence"], [{"label": "Commit aa3eea4", "url": f"{WEB}/commit/{MERGE}"}])
        for stage_id, name in (("dev", "dev"), ("production", "production")):
            found = stage(view, stage_id)
            self.assertIn("47489375223", found["detail"])
            self.assertIn("aa3eea4", found["detail"])
            self.assertEqual(found["evidence"][0], {"label": f"{name} job", "url": next(j["html_url"] for j in RELEASED_JOBS if j["name"] == name)})
            self.assertEqual(found["evidence"][1]["url"], f"{WEB}/compare/{MERGE}...{BATCH}")
        asked = [r["url"] for r in out[0]["requests"]]
        self.assertEqual(len(asked), len(set(asked)))
        self.assertLessEqual(len(asked), 12)
        self.assertNotIn(f"{API}/actions/workflows/release.yml/runs?head_sha={MERGE}&per_page=20", asked)  # no deployment there
        # A second look asks only for what can still change.
        again = [r["url"] for r in out[1]["requests"]]
        self.assertEqual(again, [site.url("issue"), site.url("deployments"),
                                 f"{API}/actions/workflows/release.yml/runs?head_sha={BATCH}&per_page=20"])
        self.assertEqual(states(out[1]["view"]), states(view))

    def test_green_run_with_skipped_jobs_is_not_a_deployment(self):
        merged = Site().approved_and_merged()
        merged.routes[merged.url("deployments")] = {"body": []}
        view = view_of(merged)
        self.assertStates(view, "done done done done done waiting waiting")
        self.assertIn("is recorded yet", stage(view, "dev")["detail"])
        # A dev deployment record exists for the commit, but every run of release.yml there skipped the jobs.
        skipped = Site().approved_and_merged().deployed(MERGE).release(MERGE, 47488698937, SKIPPED_JOBS)
        view = view_of(skipped)
        self.assertStates(view, "done done done done done waiting waiting")
        self.assertIn("skipped", stage(view, "production")["detail"])
        self.assertEqual(stage(view, "production")["evidence"], [])
        self.assertFalse(view["final"])
        # dev verified, production skipped: only dev is confirmed.
        half = Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, [RELEASED_JOBS[1], job("production", "skipped")])
        self.assertStates(view_of(half), "done done done done done done waiting")
        # The job is green but the step that verifies is not: not a confirmation.
        unverified = Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, [
            job("dev", "success", {VERIFY: "skipped"}), job("production", "success", {})])
        self.assertStates(view_of(unverified), "done done done done done unknown unknown")

    def test_unrelated_deployments_are_not_this_requests_release(self):
        # Before the merge; a commit that does not contain the merge; another workflow, branch or commit.
        before = Site().approved_and_merged().deployed(MERGE, at="2026-12-05T06:11:09Z").release(MERGE, 1, RELEASED_JOBS)
        out = run([{"issue": 42, "rounds": [before.round()]}])["sessions"][0]["rounds"][0]
        self.assertStates(out["view"], "done done done done done waiting waiting")
        self.assertFalse([r for r in out["requests"] if "/actions/" in r["url"]])
        for status in ("behind", "diverged"):
            apart = Site().approved_and_merged().deployed(OTHER).compare(OTHER, status).release(OTHER, 1, RELEASED_JOBS)
            self.assertStates(view_of(apart), "done done done done done waiting waiting")
        for kwargs in ({"path": ".github/workflows/release-factory.yml"}, {"branch": "factory-ui-pipeline"}):
            other = Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, RELEASED_JOBS, **kwargs)
            self.assertStates(view_of(other), "done done done done done waiting waiting")
        wrong = Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, RELEASED_JOBS)
        wrong.routes[f"{API}/actions/workflows/release.yml/runs?head_sha={MERGE}&per_page=20"]["body"]["workflow_runs"][0]["head_sha"] = OTHER
        self.assertStates(view_of(wrong), "done done done done done waiting waiting")
        # A deployment of the factory portal's environments is never asked for (environment=dev only), and one
        # that the API returns anyway is ignored.
        portal = Site().approved_and_merged()
        portal.routes[portal.url("deployments")] = {"body": [{"sha": MERGE, "environment": "factory-production", "created_at": "2026-12-05T07:00:00Z"}]}
        portal.release(MERGE, 1, RELEASED_JOBS)
        self.assertStates(view_of(portal), "done done done done done waiting waiting")
        # Merged into another branch: the release of main says nothing about it.
        side = Site().pull(merged=True, base="release-x").passed().verdict().deployed(MERGE).release(MERGE, 1, RELEASED_JOBS)
        self.assertStates(view_of(side), "done done done done unknown waiting waiting")

    def test_running_and_failed_release_jobs(self):
        running = Site().approved_and_merged().deployed(MERGE).release(
            MERGE, 1, [job("candidate", "success"), job("dev", None, status="in_progress"), job("production", None, status="queued")], status="in_progress")
        self.assertStates(view_of(running), "done done done done done running running")
        failed = Site().approved_and_merged().deployed(MERGE).release(
            MERGE, 1, [job("dev", "failure", {VERIFY: "failure"}), job("production", "skipped")])
        view = view_of(failed)
        self.assertStates(view, "done done done done done failed waiting")
        self.assertFalse(view["final"])
        # A later batch that verifies it replaces the failure; the reverse order does not undo a confirmation.
        failed.deployed(BATCH, at="2026-12-05T06:50:00Z").compare(BATCH, "ahead").release(BATCH, 2, RELEASED_JOBS)
        self.assertStates(view_of(failed), "done done done done done done done")
        later = (Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, RELEASED_JOBS)
                 .deployed(BATCH, at="2026-12-05T06:50:00Z").compare(BATCH, "ahead")
                 .release(BATCH, 2, [job("dev", "failure", {VERIFY: "failure"}), job("production", "skipped")]))
        self.assertStates(view_of(later), "done done done done done done done")

    # ------------------------------------------------------------ failures are not waiting and not success

    def test_first_read_failing_shows_unavailable_never_waiting(self):
        site = Site(57, body=FORM_BODY, labels=("target:app", "intake:request"))
        limited = {"status": 403, "body": {"message": "API rate limit exceeded"},
                   "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW // 1000 + 600)}}
        out = run([{"issue": 57, "rounds": [site.round(issue=limited)]}])["sessions"][0]["rounds"][0]
        view = out["view"]
        self.assertEqual((view["problem"], view["stages"], view["final"]), ("unavailable", [], False))
        self.assertEqual(view["rateLimit"]["resetAt"], (NOW // 1000 + 600) * 1000)
        self.assertEqual(len(out["requests"]), 1)  # nothing else is asked once the quota is gone
        self.assertEqual(out["delay"], 605_000)
        self.assertEqual(len(view["links"]), 3)
        for answer, problem in (("NETWORK", "unavailable"), ({"status": 500, "body": {}}, "unavailable"),
                                ({"status": 404, "body": {"message": "Not Found"}}, "missing")):
            view = run([{"issue": 57, "rounds": [site.round(issue=answer)]}])["sessions"][0]["rounds"][0]["view"]
            self.assertEqual(view["problem"], problem)
        # The issue is readable, the rest is not: nothing is reported as waiting on the strength of a failed read.
        view = run([{"issue": 57, "rounds": [site.round(comments="NETWORK", pulls={"status": 502, "body": {}})]}])["sessions"][0]["rounds"][0]["view"]
        self.assertStates(view, "done unavailable unavailable unknown unknown unknown unknown")
        self.assertEqual({e["kind"] for e in view["errors"]}, {"network", "server"})
        self.assertEqual(view["content"]["manifest"]["state"], "unavailable")
        self.assertIn("Unavailable", view["content"]["manifest"]["text"])

    def test_a_failed_read_keeps_what_was_already_known(self):
        site = Site().pull().passed().verdict()
        good = site.round()
        site.pull(head=OTHER)  # a new commit that the failing reads below never get to see
        bad = site.round(NOW + 120_000, pulls="NETWORK")
        bad["routes"][site.url("checks", HEAD)] = {"status": 500, "body": {}}
        limited = site.round(NOW + 240_000, issue={"status": 403, "body": {}, "headers": {
            "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW // 1000 + 3000)}})
        session = run([{"issue": 42, "rounds": [good, bad, limited]}])["sessions"][0]
        first, second, third = (r["view"] for r in session["rounds"])
        self.assertStates(first, "done done done done waiting waiting waiting")
        self.assertStates(second, "done done done done waiting waiting waiting")
        self.assertEqual([s["id"] for s in second["stages"] if s["stale"]], ["pr", "review", "merge"])
        self.assertEqual(stage(second, "review")["checkedAt"], NOW)
        self.assertEqual({e["kind"] for e in second["errors"]}, {"network", "server"})
        self.assertFalse(stage(second, "intake")["stale"])
        self.assertEqual(session["rounds"][1]["delay"], 240_000)
        self.assertStates(third, "done done done done waiting waiting waiting")
        self.assertTrue(all(s["stale"] for s in third["stages"][:4]))
        self.assertEqual(third["issue"]["originalTitle"], site.issue["title"])
        self.assertEqual(len(session["rounds"][2]["requests"]), 1)
        # The same holds across a reload: what the page stored is used when GitHub cannot be reached at all.
        reload = run([{"issue": 42, "known": session["known"], "rounds": [{"now": NOW + 300_000, "routes": {
            url: "NETWORK" for url in limited["routes"]}}]}])["sessions"][0]["rounds"][0]["view"]
        self.assertStates(reload, "done done done done waiting waiting waiting")
        self.assertTrue(stage(reload, "intake")["stale"])

    def test_published_snapshot_fills_in_when_github_cannot_be_read(self):
        """The first read of a visitor whose network has no anonymous quota left (as measured on #68)."""
        site = (Site(state="closed").approved_and_merged().deployed(BATCH).compare(BATCH, "ahead")
                .release(BATCH, 47489375223, RELEASED_JOBS))
        site.routes[site.url("manifest")] = {"text": '{"app_name": "受付デモ"}'}
        exported = run([{"issue": 42, "rounds": [site.round(NOW - 600_000)]}])["sessions"][0]
        snapshot = {"version": 1, "repo": REPO, "issue": 42, "generatedAt": NOW - 600_000, "known": exported["known"]}
        limited = {"now": NOW, "routes": {site.url("issue"): {"status": 403, "body": {}, "headers": {
            "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW // 1000 + 1400)}}}}
        out = run([{"issue": 42, "snapshot": snapshot, "rounds": [limited]}])["sessions"][0]["rounds"][0]
        view = out["view"]
        self.assertStates(view, "done done done done done done done")
        self.assertEqual(len(out["requests"]), 1)
        # What can still change is marked with the time it was read; a merged pull request, its checks and a
        # finished release job cannot change and are shown as they are.
        self.assertEqual([s["id"] for s in view["stages"] if s["stale"]], ["intake", "spec"])
        self.assertTrue(all(s["checkedAt"] == NOW - 600_000 for s in view["stages"] if s["stale"]))
        self.assertEqual(view["rateLimit"]["resetAt"], (NOW // 1000 + 1400) * 1000)
        self.assertEqual(view["content"]["manifest"]["appName"], "受付デモ")
        self.assertEqual(view["issue"]["originalTitle"], site.issue["title"])
        self.assertEqual(stage(view, "production")["evidence"], stage(exported["rounds"][0]["view"], "production")["evidence"])
        self.assertEqual(view["readAt"], NOW - 600_000)
        # Until the reset nothing more is sent to the API, in this page or after a reload; the portal's snapshot
        # is read again every minute instead, so a visitor never has to press a button to see progress.
        moving = Site().say(render.start_comment(OPERATOR, "factory/issue-42", "r"))
        def published(at: int) -> dict:
            known = run([{"issue": 42, "rounds": [moving.round(at)]}])["sessions"][0]["known"]
            return {"version": 1, "repo": REPO, "issue": 42, "generatedAt": at, "known": known}
        reset = (NOW // 1000 + 1400) * 1000
        first = {**limited, "snapshot": published(NOW - 30_000)}
        moving.pull()
        second = {"now": NOW + 60_000, "routes": moving.round()["routes"], "snapshot": published(NOW + 45_000)}
        third = {"now": reset + 1000, "routes": moving.passed().verdict().round()["routes"], "snapshot": second["snapshot"]}
        rounds = run([{"issue": 42, "rounds": [first, second, third]}])["sessions"][0]["rounds"]
        self.assertStates(rounds[0]["view"], "done done running waiting waiting waiting waiting")
        self.assertEqual((len(rounds[0]["requests"]), rounds[0]["delay"]), (1, 60_000))
        self.assertStates(rounds[1]["view"], "done done done waiting waiting waiting waiting")
        self.assertEqual([r["url"] for r in rounds[1]["requests"] if r["url"].startswith(API)], [])
        self.assertEqual((rounds[1]["delay"], rounds[1]["view"]["rateLimit"]["resetAt"], rounds[1]["view"]["readAt"]),
                         (60_000, reset, NOW + 45_000))
        self.assertStates(rounds[2]["view"], "done done done done waiting waiting waiting")
        self.assertIsNone(rounds[2]["view"]["rateLimit"])
        self.assertEqual(rounds[2]["view"]["readAt"], 0)
        reloaded = run([{"issue": 57, "limitedUntil": reset, "rounds": [{"now": NOW + 90_000, "routes": {}}]}])["sessions"][0]["rounds"][0]
        self.assertEqual((reloaded["requests"], reloaded["view"]["problem"], reloaded["delay"]), ([], "unavailable", reset - NOW - 90_000 + 5000))
        # With quota, the live answer wins over an older snapshot, and what the snapshot already holds for an
        # unchanged issue is not read again.
        stale = Site().say(render.start_comment(OPERATOR, "factory/issue-42", "r"))
        older = run([{"issue": 42, "rounds": [stale.round(NOW - 600_000)]}])["sessions"][0]
        snapshot = {"version": 1, "repo": REPO, "issue": 42, "generatedAt": NOW - 600_000, "known": older["known"]}
        same = run([{"issue": 42, "snapshot": snapshot, "rounds": [stale.round()]}])["sessions"][0]["rounds"][0]
        self.assertStates(same["view"], "done done running waiting waiting waiting waiting")
        self.assertEqual([r["url"] for r in same["requests"]], [stale.url("issue"), stale.url("pulls")])
        self.assertFalse(any(s["stale"] for s in same["view"]["stages"]))
        stale.pull()
        moved = run([{"issue": 42, "snapshot": snapshot, "rounds": [stale.round()]}])["sessions"][0]["rounds"][0]["view"]
        self.assertStates(moved, "done done done waiting waiting waiting waiting")
        # A snapshot of another request, repository or format, or with values of the wrong shape, is not used.
        for change in ({"issue": 57}, {"repo": "mallory/government_x"}, {"version": 2}, {"known": None},
                       {"known": {"issue": {"at": NOW, "data": {"number": 42, "title": "x"}},
                                  "pulls": {"at": NOW, "data": "merged"}, "jobs:1:1": {"at": NOW, "data": [{}]},
                                  "compare:a...b": {"at": "now", "data": {"status": "ahead"}}, "nonsense": {"at": NOW, "data": []}}}):
            out = run([{"issue": 42, "snapshot": {**snapshot, **change}, "rounds": [limited]}])["sessions"][0]
            self.assertEqual((out["rounds"][0]["view"]["problem"], out["rounds"][0]["view"]["stages"]), ("unavailable", []))
            self.assertEqual(out["known"], {})
        other = Site(57, title="別の要求", body=FORM_BODY, labels=("target:app", "intake:request"))
        foreign = run([{"issue": 57, "rounds": [other.round()]}])["sessions"][0]["known"]
        out = run([{"issue": 42, "snapshot": {**snapshot, "known": foreign}, "rounds": [limited]}])["sessions"][0]
        self.assertEqual(out["rounds"][0]["view"]["problem"], "unavailable")
        self.assertNotIn("別の要求", json.dumps(out, ensure_ascii=False))

    def test_what_is_printed_is_english_and_the_record_stays_as_filed(self):
        """#84: the judges' screen is English; the Issue, its title and the evidence on GitHub are not rewritten."""
        titles = [(86, "公開モック行政手続きアプリの英語化（Move-in and Birth Registration）"), (68, "転入・出産の模擬受付を1画面で作成する"), (42, "受付デモのトップページを見出しのみの表示にする"),
                  (27, "[factory-repair] PR #24 の修正"), (57, "[開発要求]"), (99, "転入・出産の模擬受付を2画面で作成する"),
                  (86, "Make the move-in and birth registration app English"), (7, ""), (8, None), (9, "  Mixed 題名 ")]
        out = run([], titles=[list(pair) for pair in titles])["titles"]
        self.assertEqual(out, [
            "Make the public mock government procedures app English (Move-in and Birth Registration)", "Build a one-screen mock intake for move-in and childbirth", "Show only the heading on the intake demo's top page",
            "[factory-repair] Fix for PR #24", "Request #57 (title recorded in Japanese)",
            "Request #99 (title recorded in Japanese)",  # edited since it was summarised: no summary is invented for it
            "Make the move-in and birth registration app English", "Request #7", "Request #8", "Request #9 (title recorded in Japanese)"])
        # Every text of a view, in every state of the fixtures, is English; only the title as filed is not.
        japanese = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]")
        app = signals.ACTIONS_APP
        sites = [
            Site(57, title="[開発要求]", body=FORM_BODY, labels=("target:app", "intake:request")),
            Site(57, body=FORM_BODY, labels=("target:app", "intake:request")).say(rules.form_park_comment(57, "0" * 12, "too-short", "短すぎます。")),
            Site(57, labels=("target:app", "intake:request")).accept(), Site(57, labels=("target:app", "intake:request")),
            Site().say(render.start_comment(OPERATOR, "factory/issue-42", "r")),
            Site().say(render.failure_comment("factory/issue-42", "r", "test", "4 件の指摘", [], True)),
            Site().pull(), Site().pull(state="closed"), Site().pull().verdict("changes-requested").checks((5, signals.CI_CHECK, "completed", "failure", app)),
            Site().pull().verdict().checks((2, "ci-unit", "in_progress", None, app)),
            Site().pull().verdict().checks((5, signals.CI_CHECK, "completed", "cancelled", app)),
            Site().approved_and_merged(), Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, SKIPPED_JOBS),
            Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, [job("dev", "failure", {VERIFY: "failure"}), job("production", "skipped")]),
            Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, [job("dev", None, status="in_progress"), job("production", None, status="waiting")], status="in_progress"),
            Site(state="closed").approved_and_merged().deployed(BATCH).compare(BATCH, "ahead").release(BATCH, 2, RELEASED_JOBS),
        ]
        limited = {"status": 403, "body": {"message": "API rate limit exceeded"}, "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW // 1000 + 600)}}
        rounds = [site.round() for site in sites]
        rounds += [sites[6].round(**{kind: answer}) for kind in ("issue", "comments", "pulls") for answer in ("NETWORK", limited, {"status": 500, "body": {}}, {"status": 404, "body": {}}, {"text": "{"})]
        seen = set()
        for site, this in zip([*sites, *[sites[6]] * 15], rounds):
            view = run([{"issue": site.n, "rounds": [this]}])["sessions"][0]["rounds"][0]["view"]
            seen.update(stage["state"] for stage in view["stages"])
            if view.get("issue"):
                self.assertEqual(view["issue"].pop("originalTitle"), site.issue["title"])
            self.assertFalse(japanese.findall(json.dumps(view, ensure_ascii=False)), view.get("summary") or view.get("problemText"))
        self.assertEqual(seen, {"done", "running", "failed", "waiting", "unknown", "unavailable"})
        source = DASHBOARD_JS.read_text(encoding="utf-8")
        # What is left in Japanese in the script: the titles it summarises, and the marks of the records it reads.
        left = [line.strip() for line in source.splitlines() if japanese.search(line)]
        self.assertEqual(len(left), 12, left)
        self.assertEqual(len([line for line in left if re.match(r'"[^"]+": "[ -~]+",$', line)]), 7)
        self.assertNotIn("originalTitle })", source)  # the title as filed is data; the page links to the Issue instead
        for mark in ('const FORM_PREFIX = "### 何を作ってほしいか\\n\\n";', 'const SPEC_HEADINGS = ["達成したいこと", "仕様・制約", "完了条件"];',
                     "factory runner が着手しました", "factory runner は PR を作成できませんでした", "の修正$/"):
            self.assertEqual(len([line for line in left if mark in line]), 1, mark)
        self.assertNotIn("ja-JP", source)
        page = (HERE.parent / "static" / "dashboard.html").read_text(encoding="utf-8")
        self.assertIn('<html lang="en">', page)
        self.assertFalse(japanese.findall(page))

    def test_a_request_closed_as_not_planned_is_not_a_run(self):
        """#57, #40, #38: withdrawn. A completed request (#68) stays, closed or not."""
        url = f"{API}/issues?labels=target%3Aapp&state=all&sort=created&direction=desc&per_page=50"
        items = [{"number": n, "title": f"t{n}", "state": state, "state_reason": reason, "created_at": "2026-12-05T07:30:29Z"}
                 for n, state, reason in ((86, "open", None), (68, "closed", "completed"), (57, "closed", "not_planned"),
                                          (51, "open", "reopened"), (40, "closed", "not_planned"), (12, "closed", None))]
        out = run([{"issue": 0, "rounds": [{"now": NOW, "list": True, "routes": {url: {"body": items}}}]}])["sessions"][0]["rounds"]
        self.assertEqual([item["number"] for item in out[0]["list"]["data"]], [86, 68, 51, 12])
        # A published list that still names one (written before it was closed) does not bring it back.
        index = {"version": 1, "repo": REPO, "generatedAt": NOW, "requests": [
            {"number": 68, "title": "a", "state": "closed", "stateReason": "completed", "createdAt": "x"},
            {"number": 57, "title": "b", "state": "closed", "stateReason": "not_planned", "createdAt": "x"},
            {"number": 51, "title": "c", "state": "open", "stateReason": "not_planned", "createdAt": "x"}]}
        self.assertEqual([item["number"] for item in run([], indexes=[index])["indexes"][0]["items"]], [68, 51])
        # Opened by its number, or read from an older snapshot: no stage, no progress, and nothing more is read.
        withdrawn = Site(57, title="[開発要求]", state="closed", labels=("target:app", "intake:request")).accept().pull(70)
        withdrawn.issue["state_reason"] = "not_planned"
        first = run([{"issue": 57, "rounds": [withdrawn.sync().round()]}])["sessions"][0]
        view = first["rounds"][0]["view"]
        self.assertEqual((view["problem"], view["stages"], view["final"], view["content"]), ("cancelled", [], True, None))
        self.assertEqual(view["problemText"], "Issue #57 was closed as not planned. It is not shown as a run.")
        self.assertEqual(len(view["links"]), 3)
        snapshot = {"version": 1, "repo": REPO, "issue": 57, "generatedAt": NOW, "known": first["known"]}
        later = run([{"issue": 57, "snapshot": snapshot, "limitedUntil": NOW + 600_000, "rounds": [withdrawn.round()]}])["sessions"][0]["rounds"][0]
        self.assertEqual((later["view"]["problem"], later["requests"]), ("cancelled", []))
        done = Site(68, state="closed").approved_and_merged()
        done.issue["state_reason"] = "completed"
        self.assertEqual(states(view_of(done.sync()))["merge"], "done")

    def test_published_request_list_is_validated(self):
        good = {"version": 1, "repo": REPO, "generatedAt": NOW, "requests": [
            {"number": 57, "title": "t" * 400, "state": "open", "createdAt": "2026-12-05T07:30:29Z", "extra": {"x": 1}}]}
        out = run([], indexes=[good, {**good, "repo": "x/y"}, {**good, "version": 3}, {**good, "requests": [{"number": "57"}]},
                               {**good, "generatedAt": "now"}, None, []])["indexes"]
        self.assertEqual(out[0], {"at": NOW, "items": [{"number": 57, "title": "t" * 300, "state": "open", "createdAt": "2026-12-05T07:30:29Z"}]})
        self.assertEqual(out[1:], [None] * 6)

    def test_release_reads_that_fail_are_unavailable_not_waiting(self):
        site = Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, RELEASED_JOBS)
        view = run([{"issue": 42, "rounds": [site.round(deployments={"status": 503, "body": {}})]}])["sessions"][0]["rounds"][0]["view"]
        self.assertStates(view, "done done done done done unavailable unavailable")
        broken = site.round()
        broken["routes"][f"{API}/actions/runs/1/jobs?per_page=50"] = "NETWORK"
        view = run([{"issue": 42, "rounds": [broken]}])["sessions"][0]["rounds"][0]["view"]
        self.assertStates(view, "done done done done done unavailable unavailable")
        batch = Site().approved_and_merged().deployed(BATCH).release(BATCH, 1, RELEASED_JOBS)  # the comparison answers 404
        self.assertStates(view_of(batch), "done done done done done unavailable unavailable")

    # ------------------------------------------------------------ what the request is, from its own records

    def test_manifest_and_procedures_come_from_the_pull_requests_commit(self):
        site = Site(57, labels=("target:app", "intake:request")).accept().pull(70)
        manifest = {"app_name": "転入・出産の手続き", "programs": ["move_in_2026"], "capabilities": [{"id": "citizen-agent-mcp"}],
                    "citizen_agent_mcp": {"server": "gov_api", "confirm": True}, "consent_ledger": {"not": "listed"},
                    "agent_interface": {"protocol": "mcp", "tools": [{"name": "submit_move_in"}]}}
        good = site.round()
        good["routes"][site.url("manifest")] = {"text": json.dumps(manifest, ensure_ascii=False)}
        good["routes"][site.url("service")] = {"text": json.dumps({
            "version": 2, "procedures": ["move-in"], "workflows": {"move-in": {"title": "転入届（模擬）"}, "x": {"title": "余分"}}}, ensure_ascii=False)}
        offline = site.round()
        offline["routes"][site.url("manifest")] = "NETWORK"
        offline["routes"][site.url("service")] = {"status": 500, "body": {}}
        garbled = site.round()
        garbled["routes"][site.url("manifest")] = {"text": "<html>"}
        garbled["routes"][site.url("service")] = {"text": "[1]"}
        out = run([{"issue": 57, "rounds": [r]} for r in (good, site.round(), offline, garbled)])["sessions"]
        present, absent, failed, invalid = (s["rounds"][0]["view"]["content"] for s in out)
        source = {"label": "app/gov-manifest.json at commit ef59f84 of PR #70", "url": f"{WEB}/blob/{HEAD}/app/gov-manifest.json"}
        self.assertEqual(present["manifest"], {
            "state": "present", "path": "app/gov-manifest.json", "source": source, "appName": "転入・出産の手続き",
            "capabilities": ["citizen-agent-mcp"], "programs": ["move_in_2026"], "tools": ["submit_move_in"],
            # The settings of a capability the manifest lists, under its key; nothing for one it does not list.
            "settings": [{"id": "citizen-agent-mcp", "key": "citizen_agent_mcp", "value": '{"server":"gov_api","confirm":true}'}]})
        self.assertEqual((present["service"]["version"], present["service"]["procedures"], present["service"]["titles"]),
                         (2, ["move-in"], {"move-in": "転入届（模擬）"}))
        # The spec selected citizen-agent-mcp and consent-ledger; this manifest lists only the first.
        self.assertIs(present["matchesSelection"], False)
        self.assertIsNone(absent["matchesSelection"])
        self.assertIsNone(failed["matchesSelection"])
        self.assertEqual(present["service"]["source"]["url"], f"{WEB}/blob/{HEAD}/app/service.json")
        for name in ("manifest", "service"):
            self.assertEqual(absent[name]["state"], "absent")
            self.assertIn("Not generated", absent[name]["text"])
            self.assertEqual(failed[name]["state"], "unavailable")
            self.assertIn("Unavailable", failed[name]["text"])
            self.assertNotIn("Not generated", failed[name]["text"])
            self.assertEqual(invalid[name]["state"], "invalid")
            for content in (absent, failed, invalid):
                self.assertFalse({"appName", "procedures", "programs", "settings", "titles"} & set(content[name]))
        # The files are read from the exact commit, with no token and no API quota, and once per commit.
        asked = out[0]["rounds"][0]["requests"]
        self.assertEqual([r["url"] for r in asked if r["url"].startswith(RAW)], [site.url("manifest"), site.url("service")])
        self.assertTrue(all(r["headers"] == [] for r in asked if r["url"].startswith(RAW)))

    def test_switching_requests_leaves_nothing_of_the_other(self):
        first = Site(57, title="転入をAIから申請できるようにする", labels=("target:app", "intake:request")).accept().pull(70).passed().verdict(number=70)
        first.routes[first.url("manifest")] = {"text": json.dumps({"app_name": "転入アプリ", "programs": ["move_in"], "capabilities": [{"id": "citizen-agent-mcp"}]})}
        first.routes[first.url("service")] = {"text": '{"version":1,"procedures":["move-in","childbirth"]}'}
        second = Site(66, title="証明書の交付を申請できるようにする", labels=("target:app", "intake:request"),
                      body=SPEC_BODY.replace("citizen-agent-mcp,consent-ledger", "e-signature").replace("move-in,childbirth", ""))
        second.accept().pull(71, head=OTHER)
        sessions = run([{"issue": 57, "rounds": [first.round()]}, {"issue": 66, "rounds": [second.round()]},
                        {"issue": 57, "rounds": [first.round()]}])["sessions"]
        one, two, back = (s["rounds"][0]["view"] for s in sessions)
        self.assertEqual(one, back)
        self.assertEqual(two["content"]["spec"]["capabilities"], ["e-signature"])
        self.assertEqual(two["content"]["spec"]["procedures"], [])
        self.assertEqual(two["content"]["manifest"]["state"], "absent")
        self.assertEqual(two["content"]["service"]["state"], "absent")
        text = json.dumps(two, ensure_ascii=False)
        for foreign in ("転入", "citizen-agent-mcp", "consent-ledger", "move-in", "childbirth", "#57", "issues/57", "pull/70", HEAD[:7]):
            self.assertNotIn(foreign, text)
        self.assertFalse([r for r in sessions[1]["rounds"][0]["requests"] if "/57" in r["url"] or HEAD in r["url"] or "/70/" in r["url"]])

    def test_only_app_requests_are_shown(self):
        for site in (Site(63, labels=("target:factory",)), Site(64, labels=())):
            out = run([{"issue": site.n, "rounds": [site.round()]}])["sessions"][0]["rounds"][0]
            self.assertEqual((out["view"]["problem"], out["view"]["stages"], out["view"]["content"], out["view"]["final"]),
                             ("not-app", [], None, True))
            self.assertEqual(len(out["requests"]), 1)
        pull = Site(45)
        pull.issue["pull_request"] = {"url": "x"}
        self.assertEqual(view_of(pull.sync())["problem"], "not-app")
        self.assertEqual(run([], params=["?issue=57", "", "?issue=abc", "?issue=0", "?issue=57&x=1", "?issue=5.7", "?issue=-1"])["params"],
                         [57, None, None, None, 57, None, None])

    def test_request_list_and_untrusted_text(self):
        url = f"{API}/issues?labels=target%3Aapp&state=all&sort=created&direction=desc&per_page=50"
        items = [{"number": 57, "title": "<img src=x onerror=alert(1)>", "state": "open", "created_at": "2026-12-05T07:30:29Z"},
                 {"number": 45, "title": "a pull request", "state": "closed", "pull_request": {}, "created_at": "x"}]
        out = run([{"issue": 0, "rounds": [{"now": NOW, "list": True, "routes": {url: {"body": items}}},
                                           {"now": NOW, "list": True, "routes": {url: "NETWORK"}}]}])["sessions"][0]["rounds"]
        self.assertEqual(out[0]["list"]["data"], [{"number": 57, "title": items[0]["title"], "state": "open", "createdAt": "2026-12-05T07:30:29Z"}])
        self.assertEqual(out[1]["list"]["error"]["kind"], "network")
        # Links are built from, or checked against, this repository on github.com.
        site = Site().say(render.start_comment(OPERATOR, "factory/issue-42", "r"))
        site.comments[0]["html_url"] = "javascript:alert(1)"
        site.issue["html_url"] = "https://evil.example/issues/42"
        view = view_of(site.sync())
        self.assertEqual(stage(view, "pr")["evidence"], [])
        self.assertEqual(view["issue"]["url"], f"{WEB}/issues/42")

    def test_polling_spends_the_anonymous_quota_slowly(self):
        site = Site(57, body=FORM_BODY, labels=("target:app", "intake:request"))
        def delay(remaining: int, seconds: int) -> int:
            routes = site.round()
            for answer in routes["routes"].values():
                answer["headers"] = {"x-ratelimit-remaining": str(remaining), "x-ratelimit-reset": str(NOW // 1000 + seconds)}
            return run([{"issue": 57, "rounds": [routes]}])["sessions"][0]["rounds"][0]["delay"]
        self.assertEqual(delay(59, 3600), 200_000)   # 3 reads a round, 54 left to spend in an hour
        self.assertEqual(delay(50, 60), 120_000)     # never faster than every two minutes
        self.assertEqual(delay(8, 3000), 1_800_000)  # nearly used up: at most every thirty minutes
        self.assertEqual(delay(5, 900), 905_000)     # the reserve is left for other tabs: wait for the reset
        # Unchanged comments are not read again: the issue's own timestamp says whether there is anything new.
        rounds = run([{"issue": 57, "rounds": [site.round(), site.round(NOW + 200_000)]}])["sessions"][0]["rounds"]
        self.assertEqual([r["url"] for r in rounds[1]["requests"]], [site.url("issue"), site.url("pulls")])
        self.assertTrue(all(r["method"] == "GET" and r["headers"] in ([], ["Accept"]) for r in rounds[0]["requests"] + rounds[1]["requests"]))

    # ------------------------------------------------------------ the names this page depends on

    def test_names_match_the_release_workflow_and_the_factory(self):
        out = run([])
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        names = out["release"]
        self.assertTrue((ROOT / names["path"]).is_file())
        self.assertEqual(names["path"], f".github/workflows/{names['file']}")
        for job_name, step in ((names["devJob"], names["devStep"]), (names["productionJob"], names["productionStep"])):
            block = re.search(rf"^  {re.escape(job_name)}:\n    name: {re.escape(job_name)}\n(.*?)(?=^  [a-z-]+:\n|\Z)", workflow, re.M | re.S)
            self.assertIsNotNone(block, job_name)
            self.assertIn(f"      - name: {step}\n", block.group(1))
            self.assertIn(f"      name: {job_name}\n", block.group(1))  # the environment, whose deployments are listed
        self.assertEqual(names["environment"], names["devJob"])
        self.assertIn("needs.dev.outputs.verified == 'true'", workflow)
        self.assertEqual(out["ciCheck"], signals.CI_CHECK)
        self.assertEqual(OPERATOR, factory_cli.DEFAULT_LOGIN)
        self.assertEqual(out["artifacts"], {"manifest": "app/gov-manifest.json", "service": "app/service.json"})
        self.assertEqual([label for _, label in out["stages"]], ["Intake", "Spec", "Implementation PR", "Review and CI", "Merge", "Dev verification", "Production verification"])

    def test_the_page_only_reads_public_github(self):
        js = DASHBOARD_JS.read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"https://[a-z.]+", js)), {"https://api.github.com", "https://raw.githubusercontent.com", "https://github.com"})
        self.assertFalse(re.findall(r"Authorization|Bearer|token|XMLHttpRequest|method:|innerHTML|document\.write|eval\(", js))


if __name__ == "__main__":
    unittest.main()
