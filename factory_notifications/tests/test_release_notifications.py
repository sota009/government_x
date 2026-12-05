import io
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from factory_notifications.github import claim_ref
from factory_notifications.notifications import Delivery, Event, EventKind, notify_with_claim
from factory_notifications.release import failed_prs, main

SHA = "a" * 40
WEBHOOK = "https://hooks.slack.com/services/AAA/BBB/CCC"
EVENT = Event(EventKind.DEV_VERIFICATION_FAILED, "org/repo", "123", SHA, prs=(4,))


class FakeGitHub:
    def __init__(self):
        self.refs = {}
        self.lock = threading.Lock()

    def __call__(self, method, url, token, body):
        with self.lock:
            if method == "POST":
                ref = body["ref"]
                if ref in self.refs:
                    return 422, {}
                self.refs[ref] = body["sha"]
                return 201, {}
            ref = "refs/" + url.split("/git/ref/", 1)[1]
            if ref not in self.refs:
                return 404, {}
            return 200, {"ref": ref, "object": {"type": "commit", "sha": self.refs[ref]}}


class ReleaseNotificationTests(unittest.TestCase):
    def verdict(self):
        return {"version": 1, "sha": SHA, "verified": False, "prs": [4, 5],
                "reason": "not every pull request was verified: #4 failed",
                "results": [{"pr": 4, "status": "failed", "checks": [{"ok": False, "status": 200}]},
                            {"pr": 5, "status": "passed", "checks": [{"ok": True}]}]}

    def test_only_evidenced_behavioral_failure(self):
        verdict = self.verdict()
        self.assertEqual(failed_prs(verdict, SHA, (4, 5)), (4,))
        for change in ({"reason": "dev changed during the verification; results are void"},
                       {"reason": "Access token missing"}, {"sha": "b" * 40},
                       {"verified": True}, {"prs": [4]},
                       {"results": [{"pr": 4, "status": "not-run", "checks": []}]},
                       {"results": [{"pr": 4, "status": "failed", "checks": []}]},
                       {"results": [{"pr": 4, "status": "failed", "checks": [{"ok": False, "status": None}]}]}):
            with self.subTest(change=change):
                altered = verdict | change
                self.assertEqual(failed_prs(altered, SHA, (4, 5)), ())

    def test_event_kind_requires_relevant_links(self):
        for kind, issues, prs in ((EventKind.RECOVERY_HANDOFF, (1,), ()),
                                  (EventKind.RECOVERY_HANDOFF, (), (2,)),
                                  (EventKind.DEV_VERIFICATION_FAILED, (1,), ()),
                                  (EventKind.PRODUCTION_DEPLOYED, (1,), ())):
            with self.subTest(kind=kind, issues=issues, prs=prs), self.assertRaises(ValueError):
                Event(kind, "org/repo", "123", SHA, issues=issues, prs=prs)
        Event(EventKind.RECOVERY_HANDOFF, "org/repo", "123", SHA, issues=(1,), prs=(2,))
        Event(EventKind.PRODUCTION_DEPLOYED, "org/repo", "123", SHA, prs=(2,))

    def test_github_create_request_uses_commit_and_nonsecret_ref(self):
        response = io.BytesIO(b"{}")
        response.status = 201
        with patch("factory_notifications.github.urlopen", return_value=response) as opener:
            self.assertTrue(claim_ref(EVENT, "private-token"))
        req = opener.call_args.args[0]
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.full_url, "https://api.github.com/repos/org/repo/git/refs")
        self.assertEqual(json.loads(req.data), {"ref": "refs/tags/factory-notifications/123/dev_verification_failed",
                                               "sha": SHA})
        self.assertNotIn("private-token", req.full_url)
        self.assertNotIn(b"private-token", req.data)

    def test_atomic_claim_across_reruns_and_races(self):
        github = FakeGitHub()
        sent = []
        def attempt(_):
            return notify_with_claim(EVENT, WEBHOOK, lambda: claim_ref(EVENT, "token", request=github),
                                     post=lambda url, body: sent.append(body))
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(12)))
        self.assertEqual(results.count(Delivery.SENT), 1)
        self.assertEqual(results.count(Delivery.DUPLICATE), 11)
        self.assertEqual(len(sent), 1)
        self.assertEqual(github.refs, {"refs/tags/factory-notifications/123/dev_verification_failed": SHA})

    def test_claim_failure_and_sha_collision_fail_closed(self):
        github = FakeGitHub()
        self.assertTrue(claim_ref(EVENT, "token", request=github))
        collision = Event(EVENT.kind, EVENT.repository, EVENT.run_id, "b" * 40, prs=(4,))
        self.assertEqual(notify_with_claim(collision, WEBHOOK, lambda: claim_ref(collision, "token", request=github),
                                           post=lambda *_: self.fail("must not send")), Delivery.UNAVAILABLE)
        self.assertEqual(notify_with_claim(EVENT, WEBHOOK, lambda: claim_ref(EVENT, "token", request=lambda *_: (403, {})),
                                           post=lambda *_: self.fail("must not send")), Delivery.UNAVAILABLE)

    def test_ambiguous_create_timeout_is_not_resent_if_ref_was_created(self):
        github = FakeGitHub()
        def timeout_after_create(method, url, token, body):
            if method == "POST":
                github(method, url, token, body)
                raise TimeoutError()
            return github(method, url, token, body)
        sent = []
        self.assertEqual(notify_with_claim(EVENT, WEBHOOK,
                         lambda: claim_ref(EVENT, "token", request=timeout_after_create),
                         post=lambda *_: sent.append(True)), Delivery.UNAVAILABLE)
        self.assertEqual(notify_with_claim(EVENT, WEBHOOK,
                         lambda: claim_ref(EVENT, "token", request=github),
                         post=lambda *_: sent.append(True)), Delivery.DUPLICATE)
        self.assertEqual(sent, [])

    def test_missing_webhook_never_claims_ref(self):
        self.assertEqual(notify_with_claim(EVENT, "", lambda: self.fail("unexpected claim")), Delivery.UNAVAILABLE)

    def test_release_entrypoint_skips_when_webhook_unset(self):
        env = {"FACTORY_NOTIFICATION_KIND": "production_deployed", "PRS": "4", "SHA": SHA,
               "GITHUB_REPOSITORY": "org/repo", "GITHUB_RUN_ID": "123"}
        with patch.dict(os.environ, env, clear=True), patch("factory_notifications.release.notify_with_claim") as send:
            with patch("sys.stdout") as stdout:
                self.assertEqual(main(), 0)
                send.assert_not_called()
                self.assertTrue(any("FACTORY_SLACK_WEBHOOK_URL unset" in str(c) for c in stdout.write.call_args_list))

    def test_failed_send_is_not_retried(self):
        github = FakeGitHub()
        def fail(*_):
            raise TimeoutError()
        claim = lambda: claim_ref(EVENT, "token", request=github)
        self.assertEqual(notify_with_claim(EVENT, WEBHOOK, claim, post=fail), Delivery.UNAVAILABLE)
        self.assertEqual(notify_with_claim(EVENT, WEBHOOK, claim, post=lambda *_: self.fail("duplicate")),
                         Delivery.DUPLICATE)

    def test_release_entrypoint_ignores_invalid_verdict_and_all_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "verdict.json"
            path.write_text(json.dumps(self.verdict()))
            env = {"FACTORY_NOTIFICATION_KIND": "dev_verification_failed", "PRS": "4 5", "SHA": SHA,
                   "VERDICT": str(path), "GITHUB_REPOSITORY": "org/repo", "GITHUB_RUN_ID": "123",
                   "FACTORY_SLACK_WEBHOOK_URL": WEBHOOK, "GITHUB_TOKEN": "token"}
            with patch.dict(os.environ, env, clear=True), patch("factory_notifications.release.notify_with_claim") as send:
                self.assertEqual(main(), 0)
                self.assertEqual(send.call_args.args[0].prs, (4,))
                path.write_text("not json")
                send.reset_mock()
                self.assertEqual(main(), 0)
                send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
