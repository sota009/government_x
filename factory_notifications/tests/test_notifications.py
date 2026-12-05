import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from factory_notifications import Delivery, Event, EventKind, notify

WEBHOOK = "https://hooks.slack.com/services/AAA/BBB/CCC"
SHA = "a" * 40


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Path(self.tmp.name) / "events.sqlite"
        self.sent = []
        self.event = Event(EventKind.DEV_VERIFICATION_FAILED, "org/repo", "123", SHA,
                           issues=(28,), prs=(31,))

    def post(self, url, body):
        self.sent.append((url, json.loads(body)))

    def test_three_kinds_format_messages_with_expected_github_links(self):
        root = "https://github.com/org/repo/"
        cases = (
            (EventKind.RECOVERY_HANDOFF, (28,), (31,),
             "Recovery agent took over after the repair limit",
             ("issues/28", "pull/31", "actions/runs/42", "commit/" + SHA)),
            (EventKind.DEV_VERIFICATION_FAILED, (), (4,),
             "behavioral verification failed on dev",
             ("pull/4", "actions/runs/123", "commit/" + SHA)),
            (EventKind.PRODUCTION_DEPLOYED, (), (31,),
             "production deployment completed",
             ("pull/31", "actions/runs/123", "commit/" + SHA)),
        )
        for kind, issues, prs, phrase, paths in cases:
            with self.subTest(kind=kind.value):
                run_id = "42" if kind is EventKind.RECOVERY_HANDOFF else "123"
                event = Event(kind, "org/repo", run_id, SHA, issues=issues, prs=prs)
                self.assertEqual(notify(event, WEBHOOK, self.ledger, post=self.post), Delivery.SENT)
                text = self.sent[-1][1]["text"]
                self.assertIn(phrase, text)
                for path in paths:
                    self.assertIn(root + path, text)

    def test_each_kind_once_per_run_even_with_parallel_attempts(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: notify(self.event, WEBHOOK, self.ledger, post=self.post), range(8)))
        self.assertEqual(results.count(Delivery.SENT), 1)
        self.assertEqual(results.count(Delivery.DUPLICATE), 7)
        self.assertEqual(len(self.sent), 1)
        other = Event(EventKind.PRODUCTION_DEPLOYED, "org/repo", "123", SHA, prs=(31,))
        self.assertEqual(notify(other, WEBHOOK, self.ledger, post=self.post), Delivery.SENT)
        self.assertIn("production deployment completed", self.sent[-1][1]["text"])

    def test_failure_does_not_raise_or_retry(self):
        def broken(url, body):
            raise TimeoutError("secret must not be printed")
        self.assertEqual(notify(self.event, WEBHOOK, self.ledger, post=broken), Delivery.UNAVAILABLE)
        self.assertEqual(notify(self.event, WEBHOOK, self.ledger, post=self.post), Delivery.DUPLICATE)
        self.assertEqual(self.sent, [])
        self.assertEqual(notify(self.event, WEBHOOK, Path(self.tmp.name) / "missing" / "db", post=self.post),
                         Delivery.UNAVAILABLE)

    def test_invalid_webhook_not_called_and_does_not_claim(self):
        for bad in ("", "http://hooks.slack.com/services/A/B/C", "https://hooks.slack.com.evil/services/A/B/C",
                    WEBHOOK + "?x=1", "https://user@hooks.slack.com/services/A/B/C"):
            self.assertEqual(notify(self.event, bad, self.ledger, post=self.post), Delivery.UNAVAILABLE)
        self.assertEqual(notify(self.event, WEBHOOK, self.ledger, post=self.post), Delivery.SENT)

    def test_invalid_event_is_rejected(self):
        for changes in ({"repository": "org/../other"}, {"repository": "org/repo\n@here"},
                        {"run_id": "0"}, {"commit": "abc"}, {"issues": (), "prs": ()},
                        {"prs": (True,)}, {"kind": "recovery_handoff"}):
            data = dict(kind=EventKind.RECOVERY_HANDOFF, repository="org/repo", run_id="1", commit=SHA,
                        issues=(28,), prs=())
            data.update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                Event(**data)

    def test_recovery_message_says_actual_takeover(self):
        event = Event(EventKind.RECOVERY_HANDOFF, "org/repo", "42", SHA, issues=(28,), prs=(31,))
        self.assertEqual(notify(event, WEBHOOK, self.ledger, post=self.post), Delivery.SENT)
        self.assertIn("Recovery agent took over after the repair limit", self.sent[0][1]["text"])


if __name__ == "__main__":
    unittest.main()
