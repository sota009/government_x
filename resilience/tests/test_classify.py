import unittest

from resilience.classify import APP, EXTERNAL, TRANSIENT, UNKNOWN, diagnose
from resilience.tests.helpers import CHECKS, EMAIL_LOG, NET_LOG, RELEASE, VARS_LOG, VERIFY_LOG, check_result_log


def run(path=RELEASE, conclusion="failure"):
    return {"id": 1, "path": path, "conclusion": conclusion}


def job(name="dev", steps=("step",), conclusion="failure"):
    return [{"id": 10, "name": name, "conclusion": conclusion, "steps": list(steps)}]


class DiagnoseTest(unittest.TestCase):
    def test_missing_repository_variables_are_external(self):
        d = diagnose(run(), job("candidate", ["Plan"]), {10: VARS_LOG})
        self.assertEqual((d.kind, d.reason), (EXTERNAL, "repo-variables"))

    def test_unprotected_site_and_bad_token_are_external(self):
        log = "##[error]https://x.example answered HTTP 200 without login. It is NOT behind Cloudflare Access."
        self.assertEqual(diagnose(run(), job(), {10: log}).reason, "access")
        self.assertEqual(diagnose(run(), job(), {10: "✘ [ERROR] Authentication error [code: 10000]"}).reason,
                         "cloudflare-credentials")

    def test_app_findings_in_ci_are_an_app_fault(self):
        d = diagnose(run(CHECKS), job("ci-site"), {10: EMAIL_LOG})
        self.assertEqual((d.kind, d.reason), (APP, "ci-findings"))
        self.assertEqual([f["rule"] for f in d.findings], ["pii-email"])

    def test_app_text_cannot_make_ci_look_external(self):
        # The page text ends up in a finding message; pr-checks never touches outside resources.
        log = check_result_log(("broken-link", "app/index.html", "'repository variables not set' does not exist"))
        self.assertEqual(diagnose(run(CHECKS), job("ci-site"), {10: log}).kind, APP)

    def test_findings_outside_app_are_not_an_app_fault(self):
        log = check_result_log(("broken-link", "docs/index.html", "x"))
        self.assertEqual(diagnose(run(CHECKS), job("ci-site"), {10: log}).kind, UNKNOWN)

    def test_failed_dev_verification_names_the_pull_requests(self):
        steps = ["Verify every selected pull request on dev"]
        d = diagnose(run(), job("dev", steps), {10: VERIFY_LOG.replace("#15 failed", "#15 failed, #7 not-run")})
        self.assertEqual((d.kind, d.reason, d.prs), (APP, "dev-verification", [15]))

    def test_verification_voided_by_a_dev_change_is_transient(self):
        log = "##[error]production is not started: dev changed during the verification (HTTP 200); the results are void"
        self.assertEqual(diagnose(run(), job("dev", ["Verify every selected pull request on dev"]), {10: log}).kind,
                         TRANSIENT)

    def test_network_errors_timeouts_and_setup_actions_are_transient(self):
        self.assertEqual(diagnose(run(), job(), {10: NET_LOG}).kind, TRANSIENT)
        self.assertEqual(diagnose(run(), job(conclusion="timed_out"), {}).kind, TRANSIENT)
        self.assertEqual(diagnose(run(), job(steps=["Run actions/checkout@3d3c42e"]), {}).reason, "setup-action")

    def test_everything_else_is_unknown(self):
        self.assertEqual(diagnose(run(), job("candidate", ["Check the candidate"]), {10: "release blocked"}).kind,
                         UNKNOWN)

    def test_only_failed_jobs_are_read(self):
        jobs = job("ci-static", conclusion="success") + [{"id": 11, "name": "ci-unit", "conclusion": "failure",
                                                           "steps": ["Run python3 -m ci.checks unit"]}]
        self.assertEqual(diagnose(run(CHECKS), jobs, {10: NET_LOG, 11: "AssertionError"}).kind, UNKNOWN)

    def test_key_identifies_the_failure_not_the_run(self):
        a = diagnose(run(CHECKS), job("ci-site"), {10: EMAIL_LOG})
        b = diagnose(dict(run(CHECKS), id=2), job("ci-site"), {10: EMAIL_LOG.replace("city-office.jp", "other.jp")})
        c = diagnose(run(CHECKS), job("ci-site"), {10: check_result_log(("broken-link", "app/a.html", "x"))})
        self.assertEqual(a.key, b.key)
        self.assertNotEqual(a.key, c.key)
        self.assertRegex(a.key, r"^[0-9a-f]{12}$")


if __name__ == "__main__":
    unittest.main()
