import contextlib
import io
import json
import os
import unittest
from unittest import mock

from runner import cli as runner_cli

from resilience import cli
from resilience.agent import State
from resilience.lessons import default_path
from resilience.tests.helpers import CHECKS, EMAIL_LOG, REPO, AgentCase


class CliTest(AgentCase, unittest.TestCase):
    def main(self, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "ResilienceGh", lambda repo, gh_bin: self.gh), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([*argv, "--repo", REPO, "--state-dir", self.dir])
        return code, out.getvalue()

    def test_once_is_repeatable_and_status_reads_the_record(self):
        self.gh.add_run(1, path=CHECKS, event="push", log=EMAIL_LOG, job="ci-site")
        for _ in range(2):
            code, out = self.main("once")
            self.assertEqual(code, 0)
        self.assertEqual(self.gh.writes, [("issue", 100)])
        self.assertEqual(json.loads(out)["open"][0]["status"], "repair-requested")
        code, out = self.main("status")
        self.assertEqual((code, json.loads(out)["open"][0]["issue"]), (0, 100))

    def test_wrong_account_or_a_second_agent_stops(self):
        self.assertEqual(self.main("once", "--login", "someone-else")[0], 2)
        with State(self.dir).lock():
            self.assertEqual(self.main("once")[0], 2)
        self.assertEqual(self.gh.writes, [])

    def test_status_before_the_first_cycle(self):
        self.assertEqual(self.main("status")[0], 2)


class RunnerDefaultTest(unittest.TestCase):
    """Installed once: the runner finds the agent's lessons without an extra option."""

    def config(self, *extra):
        args = runner_cli.build_parser().parse_args(["run", "--repo", REPO, "--issue", "7", *extra])
        return runner_cli._config(args)

    def test_runner_reads_the_agents_file_by_default(self):
        with mock.patch.dict(os.environ, {"FACTORY_RESILIENCE_STATE": "/state"}):
            self.assertEqual(self.config().lessons_file, default_path(REPO))
            self.assertEqual(default_path(REPO), os.path.join("/state", "demo__app", "lessons.json"))
        self.assertEqual(self.config("--lessons", "none").lessons_file, "")
        self.assertEqual(self.config("--lessons", "/x/l.json").lessons_file, "/x/l.json")
        self.assertEqual(self.config("--offline", "--remote-url", "/r").lessons_file, "")  # demos stay hermetic


if __name__ == "__main__":
    unittest.main()
