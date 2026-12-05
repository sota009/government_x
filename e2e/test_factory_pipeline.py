"""Representative end-to-end case: one request goes from intake to a publishable app/.

    python3 -m unittest discover -s e2e        (from the repository root)

Path under test, using only each package's public functions:
  intake   request text -> formatted issue -> issue body (as it would be posted)
  runner   issue body -> spec -> prompts -> generator output -> safe write -> fixed checks
  ci       the written app/ passes the publishability check

No network, no model, no GitHub: the formatter and the generator are replaced by
fixed, fictional outputs. Skipped while intake/ or runner/ is not in the tree.
"""
from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "model_output.json"
HAVE_PIPELINE = all(importlib.util.find_spec(name) is not None for name in ("intake", "runner"))

REQUEST = "架空の「みなと坂商店街」の夏祭りを紹介する静的サイトを作りたい。出店の一覧と日程を載せる。"
FORMATTED = {
    "title": "みなと坂商店街 夏祭り紹介の静的サイトを作る",
    "goal": ["来場者が夏祭りの日程と出店をスマートフォンで確認できる"],
    "spec": ["HTMLとCSSと少しのJavaScriptだけで動く", "出店は架空の8店を一覧にする"],
    "done": ["トップページに日程と場所が表示される", "出店の一覧が8件表示される"],
}


@unittest.skipUnless(HAVE_PIPELINE, "intake/ and runner/ are not both present yet")
class FactoryPipelineTest(unittest.TestCase):
    def test_request_becomes_publishable_app(self) -> None:
        from intake.formatter import Formatted
        from intake.github_client import IssueRef
        from intake.service import IntakeService
        from intake.store import Store
        from runner.checks import run_fixed_checks
        from runner.generator import FixtureGenerator, build_prompts
        from runner.issue_spec import parse_issue_body
        from runner.safe_write import audit_tree, validate_plan, write_plan

        from ci import site_check

        posted: list[dict] = []

        class Formatter:
            def format(self, request_text: str) -> Formatted:
                return Formatted.from_dict(FORMATTED)

        class IssueClient:
            def create_issue(self, title: str, body: str) -> IssueRef:
                posted.append({"title": title, "body": body})
                return IssueRef(1, "https://github.com/example-org/example-repo/issues/1")

            def find_issue_by_marker(self, marker: str, since_epoch: float) -> None:
                return None

        with tempfile.TemporaryDirectory() as tmp:
            # intake: request -> issue
            service = IntakeService(Formatter(), IssueClient(), Store(Path(tmp) / "state"), "example-org/example-repo")
            prepared = service.prepare(REQUEST, True)
            created = service.create(prepared["request_id"])
            self.assertEqual(created["status"], "created")
            self.assertEqual(len(posted), 1)
            issue = posted[0]

            # runner: issue -> spec -> generated files -> app/
            spec = parse_issue_body(issue["body"])
            self.assertEqual([c.text for c in spec.criteria], FORMATTED["done"])
            system, user = build_prompts(1, issue["title"], spec, [])
            self.assertIn(FORMATTED["done"][0], user)
            self.assertNotIn(FORMATTED["done"][0], system)
            output = FixtureGenerator(str(FIXTURE)).generate(system, user)
            self.assertEqual({c["number"] for c in output["criteria"]}, {c.number for c in spec.criteria})
            work = Path(tmp) / "work"
            work.mkdir()
            written = write_plan(str(work), validate_plan(output["files"]))
            self.assertIn("app/index.html", written)
            audit_tree(str(work))
            findings, ran = run_fixed_checks(str(work / "app"), node=None)
            self.assertEqual([str(f) for f in findings], [])
            self.assertIn("no-secrets", ran)

            # ci: what was written is fit to publish
            site_findings, _ = site_check.run(work)
            self.assertEqual([f.render() for f in site_findings if f.level == "error"], [])
            expected = {e["path"]: e["content"] for e in json.loads(FIXTURE.read_text(encoding="utf-8"))["files"]}
            for rel, content in expected.items():
                self.assertEqual((work / rel).read_text(encoding="utf-8"), content)


if __name__ == "__main__":
    unittest.main()
