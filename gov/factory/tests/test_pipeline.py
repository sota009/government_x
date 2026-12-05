"""Fast tests for local ward pipeline and dashboard log schema."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from gov.demo.check_log import check_event
from gov.factory.pipeline import run_ward_pipeline

REPO = Path(__file__).resolve().parents[3]


class WardPipelineTest(unittest.TestCase):
    def test_run_ward_e2e_writes_valid_jsonl(self):
        out = REPO / "gov" / "demo" / "runs" / "_test_ward_live.jsonl"
        if out.exists():
            out.unlink()
        path = run_ward_pipeline(log_path=out, run_id="run_ward_office_test")
        self.assertEqual(path, out)
        lines = [json.loads(ln) for ln in out.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertGreaterEqual(len(lines), 15)
        self.assertTrue(any(e["event"] == "design_review" and e["status"] == "fail" for e in lines))
        self.assertTrue(any(e["event"] == "gate_result" and e["status"] == "fail" for e in lines))
        self.assertTrue(any(e["event"] == "ci_result" and e["status"] == "fail" for e in lines))
        self.assertTrue(any(e["task_id"] == "task_ward_prescan" for e in lines))
        for row in lines:
            err = check_event(row)
            self.assertIsNone(err, msg=f"{row.get('event')}: {err}")
        out.unlink(missing_ok=True)
        out.with_suffix(".meta.json").unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()