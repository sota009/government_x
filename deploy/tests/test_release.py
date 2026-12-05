"""Tests for the two-stage release guards. All data here is fictional.

Run from the repository root:
    python3 -m unittest discover -s deploy/tests -p 'test_*.py'

Nothing here reaches GitHub or Cloudflare: `World` is a small imitation of
both (pull requests, CI results, history, two Pages projects behind Access).
"""
import contextlib
import io
import json
import os
import re
import sys
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "deploy"), str(ROOT)]

import release as rl  # noqa: E402

TEAM = "example-team.cloudflareaccess.com"
DEV_HOST, PROD_HOST = "example-dev.pages.dev", "example-prod.pages.dev"
CONFIG = {
    "CLOUDFLARE_ACCOUNT_ID": "0123456789abcdef0123456789abcdef",
    "CF_ACCESS_TEAM_DOMAIN": TEAM,
    "DEV_PAGES_PROJECT": "example-dev",
    "DEV_URL": f"https://{DEV_HOST}",
    "PROD_PAGES_PROJECT": "example-prod",
    "PROD_URL": f"https://{PROD_HOST}",
}
DEV_CONFIG = {k: v for k, v in CONFIG.items() if not k.startswith("PROD_")}
REPO = "example-org/example-repo"
SECRETS = {
    rl.DEV: {"CLOUDFLARE_API_TOKEN": "dev-token", "CF_ACCESS_CLIENT_ID": "dev-id",
             "CF_ACCESS_CLIENT_SECRET": "dev-secret"},
    rl.PRODUCTION: {"CLOUDFLARE_API_TOKEN": "prod-token", "CF_ACCESS_CLIENT_ID": "prod-id",
                    "CF_ACCESS_CLIENT_SECRET": "prod-secret"},
}
DEV_TARGET = rl.Target(rl.DEV, "example-dev", f"https://{DEV_HOST}")
DEV_TOKEN = rl.AccessToken("dev-id", "dev-secret")


def sha(label: str) -> str:
    return (label.encode().hex() * 40)[:40]


BASE, M11, M12, M13 = sha("base"), sha("merge11"), sha("merge12"), sha("merge13")
ACCEPT = "- [ ] トップページのHTMLに「{}」がそのまま書かれ、画面に表示される"


def trigger(commit: str, **changes) -> dict:
    """What release.yml passes on for a finished CI run of main."""
    return {"REPO": REPO, "SHA": commit, "TRIGGER_PATH": ".github/workflows/pr-checks.yml",
            "TRIGGER_CONCLUSION": "success", "TRIGGER_EVENT": "push", "TRIGGER_BRANCH": "main",
            "TRIGGER_REPOSITORY": REPO, "TRIGGER_SHA": commit, **changes}


def write_tree(root: Path, files: dict) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def ci_run(name="factory-ci", conclusion="success", status="completed", app="github-actions"):
    return {"name": name, "status": status, "conclusion": conclusion, "app": {"slug": app}}


class World(rl.Repo):
    """Imitation of GitHub, git history and two Pages projects behind Access.

    Default story: production runs BASE. PR 11 and PR 12 were merged after it
    and both changed app/. The release candidate is main's head, M12.
    Both have a declaration file; PR 11 closes issue 1 and PR 12 issue 2.
    """

    def __init__(self, tmp: Path) -> None:
        super().__init__(REPO, tmp)
        self.tmp = tmp
        self.main = [BASE, M11, M12]
        self.pulls = {11: self.pull(11, M11), 12: self.pull(12, M12)}
        self.issues: dict = {}
        self.outcome, self.reasons, self.verdict = "", [], None
        self.checks = {s: [ci_run()] for s in (M11, M12, sha("head11"), sha("head12"))}
        self.app_changes = {M11: [11], M12: [12]}
        self.production_history = [BASE]
        self.failed_production: set = set()
        self.app = write_tree(tmp / "app", {
            "index.html": "<h1>手続き</h1><a href='form.html'>申請を始める</a>",
            "form.html": "<label>世帯人数</label>",
        })
        self.checks_dir = tmp / "release-checks"
        self.declare(11, [{"name": "トップに申請の入口がある", "path": "/", "contains": ["申請を始める"]}])
        self.declare(12, [{"name": "フォームに世帯人数の欄がある", "path": "/form.html", "contains": ["世帯人数"]}])
        self.hosts = {DEV_HOST: "example-dev", PROD_HOST: "example-prod"}
        self.sites: dict = {"example-dev": {}, "example-prod": {}}
        self.tokens = {"example-dev": "dev-secret", "example-prod": "prod-secret"}
        self.public: set = set()
        self.wrangler_calls: list = []
        self.requests: list = []
        self.on_request = None
        self.wrangler_lands_in = None

    # -- GitHub and git ----------------------------------------------------

    @staticmethod
    def pull(number, merge_sha, merged=True, base="main", repo=REPO):
        return {"number": number, "title": f"Change {number}", "body": f"Closes #{number - 10}",
                "created_at": "2026-12-05T04:00:00Z",
                "merged_at": "2026-12-05T05:00:00Z" if merged else None,
                "merge_commit_sha": merge_sha if merged else None,
                "base": {"ref": base, "repo": {"full_name": repo}}, "head": {"sha": sha(f"head{number}")}}

    def issue(self, number, *lines, **changes):
        """An issue as the intake writes it: free text plus fixed acceptance lines."""
        body = "## 達成したいこと\n\n- 手続きを案内する\n\n## 完了条件\n\n" + "\n".join(lines) + "\n\n<!-- id -->\n"
        self.issues[number] = {"number": number, "body": body, "author_association": "COLLABORATOR",
                               "created_at": "2026-12-05T03:00:00Z", **changes}

    def api(self, path):
        if path == "branches/main":
            return {"name": "main", "commit": {"sha": self.main[-1]}}
        if m := re.fullmatch(r"issues/(\d+)", path):
            if int(m.group(1)) not in self.issues:
                raise rl.GuardError(f"GitHub request failed: {path}: Not Found")
            return self.issues[int(m.group(1))]
        if m := re.fullmatch(r"commits/([0-9a-f]{40})/pulls", path):
            return [self.pulls[n] for n in self.app_changes.get(m.group(1), [])]
        if m := re.fullmatch(r"commits/([0-9a-f]{40})/check-runs\?per_page=100&filter=latest", path):
            runs = self.checks.get(m.group(1), [])
            return {"total_count": len(runs), "check_runs": runs}
        if m := re.fullmatch(r"deployments\?environment=production&per_page=100&page=(\d+)", path):
            newest_first = [{"id": i, "sha": s} for i, s in reversed(list(enumerate(self.production_history)))]
            return newest_first[(int(m.group(1)) - 1) * 100:int(m.group(1)) * 100]
        if m := re.fullmatch(r"deployments/(\d+)/statuses\?per_page=100", path):
            if self.production_history[int(m.group(1))] in self.failed_production:
                return [{"state": "failure"}, {"state": "in_progress"}]
            return [{"state": "inactive"}, {"state": "success"}, {"state": "in_progress"}]
        raise AssertionError(f"unexpected GitHub request: {path}")

    def is_ancestor(self, older, newer):
        return older in self.main and newer in self.main and self.main.index(older) <= self.main.index(newer)

    def app_commits(self, base, sha_):
        lo = self.main.index(base) if base else -1
        return [c for c in self.main[lo + 1:self.main.index(sha_) + 1] if c in self.app_changes]

    def declare(self, number, checks, pr=None):
        self.checks_dir.mkdir(exist_ok=True)
        (self.checks_dir / f"{number}.json").write_text(
            json.dumps({"pr": number if pr is None else pr, "checks": checks}, ensure_ascii=False), encoding="utf-8")

    # -- Cloudflare --------------------------------------------------------

    def wrangler(self, target, site, sha_, env):
        self.wrangler_calls.append({"env": target.name, "project": target.project, "sha": sha_,
                                    "digest": rl.tree_digest(site), "token": env.get("CLOUDFLARE_API_TOKEN")})
        project = self.wrangler_lands_in or target.project
        self.sites[project] = {"/" + p.relative_to(site).as_posix(): p.read_bytes()
                               for p in site.rglob("*") if p.is_file()}
        host = next(h for h, p in self.hosts.items() if p == project)
        return f"Uploading...\nDeployment complete! Take a peek over at https://1a2b3c4d.{host}\n"

    def fetch(self, url, headers=None):
        headers = headers or {}
        self.requests.append((url, dict(headers)))
        if self.on_request:
            self.on_request(url)
        parts = re.fullmatch(r"https://(?:[0-9a-f]{8}\.)?([a-z0-9.-]+)(/.*)?", url)
        assert parts, url
        project = self.hosts[parts.group(1)]
        path = parts.group(2) or "/"
        allowed = headers.get("CF-Access-Client-Secret") == self.tokens[project]
        if project not in self.public and not allowed:
            return 302, f"https://{TEAM}/cdn-cgi/access/login/{parts.group(1)}", b""
        files = self.sites[project]
        body = files.get(path if path != "/" else "/index.html")
        return (200, "", body) if body is not None else (404, "", b"not found")

    def deploys(self, env):
        return [call for call in self.wrangler_calls if call["env"] == env]

    # -- the workflow, step by step ---------------------------------------

    def release(self, event="workflow_run", config=None, candidate=None, force_production=True, **changes):
        """Mirror of release.yml for one run. Returns the error, or None.

        self.outcome says how a run without error ended: waiting, skipped or
        released. With force_production the production step is attempted even
        when an earlier step failed, as a mis-wired workflow would: the guards
        inside the production deploy must still refuse.
        """
        config = dict(CONFIG if config is None else config)
        candidate = candidate or self.main[-1]
        site = Path(tempfile.mkdtemp(dir=self.tmp))
        resolved = Path(tempfile.mkdtemp(dir=self.tmp))
        quiet = {"wrangler": self.wrangler, "fetch": self.fetch, "sleep": lambda s: None}
        first_error, prs, digest, verdict = None, [], "", None
        self.outcome, self.reasons = "", []
        try:
            mode, self.reasons = rl.plan({**config, **trigger(candidate, **changes)}, event, self.app)
            if mode != "release":
                self.outcome = mode
                return None
            try:
                info = rl.check_release_candidate(self, candidate, "factory-ci", self.checks_dir)
            except rl.Skip as skip:
                self.outcome, self.reasons = "skipped", [str(skip)]
                return None
            self.info = info
            rl.write_checks(resolved, info["prs"])
            prs = [record["number"] for record in info["prs"]]
            digest = rl.stage(self.app, site, candidate)
            rl.deploy_site({**config, **SECRETS[rl.DEV]}, rl.DEV, site, candidate, digest,
                           require_content=True, **quiet)
            verdict = rl.verify_release(rl.load_config(config, (rl.DEV,))[rl.DEV], candidate, digest, prs,
                                        resolved, rl.AccessToken.from_env(SECRETS[rl.DEV]),
                                        fetch=self.fetch, sleep=lambda s: None)
            self.verdict = verdict
            if not verdict["verified"]:
                raise rl.GuardError("production is not started: " + verdict["reason"])
        except rl.GuardError as error:
            first_error = error
            if not force_production:
                return first_error
        try:
            rl.deploy_site({**config, **SECRETS[rl.PRODUCTION]}, rl.PRODUCTION, site, candidate, digest,
                           verdict=verdict, prs=prs, **quiet)
        except rl.GuardError as error:
            return first_error or error
        self.production_history.append(candidate)  # the deployment record of the production job
        self.outcome = "released"
        return first_error


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.world = World(self.tmp)


class SimulationCase(TempDirTest):
    def assert_blocked(self, error, text):
        self.assertIsInstance(error, rl.GuardError)
        self.assertIn(text, str(error))
        self.assertEqual(self.world.deploys(rl.PRODUCTION), [], "production must not be deployed")

    def assert_idle(self, outcome, text):
        self.assertEqual((self.world.outcome, self.world.wrangler_calls), (outcome, []))
        self.assertIn(text, " ".join(self.world.reasons))


class ReleaseSimulationTest(SimulationCase):
    """Two pull requests, end to end, against the imitation environments."""

    def test_every_pull_request_since_production_is_found_verified_and_released_with_one_artifact(self):
        self.assertIsNone(self.world.release())
        self.assertEqual(self.world.outcome, "released")
        dev, prod = self.world.deploys(rl.DEV), self.world.deploys(rl.PRODUCTION)
        self.assertEqual((len(dev), len(prod)), (1, 1))
        self.assertEqual((dev[0]["project"], dev[0]["token"]), ("example-dev", "dev-token"))
        self.assertEqual((prod[0]["project"], prod[0]["token"]), ("example-prod", "prod-token"))
        self.assertEqual(dev[0]["sha"], M12)
        self.assertEqual(prod[0]["sha"], M12)
        self.assertEqual(dev[0]["digest"], prod[0]["digest"])
        self.assertEqual(self.world.sites["example-dev"], self.world.sites["example-prod"])
        self.assertEqual(json.loads(self.world.sites["example-prod"]["/demo-version.json"]), {"sha": M12})
        self.assertEqual((self.world.info["base"], self.world.verdict["prs"]), (BASE, [11, 12]))
        self.assertEqual([(r["pr"], r["status"]) for r in self.world.verdict["results"]],
                         [(11, "passed"), (12, "passed")])

    def test_one_pull_request_fails_on_dev(self):
        (self.world.app / "form.html").write_text("<label>氏名</label>", encoding="utf-8")
        self.assert_blocked(self.world.release(), "#12 failed")
        self.assertEqual([(r["pr"], r["status"]) for r in self.world.verdict["results"]],
                         [(11, "passed"), (12, "failed")])
        self.assertEqual(len(self.world.deploys(rl.DEV)), 1)

    def test_app_change_without_a_pull_request(self):
        self.world.main.append(M13)
        self.world.checks[M13] = [ci_run()]
        self.world.app_changes[M13] = []
        self.assert_blocked(self.world.release(), "belong to no merged pull request")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_dev_is_replaced_during_the_verification(self):
        def replace_dev_after_first_check(url):
            if url.endswith("/form.html"):
                self.world.sites["example-dev"]["/demo-version.json"] = json.dumps({"sha": M11}).encode()

        self.world.on_request = replace_dev_after_first_check
        self.assert_blocked(self.world.release(), "dev changed during the verification")

    def test_main_moving_during_the_run_does_not_change_what_is_released(self):
        def merge_another(url):
            if M13 not in self.world.main:
                self.world.main.append(M13)

        self.world.on_request = merge_another  # the first request happens after the candidate was fixed
        self.assertIsNone(self.world.release())
        self.assertEqual([c["sha"] for c in self.world.wrangler_calls], [M12, M12])

    def test_verdict_of_another_candidate_or_artifact_is_refused(self):
        self.assertIsNone(self.world.release())
        verdict, digest = self.world.verdict, self.world.deploys(rl.DEV)[0]["digest"]
        dev = rl.Target(rl.DEV, "example-dev", CONFIG["DEV_URL"])
        rl.authorize_production(verdict, M12, [11, 12], digest, dev)
        refused = (
            (None, M12, [11, 12], digest),
            (verdict, M13, [11, 12], digest),
            (verdict, M12, [11, 12], "0" * 64),
            (verdict, M12, [11], digest),
            (verdict, M12, [11, 12, 13], digest),
            (verdict, M12, [], digest),
            ({**verdict, "verified": False}, M12, [11, 12], digest),
            ({**verdict, "verified": "true"}, M12, [11, 12], digest),
            ({**verdict, "dev_url": CONFIG["PROD_URL"]}, M12, [11, 12], digest),
            ({**verdict, "results": verdict["results"][:1]}, M12, [11, 12], digest),
            ({**verdict, "results": [{**r, "checks": []} for r in verdict["results"]]}, M12, [11, 12], digest),
            ({**verdict, "results": [{**r, "status": "not-run"} for r in verdict["results"]]}, M12, [11, 12], digest),
        )
        for case in refused:
            with self.subTest(case=case[1:]), self.assertRaises(rl.GuardError):
                rl.authorize_production(*case, dev)

    def test_production_refuses_a_site_that_differs_from_the_verified_artifact(self):
        self.assertIsNone(self.world.release())
        verdict, digest = self.world.verdict, self.world.deploys(rl.DEV)[0]["digest"]
        rebuilt = self.tmp / "rebuilt"
        rebuilt.mkdir()
        (self.world.app / "index.html").write_text("<h1>別の版</h1>", encoding="utf-8")
        rl.stage(self.world.app, rebuilt, M12)
        with self.assertRaises(rl.GuardError) as caught:
            rl.deploy_site({**CONFIG, **SECRETS[rl.PRODUCTION]}, rl.PRODUCTION, rebuilt, M12, digest,
                           verdict=verdict, prs=[11, 12], wrangler=self.world.wrangler, fetch=self.world.fetch,
                           sleep=lambda s: None)
        self.assertIn("digest mismatch", str(caught.exception))
        self.assertEqual(len(self.world.deploys(rl.PRODUCTION)), 1)

    def test_app_commit_of_a_pull_request_that_is_not_merged_into_main_here(self):
        cases = {
            "not merged": (World.pull(12, M12, merged=False), "belong to no merged pull request"),
            "other base": (World.pull(12, M12, base="develop"), "belong to no merged pull request"),
            "other repository": (World.pull(12, M12, repo="someone/fork"), "belong to no merged pull request"),
            "merged elsewhere": (World.pull(12, sha("elsewhere")), "#12: is not contained in the candidate"),
        }
        for label, (pull, text) in cases.items():
            with self.subTest(label):
                world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                world.pulls[12] = pull
                self.world = world
                self.assert_blocked(world.release(), text)
                self.assertEqual(world.wrangler_calls, [])

    def test_only_pull_requests_after_the_production_version_are_collected(self):
        self.world.production_history.append(M11)
        (self.world.checks_dir / "11.json").unlink()  # already released: its evidence is not needed again
        self.assertIsNone(self.world.release())
        self.assertEqual((self.world.info["base"], self.world.verdict["prs"]), (M11, [12]))

    def test_pull_request_whose_ci_failed_or_was_skipped_blocks_the_whole_release(self):
        for commit in (sha("head11"), sha("head12")):
            for runs in ([], [ci_run(conclusion="failure")], [ci_run(conclusion="skipped")],
                         [ci_run("lint")], [ci_run(app="someone-else")],
                         [ci_run(status="in_progress", conclusion=None)]):
                with self.subTest(commit=commit[:8], runs=runs):
                    world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                    world.checks[commit] = runs
                    self.world = world
                    self.assert_blocked(world.release(), "CI on")
                    self.assertEqual(world.wrangler_calls, [])

    def test_candidate_without_successful_ci_is_not_released(self):
        for runs in ([], [ci_run(conclusion="failure")], [ci_run(status="in_progress", conclusion=None)]):
            with self.subTest(runs=runs):
                self.world.checks[M12] = runs
                self.assertIsNone(self.world.release(event="schedule"))
                self.assert_idle("skipped", "CI has succeeded on main")

    def test_shared_assertions_are_allowed_but_each_pull_request_needs_its_own(self):
        shared = {"name": "共通の見出し", "path": "/", "contains": ["手続き"]}
        own11 = {"name": "入口", "path": "/", "contains": ["申請を始める"]}
        own12 = {"name": "欄", "path": "/form.html", "contains": ["世帯人数"]}
        self.world.declare(11, [shared, own11])
        self.world.declare(12, [shared])
        self.assert_blocked(self.world.release(), "#12 has no check of its own")
        self.world.declare(12, [shared, own12])
        self.assertIsNone(self.world.release())
        self.assertEqual(len(self.world.deploys(rl.PRODUCTION)), 1)

    def test_first_release_covers_all_app_history(self):
        # Nothing was ever released; an older PR 9 also changed app/ before BASE.
        m9 = sha("merge9")
        self.world.production_history = []
        self.world.main.insert(0, m9)
        self.world.pulls[9] = World.pull(9, m9)
        self.world.checks[sha("head9")] = [ci_run()]
        self.world.app_changes[m9] = [9]
        self.assert_blocked(self.world.release(), "#9: no behaviour check")
        self.assertEqual(self.world.wrangler_calls, [])
        self.world.declare(9, [{"name": "見出し", "path": "/", "contains": ["手続き"]}])
        self.assertIsNone(self.world.release())
        self.assertEqual((self.world.info["base"], self.world.verdict["prs"]), ("", [9, 11, 12]))
        self.assertEqual(len(self.world.deploys(rl.PRODUCTION)), 1)

    def test_failed_production_runs_do_not_move_the_base(self):
        # A production run for M11 failed: production is still BASE, so #11 is collected again.
        self.world.production_history.append(M11)
        self.world.failed_production.add(M11)
        self.assertIsNone(self.world.release())
        self.assertEqual(self.world.verdict["prs"], [11, 12])

    def test_old_production_success_is_found_beyond_many_failed_deployments(self):
        failed = [sha(f"failed{i}") for i in range(130)]
        self.world.production_history = [BASE, *failed]
        self.world.failed_production.update(failed)
        self.assertEqual(rl.last_production_sha(self.world), BASE)
        self.world.production_history = failed
        self.assertIsNone(rl.last_production_sha(self.world))
        with mock.patch.object(rl, "MAX_DEPLOYMENT_PAGES", 1), self.assertRaises(rl.GuardError):
            rl.last_production_sha(self.world)

    def test_nothing_to_release(self):
        self.world.app_changes = {}
        self.assertIsNone(self.world.release())
        self.assert_idle("skipped", "no app change since the production version")

    def test_dev_and_production_cannot_be_the_same_project_or_site(self):
        mixups = (
            {"PROD_PAGES_PROJECT": "example-dev"},
            {"PROD_URL": CONFIG["DEV_URL"]},
            {"PROD_URL": f"https://{DEV_HOST.upper()}/"},
            {"PROD_URL": f"https://preview.{DEV_HOST}"},
            {"DEV_URL": f"https://main.{PROD_HOST}"},
            {"DEV_PAGES_PROJECT": "example-prod", "DEV_URL": CONFIG["PROD_URL"]},
            {"DEV_URL": "https://example.org", "PROD_URL": "https://example.org/"},
        )
        for change in mixups:
            with self.subTest(change):
                world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                self.world = world
                self.assert_blocked(world.release(config={**CONFIG, **change}), "must be different")
                self.assertEqual(world.wrangler_calls, [])

    def test_separate_custom_domains_of_separate_projects_are_accepted(self):
        config = {**CONFIG, "DEV_URL": "https://dev.example.org", "PROD_URL": "https://example.org"}
        self.assertEqual(rl.plan(config, "workflow_dispatch", self.world.app), ("release", []))
        self.assertEqual(set(rl.load_config(config, (rl.DEV, rl.PRODUCTION))), {rl.DEV, rl.PRODUCTION})

    def test_upload_that_lands_in_the_other_project_is_detected(self):
        self.world.wrangler_lands_in = "example-prod"
        error = self.world.release(force_production=False)
        self.assertIn("expected exactly one deployment URL of this project", str(error))
        self.assertEqual(self.world.deploys(rl.PRODUCTION), [])

    def test_production_environment_is_never_reached_with_dev_only_settings(self):
        self.assert_blocked(self.world.release(event="workflow_dispatch", config=DEV_CONFIG),
                            "PROD_PAGES_PROJECT, PROD_URL")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_public_site_is_refused_before_any_upload(self):
        self.world.public.add("example-dev")
        self.world.sites["example-dev"] = {"/index.html": b"old"}
        self.assert_blocked(self.world.release(), "NOT behind")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_service_tokens_stay_with_their_own_environment(self):
        self.assertIsNone(self.world.release())
        for url, headers in self.world.requests:
            secret = headers.get("CF-Access-Client-Secret")
            if secret == "dev-secret":
                self.assertTrue(url.startswith(f"https://{DEV_HOST}/"), url)
            elif secret == "prod-secret":
                self.assertTrue(url.startswith(f"https://{PROD_HOST}/"), url)
            else:
                self.assertIsNone(secret)


class AutomationTest(SimulationCase):
    """No person picks the pull requests, presses a button or re-runs anything."""

    def test_only_a_successful_main_build_of_this_repository_starts_a_release(self):
        excluded = {
            "failed": {"TRIGGER_CONCLUSION": "failure"},
            "cancelled": {"TRIGGER_CONCLUSION": "cancelled"},
            "pull request": {"TRIGGER_EVENT": "pull_request"},
            "fork": {"TRIGGER_REPOSITORY": "someone/fork"},
            "fork branch named main": {"TRIGGER_REPOSITORY": "someone/fork", "TRIGGER_EVENT": "pull_request"},
            "other branch": {"TRIGGER_BRANCH": "feature"},
            "workflow that borrows the name": {"TRIGGER_PATH": ".github/workflows/other.yml"},
            "older commit than this run": {"TRIGGER_SHA": M11},
            "no commit": {"TRIGGER_SHA": ""},
            "no repository": {"REPO": "", "TRIGGER_REPOSITORY": ""},
        }
        for label, change in excluded.items():
            with self.subTest(label):
                self.assertIsNone(self.world.release(**change))
                self.assert_idle("skipped", "not a successful build of the current main commit")
        for event in ("push", "pull_request", "pull_request_target", ""):
            with self.subTest(event), self.assertRaises(rl.GuardError):
                rl.plan({**CONFIG, **trigger(M12)}, event, self.world.app)

    def test_superseded_candidate_is_left_to_the_run_of_the_newer_commit(self):
        self.world.main.append(M13)
        self.assertIsNone(self.world.release(candidate=M12))
        self.assert_idle("skipped", "superseded")

    def test_replay_of_the_same_event_releases_nothing_twice(self):
        self.assertIsNone(self.world.release())
        for event in ("workflow_run", "schedule", "workflow_dispatch"):
            self.assertIsNone(self.world.release(event=event))
            self.assertEqual(self.world.outcome, "skipped")
            self.assertIn("already the production version", self.world.reasons[0])
        self.assertEqual([c["env"] for c in self.world.wrangler_calls], [rl.DEV, rl.PRODUCTION])

    def test_waits_without_cloudflare_settings_and_the_schedule_releases_once_they_exist(self):
        for config in ({}, DEV_CONFIG, {**CONFIG, "PROD_URL": " "}):
            self.assertIsNone(self.world.release(config=config))
            self.assert_idle("waiting", "repository variables not set")
        self.assertIsNone(self.world.release(event="schedule"))
        self.assertEqual((self.world.outcome, self.world.verdict["prs"]), ("released", [11, 12]))
        self.assertEqual([c["sha"] for c in self.world.wrangler_calls], [M12, M12])

    def test_failed_run_is_retried_by_the_schedule_and_promotes_only_when_green(self):
        def dev_is_flaky(url):
            if url.endswith("/form.html"):
                raise urllib.error.URLError("reset")

        self.world.on_request = dev_is_flaky
        self.assert_blocked(self.world.release(), "#12 failed")
        self.world.on_request = None
        self.assertIsNone(self.world.release(event="schedule"))
        self.assertEqual([c["env"] for c in self.world.wrangler_calls], [rl.DEV, rl.DEV, rl.PRODUCTION])
        self.assertEqual(len({(c["sha"], c["digest"]) for c in self.world.wrangler_calls}), 1)

    def test_next_event_collects_only_what_came_after_the_last_release(self):
        self.assertIsNone(self.world.release())
        self.world.main.append(M13)
        self.world.pulls[13] = World.pull(13, M13)
        self.world.checks.update({M13: [ci_run()], sha("head13"): [ci_run()]})
        self.world.app_changes[M13] = [13]
        self.world.declare(13, [{"name": "見出し", "path": "/", "contains": ["手続き"]}])
        self.assertIsNone(self.world.release())
        self.assertEqual((self.world.info["base"], self.world.verdict["prs"]), (M12, [13]))
        self.assertEqual([c["sha"] for c in self.world.deploys(rl.PRODUCTION)], [M12, M13])

    def test_cli_candidate_writes_the_resolved_checks_or_reports_a_skip(self):
        out, outputs = self.tmp / "resolved", self.tmp / "outputs"
        argv = ["candidate", "--repo", REPO, "--sha", M12, "--checks-dir", str(self.world.checks_dir),
                "--out-checks", str(out)]
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(outputs)}, clear=True), \
                mock.patch.object(rl, "Repo", lambda name, cwd: self.world), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rl.main(argv), 0)
            self.assertEqual(outputs.read_text(), f"mode=release\nprs=11 12\nbase={BASE}\n")
            self.assertEqual(rl.load_checks(out, 12), rl.load_checks(self.world.checks_dir, 12))
            outputs.unlink()
            self.world.production_history.append(M12)
            self.assertEqual(rl.main(argv), 0)
            self.assertEqual(outputs.read_text(), "mode=skipped\n")


class IssueEvidenceTest(SimulationCase):
    """Factory pull requests ship no declaration file: the issue they close says what to verify."""

    def setUp(self):
        super().setUp()
        for number in (11, 12):
            (self.world.checks_dir / f"{number}.json").unlink()
        (self.world.app / "index.html").write_text(
            "<h1>手続き</h1><a href='form.html'>申請を始める</a><p>受付時間は9時から17時です。</p>", encoding="utf-8")
        self.world.issue(1, "- [ ] 入口がある", ACCEPT.format("申請を始める"))
        self.world.issue(2, "- [ ] 受付時間が分かる", ACCEPT.format("受付時間は9時から17時です。"))

    def test_acceptance_lines_of_the_closed_issues_are_verified_on_dev(self):
        self.assertIsNone(self.world.release())
        self.assertEqual(self.world.outcome, "released")
        self.assertEqual([(r["number"], r["source"], [c["contains"] for c in r["checks"]])
                          for r in self.world.info["prs"]],
                         [(11, "issue #1", [["申請を始める"]]), (12, "issue #2", [["受付時間は9時から17時です。"]])])
        self.assertEqual([[c["ok"] for c in r["checks"]] for r in self.world.verdict["results"]], [[True], [True]])

    def test_expectation_is_the_issue_text_not_whatever_the_app_shows(self):
        (self.world.app / "index.html").write_text(
            "<h1>手続き</h1><a href='form.html'>申請を始める</a><p>受付時間は10時から16時です。</p>", encoding="utf-8")
        self.assert_blocked(self.world.release(), "#12 failed")
        self.assertEqual(self.world.verdict["results"][1]["checks"][0]["missing"], ["受付時間は9時から17時です。"])

    def test_issue_without_a_usable_acceptance_line_blocks_before_dev(self):
        gaps = {
            "free text only": lambda w: w.issue(2, "- [ ] トップページが表示される", "- [ ] 受付時間が分かる"),
            "empty text": lambda w: w.issue(2, ACCEPT.format(" ")),
            "line outside the section": lambda w: w.issue(2, "- [ ] 受付時間が分かる", "", "## メモ", ACCEPT.format("手続き")),
            "not a member": lambda w: w.issue(2, ACCEPT.format("手続き"), author_association="NONE"),
            "written after the pull request": lambda w: w.issue(2, ACCEPT.format("手続き"),
                                                               created_at="2026-12-05T04:30:00Z"),
            "a pull request": lambda w: w.issue(2, ACCEPT.format("手続き"), pull_request={}),
            "unknown issue": lambda w: w.issues.pop(2),
            "closes nothing": lambda w: w.pulls[12].update(body="Refs #2"),
        }
        for label, change in gaps.items():
            with self.subTest(label):
                world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                self.world = world
                for number in (11, 12):
                    (world.checks_dir / f"{number}.json").unlink()
                world.issue(1, ACCEPT.format("申請を始める"))
                world.issue(2, ACCEPT.format("手続き"))
                change(world)
                self.assert_blocked(world.release(), "#12: " if label == "unknown issue" else "#12: no behaviour check")
                self.assertEqual(world.wrangler_calls, [])

    def test_two_pull_requests_cannot_be_verified_by_the_same_line(self):
        self.world.issue(2, ACCEPT.format("申請を始める"))
        self.assert_blocked(self.world.release(), "has no check of its own")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_declaration_file_and_issue_can_be_mixed_and_the_file_wins(self):
        self.world.declare(12, [{"name": "欄", "path": "/form.html", "contains": ["世帯人数"]}])
        self.world.issues.pop(2)
        self.assertIsNone(self.world.release())
        self.assertEqual([r["source"] for r in self.world.info["prs"]], ["issue #1", "deploy/release-checks/12.json"])

    def test_every_closed_issue_must_supply_lines(self):
        self.world.pulls[12]["body"] = "Fixes #2 and #3"
        self.assert_blocked(self.world.release(), "#12: ")
        self.world.issue(3, ACCEPT.format("手続き"))
        self.assertIsNone(self.world.release())
        self.assertEqual([c["contains"] for c in self.world.info["prs"][1]["checks"]],
                         [["受付時間は9時から17時です。"], ["手続き"]])

    def test_issue_body_with_crlf_line_endings_is_read_the_same(self):
        for newline in ("\r\n", "\r"):
            for issue in self.world.issues.values():
                issue["body"] = issue["body"].replace("\r\n", "\n").replace("\n", newline)
            self.assertEqual([c["contains"] for c in rl.issue_checks(self.world.issues[2], self.world.pulls[12])],
                             [["受付時間は9時から17時です。"]])
        self.assertIsNone(self.world.release())
        self.assertEqual(self.world.outcome, "released")

    def test_too_many_acceptance_lines_block_instead_of_dropping_some(self):
        limit = rl.MAX_CHECKS_PER_PR
        lines = [ACCEPT.format(f"確認する文言その{i}") for i in range(limit + 1)]
        self.world.issue(2, *lines[:limit])
        self.assertEqual(len(rl.issue_checks(self.world.issues[2], self.world.pulls[12])), limit)
        self.world.issue(2, *lines)  # one issue over the limit
        self.assert_blocked(self.world.release(), f"#12: no behaviour check: issue #2 has more than {limit}")
        self.world.issue(2, *lines[:limit])  # two issues, each within the limit, together over it
        self.world.issue(3, lines[limit])
        self.world.pulls[12]["body"] = "Closes #2, #3"
        self.assert_blocked(self.world.release(), f"#12: no behaviour check: its issues have more than {limit}")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_issue_written_by_the_intake_yields_exactly_its_verify_texts(self):
        from intake.formatter import render_issue_body, validate_formatted

        model_output = {"title": "受付時間を表示する", "goal": ["利用者が受付時間を確認できる"],
                        "spec": ["静的なHTMLだけで動く"], "done": ["受付時間が「トップ」に出る", "画面が崩れない"],
                        "verify": ["受付時間は9時から17時です。", "お問い合わせは窓口まで"]}
        body = render_issue_body(validate_formatted(model_output, need_verify=True), "a" * 24)
        issue = {"number": 2, "body": body, "author_association": "OWNER", "created_at": "2026-12-05T03:00:00Z"}
        checks = rl.issue_checks(issue, self.world.pulls[12])
        self.assertEqual([(c["path"], c["status"], c["contains"]) for c in checks],
                         [("/", 200, ["受付時間は9時から17時です。"]), ("/", 200, ["お問い合わせは窓口まで"])])


class RepairLinkTest(unittest.TestCase):
    """A repair restores what other pull requests must show; it has no text of its own."""

    MARKER = "<!-- factory-incident v=1 key=0123456789ab class=app workflow=release run=7 sha=" + "a" * 40 + " -->"

    class Issues(rl.Repo):
        def __init__(self, issues):
            self.issues = issues

        def api(self, path):
            number = int(path.split("/")[1])
            if number not in self.issues:
                raise rl.GuardError("404")
            return self.issues[number]

    def issue(self, body=None, **changes):
        body = f"{self.MARKER}\n<!-- factory-repairs prs=15 -->\n## 完了条件\n" if body is None else body
        return dict({"body": body, "author_association": "COLLABORATOR", "created_at": "2027-01-15T08:00:00Z"}, **changes)

    def targets(self, issue, body="Closes #100\n"):
        pull = {"title": "", "body": body, "created_at": "2027-01-15T09:00:00Z"}
        return rl.repair_targets(self.Issues({100: issue, 101: self.issue()}), pull)

    @staticmethod
    def check(*texts):
        return [{"name": "x", "path": "/", "status": 200, "contains": list(texts)}]

    def test_incident_issue_names_the_pull_requests_it_restores(self):
        self.assertEqual(self.targets(self.issue()), [15])
        body = f"{self.MARKER}\r\n<!-- factory-repairs prs=16,15,16 -->\r\n"
        self.assertEqual(self.targets(self.issue(body)), [15, 16])

    def test_anything_else_is_not_a_repair(self):
        line = "<!-- factory-repairs prs=15 -->"
        for issue in (
            self.issue(f"{line}\n"),  # no incident marker
            self.issue(f"{self.MARKER}\n\n{line}\n"),  # not line 2
            self.issue(f"> {self.MARKER}\n{line}\n"),
            self.issue(f"{self.MARKER}\n<!-- factory-repairs prs=15 --> x\n"),
            self.issue(f"{self.MARKER}\n<!-- factory-repairs prs= -->\n"),
            self.issue(f"{self.MARKER}\n<!-- factory-repairs prs=15,x -->\n"),
            self.issue(author_association="NONE"),
            self.issue(author_association="CONTRIBUTOR"),
            self.issue(created_at="2027-01-15T09:00:00Z"),  # not before the pull request
            self.issue(created_at=""),
            self.issue(pull_request={}),
        ):
            self.assertEqual(self.targets(issue), [], issue)
        self.assertEqual(self.targets(self.issue(), "Closes #100, closes #101\n"), [])
        self.assertEqual(self.targets(self.issue(), "Closes #999\n"), [])
        self.assertEqual(self.targets(self.issue(), "see #100\n"), [])

    def test_repair_may_share_every_check_with_the_pull_requests_it_names(self):
        declared = {15: self.check("A"), 200: self.check("A")}
        with self.assertRaisesRegex(rl.GuardError, "#15 has no check of its own"):
            rl.check_own_checks(declared)
        rl.check_own_checks(declared, {200: [15]})
        rl.check_own_checks({**declared, 201: self.check("A")}, {200: [15], 201: [15]})

    def test_the_link_does_not_reach_further_than_it_says(self):
        a, b = self.check("A"), self.check("B")
        for declared, repairs in (
            ({15: a, 200: a}, {200: [16]}),  # names a pull request outside the release
            ({15: a, 200: a}, {200: [15, 16]}),
            ({15: a, 200: a}, {15: [200]}),  # only a later pull request can repair an earlier one
            ({15: a, 16: b, 200: a + b}, {200: [15]}),  # checked for more than #15 is
            ({15: a, 16: a, 200: a}, {200: [15]}),  # the two ordinary ones still share everything
            ({15: a, 200: a}, {}),
            ({15: a, 200: a}, {200: []}),
        ):
            with self.assertRaisesRegex(rl.GuardError, "has no check of its own"):
                rl.check_own_checks(declared, repairs)
        rl.check_own_checks({15: a, 16: b, 200: a + b}, {200: [15, 16]})
        rl.check_own_checks({15: a, 200: b}, {200: [16]})  # a repair with a check of its own needs no link


class PlanTest(TempDirTest):
    def test_automatic_runs_wait_quietly_until_both_environments_are_configured(self):
        for event in rl.AUTOMATIC_EVENTS:
            mode, reasons = rl.plan(trigger(M12), event, self.tmp / "missing-app")
            self.assertEqual((mode, len(reasons)), ("waiting", 2))
            mode, reasons = rl.plan({**CONFIG, **trigger(M12), "DEV_URL": " "}, event, self.world.app)
            self.assertEqual((mode, reasons), ("waiting", ["repository variables not set: DEV_URL"]))
            self.assertEqual(rl.plan({**DEV_CONFIG, **trigger(M12)}, event, self.world.app)[0], "waiting")
            self.assertEqual(rl.plan({**CONFIG, **trigger(M12)}, event, self.tmp / "missing-app")[0], "waiting")
            self.assertEqual(rl.plan({**CONFIG, **trigger(M12)}, event, self.world.app), ("release", []))
        self.assertEqual(rl.plan(CONFIG, "schedule", self.world.app), ("release", []))

    def test_release_request_without_settings_or_app_is_an_error(self):
        for config, app in (({}, self.world.app), (DEV_CONFIG, self.world.app), (CONFIG, self.tmp / "none")):
            with self.assertRaises(rl.GuardError):
                rl.plan(config, "workflow_dispatch", app)
        self.assertEqual(rl.plan(CONFIG, "workflow_dispatch", self.world.app), ("release", []))

    def test_bad_values_fail_instead_of_waiting(self):
        bad = {
            "CLOUDFLARE_ACCOUNT_ID": "not-an-id",
            "DEV_PAGES_PROJECT": "Bad_Name",
            "CF_ACCESS_TEAM_DOMAIN": "example-team.example.com",
            "DEV_URL": "http://example-dev.pages.dev",
            "RELEASE_REQUIRED_CHECK": " factory-ci",
        }
        for name, value in bad.items():
            with self.subTest(name), self.assertRaises(rl.GuardError):
                rl.plan({**CONFIG, name: value}, "schedule", self.world.app)

    def test_the_declaration_shipped_for_the_sample_pull_request_is_valid(self):
        checks = rl.load_checks(ROOT / "deploy" / "release-checks", 15)
        self.assertEqual(checks[0]["contains"], ["開発要求の受付デモ", "受付時間は9時から17時です。"])

    def test_site_url_must_be_plain_https_root(self):
        for url in (
            "https://user:pw@example-dev.pages.dev", "https://example-dev.pages.dev:8443",
            "https://example-dev.pages.dev/path", "https://example-dev.pages.dev/?q=1",
            "ftp://example-dev.pages.dev", "https://example-dev.pages.dev:notaport", "https://192.0.2.10",
            "https://[2001:db8::1]", "https://localhost", "https://bad_host.example", "https://", "",
        ):
            with self.subTest(url), self.assertRaises(rl.GuardError):
                rl.validate_site_url(url)
        self.assertEqual(rl.site_host("https://Example-Dev.Pages.Dev/"), DEV_HOST)

    def test_required_check_defaults_to_factory_ci(self):
        self.assertEqual(rl.required_check({}), "factory-ci")
        self.assertEqual(rl.required_check({"RELEASE_REQUIRED_CHECK": "renamed-ci"}), "renamed-ci")

    def test_cli_waiting_exits_zero_and_reports(self):
        out_file, summary = self.tmp / "out", self.tmp / "summary"
        env = {"GITHUB_OUTPUT": str(out_file), "GITHUB_STEP_SUMMARY": str(summary)}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(io.StringIO()):
            code = rl.main(["plan", "--event", "schedule", "--app", str(self.tmp / "none")])
        self.assertEqual(code, 0)
        self.assertEqual(out_file.read_text(), "mode=waiting\n")
        self.assertIn("Nothing was deployed", summary.read_text())

    def test_cli_reports_guard_errors_with_exit_one(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rl.main(["plan", "--event", "workflow_dispatch", "--app", str(self.world.app)]), 1)


class SelectionTest(unittest.TestCase):
    def test_parse_prs(self):
        self.assertEqual(rl.parse_prs("12, #11 12\n15"), [11, 12, 15])
        for text in ("", "#", "1e3", "12a", "１２", "12 --base x", "1234567890"):
            with self.subTest(text), self.assertRaises(rl.GuardError):
                rl.parse_prs(text)
        with self.assertRaises(rl.GuardError):
            rl.parse_prs(" ".join(str(n) for n in range(1, rl.MAX_PRS + 2)))

    def test_issue_references(self):
        self.assertEqual(rl.referenced_issues("Closes #5\nRefs #3, #4 and #5"), [5, 3, 4])
        self.assertEqual(rl.referenced_issues("see #9 maybe"), [])
        self.assertEqual(rl.referenced_issues(None), [])
        self.assertEqual(rl.referenced_issues("Refs #3\nfixes #5, #6", rl.CLOSING_REF), [5, 6])

    def test_incomplete_check_listing_is_rejected(self):
        with self.assertRaises(rl.GuardError):
            rl.verify_checks([ci_run()], "factory-ci", total=101)
        with self.assertRaises(rl.GuardError):
            rl.verify_checks([ci_run(), ci_run(conclusion="failure")], "factory-ci")
        self.assertEqual(rl.verify_checks([ci_run(), ci_run("lint", "failure")], "factory-ci"),
                         "factory-ci (github-actions)")


class GitHistoryTest(unittest.TestCase):
    """The real git queries, on a throw-away repository."""

    def test_app_commits_and_ancestry(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                env = {"PATH": os.environ["PATH"], "HOME": tmp, "GIT_CONFIG_NOSYSTEM": "1",
                       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
                return subprocess.run(["git", *args], cwd=root, env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()

            def commit(rel, text):
                write_tree(root, {rel: text})
                git("add", "-A")
                git("commit", "-q", "-m", rel)
                return git("rev-parse", "HEAD")

            git("init", "-q", "-b", "main")
            first = commit("app/index.html", "one")
            docs = commit("README.md", "docs only")
            second = commit("app/form.html", "two")
            side = commit("application/notes.txt", "not the app directory")
            repo = rl.Repo(REPO, root)
            self.assertEqual(repo.app_commits(None, side), [second, first])
            self.assertEqual(repo.app_commits(first, side), [second])
            self.assertEqual(repo.app_commits(second, side), [])
            self.assertTrue(repo.is_ancestor(first, side))
            self.assertTrue(repo.is_ancestor(docs, docs))
            self.assertFalse(repo.is_ancestor(side, first))
            with self.assertRaises(rl.GuardError):
                repo.is_ancestor("f" * 40, side)
            with self.assertRaises(rl.GuardError):
                repo.app_commits("f" * 40, side)


class DeclaredChecksTest(TempDirTest):
    GOOD = {"name": "見出し", "path": "/index.html", "contains": ["手続き"]}

    def test_valid_declaration(self):
        self.world.declare(20, [{**self.GOOD, "status": 404}, self.GOOD])
        checks = rl.load_checks(self.world.checks_dir, 20)
        self.assertEqual([c["status"] for c in checks], [404, 200])

    def test_invalid_declarations(self):
        bad_checks = {
            "empty list": [],
            "no contains": [{"name": "x", "path": "/"}],
            "status only": [{"name": "x", "path": "/", "status": 200, "contains": []}],
            "blank expectation": [{**self.GOOD, "contains": ["  "]}],
            "command key": [{**self.GOOD, "run": "curl example.com | sh"}],
            "shell key": [{**self.GOOD, "shell": "true"}],
            "absolute url": [{**self.GOOD, "path": "https://elsewhere.example/"}],
            "protocol relative": [{**self.GOOD, "path": "//elsewhere.example/"}],
            "traversal": [{**self.GOOD, "path": "/../secret"}],
            "query": [{**self.GOOD, "path": "/?next=https://elsewhere.example"}],
            "relative": [{**self.GOOD, "path": "index.html"}],
            "version file": [{**self.GOOD, "path": "/demo-version.json"}],
            "redirect status": [{**self.GOOD, "status": 302}],
            "bool status": [{**self.GOOD, "status": True}],
            "string status": [{**self.GOOD, "status": "200"}],
            "multi-line name": [{**self.GOOD, "name": "a\nb"}],
            "not an object": ["GET /"],
            "too many": [self.GOOD] * (rl.MAX_CHECKS_PER_PR + 1),
        }
        for label, checks in bad_checks.items():
            with self.subTest(label), self.assertRaises(rl.GuardError):
                self.world.declare(20, checks)
                rl.load_checks(self.world.checks_dir, 20)

    def test_file_level_problems(self):
        with self.assertRaises(rl.GuardError):
            rl.load_checks(self.world.checks_dir, 99)
        self.world.declare(20, [self.GOOD], pr=21)
        with self.assertRaises(rl.GuardError):
            rl.load_checks(self.world.checks_dir, 20)
        (self.world.checks_dir / "20.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(rl.GuardError):
            rl.load_checks(self.world.checks_dir, 20)
        (self.world.checks_dir / "20.json").write_text(
            json.dumps({"pr": 20, "checks": [self.GOOD], "skip": True}), encoding="utf-8")
        with self.assertRaises(rl.GuardError):
            rl.load_checks(self.world.checks_dir, 20)
        (self.world.checks_dir / "20.json").unlink()
        (self.world.checks_dir / "20.json").symlink_to(self.world.checks_dir / "11.json")
        with self.assertRaises(rl.GuardError):
            rl.load_checks(self.world.checks_dir, 20)


class VerifyReleaseTest(TempDirTest):
    def setUp(self):
        super().setUp()
        site = self.tmp / "site"
        site.mkdir()
        self.digest = rl.stage(self.world.app, site, M12)
        self.world.wrangler(DEV_TARGET, site, M12, {})

    def verify(self, prs, token=DEV_TOKEN, **kwargs):
        return rl.verify_release(DEV_TARGET, M12, self.digest, prs, self.world.checks_dir, token,
                                 fetch=self.world.fetch, sleep=lambda s: None, **kwargs)

    def test_verified(self):
        verdict = self.verify([11, 12])
        self.assertTrue(verdict["verified"])
        self.assertEqual(verdict["prs"], [11, 12])

    def test_notification_uses_actual_behavioral_failure_verdict(self):
        from factory_notifications.release import failed_prs

        self.world.sites["example-dev"]["/form.html"] = b"missing the required text"
        verdict = self.verify([11, 12])
        self.assertEqual(failed_prs(verdict, M12, (11, 12)), (12,))
        self.assertEqual(failed_prs(self.verify([11, 12], token=None), M12, (11, 12)), ())
        self.world.sites["example-dev"]["/demo-version.json"] = json.dumps({"sha": M11}).encode()
        self.assertEqual(failed_prs(self.verify([11, 12]), M12, (11, 12)), ())

    def test_never_verified_without_pull_requests_token_or_matching_version(self):
        self.assertFalse(self.verify([])["verified"])
        verdict = self.verify([11, 12], token=None)
        self.assertFalse(verdict["verified"])
        self.assertEqual({r["status"] for r in verdict["results"]}, {"not-run"})
        verdict = self.verify([11, 12], token=rl.AccessToken("dev-id", "wrong"))
        self.assertEqual({r["status"] for r in verdict["results"]}, {"not-run"})
        self.world.sites["example-dev"]["/demo-version.json"] = json.dumps({"sha": M11}).encode()
        verdict = self.verify([11, 12])
        self.assertFalse(verdict["verified"])
        self.assertIn("does not serve", verdict["reason"])

    def test_undefined_pull_request_is_recorded_and_blocks(self):
        verdict = self.verify([11, 12, 13])
        self.assertFalse(verdict["verified"])
        self.assertEqual([(r["pr"], r["status"]) for r in verdict["results"]],
                         [(11, "passed"), (12, "passed"), (13, "undefined")])

    def test_wrong_status_and_request_errors_fail_the_pull_request(self):
        self.world.declare(11, [{"name": "missing page", "path": "/nope.html", "contains": ["x"]}])
        verdict = self.verify([11, 12])
        self.assertEqual(verdict["results"][0]["status"], "failed")
        self.assertIn("HTTP 404", verdict["results"][0]["checks"][0]["detail"])

        def broken(url, headers=None):
            if url.endswith("/form.html"):
                raise urllib.error.URLError("reset")
            return self.world.fetch(url, headers)

        verdict = rl.verify_release(DEV_TARGET, M12, self.digest, [12], self.world.checks_dir, DEV_TOKEN,
                                    fetch=broken, sleep=lambda s: None)
        self.assertFalse(verdict["verified"])
        self.assertEqual(verdict["results"][0]["status"], "failed")

    def test_cli_writes_verdict_and_fails_when_not_verified(self):
        out, summary = self.tmp / "verdict.json", self.tmp / "summary"
        env = {**DEV_CONFIG, **SECRETS[rl.DEV], "GITHUB_STEP_SUMMARY": str(summary)}
        argv = ["verify", "--sha", M12, "--digest", self.digest, "--out", str(out),
                "--checks-dir", str(self.world.checks_dir), "--prs"]
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(rl, "http_get", self.world.fetch), \
                mock.patch.object(rl.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rl.main(argv + ["11 12 13"]), 1)
            self.assertNotIn("verified=true", stdout.getvalue())
            self.assertFalse(json.loads(out.read_text())["verified"])
        self.assertIn("#13 | undefined", summary.read_text())

    def test_cli_emits_verified_only_on_success(self):
        out, outputs = self.tmp / "verdict.json", self.tmp / "outputs"
        env = {**DEV_CONFIG, **SECRETS[rl.DEV], "GITHUB_OUTPUT": str(outputs)}
        argv = ["verify", "--sha", M12, "--digest", self.digest, "--out", str(out),
                "--checks-dir", str(self.world.checks_dir), "--prs", "11 12"]
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(rl, "http_get", self.world.fetch), \
                mock.patch.object(rl.time, "sleep", lambda s: None), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rl.main(argv), 0)
        self.assertEqual(outputs.read_text(), "verified=true\n")
        self.assertTrue(json.loads(out.read_text())["verified"])


class SiteRequestTest(TempDirTest):
    def test_token_goes_only_to_the_target_host_and_safe_paths(self):
        calls = []

        def fetch(url, headers=None):
            calls.append((url, headers))
            return 200, "", b"{}"

        rl.site_get(DEV_TARGET, "/form.html", DEV_TOKEN, fetch)
        self.assertEqual(calls[0][0], f"https://{DEV_HOST}/form.html")
        self.assertEqual(calls[0][1]["CF-Access-Client-Secret"], "dev-secret")
        for path in ("//elsewhere.example/", "/@elsewhere.example", "https://elsewhere.example", "/a/../b",
                     "/?x=1", ":8443/", "", "/a b"):
            with self.subTest(path), self.assertRaises(rl.GuardError):
                rl.site_get(DEV_TARGET, path, DEV_TOKEN, fetch)
        self.assertEqual(len(calls), 1)

    def test_redirect_is_not_followed_and_error_text_has_no_secret(self):
        calls = []

        def fetch(url, headers=None):
            calls.append(url)
            return 302, "https://elsewhere.example/demo-version.json", b""

        with self.assertRaises(rl.GuardError) as caught:
            rl.probe_content(DEV_TARGET, M12, DEV_TOKEN, attempts=2, fetch=fetch, sleep=lambda s: None)
        self.assertEqual(set(calls), {f"https://{DEV_HOST}/demo-version.json"})
        self.assertNotIn("dev-secret", str(caught.exception))

    def test_http_get_does_not_follow_redirects(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/public":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"private page")
                else:
                    self.send_response(302)
                    self.send_header("Location", "/public")
                    self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status, location, body = rl.http_get(f"http://127.0.0.1:{server.server_port}/")
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual((status, location, body), (302, "/public", b""))

    def test_classify(self):
        login = f"https://{TEAM}/cdn-cgi/access/login/x"
        self.assertEqual(rl.classify(302, login, TEAM), "protected")
        self.assertEqual(rl.classify(200, "", TEAM), "public")
        self.assertEqual(rl.classify(302, "https://other.cloudflareaccess.com/login", TEAM), "unknown")
        self.assertEqual(rl.classify(302, f"https://{TEAM}.evil.example/", TEAM), "unknown")
        self.assertEqual(rl.classify(302, f"http://{TEAM}/", TEAM), "unknown")
        for status in (401, 403, 404, 500):
            self.assertEqual(rl.classify(status, "", TEAM), "unknown")

    def test_public_fails_immediately_and_unknown_after_retries(self):
        calls = []

        def public(url):
            calls.append(url)
            return 200, "", b"<h1>demo</h1>"

        with self.assertRaises(rl.GuardError):
            rl.probe_protected(CONFIG["DEV_URL"], TEAM, attempts=5, fetch=public, sleep=lambda s: None)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(rl.GuardError):
            rl.probe_protected(CONFIG["DEV_URL"], TEAM, attempts=2, fetch=lambda url: (404, "", b""),
                               sleep=lambda s: None)

    def test_deployment_url(self):
        log = "Deployment complete! Take a peek over at https://1a2b3c4d.example-dev.pages.dev\n"
        self.assertEqual(rl.deployment_url(log + log, CONFIG["DEV_URL"]), "https://1a2b3c4d.example-dev.pages.dev")
        for bad in ("no url", log + "https://ffff0000.example-dev.pages.dev\n",
                    "https://1a2b3c4d.example-prod.pages.dev\n"):
            with self.assertRaises(rl.GuardError):
                rl.deployment_url(bad, CONFIG["DEV_URL"])


class DeployGuardTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.site = self.tmp / "site"
        self.site.mkdir()
        self.digest = rl.stage(self.world.app, self.site, M12)
        self.io = {"wrangler": self.world.wrangler, "fetch": self.world.fetch, "sleep": lambda s: None}

    def test_missing_deploy_token_or_required_service_token(self):
        with self.assertRaises(rl.GuardError):
            rl.deploy_site(DEV_CONFIG, rl.DEV, self.site, M12, self.digest, **self.io)
        with self.assertRaises(rl.GuardError):
            rl.deploy_site({**DEV_CONFIG, "CLOUDFLARE_API_TOKEN": "t"}, rl.DEV, self.site, M12, self.digest,
                           require_content=True, **self.io)
        self.assertEqual(self.world.wrangler_calls, [])

    def test_production_without_verdict_or_with_unknown_environment(self):
        env = {**CONFIG, **SECRETS[rl.PRODUCTION]}
        with self.assertRaises(rl.GuardError):
            rl.deploy_site(env, rl.PRODUCTION, self.site, M12, self.digest, prs=[11, 12], **self.io)
        with self.assertRaises(rl.GuardError):
            rl.deploy_site(env, "staging", self.site, M12, self.digest, **self.io)
        self.assertEqual(self.world.wrangler_calls, [])

    def test_cli_production_needs_verdict_file_and_selection(self):
        env = {**CONFIG, **SECRETS[rl.PRODUCTION]}
        base = ["deploy", "--env", "production", "--site", str(self.site), "--sha", M12, "--digest", self.digest]
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(rl, "run_wrangler") as wrangler, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(rl.main(base), 1)
            self.assertEqual(rl.main(base + ["--prs", "11 12"]), 1)
            self.assertEqual(rl.main(base + ["--prs", "11 12", "--verdict", str(self.tmp / "none.json")]), 1)
        wrangler.assert_not_called()

    def test_wrangler_child_gets_no_access_token_and_runs_outside_the_repository(self):
        seen = {}

        def fake_run(argv, cwd, env, **kwargs):
            seen.update(argv=argv, cwd=cwd, env=env)
            return mock.Mock(returncode=0, stdout="ok")

        with mock.patch.object(rl.subprocess, "run", fake_run), contextlib.redirect_stdout(io.StringIO()):
            rl.run_wrangler(DEV_TARGET, self.site, M12, {**SECRETS[rl.DEV], "PATH": "/usr/bin"})
        self.assertNotIn("CF_ACCESS_CLIENT_SECRET", seen["env"])
        self.assertEqual(seen["env"]["CLOUDFLARE_API_TOKEN"], "dev-token")
        self.assertEqual(seen["argv"][:5], ["npx", "--yes", rl.WRANGLER, "pages", "deploy"])
        self.assertIn("example-dev", seen["argv"])
        self.assertNotIn("create", seen["argv"])
        self.assertFalse(Path(seen["cwd"]).resolve().is_relative_to(ROOT))
        self.assertRegex(rl.WRANGLER, r"^wrangler@\d+\.\d+\.\d+$")


class StageTest(TempDirTest):
    def test_copies_only_app_and_adds_version(self):
        (self.tmp / "gov").mkdir()
        (self.tmp / "gov" / "private.json").write_text("{}")
        dest = self.tmp / "site"
        dest.mkdir()
        digest = rl.stage(self.world.app, dest, M12)
        staged = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        self.assertEqual(staged, ["demo-version.json", "form.html", "index.html"])
        self.assertEqual(json.loads((dest / "demo-version.json").read_text()), {"sha": M12})
        self.assertEqual(digest, rl.tree_digest(dest))
        rl.verify_site(dest, M12, digest)

    def test_digest_changes_with_content_name_and_commit(self):
        a, b = self.tmp / "a", self.tmp / "b"
        a.mkdir()
        b.mkdir()
        digest = rl.stage(self.world.app, a, M12)
        self.assertNotEqual(digest, rl.stage(self.world.app, b, M11))
        with self.assertRaises(rl.GuardError):
            rl.verify_site(a, M11, digest)
        (a / "form.html").rename(a / "form2.html")
        with self.assertRaises(rl.GuardError):
            rl.verify_site(a, M12, digest)
        (a / "form2.html").rename(a / "form.html")
        rl.verify_site(a, M12, digest)
        (a / "extra.html").write_text("x")
        with self.assertRaises(rl.GuardError):
            rl.verify_site(a, M12, digest)

    def rejects(self, files, expected):
        with tempfile.TemporaryDirectory(dir=self.tmp) as root:
            app = write_tree(Path(root) / "app", {"index.html": "x", **files})
            with self.assertRaises(rl.GuardError) as caught:
                rl.check_static_tree(app)
        self.assertIn(expected, str(caught.exception))

    def test_rejects_non_static_content(self):
        for name in (".env", ".git/config", "server.py", "run.sh", "data.jsonl", "key.pem", "notes.md",
                     "Makefile", "_worker.js", "_routes.json", "_headers", "_redirects", "sub/_headers",
                     "_worker.js/index.js", "_Worker.JS", "demo-version.json"):
            with self.subTest(name):
                self.rejects({name: "x"}, name.split("/")[0])

    def test_rejects_symlinks_and_missing_index(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "secret.html").write_text("private")
        (self.world.app / "leak.html").symlink_to(outside / "secret.html")
        (self.world.app / "linked").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(rl.GuardError) as caught:
            rl.check_static_tree(self.world.app)
        self.assertIn("leak.html: symlinks", str(caught.exception))
        self.assertIn("linked: symlinks", str(caught.exception))
        with self.assertRaises(rl.GuardError):
            rl.check_static_tree(write_tree(self.tmp / "other", {"page.html": "x"}))

    def test_nothing_is_staged_when_the_tree_is_rejected(self):
        (self.world.app / "server.py").write_text("x")
        dest = self.tmp / "site"
        dest.mkdir()
        with self.assertRaises(rl.GuardError):
            rl.stage(self.world.app, dest, M12)
        self.assertEqual(list(dest.iterdir()), [])
        with self.assertRaises(rl.GuardError):
            rl.stage(self.world.app, dest, "abc123")


class WorkflowTest(unittest.TestCase):
    """Text-level invariants of the workflow (no YAML dependency)."""

    @classmethod
    def setUpClass(cls):
        workflows = ROOT / ".github" / "workflows"
        cls.workflows = workflows
        cls.text = (workflows / "release.yml").read_text(encoding="utf-8")
        jobs = re.split(r"\n  (candidate|dev|production|notify-dev-failure|notify-production):\n", cls.text)
        cls.head = jobs[0]
        cls.jobs = dict(zip(jobs[1::2], jobs[2::2]))

    def test_one_deploy_workflow_only(self):
        self.assertFalse((self.workflows / "deploy-demo.yml").exists())
        deploying = sorted(p.name for p in self.workflows.glob("*.y*ml") if "CLOUDFLARE_API_TOKEN" in p.read_text())
        # factory-portal.yml: built portal; release-factory.yml: gov/demo dashboard kit.
        self.assertEqual(deploying, ["factory-portal.yml", "release-factory.yml", "release.yml"])
        self.assertIn("group: release\n  cancel-in-progress: false", self.head)

    def test_triggers_are_main_ci_schedule_and_an_input_free_manual_run(self):
        on = self.head.split("\non:\n")[1].split("\npermissions:")[0]
        self.assertEqual(re.findall(r"^  (\w+):", on, re.M), ["workflow_run", "schedule", "workflow_dispatch"])
        self.assertIn("    workflows: [pr-checks]\n    types: [completed]\n    branches: [main]\n", on)
        self.assertNotIn("inputs", self.text)
        for trigger_name in ("pull_request", "push:", "issue_comment", "repository_dispatch"):
            self.assertNotIn(trigger_name, self.text)
        self.assertEqual(self.text.count("if: github.ref != 'refs/heads/main'"), 1)
        ci = (self.workflows / "pr-checks.yml").read_text(encoding="utf-8")
        self.assertTrue(ci.startswith("name: pr-checks\n"))
        self.assertEqual(rl.CI_WORKFLOW, ".github/workflows/pr-checks.yml")

    def test_the_triggering_run_is_only_data_for_the_plan_and_is_never_checked_out(self):
        plan = self.jobs["candidate"].split("- name: Plan")[1].split("- name:")[0]
        used = re.findall(r"^\s+(\w+): \$\{\{ github\.event\.workflow(?:_run)?\.[\w.]+ \}\}$", self.text, re.M)
        self.assertEqual(sorted(used), sorted(k for k in trigger(M12) if k.startswith("TRIGGER_")))
        self.assertEqual(self.text.count("github.event."), len(used))
        for name in used:
            self.assertIn(f"          {name}: ", plan)
        self.assertNotIn("ref:", self.text.split("jobs:")[1].replace("github.ref", ""))
        self.assertIn("if: steps.plan.outputs.mode == 'release'", self.jobs["candidate"])
        self.assertEqual(self.jobs["candidate"].count("if: steps.candidate.outputs.mode == 'release'"), 3)
        self.assertIn("mode: ${{ steps.candidate.outputs.mode || steps.plan.outputs.mode }}", self.jobs["candidate"])
        self.assertIn("if: needs.candidate.outputs.mode == 'release'\n", self.jobs["dev"])

    def test_dev_verifies_the_checks_resolved_for_this_candidate(self):
        self.assertIn('--out-checks "$RUNNER_TEMP/checks"', self.jobs["candidate"])
        self.assertIn("name: checks\n          path: ${{ runner.temp }}/checks", self.jobs["candidate"])
        self.assertIn("name: checks\n          path: ${{ runner.temp }}/checks", self.jobs["dev"])
        self.assertIn('--prs "$PRS" --checks-dir "$RUNNER_TEMP/checks"', self.jobs["dev"])
        self.assertIn("--require-content", self.jobs["dev"])

    def test_only_isolated_notification_jobs_can_write(self):
        self.assertIn("\npermissions: {}\n", self.head)
        self.assertNotIn("write-all", self.text)
        for name in ("candidate", "dev", "production"):
            self.assertNotIn(": write", self.jobs[name])
        for name in ("notify-dev-failure", "notify-production"):
            job = self.jobs[name]
            self.assertEqual(job.count(": write"), 1)
            self.assertIn("permissions:\n      contents: write", job)
            self.assertIn("github.ref == 'refs/heads/main'", job)
            self.assertIn("continue-on-error: true", job)
            self.assertNotIn("CLOUDFLARE_API_TOKEN", job)
            self.assertNotIn("npx", job)
        self.assertEqual(self.text.count(": write"), 2)

    def test_notification_jobs_depend_on_actual_outcomes(self):
        dev = self.jobs["notify-dev-failure"]
        production = self.jobs["notify-production"]
        self.assertIn("needs: [candidate, dev]", dev)
        self.assertIn("needs.dev.outputs.verify_outcome == 'failure'", dev)
        self.assertIn("name: notification-verdict-${{ github.run_attempt }}", dev)
        self.assertIn("name: notification-verdict-${{ github.run_attempt }}", self.jobs["dev"])
        self.assertIn("if: always() && steps.verify.outcome == 'failure'", self.jobs["dev"])
        self.assertNotIn("env.MODE", self.jobs["dev"])
        self.assertIn("FACTORY_NOTIFICATION_KIND: dev_verification_failed", dev)
        self.assertIn("needs: [candidate, production]", production)
        self.assertIn("needs.production.result == 'success'", production)
        self.assertIn("FACTORY_NOTIFICATION_KIND: production_deployed", production)
        self.assertNotIn("recovery_handoff", self.text)

    def test_actions_are_pinned_to_commit_ids(self):
        uses = re.findall(r"uses:\s*(\S+)", self.text)
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"^actions/[a-z-]+@[0-9a-f]{40}$")

    def test_production_only_after_verified_release(self):
        prod = self.jobs["production"]
        self.assertIn("needs: [candidate, dev]", prod)
        self.assertIn("if: needs.candidate.outputs.mode == 'release' && needs.dev.outputs.verified == 'true'", prod)
        self.assertNotIn("always()", prod)
        self.assertNotIn("continue-on-error", prod)
        self.assertIn("verified: ${{ steps.verify.outputs.verified }}", self.jobs["dev"])
        self.assertIn('--verdict "$RUNNER_TEMP/verdict/verdict.json"', prod)
        self.assertIn('--prs "$PRS"', prod)

    def test_each_job_uses_its_own_environment(self):
        self.assertNotIn("environment:", self.jobs["candidate"])
        self.assertNotIn("secrets.", self.jobs["candidate"])
        for job, env, url in (("dev", "dev", "DEV_URL"), ("production", "production", "PROD_URL")):
            text = self.jobs[job]
            self.assertIn(f"environment:\n      name: {env}\n      url: ${{{{ vars.{url} }}}}", text)
            self.assertEqual(text.count("environment:"), 1)
            self.assertEqual(re.findall(r"deploy --env (\S+)", text), [env])
        self.assertNotIn("--env production", self.jobs["dev"])

    def test_same_commit_and_artifact_everywhere_without_rebuild(self):
        self.assertIn("SHA: ${{ github.sha }}", self.head)
        self.assertEqual(self.text.count("release.py stage"), 1)
        self.assertIn("release.py stage", self.jobs["candidate"])
        for job in ("dev", "production"):
            self.assertIn("name: site\n          path: ${{ runner.temp }}/site", self.jobs[job])
            self.assertIn("DIGEST: ${{ needs.candidate.outputs.digest }}", self.jobs[job])
            self.assertIn('--sha "$SHA" --digest "$DIGEST"', self.jobs[job])
            self.assertNotIn("ref:", self.jobs[job])

    def test_no_expression_is_interpolated_into_shell(self):
        in_run, indent = False, 0
        for line in self.text.splitlines():
            stripped = line.strip()
            if re.match(r"run:\s*[|>]?", stripped):
                in_run = stripped in ("run: |", "run: >")
                indent = len(line) - len(line.lstrip())
                self.assertNotIn("${{", stripped)
            elif in_run:
                if stripped and len(line) - len(line.lstrip()) <= indent:
                    in_run = False
                else:
                    self.assertNotIn("${{", line)

    def test_submission_files_do_not_reference_development_notes(self):
        for path in (ROOT / "deploy").rglob("*"):
            if path.is_file() and path.suffix in (".md", ".py", ".json") and "tests" not in path.parts:
                self.assertNotIn("_dev_" + "share", path.read_text(encoding="utf-8"), path)
        self.assertNotIn("_dev_" + "share", self.text)


class FactoryStageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.demo = self.tmp / "gov" / "demo"
        self.demo.mkdir(parents=True)
        (self.demo / "index.html").write_text("<!DOCTYPE html><title>x</title>")
        (self.demo / "dashboard.html").write_text("<!DOCTYPE html><title>d</title>")
        (self.demo / "dashboard-app.js").write_text("const x=1;")
        (self.demo / "tool.py").write_text("print('dev only')")
        (self.demo / "runs").mkdir()
        (self.demo / "runs" / "live.jsonl").write_text("{}\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_stage_factory_skips_dev_scripts_and_ships_jsonl(self):
        dest = self.tmp / "site"
        digest = rl.stage_factory(self.demo, dest, M12)
        self.assertTrue(digest)
        rel = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        self.assertIn("runs/live.jsonl", rel)
        self.assertNotIn("tool.py", rel)
        self.assertIn("demo-version.json", rel)


class FactoryPublicDeployTest(unittest.TestCase):
    def test_factory_defaults_when_vars_omitted(self):
        env = {**CONFIG, "CLOUDFLARE_ACCOUNT_ID": CONFIG["CLOUDFLARE_ACCOUNT_ID"]}
        target = rl.load_factory_target(env)
        self.assertEqual(target.project, rl.DEFAULT_FACTORY_PROJECT)
        self.assertEqual(target.url, rl.DEFAULT_FACTORY_URL)

    def test_probe_public_http_requires_200(self):
        def ok(_url):
            return 200, "", b"ok"

        rl.probe_public_http(CONFIG["DEV_URL"], "/", fetch=ok)
        with self.assertRaises(rl.GuardError):
            rl.probe_public_http(CONFIG["DEV_URL"], "/", fetch=lambda _u: (302, f"https://{CONFIG['CF_ACCESS_TEAM_DOMAIN']}/", b""),
                                 team_domain=CONFIG["CF_ACCESS_TEAM_DOMAIN"])

    def test_repo_demo_tree_excludes_dev_notes_paths_and_python(self):
        demo = ROOT / "gov" / "demo"
        if not (demo / "dashboard.html").is_file():
            self.skipTest("gov/demo not in this checkout")
        dest = Path(tempfile.mkdtemp())
        try:
            rl.stage_factory(demo, dest, M12)
            rels = [p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()]
            self.assertTrue(any(r.endswith(".jsonl") for r in rels))
            self.assertFalse(any(r.endswith(".py") for r in rels))
            self.assertFalse(any(rl._DEV_SHARE_SEGMENT in r.split("/") for r in rels))
        finally:
            shutil.rmtree(dest, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
