"""The requests the promotion sends, against a stand-in for the gh binary. No network."""
import json
import os
import stat
import tempfile
import unittest

from runner.github import GitHubError

from resilience.github import ResilienceGh

# Appends one JSON line per call ({"args", "stdin"}) and answers from $GH_ANSWER, or fails with $GH_FAIL.
SCRIPT = """#!/usr/bin/env python3
import json, os, sys
stdin = sys.stdin.read() if "--input" in sys.argv else ""
with open(os.environ["GH_CALLS"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"args": sys.argv[1:], "stdin": stdin}) + "\\n")
if os.environ.get("GH_FAIL"):
    sys.stderr.write(os.environ["GH_FAIL"] + "\\n")
    sys.exit(1)
sys.stdout.write(os.environ.get("GH_ANSWER", ""))
"""
SHA = "a" * 40


class RequestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "gh")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(SCRIPT)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        self.calls = os.path.join(tmp.name, "calls")
        self.env(GH_CALLS=self.calls)
        self.gh = ResilienceGh("demo/app", gh_bin=path)

    def env(self, **values):
        for name, value in values.items():
            os.environ[name] = value
            self.addCleanup(os.environ.pop, name, None)

    def sent(self):
        with open(self.calls, encoding="utf-8") as fh:
            calls = [json.loads(line) for line in fh]
        os.remove(self.calls)
        return [(c["args"], json.loads(c["stdin"]) if c["stdin"] else None) for c in calls]

    def test_publish_adds_one_file_on_a_new_branch_and_never_moves_an_existing_one(self):
        self.env(GH_ANSWER="1" * 40 + "\n")
        self.gh.publish_file("factory/lesson-release-check--15", SHA, "resilience/shared-lessons/x.json", "{}\n", "m\n")
        (read, _), (tree, tree_body), (commit, commit_body), (ref, ref_body) = self.sent()
        self.assertEqual(read[:2], ["api", f"repos/demo/app/git/commits/{SHA}"])
        self.assertEqual(tree[:4], ["api", "--method", "POST", "repos/demo/app/git/trees"])
        self.assertEqual(tree_body, {"base_tree": "1" * 40, "tree": [
            {"path": "resilience/shared-lessons/x.json", "mode": "100644", "type": "blob", "content": "{}\n"}]})
        self.assertEqual(commit_body, {"message": "m\n", "tree": "1" * 40, "parents": [SHA]})
        self.assertEqual(ref[:4], ["api", "--method", "POST", "repos/demo/app/git/refs"])  # create only, no force
        self.assertEqual(ref_body, {"ref": "refs/heads/factory/lesson-release-check--15", "sha": "1" * 40})

    def test_merge_and_update_name_the_exact_head(self):
        self.env(GH_ANSWER="2" * 40 + "\n")
        self.assertEqual(self.gh.merge_pull(7, SHA), "2" * 40)
        self.gh.update_branch(7, SHA)
        (merge, merge_body), (update, update_body) = self.sent()
        self.assertEqual(merge[:4], ["api", "--method", "PUT", "repos/demo/app/pulls/7/merge"])
        self.assertEqual(merge_body, {"sha": SHA, "merge_method": "merge"})
        self.assertEqual(update[:4], ["api", "--method", "PUT", "repos/demo/app/pulls/7/update-branch"])
        self.assertEqual(update_body, {"expected_head_sha": SHA})

    def test_open_pull_sends_the_text_as_data(self):
        self.env(GH_ANSWER="31\n")
        self.assertEqual(self.gh.open_pull("factory/lesson-ci-site--html-lang", "main", "題", "本文 `x`\n"), 31)
        ((args, body),) = self.sent()
        self.assertEqual(args[:4], ["api", "--method", "POST", "repos/demo/app/pulls"])
        self.assertEqual(body, {"head": "factory/lesson-ci-site--html-lang", "base": "main", "title": "題",
                                "body": "本文 `x`\n"})

    def test_reads(self):
        self.env(GH_ANSWER='{"behind_by": 0, "files": []}\n')
        self.assertEqual(self.gh.compare(SHA, "b" * 40), {"behind_by": 0, "files": []})
        self.env(GH_ANSWER="{}\n")
        self.assertEqual(self.gh.file_text("resilience/shared-lessons/x.json", SHA), "{}\n")  # exact bytes
        (compare, _), (text, _) = self.sent()
        self.assertEqual(compare[1], f"repos/demo/app/compare/{SHA}...{'b' * 40}")
        self.assertEqual(text[-1], f"repos/demo/app/contents/resilience/shared-lessons/x.json?ref={SHA}")
        self.assertIn("Accept: application/vnd.github.raw+json", text)

    def test_only_fork_free_pull_requests_of_this_account_occupy_a_branch(self):
        rows = [{"number": 4, "state": "closed", "merged": True, "user": "bot", "repo": "demo/app"},
                {"number": 5, "state": "open", "merged": False, "user": "bot", "repo": "fork/app"},
                {"number": 6, "state": "open", "merged": False, "user": "other", "repo": "demo/app"}]
        self.env(GH_ANSWER="".join(json.dumps(row) + "\n" for row in rows))
        self.assertEqual(self.gh.branch_pull("factory/lesson-ci-site--html-lang", "bot"),
                         {"number": 4, "state": "MERGED"})
        ((args, _),) = self.sent()
        self.assertIn("repos/demo/app/pulls?head=demo:factory/lesson-ci-site--html-lang&state=all&per_page=100", args)

    def test_missing_is_an_answer_and_any_other_failure_is_not(self):
        self.env(GH_FAIL="gh: Not Found (HTTP 404)")
        self.assertIsNone(self.gh.get_run(9))
        self.assertIsNone(self.gh.file_text("a", SHA))
        self.assertEqual(self.gh.branch_sha("factory/lesson-ci-site--html-lang"), "")
        self.env(GH_FAIL="gh: Bad Gateway (HTTP 502)")
        for call in (lambda: self.gh.get_run(9), lambda: self.gh.file_text("a", SHA), lambda: self.gh.branch_sha("b")):
            with self.assertRaises(GitHubError):
                call()


if __name__ == "__main__":
    unittest.main()
