"""The government API in the two-stage release. All data here is fictional.

    python3 -m unittest discover -s deploy/tests -p 'test_*.py'

Nothing here reaches GitHub or Cloudflare. `ApiWorld` adds two Workers with one
D1 database each to the imitation of test_release.py. `RealRuntimeTest` runs
the reviewed runtime itself (gov_api/worker.mjs on Node, a real SQLite file per
environment) and its own smoke client, both taken from the bundle the release
built: what would be uploaded is what is exercised.
"""
import dataclasses
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import test_release as base
from test_release import CONFIG, M11, M12, SECRETS, World, rl, sha, write_tree

from resilience.classify import EXTERNAL, diagnose

ROOT = Path(__file__).resolve().parents[2]
FULL = '{"version": 1, "procedures": ["move-in", "childbirth"]}'  # an earlier app: procedures only
# What a newly generated app declares: its own workflows (fictional), written as a model writes a file.
WORKFLOWS = """{
  "version": 2,
  "procedures": ["move-in", "childbirth"],
  "workflows": {
    "move-in": {"title": "転入の届出", "reuse": ["address", "identity"], "persist": ["current_address"]},
    "childbirth": {"title": "出生の届出と児童手当", "reuse": ["identity", "address", "household"], "persist": []}
  }
}
"""
WORKFLOWS_VAR = ('{"version":2,"procedures":["move-in","childbirth"],"workflows":{"move-in":{"title":"転入の届出",'
                 '"reuse":["identity","address"],"persist":["current_address"]},"childbirth":{"title":'
                 '"出生の届出と児童手当","reuse":["identity","address","household"],"persist":[]}}}')
SUBDOMAIN = "example-team.workers.dev"
WORKER = dict(rl.API_WORKERS)
API_URL = {name: f"https://{worker}.{SUBDOMAIN}" for name, worker in WORKER.items()}
D1 = {rl.DEV: "11111111-1111-4111-8111-111111111111", rl.PRODUCTION: "22222222-2222-4222-8222-222222222222"}
TOKENS = {name: {"GOV_DEMO_AGENT_TOKEN_A": f"{name}-resident-a-" + "a" * 40,
                 "GOV_DEMO_AGENT_TOKEN_B": f"{name}-resident-b-" + "b" * 40} for name in WORKER}
M13, M14 = sha("merge13"), sha("merge14")
BASE_RUNTIME = sha("runtime0")
MARKER = "<!-- intake-capabilities-v1:citizen-agent-mcp -->"
RUNTIME = {
    "worker.mjs": "export default { fetch() { return new Response('ok'); } };\n",
    "smoke.mjs": "console.log('smoke');\n",
    "service.schema.json": "{}\n",
    "migrations/0001_init.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY);\n",
    # never shipped:
    "contract.py": "X = 1\n", "README.md": "# runtime\n", "wrangler.toml": 'name = "someone-elses-worker"\n',
    "tests/test_runtime.py": "X = 1\n", "local/serve.mjs": "// local only\n", ".env": "SECRET=1\n",
}


def api_env(name, **changes):
    """What release.yml hands the `api` step of one environment."""
    env = {**CONFIG, "PATH": os.environ.get("PATH", ""), "HOME": "/nonexistent",
           "GOV_API_WORKER": WORKER[name], "GOV_API_URL": API_URL[name], "GOV_D1_DATABASE_ID": D1[name],
           "CLOUDFLARE_API_TOKEN": SECRETS[name]["CLOUDFLARE_API_TOKEN"], **TOKENS[name], **changes}
    return {key: value for key, value in env.items() if value is not None}


class ApiWorld(World):
    """test_release.World plus Cloudflare's side of the API: per environment a Worker and a D1 database.

    Story: production runs BASE. PR 11 and PR 12 changed app/; PR 12 added
    app/service.json because its issue selected the API. gov_api/ is on main.
    """

    def __init__(self, tmp: Path) -> None:
        super().__init__(tmp)
        (self.app / "service.json").write_text(FULL, encoding="utf-8")
        self.gov_api = write_tree(tmp / "gov_api", RUNTIME)
        self.api_changes: dict = {}
        self.api_released: set = set()  # production versions whose app carried the declaration
        self.databases: dict = {D1[rl.DEV]: [], D1[rl.PRODUCTION]: []}
        self.records: dict = {D1[rl.DEV]: [], D1[rl.PRODUCTION]: []}
        self.workers: dict = {}
        self.worker_secrets = {WORKER[name]: dict(TOKENS[name]) for name in WORKER}
        self.api_calls: list = []
        self.smokes: list = []
        self.reported_url = None
        self.smoke_fails = False
        self.health_changes: dict = {}
        self.order: list = []

    # -- GitHub and git ----------------------------------------------------

    def api_commits(self, base_sha, sha_):
        lo = self.main.index(base_sha) if base_sha else -1
        return [c for c in self.main[lo + 1:self.main.index(sha_) + 1] if c in self.api_changes]

    def api(self, path):
        if m := re.fullmatch(r"commits/([0-9a-f]{40})/pulls", path):
            numbers = self.app_changes.get(m.group(1), []) + self.api_changes.get(m.group(1), [])
            return [self.pulls[n] for n in dict.fromkeys(numbers)]
        return super().api(path)

    def declared_api_at(self, sha_):
        return sha_ in self.api_released

    def merge_runtime_pr(self, number, merge_sha):
        """A reviewed pull request that changed only gov_api/ (a fix of the Worker), merged after production."""
        self.main.append(merge_sha)
        self.pulls[number] = self.pull(number, merge_sha)
        self.checks[merge_sha] = self.checks[sha(f"head{number}")] = [base.ci_run()]
        self.api_changes[merge_sha] = [number]

    # -- Cloudflare: Workers and D1 ---------------------------------------

    def api_wrangler(self, args, cwd, env):
        config = json.loads((cwd / "wrangler.json").read_text(encoding="utf-8"))
        database = config["d1_databases"][0]
        self.api_calls.append({"args": list(args), "worker": config["name"], "token": env.get("CLOUDFLARE_API_TOKEN"),
                               "env": dict(env), "config": config, "files": sorted(
                                   p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file())})
        self.order.append(f"api:{config['name']}:{args[0]}")
        assert args[-2:] == ["--config", "wrangler.json"], args
        if args[:3] == ["d1", "migrations", "apply"]:
            assert args[3] == database["database_name"] and "--remote" in args
            names = sorted(p.name for p in (cwd / database["migrations_dir"]).glob("*.sql"))
            self.databases[database["database_id"]] = names
            return "Migrations applied\n"
        assert args[0] == "deploy", args
        assert (cwd / config["main"]).is_file()
        self.workers[config["name"]] = {
            "vars": config["vars"], "database": database["database_id"],
            "expects": len(list((cwd / database["migrations_dir"]).glob("*.sql")))}
        url = f"https://{config['name']}.{SUBDOMAIN}" if self.reported_url is None else self.reported_url
        return f"Uploaded {config['name']} (1.2 sec)\nDeployed {config['name']} triggers\n  {url}\nCurrent Version ID: x\n"

    def health(self, worker):
        deployed = self.workers.get(worker)
        if deployed is None:
            return 404, "", b'{"error":"not_found"}'
        declared = json.loads(deployed["vars"]["SERVICE_CONFIG"])
        schema = len(self.databases[deployed["database"]])
        secrets = self.worker_secrets.get(worker) or {}
        checks = {"release_sha": True, "service_config": True, "agent_tokens": len(set(secrets.values())) == 2,
                  "database": schema == deployed["expects"]}
        body = {"ok": all(checks.values()), "sha": deployed["vars"]["RELEASE_SHA"], "procedures": declared["procedures"],
                "contract_version": declared["version"],
                "schema_version": schema or None, "expected_schema_version": deployed["expects"], "checks": checks,
                **self.health_changes}
        return (200 if body["ok"] else 503), "", json.dumps(body).encode()

    def fetch(self, url, headers=None):
        host = url.split("/")[2]
        if host.endswith(".workers.dev"):
            self.requests.append((url, dict(headers or {})))
            assert url == f"https://{host}/health", url
            return self.health(host.split(".")[0])
        return super().fetch(url, headers)

    def smoke(self, api, target, sha_, env):
        """Stands in for `node smoke.mjs`: two residents write to the database behind the Worker at target.url."""
        self.order.append(f"smoke:{target.name}")
        self.smokes.append({"env": target.name, "url": target.url, "sha": sha_, "bundle": rl.tree_digest(api),
                            "tokens": [env[name] for name in rl.API_TOKENS]})
        worker = target.host.split(".")[0]
        if self.smoke_fails or self.worker_secrets[worker] != {name: env[name] for name in rl.API_TOKENS}:
            raise rl.GuardError(f"the API smoke client failed on {target.name} (exit 1)")
        self.records[self.workers[worker]["database"]] += ["receipt-a", "receipt-b"]

    def wrangler(self, target, site, sha_, env):
        self.order.append(f"pages:{target.name}")
        return super().wrangler(target, site, sha_, env)

    # -- the workflow, step by step ---------------------------------------

    def prepare(self, candidate=None):
        candidate = candidate or self.main[-1]
        r = SimpleNamespace(sha=candidate, site=Path(tempfile.mkdtemp(dir=self.tmp)),
                            api=Path(tempfile.mkdtemp(dir=self.tmp)), resolved=Path(tempfile.mkdtemp(dir=self.tmp)),
                            dev=None, prod=None, verdict=None)
        r.info = rl.check_release_candidate(self, candidate, "factory-ci", self.checks_dir, self.app)
        rl.write_checks(r.resolved, r.info["prs"])
        r.prs = [record["number"] for record in r.info["prs"]]
        r.digest = rl.stage(self.app, r.site, candidate)
        r.api_digest = rl.bundle_api(self.app, self.gov_api, r.api, candidate)
        return r

    @property
    def quiet(self):
        return {"fetch": self.fetch, "sleep": lambda s: None}

    def api_step(self, r, name, env=None, **changes):
        result = rl.deploy_api(env or api_env(name), name, r.api, r.site, r.sha, r.digest, r.api_digest,
                               wrangler=self.api_wrangler, smoke=self.smoke, **self.quiet,
                               **({"verdict": r.verdict, "prs": r.prs} if name == rl.PRODUCTION else {}), **changes)
        setattr(r, "dev" if name == rl.DEV else "prod", result)
        return result

    def site_step(self, r, name, **changes):
        args = {"api_result": r.dev if name == rl.DEV else r.prod, **changes}
        if name == rl.PRODUCTION:
            args.update(verdict=r.verdict, prs=r.prs)
        return rl.deploy_site({**CONFIG, **SECRETS[name]}, name, r.site, r.sha, r.digest,
                              require_content=name == rl.DEV, wrangler=self.wrangler, **self.quiet, **args)

    def verify_step(self, r, **changes):
        r.verdict = rl.verify_release(rl.load_config(CONFIG, (rl.DEV,))[rl.DEV], r.sha, r.digest, r.prs, r.resolved,
                                      rl.AccessToken.from_env(SECRETS[rl.DEV]), **self.quiet,
                                      **{"api": r.dev, **changes})
        return r.verdict

    def to_dev(self, r):
        if r.api_digest:
            self.api_step(r, rl.DEV)
        self.site_step(r, rl.DEV)
        return self.verify_step(r)

    def to_production(self, r):
        if r.api_digest:
            self.api_step(r, rl.PRODUCTION)
        self.site_step(r, rl.PRODUCTION)
        self.production_history.append(r.sha)
        if r.api_digest:
            self.api_released.add(r.sha)

    def release_all(self):
        r = self.prepare()
        if not self.to_dev(r)["verified"]:
            raise rl.GuardError("production is not started: " + r.verdict["reason"])
        self.to_production(r)
        return r

    def touched(self, name):
        return [call for call in self.api_calls if call["worker"] == WORKER[name]]


class ApiCase(base.TempDirTest):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.world = ApiWorld(self.tmp)

    def blocked(self, text, call, *args, **kwargs):
        with self.assertRaises(rl.GuardError) as ctx:
            call(*args, **kwargs)
        self.assertIn(text, str(ctx.exception))
        return str(ctx.exception)


class ApiReleaseTest(ApiCase):
    def test_declared_api_is_proven_on_dev_then_the_same_bundle_goes_to_production(self):
        w = self.world
        r = w.release_all()
        self.assertEqual(w.order, [
            f"api:{WORKER[rl.DEV]}:d1", f"api:{WORKER[rl.DEV]}:deploy", "smoke:dev", "pages:dev",
            f"api:{WORKER[rl.PRODUCTION]}:d1", f"api:{WORKER[rl.PRODUCTION]}:deploy", "smoke:production",
            "pages:production"])
        self.assertTrue(r.verdict["verified"])
        self.assertEqual(r.verdict["api"]["api_digest"], r.api_digest)
        self.assertEqual({s["bundle"] for s in w.smokes}, {r.api_digest})  # one bundle, both environments
        for name in (rl.DEV, rl.PRODUCTION):
            deployed = w.workers[WORKER[name]]
            self.assertEqual(deployed["vars"], {"RELEASE_SHA": M12,
                                                "SERVICE_CONFIG": '{"version":1,"procedures":["move-in","childbirth"]}'})
            self.assertEqual((deployed["database"], w.databases[D1[name]]), (D1[name], ["0001_init.sql"]))
            self.assertEqual(w.records[D1[name]], ["receipt-a", "receipt-b"])  # each environment its own data
        self.assertEqual(r.prod["migrations"], ["0001_init.sql"])
        self.assertEqual((r.prod["health"], r.prod["smoke"]), ("verified", "passed"))
        self.assertEqual(w.production_history[-1], M12)

    def test_workflows_the_app_defined_reach_both_workers_whole(self):
        w = self.world
        (w.app / "service.json").write_text(WORKFLOWS, encoding="utf-8")
        r = w.release_all()
        self.assertEqual(rl.service_config_text(r.api / "service.json"), WORKFLOWS_VAR)
        for name in (rl.DEV, rl.PRODUCTION):  # the trusted serializer's text, unchanged: nothing is cut down to ids
            self.assertEqual(w.workers[WORKER[name]]["vars"]["SERVICE_CONFIG"], WORKFLOWS_VAR)
        for call in w.api_calls:
            self.assertEqual(call["config"]["vars"]["SERVICE_CONFIG"], WORKFLOWS_VAR)
        self.assertEqual((r.dev["contract"], r.prod["contract"], r.prod["procedures"]), (2, 2, ["move-in", "childbirth"]))
        self.assertEqual((r.api / "service.json").read_text(encoding="utf-8"), WORKFLOWS)  # the file itself, as written

    def test_worker_running_another_contract_version_is_not_healthy(self):
        w = self.world
        (w.app / "service.json").write_text(WORKFLOWS, encoding="utf-8")
        w.health_changes.update(contract_version=1)  # e.g. an older runtime that reads only the ids
        r = w.prepare()
        self.blocked("does not run the declared contract version", w.api_step, r, rl.DEV)
        self.assertEqual((w.smokes, w.deploys(rl.DEV)), ([], []))

    def test_only_the_runtime_is_bundled_and_the_configuration_is_written_by_the_release(self):
        w = self.world
        r = w.release_all()
        self.assertEqual(sorted(p.relative_to(r.api).as_posix() for p in r.api.rglob("*") if p.is_file()),
                         ["migrations/0001_init.sql", "release.json", "service.json", "service.schema.json",
                          "smoke.mjs", "worker.mjs"])
        self.assertEqual((r.api / "service.json").read_bytes(), (r.site / "service.json").read_bytes())
        for call in w.api_calls:
            self.assertEqual(call["files"], sorted(["wrangler.json"] + [f"api/{p.relative_to(r.api).as_posix()}"
                                                                        for p in r.api.rglob("*") if p.is_file()]))
            config = call["config"]
            self.assertEqual((config["name"], config["main"]), (call["worker"], "api/worker.mjs"))
            self.assertEqual(config["d1_databases"][0]["binding"], "DB")
            self.assertEqual(config["d1_databases"][0]["database_name"], call["worker"])
            self.assertNotIn("resident", json.dumps(config))  # no secret is ever written into the configuration

    def test_static_site_needs_no_api_settings_and_touches_no_worker(self):
        w = self.world
        (w.app / "service.json").unlink()
        r = w.prepare()
        self.assertEqual((r.api_digest, list(r.api.iterdir())), ("", []))
        self.assertTrue(w.to_dev(r)["verified"])
        self.assertNotIn("api", r.verdict)
        w.to_production(r)
        self.assertEqual((w.api_calls, w.smokes), ([], []))
        self.assertEqual(w.order, ["pages:dev", "pages:production"])
        self.assertFalse([url for url, _ in w.requests if "workers.dev" in url])
        self.assertIsNone(base.World(self.tmp / "plain").release(force_production=False))  # the unchanged old path

    def test_each_secret_reaches_only_its_own_tool_and_host(self):
        w = self.world
        env = api_env(rl.DEV, GOV_API_DEPLOY_TOKEN="dedicated-api-deploy-token",
                      CF_ACCESS_CLIENT_ID="dev-id", CF_ACCESS_CLIENT_SECRET="dev-secret", GITHUB_TOKEN_LIKE="x")
        r = w.prepare()
        w.api_step(r, rl.DEV, env=env)
        for call in w.api_calls:  # wrangler: the deploy token, no resident token, no Access token
            self.assertEqual(call["token"], "dedicated-api-deploy-token")
            self.assertFalse([k for k in call["env"] if k.startswith(("GOV_", "CF_ACCESS_"))])
            self.assertNotIn("resident", json.dumps(call["env"]))
        health = [(url, headers) for url, headers in w.requests if "workers.dev" in url]
        self.assertEqual({url for url, _ in health}, {API_URL[rl.DEV] + "/health"})
        self.assertEqual([headers for _, headers in health], [{}] * len(health))  # nothing is sent with /health
        self.assertEqual([(s["url"], s["tokens"]) for s in w.smokes],
                         [(API_URL[rl.DEV], list(TOKENS[rl.DEV].values()))])
        self.assertEqual(rl.api_deploy_token(api_env(rl.DEV)), SECRETS[rl.DEV]["CLOUDFLARE_API_TOKEN"])

    def test_smoke_child_gets_only_the_origin_the_two_tokens_the_commit_and_the_declaration(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen.update(argv=argv, **kwargs)
            return subprocess.CompletedProcess(argv, 0, f"ok {TOKENS[rl.DEV]['GOV_DEMO_AGENT_TOKEN_A']}\n")

        r = self.world.prepare()
        target = rl.ApiTarget(rl.DEV, WORKER[rl.DEV], API_URL[rl.DEV], D1[rl.DEV])
        env = api_env(rl.DEV, GOV_API_DEPLOY_TOKEN="dedicated", CF_ACCESS_CLIENT_SECRET="dev-secret")
        with unittest.mock.patch.object(rl.subprocess, "run", fake_run), base.contextlib.redirect_stdout(base.io.StringIO()) as out:
            rl.run_smoke(r.api, target, M12, env)
        self.assertEqual((seen["argv"], seen["cwd"]), (["node", "smoke.mjs"], r.api))
        self.assertEqual(set(seen["env"]), {"PATH", "HOME", "GOV_API_URL", "RELEASE_SHA", "SERVICE_CONFIG", *rl.API_TOKENS})
        self.assertEqual((seen["env"]["GOV_API_URL"], seen["env"]["RELEASE_SHA"]), (API_URL[rl.DEV], M12))
        self.assertNotIn("resident", out.getvalue())  # the client's output is redacted before it is printed
        self.assertIn("***", out.getvalue())


class ApiGuardTest(ApiCase):
    def nothing_reached(self, name):
        self.assertEqual((self.world.touched(name), self.world.deploys(name)), ([], []))
        self.assertFalse([s for s in self.world.smokes if s["env"] == name])

    def test_missing_settings_stop_before_anything_is_deployed_and_are_an_external_cause(self):
        w = self.world
        r = w.prepare()
        for missing in ("GOV_API_WORKER", "GOV_API_URL", "GOV_D1_DATABASE_ID", "GOV_DEMO_AGENT_TOKEN_A",
                        "GOV_DEMO_AGENT_TOKEN_B", "CLOUDFLARE_API_TOKEN"):
            with self.subTest(missing=missing):
                text = self.blocked("a release was requested but is not possible yet", w.api_step, r, rl.DEV,
                                    env=api_env(rl.DEV, **{missing: None}))
                self.assertIn(missing, text)
                self.assertIn("Nothing was deployed to dev", text)
                self.assertNotIn("resident", text)
        self.nothing_reached(rl.DEV)
        # the site of an app that declares the API is not uploaded without the API's proof either
        self.blocked("was not deployed and proven on dev", w.site_step, r, rl.DEV)
        self.nothing_reached(rl.DEV)
        run = {"path": ".github/workflows/release.yml", "conclusion": "failure"}
        jobs = [{"id": 1, "name": "dev", "conclusion": "failure", "steps": ["Deploy the government API to dev and prove it"]}]
        self.assertEqual(diagnose(run, jobs, {1: "::error::" + text}).kind, EXTERNAL)  # not an app defect to repair

    def test_wrong_settings_are_errors_of_their_own(self):
        w = self.world
        r = w.prepare()
        other = "https://government-x-agent-dev.other-account.workers.dev"
        for changes, text in (
            ({"GOV_API_WORKER": "some-other-worker"}, "GOV_API_WORKER of dev must be government-x-agent-dev"),
            ({"GOV_API_WORKER": WORKER[rl.PRODUCTION]}, "GOV_API_WORKER of dev must be"),
            ({"GOV_API_URL": API_URL[rl.PRODUCTION]}, "GOV_API_URL of dev must be https://government-x-agent-dev."),
            ({"GOV_API_URL": "https://api.example.org"}, "GOV_API_URL of dev must be"),  # no custom domain
            ({"GOV_API_URL": CONFIG["DEV_URL"]}, "GOV_API_URL of dev must be"),
            ({"GOV_API_URL": f"https://x.{WORKER[rl.DEV]}.{SUBDOMAIN}"}, "GOV_API_URL of dev must be"),
            ({"GOV_API_URL": API_URL[rl.DEV].replace("https", "http")}, "GOV_API_URL: site URL must start with https://"),
            ({"GOV_API_URL": API_URL[rl.DEV] + "/mcp"}, "GOV_API_URL: site URL must be the site root"),
            ({"GOV_API_URL": f"https://user:pw@{WORKER[rl.DEV]}.{SUBDOMAIN}"}, "GOV_API_URL: "),
            ({"GOV_D1_DATABASE_ID": "government-x-agent-dev"}, "GOV_D1_DATABASE_ID must be the id"),
            ({"GOV_DEMO_AGENT_TOKEN_A": "short"}, "must be 32 to 256 printable"),
            ({"GOV_DEMO_AGENT_TOKEN_B": TOKENS[rl.DEV]["GOV_DEMO_AGENT_TOKEN_A"]}, "two different values"),
            ({"GOV_DEMO_AGENT_TOKEN_A": "t" * 40, "CLOUDFLARE_API_TOKEN": "t" * 40}, "used for nothing else"),
        ):
            with self.subTest(changes=changes):
                self.blocked(text, w.api_step, r, rl.DEV, env=api_env(rl.DEV, **changes))
        self.nothing_reached(rl.DEV)
        # a URL of another account passes the shape check, and is caught by what wrangler reports (next test)
        self.assertEqual(rl.load_api_target(api_env(rl.DEV, GOV_API_URL=other), rl.DEV).url, other)

    def test_tokens_are_only_sent_to_the_address_wrangler_reported_for_this_deployment(self):
        w = self.world
        r = w.prepare()
        elsewhere = f"https://{WORKER[rl.DEV]}.other-account.workers.dev"
        self.blocked("is not the address wrangler reported", w.api_step, r, rl.DEV,
                     env=api_env(rl.DEV, GOV_API_URL=elsewhere))
        for reported in (f"https://{WORKER[rl.DEV]}.other-account.workers.dev", "", "https://example.org"):
            w.reported_url = reported
            with self.subTest(reported=reported):
                self.blocked("the smoke client was not run", w.api_step, r, rl.DEV)
        self.assertEqual(w.smokes, [])
        self.assertFalse([url for url, _ in w.requests if "workers.dev" in url])  # not even /health
        self.assertEqual(w.deploys(rl.DEV), [])
        target = rl.ApiTarget(rl.DEV, WORKER[rl.DEV], API_URL[rl.DEV], D1[rl.DEV])
        self.blocked("reported: 2", rl.deployed_worker_url, f"{API_URL[rl.DEV]}\n{elsewhere}\n", target)
        self.assertEqual(rl.deployed_worker_url(f"x {API_URL[rl.DEV]}\n  {API_URL[rl.DEV]}\n", target), API_URL[rl.DEV])

    def test_unhealthy_api_blocks_before_the_smoke_client_and_the_site(self):
        for label, arrange, text in (
            ("other commit", lambda w: w.health_changes.update(sha=M11), "does not report this commit"),
            ("migration not applied", lambda w: w.health_changes.update(schema_version=0), "D1 schema"),
            ("schema unknown", lambda w: w.health_changes.update(schema_version=None), "D1 schema"),
            ("worker says unhealthy", lambda w: w.health_changes.update(ok=False), "not healthy"),
            ("tokens not set on the Worker", lambda w: w.worker_secrets.update({WORKER[rl.DEV]: {}}), "agent_tokens"),
            ("other procedures", lambda w: w.health_changes.update(procedures=["move-in"]), "declared procedures"),
            ("not JSON", lambda w: w.health_changes.update(checks="x"), "not the expected JSON"),
        ):
            with self.subTest(label):
                self.world = w = ApiWorld(Path(tempfile.mkdtemp(dir=self.tmp)))
                arrange(w)
                r = w.prepare()
                self.blocked(text, w.api_step, r, rl.DEV)
                self.assertEqual((w.smokes, w.deploys(rl.DEV), r.dev), ([], [], None))

    def test_health_that_echoes_a_credential_is_refused(self):
        w = self.world
        w.health_changes.update(debug=TOKENS[rl.DEV]["GOV_DEMO_AGENT_TOKEN_B"])
        text = self.blocked("answers with a credential", w.api_step, w.prepare(), rl.DEV)
        self.assertNotIn("resident", text)

    def test_failed_smoke_client_blocks_the_site_and_production(self):
        w = self.world
        w.smoke_fails = True
        r = w.prepare()
        self.blocked("smoke client failed on dev", w.api_step, r, rl.DEV)
        self.blocked("was not deployed and proven on dev", w.site_step, r, rl.DEV)
        self.assertEqual((w.deploys(rl.DEV), w.touched(rl.PRODUCTION)), ([], []))
        # the Worker's own secrets differ from the ones of the environment: the round trip shows it
        w.smoke_fails = False
        w.worker_secrets[WORKER[rl.DEV]] = {"GOV_DEMO_AGENT_TOKEN_A": "x" * 40, "GOV_DEMO_AGENT_TOKEN_B": "y" * 40}
        self.blocked("smoke client failed on dev", w.api_step, r, rl.DEV)

    def test_bundle_or_site_that_is_not_the_staged_artifact_is_refused(self):
        w = self.world
        r = w.prepare()
        (r.api / "worker.mjs").write_text("export default {}; // changed after staging\n", encoding="utf-8")
        self.blocked("API bundle to deploy is not the staged artifact", w.api_step, r, rl.DEV)
        r = w.prepare()
        other = self.tmp / "other-api"
        other.mkdir()
        other_digest = rl.bundle_api(w.app, w.gov_api, other, M11)
        self.blocked("built for a different commit", rl.deploy_api, api_env(rl.DEV), rl.DEV, other, r.site, r.sha,
                     r.digest, other_digest, wrangler=w.api_wrangler, smoke=w.smoke, **w.quiet)
        (w.app / "service.json").write_text('{"version": 1, "procedures": ["move-in"]}', encoding="utf-8")
        narrowed = w.prepare()
        self.blocked("different declarations", rl.deploy_api, api_env(rl.DEV), rl.DEV, narrowed.api, r.site, r.sha,
                     r.digest, narrowed.api_digest, wrangler=w.api_wrangler, smoke=w.smoke, **w.quiet)
        self.assertEqual(w.api_calls, [])

    def test_runtime_that_is_missing_or_incomplete_is_a_visible_stop(self):
        w = self.world
        shutil.rmtree(w.gov_api)
        self.blocked("gov_api/ is not part of this commit", w.prepare)
        for missing, text in (("worker.mjs", "worker.mjs: required file"), ("smoke.mjs", "smoke.mjs: required file"),
                              ("migrations/0001_init.sql", "at least one D1 migration")):
            with self.subTest(missing=missing):
                shutil.rmtree(w.gov_api, ignore_errors=True)
                write_tree(w.gov_api, {k: v for k, v in RUNTIME.items() if k != missing})
                self.blocked(text, w.prepare)
        write_tree(w.gov_api, {**RUNTIME, "migrations/init.sql": "x", "migrations/v2/0002_more.sql": "x"})
        text = self.blocked("migrations are named like 0001_name.sql", w.prepare)
        self.assertIn("migrations/v2/0002_more.sql", text)
        os.symlink(w.gov_api / "worker.mjs", w.gov_api / "extra.mjs")
        self.blocked("extra.mjs: not a regular file", rl.api_runtime_files, w.gov_api)

    def test_malformed_declaration_is_not_deployable(self):
        w = self.world
        for bad in ('{"version": 1, "procedures": []}', '{"version": 1, "procedures": ["passport"]}', "[]",
                    '{"version": 1, "version": 1, "procedures": ["move-in"]}'):
            (w.app / "service.json").write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad):
                self.blocked("not a valid API declaration", w.prepare)
                self.blocked("not a valid API declaration", rl.stage, w.app, Path(tempfile.mkdtemp(dir=self.tmp)), M12)
        self.assertEqual(w.api_calls, [])


class ApiProductionTest(ApiCase):
    def verified(self):
        r = self.world.prepare()
        self.assertTrue(self.world.to_dev(r)["verified"])
        return r

    def untouched(self):
        self.assertEqual((self.world.touched(rl.PRODUCTION), self.world.deploys(rl.PRODUCTION)), ([], []))
        self.assertEqual(self.world.databases[D1[rl.PRODUCTION]], [])

    def test_production_must_be_another_worker_url_and_database_before_any_migration(self):
        w = self.world
        r = self.verified()
        self.blocked("different Worker, URL and D1 database than dev", w.api_step, r, rl.PRODUCTION,
                     env=api_env(rl.PRODUCTION, GOV_D1_DATABASE_ID=D1[rl.DEV]))
        self.blocked("GOV_API_WORKER of production must be", w.api_step, r, rl.PRODUCTION,
                     env=api_env(rl.PRODUCTION, GOV_API_WORKER=WORKER[rl.DEV], GOV_API_URL=API_URL[rl.DEV]))
        self.blocked("GOV_API_URL of production must be", w.api_step, r, rl.PRODUCTION,
                     env=api_env(rl.PRODUCTION, GOV_API_URL=API_URL[rl.DEV]))
        self.blocked("not possible yet", w.api_step, r, rl.PRODUCTION, env=api_env(rl.PRODUCTION, GOV_API_URL=None))
        self.untouched()
        self.assertEqual(w.databases[D1[rl.DEV]], ["0001_init.sql"])

    def test_production_needs_the_dev_proof_of_this_very_bundle(self):
        w = self.world
        r = self.verified()
        good = r.verdict
        for label, change, text in (
            ("no API proof in the verdict", lambda v: v.pop("api"), "was not verified on dev"),
            ("proof of another bundle", lambda v: v["api"].update(api_digest="0" * 64), "different API bundle"),
            ("proof of another commit", lambda v: v["api"].update(sha=M11), "different commit or site"),
            ("production's own proof passed off as dev's", lambda v: v["api"].update(environment=rl.PRODUCTION),
             "different environment"),
            ("smoke client did not pass", lambda v: v["api"].update(smoke="skipped"), "is incomplete"),
            ("health only", lambda v: v["api"].pop("smoke"), "is incomplete"),
            ("no migrations", lambda v: v["api"].update(migrations=[]), "is incomplete"),
            ("page checks only", lambda v: v.update(api=None), "was not verified on dev"),
        ):
            with self.subTest(label):
                r.verdict = json.loads(json.dumps(good))
                change(r.verdict)
                self.blocked(text, w.api_step, r, rl.PRODUCTION)
                r.prod = {**r.dev, "environment": rl.PRODUCTION, "worker": WORKER[rl.PRODUCTION]}
                self.blocked(text, w.site_step, r, rl.PRODUCTION)  # the page alone is refused the same way
        self.untouched()

    def test_site_is_not_uploaded_to_production_without_production_s_own_api_proof(self):
        w = self.world
        r = self.verified()
        self.blocked("was not deployed and proven on production", w.site_step, r, rl.PRODUCTION)
        self.blocked("different environment", w.site_step, r, rl.PRODUCTION, api_result=r.dev)
        w.api_step(r, rl.PRODUCTION)
        for change in ({"smoke": "failed"}, {"health": "unknown"}, {"sha": M11}, {"digest": "0" * 64}):
            self.blocked("API proof", w.site_step, r, rl.PRODUCTION, api_result={**r.prod, **change})
        self.assertEqual(w.deploys(rl.PRODUCTION), [])
        w.site_step(r, rl.PRODUCTION)
        self.assertEqual(len(w.deploys(rl.PRODUCTION)), 1)

    def test_verdict_about_an_api_is_refused_for_a_site_that_declares_none(self):
        w = self.world
        r = self.verified()
        (w.app / "service.json").unlink()
        w.declare(13, [{"name": "入口", "path": "/", "contains": ["手続き"]}])
        w.main.append(M13)
        w.pulls[13] = w.pull(13, M13)
        w.checks[M13] = w.checks[sha("head13")] = [base.ci_run()]
        w.app_changes[M13] = [13]
        plain = w.prepare()
        w.site_step(plain, rl.DEV)
        self.assertTrue(w.verify_step(plain)["verified"])
        self.blocked("different commit or site", rl.check_api_result, r.dev, rl.DEV, plain.sha, plain.digest)
        good = plain.verdict
        plain.verdict = {**good, "api": {**r.dev, "sha": plain.sha, "digest": plain.digest}}
        self.blocked("covers a government API that this site does not declare", w.site_step, plain, rl.PRODUCTION)
        plain.verdict = json.loads(json.dumps(good))
        plain.verdict["results"][0]["checks"][0]["api"] = True
        self.blocked("rests on a government API that this site does not declare", w.site_step, plain, rl.PRODUCTION)
        plain.verdict = good
        w.site_step(plain, rl.PRODUCTION)

    def test_dev_changing_under_the_verification_voids_it(self):
        w = self.world
        r = w.prepare()
        w.api_step(r, rl.DEV)
        w.site_step(r, rl.DEV)
        w.workers[WORKER[rl.DEV]]["vars"]["RELEASE_SHA"] = M11  # another run replaced the Worker
        verdict = w.verify_step(r)
        self.assertFalse(verdict["verified"])
        self.assertIn("dev changed during the verification (API", verdict["reason"])

    def test_cli_wires_the_same_guards(self):
        w = self.world
        r = w.prepare()
        out = self.tmp / "api-result.json"
        argv = ["api", "--env", "dev", "--api", str(r.api), "--site", str(r.site), "--sha", r.sha, "--digest", r.digest,
                "--api-digest", r.api_digest, "--out", str(out)]
        with unittest.mock.patch.dict(os.environ, api_env(rl.DEV, GOV_API_URL=None), clear=True), \
                base.contextlib.redirect_stdout(base.io.StringIO()) as text, base.contextlib.redirect_stderr(base.io.StringIO()):
            self.assertEqual(rl.main(argv), 1)
        self.assertIn("::error::a release was requested but is not possible yet", text.getvalue())
        self.assertFalse(out.exists())
        # verify: a bundled API without its proof never yields a verdict; a static site ignores the absent file
        verify = ["verify", "--sha", r.sha, "--digest", r.digest, "--prs", "11 12", "--checks-dir", str(r.resolved),
                  "--out", str(self.tmp / "verdict.json"), "--api-result", str(out)]
        env = {**CONFIG, **SECRETS[rl.DEV]}
        with unittest.mock.patch.dict(os.environ, env, clear=True), unittest.mock.patch.object(rl, "http_get", w.fetch), \
                base.contextlib.redirect_stdout(base.io.StringIO()) as text, base.contextlib.redirect_stderr(base.io.StringIO()):
            self.assertEqual(rl.main(verify + ["--api-digest", r.api_digest]), 1)
        self.assertIn("was not deployed and proven on dev", text.getvalue())
        self.assertFalse((self.tmp / "verdict.json").exists())
        bundle = ["bundle-api", "--app", str(w.app), "--src", str(w.gov_api), "--sha", M12]
        with base.contextlib.redirect_stdout(base.io.StringIO()) as text:
            self.assertEqual(rl.main(bundle + ["--dest", str(self.tmp / "b1")]), 0)
        self.assertIn(f"api=true\napi_digest={r.api_digest}\n", text.getvalue())
        (w.app / "service.json").unlink()
        with base.contextlib.redirect_stdout(base.io.StringIO()) as text:
            self.assertEqual(rl.main(bundle + ["--dest", str(self.tmp / "b2")]), 0)
        self.assertIn("api=false\napi_digest=\n", text.getvalue())


class RuntimeOnlyReleaseTest(ApiCase):
    """After the API has shipped, a pull request that changes only gov_api/ is still released."""

    def shipped(self):
        w = self.world
        w.release_all()
        w.api_calls.clear()
        w.smokes.clear()
        w.order.clear()
        return w

    def test_worker_fix_ships_without_an_app_change_and_is_verified_by_the_api_proof(self):
        w = self.shipped()
        (w.gov_api / "worker.mjs").write_text("export default { fetch() { return new Response('fixed'); } };\n")
        (w.gov_api / "migrations" / "0002_more.sql").write_text("CREATE TABLE u (id INTEGER);\n")
        w.merge_runtime_pr(13, M13)
        r = w.prepare()
        self.assertEqual(r.prs, [13])
        self.assertEqual(r.info["prs"][0]["checks"], [rl.API_CHECK])
        self.assertTrue(w.to_dev(r)["verified"])
        (result,) = r.verdict["results"]
        self.assertEqual((result["status"], result["checks"][0]["api"], result["checks"][0]["ok"]), ("passed", True, True))
        w.to_production(r)
        self.assertEqual(w.production_history[-1], M13)
        self.assertEqual(w.databases[D1[rl.PRODUCTION]], ["0001_init.sql", "0002_more.sql"])
        self.assertEqual(w.workers[WORKER[rl.PRODUCTION]]["vars"]["RELEASE_SHA"], M13)
        self.assertEqual([s["env"] for s in w.smokes], [rl.DEV, rl.PRODUCTION])
        with self.assertRaises(rl.Skip):  # replay: nothing is released twice
            w.prepare()

    def test_runtime_only_pull_request_is_never_verified_by_page_text_or_health_alone(self):
        w = self.shipped()
        w.merge_runtime_pr(13, M13)
        r = w.prepare()
        w.api_step(r, rl.DEV)
        w.site_step(r, rl.DEV)
        verdict = w.verify_step(r, api=None)  # the page is up and unchanged, the API proof is not handed over
        self.assertFalse(verdict["verified"])
        self.assertIn("was not deployed and proven on dev", verdict["results"][0]["checks"][0]["detail"])
        r.verdict = {**verdict, "verified": True, "reason": "",
                     "results": [{"pr": 13, "status": "passed", "detail": "", "checks": [
                         {"name": "x", "path": "(government API)", "api": True, "ok": True, "detail": ""}]}]}
        self.blocked("was not verified on dev", w.api_step, r, rl.PRODUCTION)
        self.assertEqual(w.touched(rl.PRODUCTION), [])

    def test_runtime_change_needs_a_merged_pull_request_with_green_ci(self):
        w = self.shipped()
        w.merge_runtime_pr(13, M13)
        w.checks[sha("head13")] = [base.ci_run(conclusion="failure")]
        self.blocked("#13: CI on", w.prepare)
        w.checks[sha("head13")] = [base.ci_run()]
        w.main.append(M14)
        w.checks[M14] = [base.ci_run()]
        w.api_changes[M14] = []  # pushed to main directly
        self.blocked("belong to no merged pull request", w.prepare)

    def test_the_api_check_cannot_be_declared_by_a_pull_request(self):
        w = self.world
        w.declare(12, [dict(rl.API_CHECK)])
        self.blocked("allowed keys are name, path, contains", w.prepare)
        resolved = self.tmp / "resolved"
        rl.write_checks(resolved, [{"number": 13, "checks": [dict(rl.API_CHECK)]}])
        self.assertEqual(rl.load_checks(resolved, 13, resolved=True), [rl.API_CHECK])
        self.blocked("allowed keys", rl.load_checks, resolved, 13)

    def test_first_api_release_vets_the_runtime_history_that_static_releases_passed_over(self):
        """gov_api/ changed while the site was static: production moved past it without shipping or checking it."""
        w = self.world
        (w.app / "service.json").unlink()
        w.merge_runtime_pr(13, M13)
        w.checks[sha("head13")] = [base.ci_run(conclusion="failure")]  # merged although its CI failed
        w.production_history.append(M13)  # a static release: no runtime went out, nothing of gov_api/ was looked at
        (w.app / "service.json").write_text(FULL, encoding="utf-8")
        w.declare(14, [{"name": "入口", "path": "/", "contains": ["手続き"]}])
        w.main.append(M14)
        w.pulls[14] = w.pull(14, M14)
        w.checks[M14] = w.checks[sha("head14")] = [base.ci_run()]
        w.app_changes[M14] = [14]
        self.blocked("#13: CI on", w.prepare)  # the runtime commit before the production version is still vetted
        w.checks[sha("head13")] = [base.ci_run()]
        r = w.prepare()
        self.assertEqual(r.prs, [13, 14])
        w.api_changes[BASE_RUNTIME] = []  # and a runtime commit that no pull request owns blocks, however old
        w.main.insert(0, BASE_RUNTIME)
        self.blocked("belong to no merged pull request", w.prepare)

    def test_after_an_api_release_only_newer_runtime_changes_are_collected(self):
        w = self.world
        w.merge_runtime_pr(13, M13)
        self.assertEqual(w.release_all().prs, [11, 12, 13])
        w.merge_runtime_pr(14, M14)
        self.assertEqual(w.prepare().prs, [14])

    def test_runtime_changes_do_not_release_a_static_site(self):
        w = self.world
        (w.app / "service.json").unlink()
        self.assertIsNone(w.release(force_production=False))
        w.merge_runtime_pr(13, M13)
        with self.assertRaises(rl.Skip) as ctx:
            w.prepare()
        self.assertIn("no app change since the production version", str(ctx.exception))

    def test_app_and_runtime_pull_requests_in_one_release(self):
        w = self.world
        w.merge_runtime_pr(13, M13)
        r = w.release_all()
        self.assertEqual(r.prs, [11, 12, 13])
        self.assertEqual([record["source"] for record in r.info["prs"]][2], "the government API proof on dev")
        self.assertEqual(w.production_history[-1], M13)


class RequestedApiTest(ApiCase):
    """The issue is the request: what it selected must be what the candidate declares."""

    def issue(self, *markers):
        w = self.world
        (w.checks_dir / "12.json").unlink(missing_ok=True)
        w.issue(2, base.ACCEPT.format("世帯人数"))
        w.issues[2]["body"] += "\n".join(markers) + "\n"

    def test_issue_that_selected_the_api_is_not_released_as_a_static_page(self):
        self.issue(MARKER)
        (self.world.app / "service.json").unlink()
        text = self.blocked("#12: its issue selected the government API", self.world.prepare)
        self.assertIn("a static page cannot stand in for the API", text)
        (self.world.app / "service.json").write_text(FULL, encoding="utf-8")
        self.assertEqual(self.world.prepare().prs, [11, 12])

    def test_candidate_must_declare_exactly_the_procedures_the_newest_request_names(self):
        w = self.world
        self.issue(MARKER, "<!-- intake-agent-procedures-v1:move-in,childbirth -->")
        (w.app / "service.json").write_text('{"version": 1, "procedures": ["move-in"]}', encoding="utf-8")
        self.blocked("#12: its issue asks the government API for move-in, childbirth, but the app declares move-in",
                     w.prepare)
        (w.app / "service.json").write_text(FULL, encoding="utf-8")
        self.assertTrue(w.prepare().api_digest)

    def test_marker_outside_the_fixed_form_or_from_an_untrusted_issue(self):
        w = self.world
        self.issue("x " + MARKER)
        self.blocked("issue #2 has a capability marker that is not in the fixed form", w.prepare)
        self.issue(MARKER)
        (w.app / "service.json").unlink()
        w.issues[2]["author_association"] = "NONE"  # then it supplies no acceptance line either
        self.blocked("was not written by a member", w.prepare)


class WorkflowApiTest(unittest.TestCase):
    """Text-level invariants of the API steps in release.yml."""

    @classmethod
    def setUpClass(cls):
        cls.text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        jobs = re.split(r"\n  (candidate|dev|production|notify-dev-failure|notify-production):\n", cls.text)
        cls.jobs = dict(zip(jobs[1::2], jobs[2::2]))

    def steps(self, job):
        return re.findall(r"^      - (?:name: (.+)|uses: (\S+))", self.jobs[job], re.M)

    def test_bundle_is_built_once_without_secrets_and_only_for_a_declaring_app(self):
        candidate = self.jobs["candidate"]
        self.assertEqual(self.text.count("release.py bundle-api"), 1)
        self.assertIn('bundle-api --app app --src gov_api --dest "$RUNNER_TEMP/api" --sha "$SHA"', candidate)
        self.assertIn("if: steps.api.outputs.api == 'true'\n        with:\n          name: api\n", candidate)
        self.assertIn("api_digest: ${{ steps.api.outputs.api_digest }}", candidate)
        self.assertNotIn("secrets.", candidate)
        self.assertNotIn("GOV_", candidate)
        self.assertLess(candidate.index("release.py stage"), candidate.index("release.py bundle-api"))

    def test_api_is_proven_before_its_site_in_both_environments(self):
        for job, env in (("dev", "dev"), ("production", "production")):
            text = self.jobs[job]
            self.assertEqual(re.findall(r"release\.py api --env (\S+)", text), [env])
            self.assertLess(text.index("release.py api --env"), text.index("release.py deploy --env"))
            self.assertIn("API_DIGEST: ${{ needs.candidate.outputs.api_digest }}", text)
            self.assertIn('--api "$RUNNER_TEMP/api" --site "$RUNNER_TEMP/site"', text)
            self.assertIn('--api-digest "$API_DIGEST"', text)
            self.assertIn("name: api\n          path: ${{ runner.temp }}/api", text)
            self.assertEqual(text.count("if: needs.candidate.outputs.api == 'true'"), 2)  # download + the api step
            self.assertEqual(text.count('--api-result "$RUNNER_TEMP/api-result.json"'), 2 if job == "dev" else 1)
        self.assertIn('--verdict "$RUNNER_TEMP/verdict/verdict.json" --out "$RUNNER_TEMP/api-result.json"',
                      self.jobs["production"])
        verify = self.jobs["dev"].split("release.py verify")[1].split("- uses:")[0]
        self.assertIn('--api-digest "$API_DIGEST" --api-result "$RUNNER_TEMP/api-result.json"', verify)

    def test_api_settings_and_resident_tokens_exist_only_in_the_two_api_steps(self):
        names = [*rl.API_VARS, *rl.API_TOKENS, "GOV_API_DEPLOY_TOKEN"]
        for name in names:
            source = "secrets" if name in (*rl.API_TOKENS, "GOV_API_DEPLOY_TOKEN") else "vars"
            self.assertEqual(self.text.count(f"{name}: ${{{{ {source}.{name} }}}}"), 2, name)
            self.assertEqual(self.text.count(name), 4, name)  # nowhere else
        for job in ("dev", "production"):
            api_step = self.jobs[job].split("release.py api --env")[0].rsplit("      - name:", 1)[1]
            for name in names:
                self.assertIn(f"          {name}: ", api_step)
            self.assertNotIn("CF_ACCESS", api_step)
            for other in self.jobs[job].split("      - ")[1:]:
                if "release.py api --env" not in other:
                    self.assertNotIn("GOV_", other)
        for job in ("candidate", "notify-dev-failure", "notify-production"):
            self.assertNotIn("GOV_", self.jobs[job])
        ci = (ROOT / ".github" / "workflows" / "pr-checks.yml").read_text(encoding="utf-8")
        self.assertNotIn("secrets.", ci)  # pull request context: no secret of any kind
        self.assertNotIn("GOV_", ci)

    def test_step_names_keep_the_incident_agent_s_meaning(self):
        self.assertIn(("Stage app/ only (built once, reused by every environment)", ""), self.steps("candidate"))
        names = [name for name, _ in self.steps("candidate") + self.steps("dev") + self.steps("production") if "API" in name]
        self.assertEqual(len(names), 3)
        for name in names:  # an API stop is not "Stage app/" or "Verify every ..." (resilience/classify.py)
            self.assertFalse(name.startswith(("Stage app/", "Verify every")), name)


class RealRuntimeTest(unittest.TestCase):
    """The backend artifact itself: gov_api/ of this tree, bundled by the release and run from that bundle."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.build(FULL)
        self.running: dict = {}
        self.addCleanup(self.stop_all)
        self.worker_tokens = {name: dict(TOKENS[name]) for name in WORKER}
        self.skip_migration = False

    def build(self, declaration):
        """What the candidate job does for an app with this declaration: stage the site, bundle the runtime."""
        root = Path(tempfile.mkdtemp(dir=self.tmp))
        self.app = write_tree(root / "app", {"index.html": "<h1>手続き</h1>", "service.json": declaration})
        self.site, self.api = root / "site", root / "api"
        self.site.mkdir()
        self.api.mkdir()
        self.digest = rl.stage(self.app, self.site, M12)
        self.api_digest = rl.bundle_api(self.app, ROOT / "gov_api", self.api, M12)

    def stop_all(self):
        for proc, _ in self.running.values():
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()

    def db_file(self, name):
        return self.tmp / f"{name}.sqlite"

    def wrangler(self, args, cwd, env):
        """Cloudflare's part, locally: D1 is a SQLite file, the Worker runs on Node. Both from the copied bundle."""
        config = json.loads((cwd / "wrangler.json").read_text(encoding="utf-8"))
        name = next(env_name for env_name, worker in WORKER.items() if worker == config["name"])
        local = ROOT / "gov_api" / "local"
        if args[0] == "d1":
            if not self.skip_migration:
                subprocess.run([sys.executable, str(local / "d1_sqlite.py"), "migrate", str(self.db_file(name)),
                                str(cwd / config["d1_databases"][0]["migrations_dir"])], check=True, capture_output=True)
            return "applied\n"
        run = self.tmp / f"run-{name}-{len(self.running)}"
        shutil.copytree(cwd / "api", run)  # worker.mjs exactly as bundled
        shutil.copytree(local, run / "local")  # the local stand-in for the Workers runtime (never deployed)
        self.assertFalse((cwd / "api" / "local").exists())
        if name in self.running:
            self.running.pop(name)[0].send_signal(signal.SIGTERM)
        child = {"PATH": os.environ.get("PATH", ""), "PYTHON": sys.executable, **config["vars"],
                 **self.worker_tokens[name]}  # variables from the release, secrets as set on the Worker
        proc = subprocess.Popen(["node", str(run / "local" / "serve.mjs"), "--db", str(self.db_file(name)),
                                 "--no-migrate"], env=child, stdout=subprocess.PIPE, text=True)
        port = json.loads(proc.stdout.readline())["listening"]
        self.running[name] = (proc, f"http://127.0.0.1:{port}")
        return f"Deployed {config['name']}\n  {API_URL[name]}\n"

    def fetch(self, url, headers=None):
        assert not headers, headers
        name = next(env_name for env_name, api_url in API_URL.items() if url.startswith(api_url + "/"))
        return rl.http_get(self.running[name][1] + url[len(API_URL[name]):])

    def smoke(self, api, target, sha_, env):
        """The real client from the bundle. Only the address differs: the local stand-in for target.url."""
        rl.run_smoke(api, dataclasses.replace(target, url=self.running[target.name][1]), sha_, env)

    def deploy(self, name, **changes):
        with base.contextlib.redirect_stdout(base.io.StringIO()) as out:
            try:
                return rl.deploy_api(api_env(name, HOME=os.environ.get("HOME", "")), name, self.api, self.site, M12,
                                     self.digest, self.api_digest, wrangler=self.wrangler, smoke=self.smoke,
                                     fetch=self.fetch, sleep=lambda s: None, **changes)
            finally:
                self.output = out.getvalue()

    def rows(self, name, table):
        with sqlite3.connect(self.db_file(name)) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 (fixed table names)

    def test_bundle_holds_the_runtime_and_nothing_else(self):
        files = sorted(p.relative_to(self.api).as_posix() for p in self.api.rglob("*") if p.is_file())
        self.assertEqual([f for f in files if not f.startswith("migrations/")],
                         ["release.json", "service.json", "service.schema.json", "smoke.mjs", "worker.mjs"])
        self.assertTrue([f for f in files if f.startswith("migrations/")])
        self.assertEqual((self.api / "worker.mjs").read_bytes(), (ROOT / "gov_api" / "worker.mjs").read_bytes())

    def test_release_proves_the_real_worker_on_dev_and_production_with_separate_databases(self):
        dev = self.deploy(rl.DEV)
        self.assertEqual((dev["health"], dev["smoke"], dev["procedures"]), ("verified", "passed", ["move-in", "childbirth"]))
        self.assertIn("SMOKE_RESULT", self.output)
        for token in TOKENS[rl.DEV].values():
            self.assertNotIn(token, self.output)
        self.assertGreater(self.rows(rl.DEV, "submissions"), 0)  # the smoke client really wrote through the API
        self.assertFalse(self.db_file(rl.PRODUCTION).exists())
        verdict = {"version": 1, "sha": M12, "digest": self.digest, "dev_url": CONFIG["DEV_URL"], "prs": [12],
                   "verified": True, "reason": "", "api": dev,
                   "results": [{"pr": 12, "status": "passed", "detail": "", "checks": [{"ok": True}]}]}
        prod = self.deploy(rl.PRODUCTION, verdict=verdict, prs=[12])
        self.assertEqual((prod["environment"], prod["smoke"]), (rl.PRODUCTION, "passed"))
        self.assertGreater(self.rows(rl.PRODUCTION, "submissions"), 0)
        before = self.rows(rl.DEV, "submissions")
        self.deploy(rl.DEV)  # a retried release: same commit, same database, nothing doubled
        self.assertEqual(self.rows(rl.DEV, "submissions"), before)
        status, _, body = rl.http_get(self.running[rl.DEV][1] + "/health")
        health = json.loads(body)
        self.assertEqual((status, health["sha"], health["ok"]), (200, M12, True))
        self.assertEqual(rl.api_health(rl.ApiTarget(rl.DEV, WORKER[rl.DEV], API_URL[rl.DEV], D1[rl.DEV]), M12, self.fetch,
                                       procedures=["move-in", "childbirth"])[0], True)

    def test_app_defined_workflows_run_on_the_real_worker_and_its_smoke_client_proves_them(self):
        self.build(WORKFLOWS)
        dev = self.deploy(rl.DEV)  # the smoke client is given SERVICE_CONFIG and compares titles, scopes and stored fields
        self.assertEqual((dev["contract"], dev["health"], dev["smoke"]), (2, "verified", "passed"))
        self.assertIn("SMOKE_RESULT", self.output)
        url = self.running[rl.DEV][1]
        self.assertEqual(json.loads(rl.http_get(url + "/health")[2])["contract_version"], 2)
        request = urllib.request.Request(url + "/mcp", method="POST", data=json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "list_procedures", "arguments": {}}}).encode(), headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "Authorization": "Bearer " + TOKENS[rl.DEV]["GOV_DEMO_AGENT_TOKEN_A"]})
        with urllib.request.urlopen(request) as response:  # an authenticated agent sees what the app defined
            answer = json.loads(response.read())["result"]["structuredContent"]
        listed = {p["procedure_id"]: p for p in answer["procedures"]}
        self.assertEqual({k: v["title"] for k, v in listed.items()},
                         {"move-in": "転入の届出", "childbirth": "出生の届出と児童手当"})
        self.assertEqual((listed["move-in"]["records"], listed["childbirth"]["records"]), (["current_address"], []))
        # the same bundle with an older declaration still deploys: an earlier app is not broken by the new contract
        self.build(FULL)
        self.assertEqual(self.deploy(rl.DEV)["contract"], 1)

    def test_real_worker_without_migration_or_with_other_secrets_is_not_released(self):
        self.skip_migration = True
        with self.assertRaises(rl.GuardError) as ctx:
            self.deploy(rl.DEV)
        self.assertIn("not healthy: database", str(ctx.exception))
        self.skip_migration = False
        self.worker_tokens[rl.DEV] = {"GOV_DEMO_AGENT_TOKEN_A": "p" * 48, "GOV_DEMO_AGENT_TOKEN_B": "q" * 48}
        with self.assertRaises(rl.GuardError) as ctx:
            self.deploy(rl.DEV)
        self.assertIn("smoke client failed on dev", str(ctx.exception))
        for token in TOKENS[rl.DEV].values():
            self.assertNotIn(token, self.output)

    def test_health_of_the_real_worker_carries_what_the_release_compares(self):
        self.deploy(rl.DEV)
        target = rl.ApiTarget(rl.DEV, WORKER[rl.DEV], API_URL[rl.DEV], D1[rl.DEV])
        self.assertEqual(rl.api_health(target, M11, self.fetch)[1], "/health does not report this commit")
        self.assertEqual(rl.api_health(target, M12, self.fetch, procedures=["move-in"])[1],
                         "the API does not offer exactly the declared procedures")
        with urllib.request.urlopen(self.running[rl.DEV][1] + "/health") as response:
            body = response.read().decode()
        for token in (*TOKENS[rl.DEV].values(), "resident"):
            self.assertNotIn(token, body)


if __name__ == "__main__":
    unittest.main()
