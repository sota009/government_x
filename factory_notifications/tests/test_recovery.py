import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from factory_notifications.notifications import Delivery
from factory_notifications.recovery import run_id_for_pr_sha, run_id_from_checks, try_notify_handoff


SHA = "a" * 40
WEBHOOK = "https://hooks.slack.com/services/AAA/BBB/CCC"


class RecoveryNotificationTests(unittest.TestCase):
    def test_run_id_from_check_run_url(self):
        runs = [{"app": "github-actions", "url": f"https://github.com/o/r/actions/runs/999/job/1"}]
        self.assertEqual(run_id_from_checks(runs), "999")

    def test_run_id_prefers_matching_pr_checks_workflow(self):
        gh = MagicMock()
        gh.get_pr.return_value = {"head_ref": "factory/issue-41"}
        gh.workflow_runs.return_value = [
            {"id": 11, "path": ".github/workflows/other.yml", "head_sha": SHA},
            {"id": 22, "path": ".github/workflows/pr-checks.yml", "head_sha": SHA},
        ]
        self.assertEqual(run_id_for_pr_sha(gh, 15, SHA), "22")

    def test_handoff_skips_without_webhook(self):
        with tempfile.TemporaryDirectory() as tmp:
            gh = MagicMock()
            ledger = Path(tmp) / "ledger.sqlite"
            with unittest.mock.patch.dict("os.environ", {}, clear=True):
                self.assertIsNone(try_notify_handoff(repository="org/repo", issue_number=41, pr_number=15,
                                                     commit_sha=SHA, gh=gh, ledger=ledger))
            gh.assert_not_called()

    def test_handoff_sends_recovery_event(self):
        from unittest.mock import patch

        seen = []

        def capture(event, _webhook, _ledger, **kw):
            seen.append(event)
            return Delivery.SENT

        gh = MagicMock()
        gh.get_pr.return_value = {"head_ref": "factory/issue-41"}
        gh.workflow_runs.return_value = [
            {"id": 55, "path": ".github/workflows/pr-checks.yml", "head_sha": SHA},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / "ledger.sqlite"
            with patch.dict("os.environ", {"FACTORY_SLACK_WEBHOOK_URL": WEBHOOK}, clear=True):
                with patch("factory_notifications.recovery.notify", side_effect=capture):
                    outcome = try_notify_handoff(repository="org/repo", issue_number=41, pr_number=15,
                                                 commit_sha=SHA, gh=gh, ledger=ledger)
        self.assertEqual(outcome, Delivery.SENT)
        event = seen[0]
        self.assertEqual(event.kind.value, "recovery_handoff")
        self.assertEqual(event.issues, (41,))
        self.assertEqual(event.prs, (15,))
        self.assertEqual(event.run_id, "55")


if __name__ == "__main__":
    unittest.main()