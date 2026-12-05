"""The dashboard's snapshot collector, run under Node with every GET answered locally: no network, no GitHub."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from factory_portal import build

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
COLLECTOR = HERE.parent / "dashboard_data.js"
FAKE = HERE / "fake_dashboard_module.js"
REAL = HERE.parent / "static" / "dashboard.js"
WORKFLOW = ROOT / ".github" / "workflows" / "dashboard-data.yml"
NODE = shutil.which("node")
REPO = build.REPO
API = f"https://api.github.com/repos/{REPO}"
RAW = f"https://raw.githubusercontent.com/{REPO}"
LIST = f"{API}/issues?labels=target%3Aapp"
ARTIFACT = f"{RAW}/0123456789abcdef0123456789abcdef01234567/app/service.json"
TOKEN = "ghs_" + "A1b2C3d4E5" * 3


def listed(*numbers: int) -> dict:
    return {"body": [{"number": n, "title": f"request {n}", "state": "open", "created_at": "2026-01-02T03:04:05Z"}
                     for n in numbers]}


def issue(number: int, **fields: object) -> dict:
    return {"body": {"number": number, "url": f"https://github.com/{REPO}/issues/{number}", **fields}}


@unittest.skipUnless(NODE, "node is not installed")
class Collector(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name) / "dashboard-data"

    def run_collector(self, routes: dict, *extra: str, module: Path = FAKE, token: str = TOKEN, rounds: int = 1,
                      now: int = 1_700_000_000_000) -> dict:
        argv = ["collect", "--out", str(self.out), "--dashboard-module", str(module), *extra]
        proc = subprocess.run([NODE, str(HERE / "dashboard_data_harness.js"), str(COLLECTOR)],
                              input=json.dumps({"argv": argv, "env": {"GITHUB_TOKEN": token} if token else {},
                                                "routes": routes, "now": now, "rounds": rounds}),
                              capture_output=True, text=True, timeout=60, check=True)
        return json.loads(proc.stdout)

    def verify(self, directory: Path) -> subprocess.CompletedProcess:
        return subprocess.run([NODE, str(COLLECTOR), "verify", str(directory)], capture_output=True, text=True,
                              timeout=60, check=False)

    def read(self, name: str) -> dict:
        return json.loads((self.out / name).read_text(encoding="utf-8"))

    def test_writes_the_agreed_files_from_the_trackers_state(self) -> None:
        routes = {LIST: listed(7, 5), f"{API}/issues/7": issue(7, state="open"), f"{API}/issues/5": issue(5),
                  ARTIFACT: {"body": {}}}
        result = self.run_collector(routes, "--refresh-seconds", "600")
        self.assertEqual(result["code"], 0, result["log"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json", "issue-5.json", "issue-7.json"])
        index = self.read("index.json")
        self.assertEqual({k: index[k] for k in ("version", "repo", "refreshSeconds")},
                         {"version": 1, "repo": REPO, "refreshSeconds": 600})
        self.assertEqual(index["requests"], [
            {"number": 7, "title": "request 7", "state": "open", "createdAt": "2026-01-02T03:04:05Z"},
            {"number": 5, "title": "request 5", "state": "open", "createdAt": "2026-01-02T03:04:05Z"}])
        one = self.read("issue-7.json")
        self.assertEqual(sorted(one), ["generatedAt", "issue", "known", "repo", "version"])
        self.assertEqual((one["version"], one["repo"], one["issue"]), (1, REPO, 7))
        self.assertGreater(one["generatedAt"], 1_700_000_000_000)
        self.assertLessEqual(one["generatedAt"], index["generatedAt"])
        self.assertEqual(one["known"]["issue"]["data"], routes[f"{API}/issues/7"]["body"])
        self.assertEqual(one["known"]["digest"]["data"], "ba7816bf8f01")  # first 12 hex of sha256("abc")
        self.assertEqual(self.verify(self.out).returncode, 0)

    def test_the_token_goes_to_the_api_only_and_is_never_written(self) -> None:
        routes = {LIST: listed(7), f"{API}/issues/7": issue(7), ARTIFACT: {"body": {}}}
        result = self.run_collector(routes)
        self.assertTrue(result["requests"])
        for request in result["requests"]:
            self.assertEqual((request["method"], request["redirect"]), ("GET", "error"))
            expected = f"Bearer {TOKEN}" if request["url"].startswith("https://api.github.com/") else ""
            self.assertEqual(request["authorization"], expected, request["url"])
        self.assertIn(ARTIFACT, [r["url"] for r in result["requests"]])
        for path in self.out.iterdir():
            self.assertNotIn(TOKEN, path.read_text(encoding="utf-8"))
        self.assertNotIn(TOKEN, json.dumps(result["log"]))

    def test_works_without_a_token(self) -> None:
        result = self.run_collector({LIST: listed(7), f"{API}/issues/7": issue(7)}, token="")
        self.assertEqual(result["code"], 0)
        self.assertEqual({r["authorization"] for r in result["requests"]}, {""})

    def test_only_bounded_values_and_links_into_the_repository_are_written(self) -> None:
        routes = {LIST: listed(7), f"{API}/issues/7": issue(
            7, title="x" * 5000, elsewhere="https://example.com/a", script="javascript://x", control="a\u0000b\u001fc",
            many=list(range(2000)), deep={"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": {"j": 1}}}}}}}}}},
            other_repo="https://github.com/someone/else/issues/1")}
        self.assertEqual(self.run_collector(routes)["code"], 0)
        data = self.read("issue-7.json")["known"]["issue"]["data"]
        self.assertEqual(len(data["title"]), 400)
        self.assertEqual((data["elsewhere"], data["script"], data["other_repo"]), ("", "", ""))
        self.assertEqual(data["url"], f"https://github.com/{REPO}/issues/7")
        self.assertEqual(data["control"], "abc")
        self.assertEqual(len(data["many"]), 500)
        self.assertNotIn('"j"', json.dumps(data["deep"]))
        self.assertEqual(self.verify(self.out).returncode, 0)

    def test_anything_token_shaped_is_not_published(self) -> None:
        secret = "ghp_" + "Z9y8X7w6V5" * 3
        routes = {LIST: listed(7, 5), f"{API}/issues/7": issue(7, note=f"leaked {secret}"), f"{API}/issues/5": issue(5)}
        (self.out).mkdir(parents=True)
        (self.out / "issue-7.json").write_text(json.dumps(
            {"version": 1, "repo": REPO, "issue": 7, "generatedAt": 5, "known": {"issue": {"data": {}, "at": 5}}}))
        result = self.run_collector(routes)
        self.assertEqual(result["code"], 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json", "issue-5.json"])
        self.assertEqual([r["number"] for r in self.read("index.json")["requests"]], [5])
        for path in self.out.iterdir():
            self.assertNotIn(secret, path.read_text(encoding="utf-8"))

        routes[LIST]["body"][1]["title"] = f"title {secret}"
        self.assertEqual(self.run_collector(routes)["code"], 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json"])
        self.assertEqual(self.read("index.json")["requests"], [])

    def test_a_failed_round_leaves_the_earlier_snapshots_and_their_time(self) -> None:
        routes = {LIST: listed(7), f"{API}/issues/7": issue(7)}
        self.assertEqual(self.run_collector(routes, now=1_700_000_000_000)["code"], 0)
        before = {p.name: p.read_bytes() for p in self.out.iterdir()}
        for failing in ({LIST: {"status": 403, "body": {}}}, {LIST: {"status": 500, "body": {}}}, {}):
            result = self.run_collector(failing, now=1_800_000_000_000)
            self.assertEqual(result["code"], 1, result["log"])
            self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, before)
        # The issue itself cannot be read: its earlier snapshot stays, with the earlier time.
        result = self.run_collector({LIST: listed(7), f"{API}/issues/7": {"status": 500, "body": {}}}, now=1_800_000_000_000)
        self.assertEqual(result["code"], 0)
        self.assertEqual(self.read("issue-7.json")["generatedAt"], json.loads(before["issue-7.json"])["generatedAt"])
        self.assertEqual([r["number"] for r in self.read("index.json")["requests"]], [7])

    def test_an_issue_that_was_never_read_is_not_listed(self) -> None:
        result = self.run_collector({LIST: listed(7), f"{API}/issues/7": {"status": 500, "body": {}}})
        self.assertEqual(result["code"], 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json"])
        self.assertEqual(self.read("index.json")["requests"], [])

    def test_a_request_closed_as_not_planned_is_not_published(self) -> None:
        """#84: a withdrawn request leaves the published list and its file is removed; a completed one stays."""
        routes = {LIST: listed(7, 5), f"{API}/issues/7": issue(7, state="open"), f"{API}/issues/5": issue(5, state="open")}
        self.run_collector(routes)
        routes = {LIST: listed(7, 5), f"{API}/issues/7": issue(7, state="closed", stateReason="not_planned"),
                  f"{API}/issues/5": issue(5, state="closed", stateReason="completed")}
        result = self.run_collector(routes)
        self.assertEqual(result["code"], 0, result["log"])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json", "issue-5.json"])
        self.assertEqual([r["number"] for r in self.read("index.json")["requests"]], [5])
        self.assertEqual(self.verify(self.out).returncode, 0)

    def test_the_earlier_state_is_the_trackers_starting_state_and_unlisted_issues_are_removed(self) -> None:
        routes = {LIST: listed(7, 5), f"{API}/issues/7": issue(7, round=1), f"{API}/issues/5": issue(5)}
        self.run_collector(routes)
        routes = {LIST: listed(7), f"{API}/issues/7": issue(7, round=2)}
        self.assertEqual(self.run_collector(routes)["code"], 0)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json", "issue-7.json"])
        known = self.read("issue-7.json")["known"]
        self.assertEqual(known["issue"]["data"]["round"], 2)
        self.assertEqual(known["before"]["data"]["issue"]["data"]["round"], 1)

    def test_a_foreign_earlier_file_is_not_used_as_state(self) -> None:
        self.out.mkdir(parents=True)
        (self.out / "issue-7.json").write_text(json.dumps(
            {"version": 1, "repo": "someone/else", "issue": 7, "generatedAt": 5, "known": {"issue": {"data": {"x": 1}}}}))
        self.run_collector({LIST: listed(7), f"{API}/issues/7": issue(7)})
        self.assertEqual(self.read("issue-7.json")["known"]["before"]["data"], {})

    def test_issue_selects_the_requests_to_collect(self) -> None:
        routes = {LIST: listed(9, 7, 5), **{f"{API}/issues/{n}": issue(n) for n in (9, 7, 5, 3)}}
        result = self.run_collector(routes, "--issue", "5", "--issue", "3")
        self.assertEqual(result["code"], 0)
        self.assertEqual([r["number"] for r in self.read("index.json")["requests"]], [5, 3])
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["index.json", "issue-3.json", "issue-5.json"])
        self.assertNotIn(f"{API}/issues/9", [r["url"] for r in result["requests"]])

    def test_at_most_twenty_requests_and_it_stops_while_quota_is_left_for_the_factory(self) -> None:
        numbers = list(range(130, 100, -1))
        routes = {LIST: listed(*numbers), **{f"{API}/issues/{n}": issue(n) for n in numbers}}
        self.assertEqual(self.run_collector(routes)["code"], 0)
        self.assertEqual([r["number"] for r in self.read("index.json")["requests"]], numbers[:20])

        routes[f"{API}/issues/129"]["headers"] = {"x-ratelimit-remaining": "99"}
        first = self.read("issue-128.json")
        result = self.run_collector(routes, now=1_800_000_000_000)
        self.assertEqual(result["code"], 0)
        asked = [r["url"] for r in result["requests"]]
        self.assertIn(f"{API}/issues/129", asked)
        self.assertNotIn(f"{API}/issues/128", asked)
        self.assertEqual(self.read("issue-128.json"), first)  # kept, with the time it was read
        self.assertGreater(self.read("issue-129.json")["generatedAt"], first["generatedAt"])
        self.assertEqual(len(self.read("index.json")["requests"]), 20)

    def test_every_repeats_until_stopped_and_reports_its_interval(self) -> None:
        routes = {LIST: listed(7), f"{API}/issues/7": issue(7)}
        result = self.run_collector(routes, "--every", "45", rounds=3)
        self.assertEqual((result["code"], result["sleeps"]), ("stopped", 3))
        self.assertEqual([r["url"] for r in result["requests"]].count(LIST), 3)
        self.assertEqual(self.read("index.json")["refreshSeconds"], 45)

    def test_bad_arguments_and_a_missing_module_fail_before_any_request(self) -> None:
        for extra, module in ((["--issue", "0"], FAKE), (["--repo", "a/b"], FAKE), ([], HERE / "missing.js")):
            result = self.run_collector({LIST: listed(7)}, *extra, module=module)
            self.assertEqual((result["code"], result["requests"]), (2, []), result["log"])
        self.assertFalse(self.out.exists())

    def test_verify_accepts_only_what_the_collector_writes(self) -> None:
        self.run_collector({LIST: listed(7), f"{API}/issues/7": issue(7)})
        self.assertEqual(self.verify(self.out).returncode, 0)
        good = {p.name: p.read_text(encoding="utf-8") for p in self.out.iterdir()}
        one = json.loads(good["issue-7.json"])
        index = json.loads(good["index.json"])
        cases = {
            "an unexpected file": {"notes.txt": "x"},
            "a script": {"index.html": "<script></script>"},
            "another repository": {"issue-7.json": json.dumps({**one, "repo": "someone/else"})},
            "another issue": {"issue-7.json": json.dumps({**one, "issue": 8})},
            "another version": {"index.json": json.dumps({**index, "version": 2})},
            "no time": {"index.json": json.dumps({**index, "generatedAt": "now"})},
            "a link elsewhere": {"issue-7.json": json.dumps({**one, "known": {"x": {"data": "https://example.com/"}}})},
            "a token": {"issue-7.json": json.dumps({**one, "known": {"x": {"data": TOKEN}}})},
            "too large": {"issue-7.json": json.dumps({**one, "known": {str(i): "y" * 400 for i in range(399)}} | {"pad": " " * 200_000})},
            "not JSON": {"issue-7.json": "{"},
            "too many requests": {"index.json": json.dumps({**index, "requests": [{"number": n} for n in range(1, 22)]})},
        }
        for name, files in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                for file, text in {**good, **files}.items():
                    (Path(tmp) / file).write_text(text, encoding="utf-8")
                proc = self.verify(Path(tmp))
                self.assertEqual(proc.returncode, 2, proc.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.verify(Path(tmp)).returncode, 2)  # no index.json

    @unittest.skipUnless(REAL.is_file(), "static/dashboard.js is not in this tree yet")
    def test_with_the_pages_own_module(self) -> None:
        routes = {
            f"{API}/issues?labels=target%3Aapp&state=all&sort=created&direction=desc&per_page=50":
                {"body": [{"number": 7, "title": "t", "state": "open", "created_at": "2026-01-02T03:04:05Z"}]},
            f"{API}/issues/7": {"body": {
                "number": 7, "title": "t", "state": "open", "user": {"login": "someone"}, "body": "PRIVATE-BODY-TEXT",
                "labels": [{"name": "target:app"}], "html_url": f"https://github.com/{REPO}/issues/7",
                "created_at": "2026-01-02T03:04:05Z", "updated_at": "2026-01-02T03:04:05Z"}},
            f"{API}/issues/7/comments?per_page=100&page=1": {"body": []},
            f"{API}/pulls?head={REPO.split('/')[0]}:factory/issue-7&state=all&per_page=100&page=1": {"body": []},
        }
        result = self.run_collector(routes, module=REAL)
        self.assertEqual(result["code"], 0, result["log"])
        text = (self.out / "issue-7.json").read_text(encoding="utf-8")
        self.assertNotIn("PRIVATE-BODY-TEXT", text)
        known = json.loads(text)["known"]
        self.assertEqual(known["issue"]["data"]["labels"], ["target:app"])
        self.assertEqual(known["pulls"]["data"], [])
        self.assertEqual(self.read("index.json")["requests"][0]["number"], 7)
        self.assertEqual(self.verify(self.out).returncode, 0)


@unittest.skipUnless(NODE, "node is not installed")
class Constants(unittest.TestCase):
    def test_the_repository_and_the_operator_are_the_portals(self) -> None:
        proc = subprocess.run([NODE, "-e", "const c=require(process.argv[1]);console.log(JSON.stringify([c.REPO,c.OPERATOR]))",
                               str(COLLECTOR)], capture_output=True, text=True, timeout=60, check=True)
        repo, operator = json.loads(proc.stdout)
        self.assertEqual(repo, build.REPO)
        self.assertEqual(operator, getattr(build, "OPERATOR", "o-shina"))

    def test_only_addresses_inside_the_repository_are_read(self) -> None:
        api, raw = f"https://api.github.com/repos/{build.REPO}", f"https://raw.githubusercontent.com/{build.REPO}"
        urls = [
            f"{api}/issues/7", f"{api}/issues?labels=target%3Aapp&state=all", f"{api}/pulls?head=sota009:factory/issue-7",
            f"{raw}/0123456789abcdef0123456789abcdef01234567/app/service.json",
            f"{api}/compare/{'a' * 40}...{'b' * 40}?per_page=1",
            f"{api}/../../../user", f"{api}/issues/..", f"{api}/./issues/7", f"{api}/%2e%2e/%2E%2E/user", f"{api}/..%2f..%2fuser", f"{api}\\..\\user",
            f"https://api.github.com/repos/{build.REPO}x/issues/1", f"https://api.github.com/repos/{build.REPO}",
            f"https://api.github.com.example.com/repos/{build.REPO}/issues/1",
            f"https://user@api.github.com/repos/{build.REPO}/issues/1",
            f"http://api.github.com/repos/{build.REPO}/issues/1", f"https://API.github.com/repos/{build.REPO}/issues/1",
            f"{raw}/../other/main/x", "https://example.com/", "", None,
        ]
        proc = subprocess.run(
            [NODE, "-e", "const c=require(process.argv[1]);let s='';process.stdin.on('data',d=>s+=d).on('end',()=>"
                         "console.log(JSON.stringify(JSON.parse(s).map(c.allowedOrigin))))", str(COLLECTOR)],
            input=json.dumps(urls), capture_output=True, text=True, timeout=60, check=True)
        api_origin, raw_origin = "https://api.github.com", "https://raw.githubusercontent.com"
        self.assertEqual(json.loads(proc.stdout), [api_origin, api_origin, api_origin, raw_origin, api_origin] + [""] * 16)

    def test_the_collector_is_not_published_with_the_site(self) -> None:
        self.assertNotIn("factory_portal/dashboard_data.js", build.ASSETS.values())
        self.assertFalse([dest for dest in build.ASSETS if dest.startswith("dashboard-data/")])


class Workflow(unittest.TestCase):
    """Text checks of .github/workflows/dashboard-data.yml: who starts it and which job may write."""

    def setUp(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        self.lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
        self.body = "\n".join(self.lines)

    def job(self, name: str) -> str:
        match = re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", self.body, re.M | re.S)
        assert match, name
        return match.group(1)

    def test_no_trigger_runs_a_pull_requests_own_workflow_or_code(self) -> None:
        self.assertNotRegex(self.body, r"pull_request")
        triggers = self.body.split("\npermissions:", 1)[0]
        for name in ("issues:", "issue_comment:", "workflow_run:", "schedule:", "workflow_dispatch:"):
            self.assertIn(f"\n  {name}", triggers)
        self.assertIn("workflows: [pr-checks, release]", triggers)
        self.assertRegex(triggers, r"\n  push:\n    branches: \[main\]\n")
        for line in self.lines:
            if "ref:" in line:
                self.assertEqual(line.strip(), "ref: refs/heads/main")
        self.assertNotIn("github.event.", self.body)
        self.assertNotIn("head_sha", self.body)

    def test_it_cannot_start_itself(self) -> None:
        self.assertNotIn("dashboard-data]", self.body.split("\npermissions:", 1)[0])
        self.assertNotIn("secrets.", self.body)  # only the workflow token, whose pushes start no workflow
        self.assertRegex(self.body, r"concurrency:\n  group: dashboard-data\n  cancel-in-progress: false")

    def test_only_the_publishing_job_can_write_and_it_runs_no_collector(self) -> None:
        self.assertIn("\npermissions: {}\n", self.body)
        collect, publish = self.job("collect"), self.job("publish")
        self.assertNotIn("write", collect)
        self.assertEqual(re.findall(r"^\s+([\w-]+): write$", publish, re.M), ["contents"])
        self.assertIn("dashboard_data.js collect", collect)
        self.assertNotIn("dashboard_data.js collect", publish)
        self.assertIn("dashboard_data.js verify", publish)
        self.assertNotIn("--force", self.body)
        self.assertIn('"HEAD:refs/heads/$DATA_BRANCH"', publish)
        self.assertIn("if: github.repository == 'sota009/government_x'", collect)
        self.assertNotIn("cloudflare", self.body.lower())


if __name__ == "__main__":
    unittest.main()
