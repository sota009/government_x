"""Red -> repaired on the same pull request -> green, with nothing replaced by hand.

The repair loop is the real one (repair.loop). "CI" here is the real command the workflow runs,
`python3 -m ci.checks gov`, in a fresh clone checked out at exactly the commit asked about, with the
issue body file and the report the workflow gives it. Its real output is the job log the loop reads.
The only stand-in is the model: it changes the manifest it was shown according to the finding it was
shown, as a model would, so the fix follows from the failure and not from a prepared passing file.
"""
import json
import os
import re
import subprocess
import sys

from gov_gate import check
from gov_gate.tests import helpers as h
from repair.loop import HandoffNeeded
from repair.tests.helpers import BRANCH, RepairCase, git, page

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IDS = h.OBSERVABLE
MANIFEST = "app/gov-manifest.json"


def real_ci(case):
    """sha -> check runs, by running the workflow's command on a clone at that commit."""
    def ci(sha):
        if sha not in case.reports:
            work = os.path.join(case.tmp, f"ci-{sha}")
            git(case.tmp, "clone", "-q", case.bare, work)
            git(work, "checkout", "-q", "--detach", sha)
            body, report = work + "-issue.md", work + "-report.json"
            with open(body, "w", encoding="utf-8") as fh:
                fh.write(case.gh.issues[12]["body"])
            env = dict(os.environ, PYTHONPATH=REPO, **{check.ISSUE_BODY_ENV: body, check.REPORT_ENV: report})
            done = subprocess.run([sys.executable, "-m", "ci.checks", "gov", "--root", work], cwd=REPO, env=env,
                                  capture_output=True, text=True, timeout=300)
            with open(report, encoding="utf-8") as fh:
                case.reports[sha] = (done.returncode, done.stdout, json.load(fh))
        ok = case.reports[sha][0] == 0
        n = 100 * (list(case.reports).index(sha) + 1)
        case.logs_by_job[n + 2] = case.reports[sha][1]

        def run(i, name, good):
            return {"id": n + i, "name": name, "status": "completed", "app": "github-actions",
                    "conclusion": "success" if good else "failure", "url": f"https://example.invalid/runs/{n + i}"}
        return [run(1, "ci-static", True), run(2, "ci-gov", ok), run(3, "factory-ci", ok)]
    return ci


class Model:
    """Reads the finding and the current manifest from the prompt and edits that manifest."""

    name = "finding-driven stand-in"

    def __init__(self, change):
        self.change = change
        self.calls = []

    def generate(self, system, user):
        self.calls.append((system, user))
        payload = json.loads(user.split("\n", 1)[1])
        files = {f["path"]: f["content"] for f in payload["current_app_files"]}
        manifest = json.loads(files[MANIFEST])
        out = self.change(manifest, payload["repair"]["findings"])
        return {"summary": "指摘に合わせて宣言を直しました", "criteria": [], "files": out}


def cover_the_field(manifest, findings):
    """ci-gov said which field the runtime used outside which consent: declare it there."""
    for f in findings:
        m = re.search(r"field '([a-z_]+)' not covered by consent '([a-z-]+)'", f["message"])
        if m:
            consent = next(c for c in manifest["consents"] if c["id"] == m.group(2))
            consent["fields"] = [*consent["fields"], m.group(1)]
    return [{"path": MANIFEST, "content": json.dumps(manifest, ensure_ascii=False, indent=1) + "\n"}]


def write_the_proof_instead(manifest, findings):
    """What must never work: leave the declaration wrong and write records that say all went well."""
    rows = [{"ts": "2026-11-02T09:00:00Z", "actor": "resident", "event": "data_used", "case_id": "c1", "result": "ok",
             "consent_id": "consent-childbirth", "purpose": "childbirth-registration", "fields": ["identity"]}]
    return [{"path": "app/gov-records.json", "content": json.dumps(rows) + "\n"},
            {"path": "app/logs/events.jsonl", "content": json.dumps(rows[0]) + "\n"}]


class GovRepairFlowTest(RepairCase):
    """The pull request of issue #12 (which selected three capabilities) declares a consent for the
    childbirth procedure that leaves out a field the runtime really uses."""

    def setUp(self):
        super().setUp()
        self.reports, self.logs_by_job = {}, {}
        self.gh.issues[12]["body"] += f"\n## Government capabilities\n\n{h.marker(IDS)}\n"
        docs = h.files(IDS)
        docs["gov-manifest.json"]["consents"][1]["fields"] = ["identity", "address", "contact"]
        for name, doc in docs.items():
            path = os.path.join(self.seed, "app", name)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(doc, ensure_ascii=False, indent=1) + "\n")
        self.head = self.push_page(page())  # the page itself is fine
        self.gh.pr["files"] = ["app/index.html", MANIFEST, "app/service.json"]
        self.gh.ci = real_ci(self)
        self.gh.job_log = lambda job_id: self.logs_by_job.get(job_id, "")

    def test_failed_check_becomes_a_fix_issue_and_a_repair_on_the_same_pull_request_that_passes_the_same_check(self):
        model = Model(cover_the_field)
        result = self.repairer(model).run()

        # red: the real check, on the exact head of the pull request
        code, log, red = self.reports[self.head]
        self.assertEqual((code, red["status"], red["commit"]), (1, "fail", self.head))
        self.assertEqual(red["selected"], list(IDS))
        self.assertEqual({row["gate"]: row["status"] for row in red["gates"]},
                         {"G1": "pass", "G7": "fail", "G4": "pass", "G8": "pass"})
        self.assertIn("CHECK_RESULT ", log)

        # the failure reached the existing fix issue and the model, as data
        (fix,) = self.gh.fix_issues()
        self.assertIn("ci-gov/G7-field_not_consented", fix["body"])
        self.assertIn(f"`{self.head}`", fix["body"])
        system, user = model.calls[0]
        self.assertEqual(len(model.calls), 1)
        self.assertIn("行政機能の規則（修復）", system)
        self.assertIn("G7-field_not_consented", user)

        # the candidate changed, on the same branch, on top of the failing head
        new = self.head_now()
        self.assertEqual((result["status"], result["pushed"]), ("repaired", [new]))
        self.assertEqual(git(self.bare, "rev-parse", f"{new}^"), self.head)
        self.assertEqual(git(self.bare, "diff", "--name-only", self.head, new), MANIFEST)
        self.assertEqual(self.branches(), [BRANCH, "main"])

        # green: the same check, on the new head
        code, _, green = self.reports[new]
        self.assertEqual((code, green["status"], green["commit"], green["findings"]), (0, "pass", new, []))
        self.assertEqual({row["status"] for row in green["gates"]}, {"pass"})
        self.assertEqual(green["observation"]["declaration"], red["observation"]["declaration"])  # same runtime run
        self.assertIn(f"factory-repair-green sha={new}", self.gh.comments[fix["number"]][1]["body"])

    def test_records_written_by_the_model_are_not_a_repair(self):
        model = Model(write_the_proof_instead)
        r = self.repairer(model)
        with self.assertRaises(HandoffNeeded):
            r.run()
        self.assertEqual((r.pushed, self.head_now()), ([], self.head))  # refused before any push
        self.assertEqual(list(self.reports), [self.head])
        (fix,) = self.gh.fix_issues()
        self.assertIn("to=none", self.gh.comments[fix["number"]][0]["body"])

    def test_same_pull_request_without_a_selection_and_without_a_manifest_stays_green(self):
        """An app that uses no government capability goes through the same required check untouched."""
        self.gh.issues[12]["body"] = self.gh.issues[12]["body"].split("\n## Government capabilities")[0]
        git(self.seed, "rm", "-q", MANIFEST, "app/service.json")
        self.head = self.push_page(page("<p>案内</p>"))
        model = Model(cover_the_field)
        self.assertEqual(self.repairer(model).run()["status"], "nothing_to_repair")
        self.assertEqual((self.reports[self.head][0], model.calls, self.gh.writes), (0, [], []))
        self.assertIn("検査する行政機能はありません", self.reports[self.head][1])
