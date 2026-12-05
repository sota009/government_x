import os
import stat
import tempfile
import unittest

from repair.tests.helpers import SITE_LOG

from repair.github import RepairGh
from repair.signals import parse_check_results

# Stand-ins for the gh binary: one refuses escape sequences unless asked (new gh),
# one does not know the flag (old gh), one always fails.
NEW = """#!/bin/sh
case " $* " in
  *" --allow-escape-sequences "*) printf '\\033[31m%s\\033[0m\\n' "$LOG_LINE"; exit 0;;
esac
echo "the response contains terminal escape sequences; pass --allow-escape-sequences" >&2
exit 1
"""
OLD = """#!/bin/sh
case " $* " in
  *" --allow-escape-sequences "*) echo "unknown flag: --allow-escape-sequences" >&2; exit 1;;
esac
printf '%s\\n' "$LOG_LINE"
"""
BROKEN = "#!/bin/sh\necho 'HTTP 404' >&2\nexit 1\n"
CREATE = """#!/bin/sh
printf '%s\\n' "$@" > "$ARGS_OUT"
echo "https://github.com/demo/app/issues/9"
"""


class JobLogTest(unittest.TestCase):
    def gh(self, script):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "gh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        os.environ["LOG_LINE"] = SITE_LOG.strip()
        self.addCleanup(os.environ.pop, "LOG_LINE", None)
        return RepairGh("demo/app", gh_bin=path)

    def test_log_with_escape_sequences_is_read_and_parsed(self):
        for script in (NEW, OLD):
            (found,) = parse_check_results(self.gh(script).job_log(7))
            self.assertEqual((found["rule"], found["path"], found["line"]), ("broken-link", "app/index.html", 9))

    def test_unreadable_log_is_empty_not_an_error(self):
        self.assertEqual(self.gh(BROKEN).job_log(7), "")

    def test_created_issue_targets_the_generated_application(self):
        gh = self.gh(CREATE)
        out = os.path.join(os.path.dirname(gh.gh_bin), "args")
        os.environ["ARGS_OUT"] = out
        self.addCleanup(os.environ.pop, "ARGS_OUT", None)
        self.assertEqual(gh.create_issue("題", "本文")["number"], 9)
        with open(out, encoding="utf-8") as fh:
            args = fh.read().splitlines()
        self.assertEqual(args[args.index("--label") + 1], "target:app")
        self.assertEqual(args.count("--label"), 1)


if __name__ == "__main__":
    unittest.main()
