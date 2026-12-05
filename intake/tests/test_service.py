import tempfile
import threading
import time
import unittest

from intake.errors import IntakeError
from intake.capabilities import CAPABILITIES_HEADING, parse_capability_ids_from_body
from intake.formatter import HEADING_DONE, HEADING_GOAL, HEADING_SPEC
from intake.service import IntakeService
from intake.store import Store

from helpers import FAKE_TOKEN, SAMPLE_REQUEST, FakeFormatter, FakeIssueClient


class ServiceTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.formatter = FakeFormatter()
        self.client = FakeIssueClient()
        self.service = self.new_service()

    def new_service(self):
        """同じ状態ディレクトリで作り直す＝サーバの再起動・2つ目のサーバ。"""
        return IntakeService(self.formatter, self.client, Store(self._tmp.name), "github:example-org/example-repo")


class PrepareTest(ServiceTestBase):
    def test_formats_into_contract_sections(self):
        view = self.service.prepare(SAMPLE_REQUEST, True)
        self.assertEqual(view["status"], "formatted")
        self.assertFalse(view["duplicate"])
        self.assertIsNone(view["issue"])
        for heading in (HEADING_GOAL, HEADING_SPEC, HEADING_DONE):
            self.assertIn(heading + "\n", view["body"])
        self.assertEqual(set(view["sections"]), {"goal", "spec", "done"})

    def test_requires_public_confirmation(self):
        for value in (False, None, "true", 1):
            with self.assertRaises(IntakeError) as ctx:
                self.service.prepare(SAMPLE_REQUEST, value)
            self.assertEqual(ctx.exception.code, "not_public")
        self.assertEqual(self.formatter.calls, [])

    def test_rejects_credentials_before_calling_agent(self):
        with self.assertRaises(IntakeError) as ctx:
            self.service.prepare(SAMPLE_REQUEST + " トークンは " + FAKE_TOKEN, True)
        self.assertEqual(ctx.exception.code, "secret_detected")
        self.assertNotIn(FAKE_TOKEN, ctx.exception.message)
        self.assertEqual(self.formatter.calls, [])

    def test_rejects_bad_sizes_and_types(self):
        for text in ("短い", "あ" * 4001, None, 123, ["x"]):
            with self.assertRaises(IntakeError):
                self.service.prepare(text, True)
        self.assertEqual(self.formatter.calls, [])

    def test_same_request_is_formatted_once(self):
        first = self.service.prepare(SAMPLE_REQUEST, True)
        again = self.service.prepare("  " + SAMPLE_REQUEST + "\r\n", True)
        self.assertEqual(first["request_id"], again["request_id"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(self.formatter.calls), 1)

    def test_different_capabilities_change_request_id(self):
        caps = ("identity-link", "resident-prefill")
        a = self.service.prepare(SAMPLE_REQUEST, True, list(caps))
        b = self.service.prepare(SAMPLE_REQUEST, True, [])
        self.assertNotEqual(a["request_id"], b["request_id"])
        self.assertEqual(a["capabilities"], list(caps))

    def test_capabilities_section_in_issue_body(self):
        caps = ["identity-link", "consent-ledger"]
        rid = self.service.prepare(SAMPLE_REQUEST, True, caps)["request_id"]
        view = self.service.create(rid)
        body = self.client.issues[0]["body"]
        self.assertIn(CAPABILITIES_HEADING, body)
        self.assertEqual(parse_capability_ids_from_body(body), tuple(sorted(caps)))
        self.assertEqual(view["capabilities"], caps)

    def test_failed_format_can_be_retried(self):
        self.formatter.fail_times = 1
        with self.assertRaises(IntakeError):
            self.service.prepare(SAMPLE_REQUEST, True)
        self.assertEqual(self.service.prepare(SAMPLE_REQUEST, True)["status"], "formatted")

    def test_raw_request_is_not_stored(self):
        self.service.prepare(SAMPLE_REQUEST + " 目印XYZZY", True)
        import pathlib
        stored = "".join(p.read_text(encoding="utf-8") for p in pathlib.Path(self._tmp.name).rglob("*") if p.is_file())
        self.assertNotIn("XYZZY", stored)


class CreateTest(ServiceTestBase):
    def test_creates_issue_with_number_and_url(self):
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        view = self.service.create(rid)
        self.assertEqual(view["status"], "created")
        self.assertEqual(view["issue"], {"number": 1, "url": "https://github.com/example-org/example-repo/issues/1", "dry_run": False})
        body = self.client.issues[0]["body"]
        for heading in (HEADING_GOAL, HEADING_SPEC, HEADING_DONE):
            self.assertIn(heading, body)
        self.assertIn(rid, body)

    def test_unknown_or_malformed_id(self):
        for bad in (None, "", "x", "../../etc/passwd", "g" * 24, 5):
            with self.assertRaises(IntakeError):
                self.service.create(bad)
        with self.assertRaises(IntakeError) as ctx:
            self.service.create("0" * 24)
        self.assertEqual(ctx.exception.status, 404)
        self.assertEqual(self.client.create_calls, 0)

    def test_retry_after_success_returns_same_issue(self):
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        first = self.service.create(rid)
        second = self.service.create(rid)
        self.assertEqual(first["issue"], second["issue"])
        self.assertTrue(second["duplicate"])
        self.assertEqual(self.client.create_calls, 1)
        # 作成後に同じ要求をもう一度送っても、整形もせず既存の Issue を返す。
        again = self.service.prepare(SAMPLE_REQUEST, True)
        self.assertEqual(again["issue"], first["issue"])
        self.assertEqual(len(self.formatter.calls), 1)

    def test_survives_restart(self):
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        first = self.service.create(rid)
        second = self.new_service().create(rid)
        self.assertEqual(first["issue"], second["issue"])
        self.assertEqual(self.client.create_calls, 1)

    def test_recovers_when_issue_was_created_but_response_was_lost(self):
        self.client.fail_after_create = 1
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        before = time.time()
        with self.assertRaises(IntakeError):
            self.service.create(rid)
        view = self.service.create(rid)
        self.assertEqual(view["issue"]["number"], 1)
        self.assertTrue(view["duplicate"])
        self.assertEqual(len(self.client.issues), 1)
        self.assertEqual(self.client.create_calls, 1)
        self.assertLessEqual(self.client.find_since, time.time())
        self.assertGreaterEqual(self.client.find_since, before - 1)

    def test_lookup_window_starts_at_first_attempt_across_retries(self):
        self.client.fail_before_create = 2
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        with self.assertRaises(IntakeError):
            self.service.create(rid)
        with self.assertRaises(IntakeError):
            self.service.create(rid)
        first_since = self.client.find_since
        self.service.create(rid)
        self.assertEqual(self.client.find_since, first_since)  # 後の試行で窓が狭まらない
        self.assertEqual(len(self.client.issues), 1)

    def test_does_not_create_when_previous_outcome_cannot_be_confirmed(self):
        self.client.fail_after_create = 1
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        with self.assertRaises(IntakeError):
            self.service.create(rid)
        self.client.find_error = IntakeError("github_uncertain", "確認できません", 409)
        for _ in range(2):
            with self.assertRaises(IntakeError) as ctx:
                self.service.create(rid)
            self.assertEqual(ctx.exception.code, "github_uncertain")
        self.assertEqual(self.client.create_calls, 1)
        self.assertEqual(len(self.client.issues), 1)
        self.client.find_error = None
        self.assertEqual(self.service.create(rid)["issue"]["number"], 1)
        self.assertEqual(self.client.create_calls, 1)

    def test_retry_after_definite_failure_creates_once_without_reformatting(self):
        self.client.fail_before_create = 1
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        with self.assertRaises(IntakeError):
            self.service.create(rid)
        view = self.service.create(rid)
        self.assertEqual(view["issue"]["number"], 1)
        self.assertFalse(view["duplicate"])
        self.assertEqual(len(self.client.issues), 1)
        self.assertEqual(len(self.formatter.calls), 1)

    def test_different_requests_get_different_issues(self):
        a = self.service.create(self.service.prepare(SAMPLE_REQUEST, True)["request_id"])
        b = self.service.create(self.service.prepare(SAMPLE_REQUEST + " 地図も載せる。", True)["request_id"])
        self.assertNotEqual(a["issue"]["number"], b["issue"]["number"])


class SubmitTest(ServiceTestBase):
    """通常運転: 1 回の送信で Issue まで進む。"""

    def test_one_call_formats_and_creates(self):
        view = self.service.submit(SAMPLE_REQUEST, True)
        self.assertEqual((view["status"], view["issue"]["number"], view["duplicate"]), ("created", 1, False))
        self.assertIn(f"<!-- intake-request-id: {view['request_id']} -->", self.client.issues[0]["body"])

    def test_resubmission_after_restart_returns_the_same_issue(self):
        first = self.service.submit(SAMPLE_REQUEST, True)
        again = self.new_service().submit(" " + SAMPLE_REQUEST + "\r\n", True)
        self.assertEqual((again["issue"], again["duplicate"]), (first["issue"], True))
        self.assertEqual((self.client.create_calls, len(self.formatter.calls)), (1, 1))

    def test_lost_response_is_recovered_not_created_twice(self):
        self.client.fail_after_create = 1
        with self.assertRaises(IntakeError):
            self.service.submit(SAMPLE_REQUEST, True)
        view = self.service.submit(SAMPLE_REQUEST, True)
        self.assertEqual((view["issue"]["number"], self.client.create_calls, len(self.client.issues)), (1, 1, 1))

    def test_submission_after_an_explicit_draft_uses_that_draft(self):
        draft = self.service.prepare(SAMPLE_REQUEST, True)
        view = self.service.submit(SAMPLE_REQUEST, True)
        self.assertEqual((view["request_id"], len(self.formatter.calls)), (draft["request_id"], 1))

    def test_checks_run_before_anything_is_created(self):
        for text, ok, code in ((SAMPLE_REQUEST, False, "not_public"),
                               (SAMPLE_REQUEST + " " + FAKE_TOKEN, True, "secret_detected"), ("短い", True, "too_short")):
            with self.assertRaises(IntakeError) as ctx:
                self.service.submit(text, ok)
            self.assertEqual(ctx.exception.code, code)
        self.assertEqual((self.client.create_calls, self.formatter.calls), (0, []))

    def test_parallel_submissions_make_one_issue(self):
        self.formatter.delay = self.client.delay = 0.05
        views = []
        threads = [threading.Thread(target=lambda: views.append(self.service.submit(SAMPLE_REQUEST, True)))
                   for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(({v["issue"]["number"] for v in views}, self.client.create_calls), ({1}, 1))


class ConcurrencyTest(ServiceTestBase):
    def run_parallel(self, fn, count=8):
        results, errors = [], []
        barrier = threading.Barrier(count)

        def work():
            try:
                barrier.wait()
                results.append(fn())
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=work) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
        self.assertEqual(errors, [])
        return results

    def test_parallel_submissions_format_once(self):
        self.formatter.delay = 0.1
        results = self.run_parallel(lambda: self.service.prepare(SAMPLE_REQUEST, True))
        self.assertEqual(len({r["request_id"] for r in results}), 1)
        self.assertEqual(len(self.formatter.calls), 1)
        self.assertEqual(sum(1 for r in results if not r["duplicate"]), 1)

    def test_parallel_creates_make_one_issue(self):
        self.client.delay = 0.1
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        results = self.run_parallel(lambda: self.service.create(rid))
        self.assertEqual(len(self.client.issues), 1)
        self.assertEqual(self.client.create_calls, 1)
        self.assertEqual({r["issue"]["url"] for r in results}, {"https://github.com/example-org/example-repo/issues/1"})

    def test_parallel_creates_across_two_servers_make_one_issue(self):
        self.client.delay = 0.1
        rid = self.service.prepare(SAMPLE_REQUEST, True)["request_id"]
        services = [self.service, self.new_service()]
        counter = iter(range(100))
        self.run_parallel(lambda: services[next(counter) % 2].create(rid))
        self.assertEqual(len(self.client.issues), 1)


if __name__ == "__main__":
    unittest.main()
