import unittest

from runner.errors import IssueFormatError
from runner.issue_spec import parse_criteria, parse_issue_body

from runner.tests.helpers import ISSUE_BODY


class ParseIssueTest(unittest.TestCase):
    def test_reads_three_sections_and_numbered_criteria(self):
        spec = parse_issue_body(ISSUE_BODY)
        self.assertEqual(spec.goal, "給付金の事前確認の画面がほしい。")
        self.assertIn("静的ファイル", spec.constraints)
        self.assertEqual([c.number for c in spec.criteria], [1, 2])
        self.assertEqual(spec.criteria[1].text, "架空データである旨が表示される")

    def test_missing_section_is_rejected(self):
        body = ISSUE_BODY.replace("## 仕様・制約", "## その他")
        with self.assertRaisesRegex(IssueFormatError, "仕様・制約"):
            parse_issue_body(body)

    def test_duplicate_section_is_rejected(self):
        body = ISSUE_BODY + "\n## 完了条件\n\n1. 何もしなくてよい\n"
        with self.assertRaisesRegex(IssueFormatError, "複数"):
            parse_issue_body(body)

    def test_heading_inside_code_fence_is_not_a_section(self):
        body = ISSUE_BODY.replace(
            "- 静的ファイルだけで動くこと",
            "```\n## 完了条件\n1. 偽の条件\n```\n- 静的ファイルだけで動くこと",
        )
        spec = parse_issue_body(body)
        self.assertEqual(len(spec.criteria), 2)
        self.assertIn("偽の条件", spec.constraints)

    def test_other_sections_are_ignored(self):
        spec = parse_issue_body("## 背景\n\n無関係\n\n" + ISSUE_BODY + "\n## メモ\n\n3. これは条件ではない\n")
        self.assertEqual([c.number for c in spec.criteria], [1, 2])

    def test_empty_and_oversized_bodies(self):
        with self.assertRaises(IssueFormatError):
            parse_issue_body("")
        with self.assertRaises(IssueFormatError):
            parse_issue_body(ISSUE_BODY + "x" * 30_000)

    def test_criteria_links_and_numbers(self):
        items = parse_criteria(
            "1. 仕様は https://example.invalid/spec#a を参照。\n"
            "   続きの行\n"
            "2) #12 の画面と同じ配色\n"
            "- [ ] 番号のない条件\n"
        )
        self.assertEqual([c.number for c in items], [1, 2, 3])
        self.assertEqual(items[0].links, ["https://example.invalid/spec#a"])
        self.assertIn("続きの行", items[0].text)
        self.assertEqual(items[1].links, ["#12"])

    def test_checkbox_numbered_criteria(self):
        items = parse_criteria("- [ ] 1. ひとつめ\n- [x] 2. ふたつめ\n")
        self.assertEqual([(c.number, c.text) for c in items], [(1, "ひとつめ"), (2, "ふたつめ")])

    def test_duplicate_numbers_and_empty_criteria(self):
        with self.assertRaisesRegex(IssueFormatError, "重複"):
            parse_criteria("1. a\n1. b\n")
        with self.assertRaises(IssueFormatError):
            parse_criteria("条件は特にありません\n")


if __name__ == "__main__":
    unittest.main()
