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
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "deploy"))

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
    """

    def __init__(self, tmp: Path) -> None:
        super().__init__(REPO, tmp)
        self.tmp = tmp
        self.main = [BASE, M11, M12]
        self.pulls = {11: self.pull(11, M11), 12: self.pull(12, M12)}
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
                "merged_at": "2026-12-05T05:00:00Z" if merged else None,
                "merge_commit_sha": merge_sha if merged else None,
                "base": {"ref": base, "repo": {"full_name": repo}}, "head": {"sha": sha(f"head{number}")}}

    def api(self, path):
        if m := re.fullmatch(r"pulls/(\d+)", path):
            if int(m.group(1)) not in self.pulls:
                raise rl.GuardError(f"GitHub request failed: {path}: Not Found")
            return self.pulls[int(m.group(1))]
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

    def release(self, prs_text, config=None, candidate=None, force_production=True):
        """Mirror of release.yml for a manual run. Returns the error, or None.

        With force_production the production step is attempted even when an
        earlier step failed, as a mis-wired workflow would: the guards inside
        the production deploy must still refuse.
        """
        config = dict(CONFIG if config is None else config)
        candidate = candidate or self.main[-1]
        site = Path(tempfile.mkdtemp(dir=self.tmp))
        quiet = {"wrangler": self.wrangler, "fetch": self.fetch, "sleep": lambda s: None}
        first_error, prs, digest, verdict = None, [], "", None
        try:
            rl.plan(config, "workflow_dispatch", self.app)
            prs = rl.parse_prs(prs_text)
            rl.check_release_candidate(self, candidate, prs, "factory-ci", self.checks_dir)
            digest = rl.stage(self.app, site, candidate)
            rl.deploy_site({**config, **SECRETS[rl.DEV]}, rl.DEV, site, candidate, digest,
                           require_content=True, **quiet)
            verdict = rl.verify_release(rl.load_config(config, (rl.DEV,))[rl.DEV], candidate, digest, prs,
                                        self.checks_dir, rl.AccessToken.from_env(SECRETS[rl.DEV]),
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
        return first_error


class TempDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.world = World(self.tmp)


class ReleaseSimulationTest(TempDirTest):
    """Two pull requests, end to end, against the imitation environments."""

    def assert_blocked(self, error, text):
        self.assertIsInstance(error, rl.GuardError)
        self.assertIn(text, str(error))
        self.assertEqual(self.world.deploys(rl.PRODUCTION), [], "production must not be deployed")

    def test_both_pull_requests_verified_then_production_once_with_the_same_artifact(self):
        self.assertIsNone(self.world.release("11 12"))
        dev, prod = self.world.deploys(rl.DEV), self.world.deploys(rl.PRODUCTION)
        self.assertEqual((len(dev), len(prod)), (1, 1))
        self.assertEqual((dev[0]["project"], dev[0]["token"]), ("example-dev", "dev-token"))
        self.assertEqual((prod[0]["project"], prod[0]["token"]), ("example-prod", "prod-token"))
        self.assertEqual(dev[0]["sha"], M12)
        self.assertEqual(prod[0]["sha"], M12)
        self.assertEqual(dev[0]["digest"], prod[0]["digest"])
        self.assertEqual(self.world.sites["example-dev"], self.world.sites["example-prod"])
        self.assertEqual([(r["pr"], r["status"]) for r in self.world.verdict["results"]],
                         [(11, "passed"), (12, "passed")])

    def test_one_pull_request_fails_on_dev(self):
        (self.world.app / "form.html").write_text("<label>氏名</label>", encoding="utf-8")
        self.assert_blocked(self.world.release("11 12"), "#12 failed")
        self.assertEqual([(r["pr"], r["status"]) for r in self.world.verdict["results"]],
                         [(11, "passed"), (12, "failed")])
        self.assertEqual(len(self.world.deploys(rl.DEV)), 1)

    def test_one_pull_request_has_no_declared_check(self):
        (self.world.checks_dir / "12.json").unlink()
        self.assert_blocked(self.world.release("11 12"), "#12: no behaviour check is declared")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_selected_set_omits_a_pull_request_that_changed_the_app(self):
        self.assert_blocked(self.world.release("11"), "not selected: #12")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_app_change_without_a_pull_request(self):
        self.world.main.append(M13)
        self.world.checks[M13] = [ci_run()]
        self.world.app_changes[M13] = []
        self.assert_blocked(self.world.release("11 12"), "belong to no merged pull request")

    def test_dev_is_replaced_during_the_verification(self):
        def replace_dev_after_first_check(url):
            if url.endswith("/form.html"):
                self.world.sites["example-dev"]["/demo-version.json"] = json.dumps({"sha": M11}).encode()

        self.world.on_request = replace_dev_after_first_check
        self.assert_blocked(self.world.release("11 12"), "dev changed during the verification")

    def test_main_moves_after_the_candidate_was_chosen(self):
        self.world.main.append(M13)  # a later merge; the candidate stays M12
        self.assertIsNone(self.world.release("11 12", candidate=M12))
        self.assertEqual([c["sha"] for c in self.world.wrangler_calls], [M12, M12])

    def test_verdict_of_another_candidate_or_artifact_is_refused(self):
        self.assertIsNone(self.world.release("11 12"))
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
        self.assertIsNone(self.world.release("11 12"))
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

    def test_empty_or_malformed_selection(self):
        for text in ("", "  ,  ", "eleven", "11; rm -rf /", "0", "-3", "11 12.5", "$(id)"):
            with self.subTest(text):
                self.assert_blocked(self.world.release(text), "pull request")
                self.assertEqual(self.world.wrangler_calls, [])

    def test_pull_request_not_merged_not_in_candidate_or_other_repository(self):
        cases = {
            "is not merged": World.pull(12, M12, merged=False),
            "is not merged into main": World.pull(12, M12, base="develop"),
            "is not merged into main of this": World.pull(12, M12, repo="someone/fork"),
            "is not contained in the candidate": World.pull(12, sha("elsewhere")),
        }
        for text, pull in cases.items():
            with self.subTest(text):
                world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                world.pulls[12] = pull
                self.world = world
                self.assert_blocked(world.release("11 12"), text)
                self.assertEqual(world.wrangler_calls, [])

    def test_unknown_pull_request(self):
        self.assert_blocked(self.world.release("11 12 99"), "#99")

    def test_pull_request_already_in_production(self):
        self.world.production_history.append(M11)
        self.assert_blocked(self.world.release("11 12"), "#11: is already in the production version")

    def test_ci_must_have_succeeded_on_every_pull_request_and_on_the_candidate(self):
        for commit in (sha("head11"), sha("head12"), M12):
            for runs in ([], [ci_run(conclusion="failure")], [ci_run(conclusion="skipped")],
                         [ci_run("lint")], [ci_run(app="someone-else")],
                         [ci_run(status="in_progress", conclusion=None)]):
                with self.subTest(commit=commit[:8], runs=runs):
                    world = World(Path(tempfile.mkdtemp(dir=self.tmp)))
                    world.checks[commit] = runs
                    self.world = world
                    self.assert_blocked(world.release("11 12"), "CI on")
                    self.assertEqual(world.wrangler_calls, [])

    def test_shared_assertions_are_allowed_but_each_pull_request_needs_its_own(self):
        shared = {"name": "共通の見出し", "path": "/", "contains": ["手続き"]}
        own11 = {"name": "入口", "path": "/", "contains": ["申請を始める"]}
        own12 = {"name": "欄", "path": "/form.html", "contains": ["世帯人数"]}
        self.world.declare(11, [shared, own11])
        self.world.declare(12, [shared])
        self.assert_blocked(self.world.release("11 12"), "#12 declares no check of its own")
        self.world.declare(12, [shared, own12])
        self.assertIsNone(self.world.release("11 12"))
        self.assertEqual(len(self.world.deploys(rl.PRODUCTION)), 1)

    def test_first_release_covers_all_app_history_without_a_typed_base(self):
        # Nothing was ever released; an older PR 9 also changed app/ before BASE.
        m9 = sha("merge9")
        self.world.production_history = []
        self.world.main.insert(0, m9)
        self.world.pulls[9] = World.pull(9, m9)
        self.world.checks[sha("head9")] = [ci_run()]
        self.world.app_changes[m9] = [9]
        self.assert_blocked(self.world.release("11 12"), "not selected: #9")
        self.assertEqual(self.world.wrangler_calls, [])
        self.world.declare(9, [{"name": "見出し", "path": "/", "contains": ["手続き"]}])
        self.assertIsNone(self.world.release("9 11 12"))
        self.assertEqual(len(self.world.deploys(rl.PRODUCTION)), 1)

    def test_failed_production_runs_do_not_move_the_base(self):
        # A production run for M11 failed: production is still BASE, so #11 must be selected.
        self.world.production_history.append(M11)
        self.world.failed_production.add(M11)
        self.assert_blocked(self.world.release("12"), "not selected: #11")
        self.assertIsNone(self.world.release("11 12"))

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
        self.assert_blocked(self.world.release("11 12"), "nothing to release")

    def test_candidate_already_in_production(self):
        self.world.production_history.append(M12)
        self.assert_blocked(self.world.release("11 12"), "already the production version")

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
                self.assert_blocked(world.release("11 12", config={**CONFIG, **change}), "must be different")
                self.assertEqual(world.wrangler_calls, [])

    def test_separate_custom_domains_of_separate_projects_are_accepted(self):
        config = {**CONFIG, "DEV_URL": "https://dev.example.org", "PROD_URL": "https://example.org"}
        self.assertEqual(rl.plan(config, "workflow_dispatch", self.world.app), ("release", []))
        self.assertEqual(set(rl.load_config(config, (rl.DEV, rl.PRODUCTION))), {rl.DEV, rl.PRODUCTION})

    def test_upload_that_lands_in_the_other_project_is_detected(self):
        self.world.wrangler_lands_in = "example-prod"
        error = self.world.release("11 12", force_production=False)
        self.assertIn("expected exactly one deployment URL of this project", str(error))
        self.assertEqual(self.world.deploys(rl.PRODUCTION), [])

    def test_production_environment_is_never_reached_with_dev_only_settings(self):
        self.assert_blocked(self.world.release("11 12", config=DEV_CONFIG), "PROD_PAGES_PROJECT, PROD_URL")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_public_site_is_refused_before_any_upload(self):
        self.world.public.add("example-dev")
        self.world.sites["example-dev"] = {"/index.html": b"old"}
        self.assert_blocked(self.world.release("11 12"), "NOT behind")
        self.assertEqual(self.world.wrangler_calls, [])

    def test_service_tokens_stay_with_their_own_environment(self):
        self.assertIsNone(self.world.release("11 12"))
        for url, headers in self.world.requests:
            secret = headers.get("CF-Access-Client-Secret")
            if secret == "dev-secret":
                self.assertTrue(url.startswith(f"https://{DEV_HOST}/"), url)
            elif secret == "prod-secret":
                self.assertTrue(url.startswith(f"https://{PROD_HOST}/"), url)
            else:
                self.assertIsNone(secret)

    def test_merge_to_main_reaches_dev_only(self):
        self.assertEqual(rl.plan(DEV_CONFIG, "push", self.world.app), ("dev", []))
        self.assertEqual(rl.plan(CONFIG, "push", self.world.app), ("dev", []))
        info = rl.check_push_candidate(self.world, M12, "factory-ci")
        self.assertEqual([r["number"] for r in info["prs"]], [12])
        site = self.tmp / "site"
        site.mkdir()
        digest = rl.stage(self.world.app, site, M12)
        result = rl.deploy_site({**DEV_CONFIG, "CLOUDFLARE_API_TOKEN": "dev-token"}, rl.DEV, site, M12, digest,
                                wrangler=self.world.wrangler, fetch=self.world.fetch, sleep=lambda s: None)
        self.assertEqual(result["content"], "unverified")
        self.assertEqual([c["env"] for c in self.world.wrangler_calls], [rl.DEV])

    def test_direct_push_is_not_deployed(self):
        self.world.app_changes[M12] = []
        with self.assertRaises(rl.GuardError):
            rl.check_push_candidate(self.world, M12, "factory-ci")


class PlanTest(TempDirTest):
    def test_merge_waits_quietly_until_dev_is_configured(self):
        mode, reasons = rl.plan({}, "push", self.tmp / "missing-app")
        self.assertEqual(mode, "waiting")
        self.assertEqual(len(reasons), 2)
        mode, reasons = rl.plan({**DEV_CONFIG, "DEV_URL": " "}, "push", self.world.app)
        self.assertEqual((mode, reasons), ("waiting", ["repository variables not set: DEV_URL"]))
        self.assertEqual(rl.plan(CONFIG, "push", self.tmp / "missing-app")[0], "waiting")

    def test_release_request_without_settings_or_app_is_an_error(self):
        for config, app in (({}, self.world.app), (DEV_CONFIG, self.world.app), (CONFIG, self.tmp / "none")):
            with self.assertRaises(rl.GuardError):
                rl.plan(config, "workflow_dispatch", app)
        self.assertEqual(rl.plan(CONFIG, "workflow_dispatch", self.world.app), ("release", []))

    def test_other_events_are_refused(self):
        for event in ("pull_request", "schedule", ""):
            with self.assertRaises(rl.GuardError):
                rl.plan(CONFIG, event, self.world.app)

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
                rl.plan({**DEV_CONFIG, name: value}, "push", self.world.app)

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
            code = rl.main(["plan", "--event", "push", "--app", str(self.tmp / "none")])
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
        jobs = re.split(r"\n  (candidate|dev|production):\n", cls.text)
        cls.head = jobs[0]
        cls.jobs = dict(zip(jobs[1::2], jobs[2::2]))

    def test_one_deploy_workflow_only(self):
        self.assertFalse((self.workflows / "deploy-demo.yml").exists())
        deploying = [p.name for p in self.workflows.glob("*.y*ml") if "CLOUDFLARE_API_TOKEN" in p.read_text()]
        self.assertEqual(deploying, ["release.yml"])
        self.assertIn("group: release\n  cancel-in-progress: false", self.head)

    def test_triggers_are_main_push_and_manual_only(self):
        self.assertIn("branches: [main]", self.head)
        self.assertIn('- "app/**"', self.head)
        self.assertIn("workflow_dispatch:", self.head)
        for trigger in ("pull_request", "schedule:", "workflow_run", "issue_comment", "repository_dispatch"):
            self.assertNotIn(trigger, self.text)
        self.assertEqual(self.text.count("if: github.ref != 'refs/heads/main'"), 1)
        self.assertEqual(re.findall(r"^      (\w+):$", self.head.split("inputs:")[1], re.M), ["prs"])

    def test_default_permissions_are_empty_and_nothing_is_writable(self):
        self.assertIn("\npermissions: {}\n", self.head)
        self.assertNotIn(": write", self.text)
        self.assertNotIn("write-all", self.text)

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
        self.assertNotIn("continue-on-error", self.text)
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


if __name__ == "__main__":
    unittest.main()
