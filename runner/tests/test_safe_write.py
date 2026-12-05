import os
import stat
import unittest

from runner.errors import UnsafeOutput
from runner.safe_write import audit_tree, validate_path, validate_plan, write_plan

from runner.tests.helpers import TempDirMixin


def f(path, content="x"):
    return {"path": path, "content": content}


class ValidatePathTest(unittest.TestCase):
    def test_accepts_plain_static_files(self):
        for path in ("app/index.html", "app/css/style.css", "app/js/app-main_2.js", "app/data/demo.json"):
            self.assertEqual(validate_path(path), path)

    def test_rejects_unsafe_paths(self):
        bad = [
            "index.html", "app", "app/", "/app/index.html", "./app/index.html",
            "app/../README.md", "app/../../etc/passwd.txt", "app/a/../../x.html",
            "application/index.html", "gov/x.html", "docs/x.txt", "runner/cli.js",
            "app\\index.html", "app/a\\..\\x.html", "C:/app/index.html", "app//index.html",
            "app/./index.html", "app/.htaccess", "app/.git/config.txt", "app/.github/x.json",
            "app/x.html\x00.txt", "app/Index.html", "app/日本語.html", "app/a b.html",
            "app/run.sh", "app/x.py", "app/x.php", "app/x.html.exe", "app/Makefile",
            "app/package.json/../x.html", "app/a/b/c/d/e.html", "app/x.html.", "app/a..b.html",
            "app/-x.html", "~/app/x.html", "app/x.html/", "app/\u202ex.html",
        ]
        for path in bad:
            with self.subTest(path=path), self.assertRaises(UnsafeOutput):
                validate_path(path)

    def test_rejects_non_strings(self):
        for path in (None, 3, ["app/x.html"], ""):
            with self.subTest(path=path), self.assertRaises(UnsafeOutput):
                validate_path(path)


class ValidatePlanTest(unittest.TestCase):
    def test_returns_sorted_bytes(self):
        plan = validate_plan([f("app/b.css", "b"), f("app/a.html", "あ")])
        self.assertEqual(plan, [("app/a.html", "あ".encode()), ("app/b.css", b"b")])

    def test_rejects_bad_shapes(self):
        cases = [
            [], None, "files", [None], [{"path": "app/a.html"}],
            [{"path": "app/a.html", "content": "x", "mode": "755"}],
            [f("app/a.html", 1)], [f("app/a.html", "a\x00b")], [f("app/a.html", "\ud800")],
            [f("app/a.html"), f("app/a.html")],
            [f("app/a.html"), f("app/a.html/b.html")],
            [f(f"app/f{i}.html") for i in range(31)],
            [f("app/a.html", "x" * 200_001)],
            [f(f"app/f{i}.html", "x" * 150_000) for i in range(8)],
        ]
        for files in cases:
            with self.subTest(files=str(files)[:60]), self.assertRaises(UnsafeOutput):
                validate_plan(files)

    def test_one_bad_entry_rejects_everything(self):
        with self.assertRaises(UnsafeOutput):
            validate_plan([f("app/index.html"), f("app/../.github/workflows/x.json")])


class WritePlanTest(TempDirMixin, unittest.TestCase):
    def test_writes_files_with_plain_mode(self):
        write_plan(self.tmp, validate_plan([f("app/index.html", "<p>"), f("app/js/a.js", "1")]))
        with open(os.path.join(self.tmp, "app/js/a.js")) as fh:
            self.assertEqual(fh.read(), "1")
        mode = stat.S_IMODE(os.stat(os.path.join(self.tmp, "app/index.html")).st_mode)
        self.assertEqual(mode & 0o111, 0)
        self.assertEqual(os.listdir(os.path.join(self.tmp, "app", "js")), ["a.js"])
        audit_tree(self.tmp)

    def test_overwrites_existing_regular_file(self):
        os.mkdir(os.path.join(self.tmp, "app"))
        with open(os.path.join(self.tmp, "app/index.html"), "w") as fh:
            fh.write("old")
        write_plan(self.tmp, validate_plan([f("app/index.html", "new")]))
        with open(os.path.join(self.tmp, "app/index.html")) as fh:
            self.assertEqual(fh.read(), "new")

    def test_refuses_symlinked_app_dir(self):
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        root = os.path.join(self.tmp, "root")
        os.mkdir(root)
        os.symlink(outside, os.path.join(root, "app"))
        with self.assertRaises(UnsafeOutput):
            write_plan(root, validate_plan([f("app/index.html")]))
        self.assertEqual(os.listdir(outside), [])

    def test_refuses_symlinked_subdirectory(self):
        outside = os.path.join(self.tmp, "outside")
        os.mkdir(outside)
        root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(root, "app"))
        os.symlink(outside, os.path.join(root, "app", "js"))
        with self.assertRaises(UnsafeOutput):
            write_plan(root, validate_plan([f("app/js/a.js")]))
        self.assertEqual(os.listdir(outside), [])

    def test_refuses_symlink_target_file(self):
        secret = os.path.join(self.tmp, "secret.txt")
        with open(secret, "w") as fh:
            fh.write("keep")
        root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(root, "app"))
        os.symlink(secret, os.path.join(root, "app", "index.html"))
        with self.assertRaises(UnsafeOutput):
            write_plan(root, validate_plan([f("app/index.html", "overwritten")]))
        with open(secret) as fh:
            self.assertEqual(fh.read(), "keep")

    def test_refuses_hardlinked_target_file(self):
        secret = os.path.join(self.tmp, "secret.txt")
        with open(secret, "w") as fh:
            fh.write("keep")
        root = os.path.join(self.tmp, "root")
        os.makedirs(os.path.join(root, "app"))
        os.link(secret, os.path.join(root, "app", "index.html"))
        with self.assertRaises(UnsafeOutput):
            write_plan(root, validate_plan([f("app/index.html", "overwritten")]))
        with open(secret) as fh:
            self.assertEqual(fh.read(), "keep")

    def test_refuses_directory_as_target(self):
        os.makedirs(os.path.join(self.tmp, "app", "index.html"))
        with self.assertRaises(UnsafeOutput):
            write_plan(self.tmp, validate_plan([f("app/index.html")]))

    def test_audit_finds_symlink_left_in_tree(self):
        os.makedirs(os.path.join(self.tmp, "app"))
        os.symlink("/etc/hosts", os.path.join(self.tmp, "app", "hosts.txt"))
        with self.assertRaisesRegex(UnsafeOutput, "安全でない"):
            audit_tree(self.tmp)


if __name__ == "__main__":
    unittest.main()
