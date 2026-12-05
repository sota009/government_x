import unittest

from intake.safety import find_secret_kinds, normalize_request, redact, request_id_for


class SafetyTest(unittest.TestCase):
    def test_normalize_absorbs_whitespace_only(self):
        a = normalize_request("  夏祭りの静的サイト\r\n\r\n\r\n出店一覧　を載せる  ")
        b = normalize_request("夏祭りの静的サイト\n\n出店一覧 を載せる")
        self.assertEqual(a, b)
        self.assertNotEqual(a, normalize_request("夏祭りの静的サイト\n\n出店一覧を載せない"))

    def test_request_id_is_stable_and_scoped(self):
        text = normalize_request("夏祭りの静的サイトを作りたい")
        self.assertEqual(request_id_for("github:a/b", text), request_id_for("github:a/b", text))
        self.assertNotEqual(request_id_for("github:a/b", text), request_id_for("github:a/c", text))
        self.assertRegex(request_id_for("x", text), r"^[0-9a-f]{24}$")

    def test_detects_credentials(self):
        samples = [
            "トークンは ghp_" + "a" * 36 + " です",
            "github_pat_" + "A1" * 20,
            "sk-" + "b" * 30,
            "AKIA" + "ABCDEFGHIJKLMNOP",
            "-----BEGIN RSA PRIVATE KEY-----",
            "password = hunter2hunter2",
            "Authorization: Bearer abcdefghijklmnop",
        ]
        for sample in samples:
            self.assertTrue(find_secret_kinds(sample), sample)

    def test_plain_request_passes(self):
        self.assertEqual(find_secret_kinds("架空の商店街の夏祭りを紹介する静的サイト。ログインやパスワードは不要。"), [])

    def test_redact(self):
        out = redact("failed token=abc123XYZ and ghp_" + "c" * 36, ("abc123XYZ",))
        self.assertNotIn("abc123XYZ", out)
        self.assertNotIn("ghp_", out)


if __name__ == "__main__":
    unittest.main()
