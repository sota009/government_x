"""static/monitor.js: the factory monitor of gov/demo fed with real requests.

The views are produced by static/dashboard.js from the same fixtures as test_dashboard.py; here they are turned
into what the monitor shows. No browser, no network: the parts of the page that only a browser can show are
covered by the names this file checks against gov/demo.
"""
from __future__ import annotations

import json
import re
import subprocess
import unittest

from factory_portal.tests.test_dashboard import (
    BATCH, FORM_BODY, HEAD, HERE, MERGE, NODE, NOW, RELEASED_JOBS, ROOT, SKIPPED_JOBS, VERIFY, Site, job, run, view_of,
)
from repair import signals

MONITOR_JS = HERE.parent / "static" / "monitor.js"
DEMO = ROOT / "gov" / "demo"
# The columns of gov/demo/factory-board.js, as its stageFromEvent/columnFromStage place an event.
COLUMN = {"request": "intake", "plan": "plan", "build": "build", "gov_check": "checks", "ci": "ci", "merge": "merged",
          "deploy_dev": "deployed", "production": "deployed"}


def monitor(views: list, **extra) -> dict:
    proc = subprocess.run([NODE, str(HERE / "monitor_harness.js"), str(MONITOR_JS)],
                          input=json.dumps({"views": views, **extra}), capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr)
    return json.loads(proc.stdout)


def board_column(event: dict) -> str:
    """Where factory-board.js puts a card whose last event is this one (the rules this page relies on)."""
    if event["event"] == "task_created":
        return "intake"
    if event["event"] == "ci_result":
        return "ci"
    if event["event"] == "deploy":
        detail = event["detail"]
        return "deployed" if re.search("production", detail, re.I) or not re.search("merge", detail, re.I) else "merged"
    return COLUMN[event["stage"]]


def finished() -> Site:
    return (Site(state="closed").approved_and_merged().deployed(BATCH).compare(BATCH, "ahead")
            .release(MERGE, 47488698937, SKIPPED_JOBS).release(BATCH, 47489375223, RELEASED_JOBS))


@unittest.skipUnless(NODE, "node is not installed")
class MonitorTest(unittest.TestCase):
    def test_everything_it_replaces_or_reads_still_exists_in_the_demo(self):
        """A rename in gov/demo must fail here, not show the sample (or nothing) on /dashboard/."""
        out = monitor([])
        app = (DEMO / "dashboard-app.js").read_text(encoding="utf-8")
        page = (DEMO / "dashboard.html").read_text(encoding="utf-8")
        board = (DEMO / "factory-board.js").read_text(encoding="utf-8")
        widgets = (DEMO / "motion-widgets.js").read_text(encoding="utf-8")
        source = MONITOR_JS.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(out["hooks"]), 14)
        for name in out["hooks"]:
            self.assertRegex(app, rf"(?m)^(?:async )?function {name}\(", name)
            self.assertRegex(source, rf"window\.{name} = |const baseRender = window\.{name};", name)
        for name in out["globals"]:
            self.assertRegex(app, rf"(?m)^(?:const|let) {name}\b", name)
        self.assertRegex(app, r"(?m)^boot\(\);$")
        self.assertIn("render(await loadEventLogs())", app)
        self.assertIn("goToIndex(i, instant)", board)
        for part in ("widgets._island = { set }", "widgets._sphere", "updateRun(states, passed)"):
            self.assertIn(part, widgets)
        # The columns the events are written for, and the two words the board reads in a release event.
        self.assertEqual(re.findall(r'\{ id: "([a-z]+)", label:', board), ["intake", "plan", "design", "build", "checks", "ci", "merged", "deployed"])
        self.assertIn("if (/production/i.test(e.detail)) return \"production\";", board)
        self.assertIn("if (/merge/i.test(e.detail)) return \"merge\";", board)
        # Every element this file writes to is in the page (or made by the page's widgets).
        ids = set(re.findall(r'\$\("(\w+)"\)', source))
        self.assertGreaterEqual(len(ids), 12)
        for name in ids:
            self.assertTrue(f'id="{name}"' in page or f'id="{name}"' in widgets, name)
        for selector in re.findall(r'data-view-panel=\\?"([a-z-]+)\\?"', source):
            self.assertIn(f'data-view-panel="{selector}"', page)
        self.assertEqual(out["guard"], "factory-live-guard")
        self.assertIn("LOG_URLS.length = 0;", source)

    def test_a_finished_request_walks_the_board_with_githubs_own_times_and_accounts(self):
        view = view_of(finished())
        out = monitor([view])
        events = out["events"][0]
        self.assertEqual([(e["event"], e["stage"], e["status"]) for e in events], [
            ("task_created", "request", "ok"), ("attempt_finished", "plan", "ok"), ("attempt_finished", "build", "ok"),
            ("attempt_finished", "gov_check", "pass"), ("ci_result", "ci", "pass"), ("deploy", "merge", "ok"),
            ("deploy", "deploy_dev", "ok"), ("deploy", "production", "ok")])
        self.assertEqual([board_column(e) for e in events], ["intake", "plan", "build", "checks", "ci", "merged", "deployed", "deployed"])
        self.assertRegex(events[-1]["detail"], "production")
        self.assertNotRegex(events[-2]["detail"], "(?i)production|merge")
        self.assertNotRegex(events[-3]["detail"], "(?i)production")
        for event in events:
            self.assertEqual({event["run_id"], event["task_id"]}, {"issue_42"})
            self.assertIsNone(event["gate"])  # no government check is claimed
            self.assertRegex(event["ts"], r"^2026-12-05T0[0-9]:")  # GitHub's time, not the time of reading
            self.assertEqual(set(event), {"ts", "run_id", "task_id", "event", "actor", "status", "detail", "attempt", "gate", "stage"})
        self.assertEqual(sorted(e["ts"] for e in events), [e["ts"] for e in events])
        # A record without a time of its own (an older published snapshot) stands at the one before it.
        self.assertEqual([e["ts"][11:19] for e in events],
                         ["06:00:00", "06:00:00", "06:15:00", "06:20:00", "06:20:00", "06:22:55", "06:22:55", "06:22:55"])
        self.assertEqual([s["when"] for s in view["stages"] if s["id"] in ("dev", "production")], ["", ""])
        # With GitHub's times for the check run and the jobs, those are the ones shown.
        timed = finished()
        for check in timed.routes[timed.url("checks", HEAD)]["body"]["check_runs"]:
            check.update(started_at="2026-12-05T06:16:00Z", completed_at="2026-12-05T06:18:30Z")
        timed.release(BATCH, 47489375223, [dict(item, completed_at="2026-12-05T06:32:10Z") for item in RELEASED_JOBS])
        later = monitor([view_of(timed)])["events"][0]
        self.assertEqual([(e["stage"], e["ts"][11:19]) for e in later[3:]], [
            ("ci", "06:18:30"), ("gov_check", "06:20:00"), ("merge", "06:22:55"), ("deploy_dev", "06:32:10"), ("production", "06:32:10")])
        self.assertEqual([e["actor"] for e in events[:3]], ["o-shina"] * 3)
        self.assertEqual([e["actor"] for e in events[-2:]], ["GitHub Actions"] * 2)
        self.assertEqual(out["lines"][0], {"dot": "ok", "text": "7/7 Production verification · Confirmed"})
        self.assertEqual(out["board"][0], "done")
        top = out["tops"][0]
        self.assertEqual((top["cls"], top["island"][0], top["state"]), ("ready", "pass", "Confirmed through production verification."))
        self.assertEqual(top["branch"], "factory/issue-42 · PR #45")
        self.assertEqual(top["checks"], "CI (factory-ci): passed · independent review: approved")

    def test_what_has_not_happened_puts_nothing_on_the_board(self):
        form = Site(57, body=FORM_BODY, labels=("target:app", "intake:request"), user="citizen")
        waiting = view_of(form)
        opened = view_of(Site().pull())
        skipped = view_of(Site().approved_and_merged().deployed(MERGE).release(MERGE, 1, SKIPPED_JOBS))
        out = monitor([waiting, opened, skipped])
        self.assertEqual([(e["event"], e["actor"]) for e in out["events"][0]], [("task_created", "citizen")])
        self.assertEqual([e["stage"] for e in out["events"][1]], ["request", "plan", "build"])
        # Merged, release green with the jobs skipped: the card stops at Merged, nothing says deployed.
        self.assertEqual([board_column(e) for e in out["events"][2]][-1], "merged")
        self.assertFalse([e for e in out["events"][2] if e["stage"] in ("deploy_dev", "production")])
        for top, line, state in zip(out["tops"], out["lines"], out["board"]):
            self.assertEqual((top["cls"], top["island"][0], line["dot"], state), ("", "run", "", "queued"))
        self.assertEqual(out["lines"][0]["text"], "2/7 Spec · Waiting")
        self.assertEqual(out["tops"][1]["checks"].count(" yet"), 2)

    def test_actions_at_work_is_running_and_never_a_pass(self):
        app = signals.ACTIONS_APP
        early = view_of(Site().pull().verdict().checks((1, "ci-static", "completed", "success", app), (2, "ci-unit", "in_progress", None, app)))
        green = view_of(Site().pull().verdict().checks(*[(i, name, "completed", "success", app) for i, name in enumerate(
            ["ci-static", "ci-unit", "ci-e2e", "ci-site"], 1)]))
        out = monitor([early, green])
        for events, top, state in zip(out["events"], out["tops"], out["board"]):
            self.assertFalse([e for e in events if e["event"] == "ci_result"])
            last = [e for e in events if e["stage"] == "ci"]
            self.assertEqual([(e["event"], e["actor"]) for e in last], [("attempt_started", "GitHub Actions · CI")])
            self.assertIn("the result comes from factory-ci afterwards", last[0]["detail"])
            self.assertEqual((top["cls"], top["island"][0], top["running"], state), ("", "run", True, "running"))
            # The accepted verdict is its own fact on the board.
            self.assertEqual([(e["status"], e["detail"]) for e in events if e["stage"] == "gov_check"], [("pass", "PR #45 independent review: approved")])

    def test_failures_stay_failures(self):
        app = signals.ACTIONS_APP
        red = view_of(Site().pull().verdict("changes-requested").checks((5, signals.CI_CHECK, "completed", "failure", app)))
        broken = view_of(Site().approved_and_merged().deployed(MERGE).release(
            MERGE, 1, [job("dev", "failure", {VERIFY: "failure"}), job("production", "skipped")]))
        out = monitor([red, broken])
        self.assertEqual([(e["event"], e["status"]) for e in out["events"][0] if e["stage"] in ("ci", "gov_check")],
                         [("attempt_finished", "fail"), ("ci_result", "fail")])
        self.assertEqual([(e["event"], e["status"], e["detail"]) for e in out["events"][1] if e["stage"] == "deploy_dev"],
                         [("attempt_finished", "fail", "dev · Dev verification Failed")])
        self.assertFalse([e for e in out["events"][1] if e["event"] == "deploy" and e["stage"] != "merge"])
        for top, line, state in zip(out["tops"], out["lines"], out["board"]):
            self.assertEqual((top["cls"], top["island"][0], line["dot"], state), ("blocked", "fail", "warn", "blocked"))
        self.assertEqual(out["lines"][1]["text"], "6/7 Dev verification · Failed")

    def test_nothing_read_is_never_a_success(self):
        """GitHub unreachable, the quota used up, the Issue missing, or the first read still under way."""
        site = Site(57, body=FORM_BODY, labels=("target:app", "intake:request"))
        limited = {"status": 403, "body": {"message": "API rate limit exceeded"},
                   "headers": {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(NOW // 1000 + 600)}}
        views = [run([{"issue": 57, "rounds": [site.round(issue=answer)]}])["sessions"][0]["rounds"][0]["view"]
                 for answer in ("NETWORK", limited, {"status": 500, "body": {}}, {"status": 404, "body": {"message": "Not Found"}})]
        out = monitor([*views, None])
        for events, top, line, state in zip(out["events"], out["tops"], out["lines"], out["board"]):
            self.assertEqual(events, [])  # no card, no log line, no replay step
            self.assertEqual((top["cls"], top["island"][0], top["running"], top["checks"], top["reason"]), ("", "run", False, "—", ""))
            self.assertEqual((line["dot"], state), ("", "queued"))
            self.assertNotRegex(json.dumps([top, line], ensure_ascii=False), "Confirmed|succeeded|passed|ready")
        self.assertEqual([top["state"] for top in out["tops"]], [
            "Issue #57 could not be read: GitHub could not be reached.",
            views[1]["problemText"], views[2]["problemText"], "Issue #57 was not found.", "Loading from GitHub."])
        self.assertIn("limit", views[1]["problemText"])
        # Part of it unreadable: what was read is shown, the rest is neither waiting nor done.
        partial = run([{"issue": 57, "rounds": [site.round(comments="NETWORK", pulls={"status": 502, "body": {}})]}])["sessions"][0]["rounds"][0]["view"]
        out = monitor([partial])
        self.assertEqual([e["event"] for e in out["events"][0]], ["task_created"])
        self.assertEqual(out["lines"][0], {"dot": "", "text": "2/7 Spec · Unavailable"})
        self.assertEqual(out["tops"][0]["cls"], "")

    def test_the_run_list_follows_new_requests_and_recovers_from_a_failed_read(self):
        """#68 finished and stays on screen; the next request is filed; a read fails; the following one works."""
        first = [{"number": 68, "title": "a", "state": "closed", "createdAt": "2026-12-05T07:52:20Z"}]
        second = [{"number": 80, "title": "b", "state": "open", "createdAt": "2026-12-05T09:00:00Z"}, *first]
        out = monitor([], lists=[{"fresh": first}, {"fresh": second}, {"fresh": None, "problem": "The list could not be read from GitHub."},
                                 {"fresh": None, "fallback": first, "problem": "An older list."}, {"fresh": second}],
                      failures=[0, 1, 2, 3, 4, 9])
        self.assertEqual([[item["number"] for item in step["items"]] for step in out["lists"]], [[68], [80, 68], [80, 68], [68], [80, 68]])
        self.assertEqual([step["problem"] for step in out["lists"]], ["", "", "The list could not be read from GitHub.", "An older list.", ""])
        self.assertEqual([delay // 60_000 for delay in out["delays"]], [2, 4, 8, 16, 30, 30])
        source = MONITOR_JS.read_text(encoding="utf-8")
        # Read again only while shown, with the quota's stop respected, and the selection is not touched by it.
        watch = source[source.index("function watchList()"):source.index("function select(")]
        self.assertIn("if (document.hidden) {", watch)
        self.assertNotRegex(watch, r"\bselect\(|state\.selected\s*=")
        self.assertIn("limitedUntil: Number(load(`factory-dashboard:1:${repo}:limit`)) || 0", source)

    def test_withdrawn_requests_leave_the_runs_and_the_page_is_english(self):
        """#84. A request a reading shows as closed-not-planned is dropped even if an older list still names it."""
        withdrawn = Site(57, title="[開発要求]", state="closed", labels=("target:app", "intake:request"))
        withdrawn.issue["state_reason"] = "not_planned"
        completed = Site(68, title="転入・出産の模擬受付を1画面で作成する", state="closed").approved_and_merged()
        completed.issue["state_reason"] = "completed"
        views = [view_of(withdrawn.sync()), view_of(completed.sync()), view_of(Site(86, title="Make the app English"))]
        out = monitor(views, laws=["個人情報保護法", "行政手続オンライン化法（ワンスオンリー）", "未知の法令"])
        self.assertEqual(out["shown"], [68, 86])
        self.assertEqual((out["events"][0], out["board"][0], out["tops"][0]["cls"]), ([], "queued", ""))
        self.assertEqual(out["tops"][0]["state"], "Issue #57 was closed as not planned. It is not shown as a run.")
        self.assertEqual(views[1]["issue"]["title"], "Build a one-screen mock intake for move-in and childbirth")
        self.assertEqual(out["laws"], ["Act on the Protection of Personal Information (Japan)",
                                       "Act on Online Administrative Procedures, once-only (Japan)", "Citation recorded in Japanese (open the link)"])
        japanese = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]")
        for view in views:
            view["issue"].pop("originalTitle")
        self.assertFalse(japanese.findall(json.dumps(monitor(views), ensure_ascii=False)))
        source = MONITOR_JS.read_text(encoding="utf-8")
        left = [line.strip() for line in source.splitlines() if japanese.search(line)]
        self.assertEqual(len(left), 5, left)  # the law names it gives an English name for
        self.assertTrue(all(re.match(r'"[^"]+": "[ -~]+",$', line) for line in left), left)
        self.assertNotIn("ja-JP", source)
        # Every law name the profile cites in Japanese has its English name.
        baseline = json.loads((DEMO / "data" / "gov_baseline.json").read_text(encoding="utf-8"))
        cited = [ref["name"] for req in baseline["requirements"] for ref in req["legal_refs"] if japanese.search(ref["name"])]
        self.assertEqual(len(cited), 5)
        self.assertNotIn("Citation recorded in Japanese (open the link)", monitor([], laws=cited)["laws"])
        # An older cached list (it may still name a withdrawn request) is not read again.
        self.assertIn("`factory-dashboard:2:${repo}:list`", source)
        self.assertNotIn("factory-dashboard:1:${repo}:list", source + (HERE.parent / "static" / "dashboard.js").read_text(encoding="utf-8"))

    def test_untrusted_text_cannot_become_markup_in_the_demo_scripts(self):
        """gov/demo writes event text and run labels with innerHTML."""
        hostile = '<img src=x onerror="alert(1)">&lt;b&gt; `${x}` \'q\' \\ line\nbreak'
        site = Site(title=hostile, user="o-shina").pull()
        out = monitor([view_of(site)], texts=[hostile, None, "ok " * 200, 42], ids=["issue_42", "issue_0", "issue_42x", "run_ward_office_live", "issue_007", 42])
        for value in [*out["texts"], *[e[key] for e in out["events"][0] for key in ("detail", "actor", "run_id", "task_id")]]:
            self.assertNotRegex(value, r"[<>&\"'`\\\n]")
        self.assertEqual(out["texts"][0], "img src=x onerror= alert(1) lt;b gt; ${x} q line break")
        self.assertEqual((out["texts"][1], len(out["texts"][2]), out["texts"][3]), ("", 300, "42"))
        self.assertEqual(out["runs"], [42, 0, 0, 0, 0, 0])
        source = MONITOR_JS.read_text(encoding="utf-8")
        self.assertNotRegex(source, r"\.(?:innerHTML|outerHTML)\b|insertAdjacentHTML\(|document\.write|\beval\(")
        self.assertIn("item.url.startsWith(`https://github.com/${repo}/`)", source)

    def test_it_reads_only_through_the_collector(self):
        source = MONITOR_JS.read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r"https?://[^\s\"'`)]+", source))),
                         ["https://github.com/${repo}/", "https://github.com/${repo}/issues/${item.number}",
                          "https://raw.githubusercontent.com/${repo}/"])
        self.assertEqual(len(re.findall(r"window\.fetch\(", source)), 3)  # published files, and the collector's reads
        self.assertNotRegex(source, r"method:|Authorization|XMLHttpRequest|sendBeacon|WebSocket|localStorage")


if __name__ == "__main__":
    unittest.main()
