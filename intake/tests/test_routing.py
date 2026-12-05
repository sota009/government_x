"""文章だけの要求の振り分け（intake.routing）。実際の Claude Code は呼ばない。

経路を選ぶのは、整形係の型付きの判定と、原文に対する規則の両方が一致したときだけ。
実装側（#52）が読むのは `<!-- intake-capabilities-v1:... -->` の 1 行で、ここではその行まで確かめる。
"""
import json
import re
import subprocess
import tempfile
import unittest

from intake.capabilities import CAPABILITIES_HEADING, load_catalog, capability_index, parse_capability_ids_from_body
from intake.errors import IntakeError
from intake.formatter import OUTPUT_SCHEMA, SYSTEM_PROMPT, ClaudeFormatter, validate_formatted
from intake.issue_form import FORM_HEADING, form_service, parse_form_body
from intake.routing import (
    API_CAPABILITY,
    CONFLICT,
    EXCLUDED,
    NONE,
    POSITIVE,
    PROCEDURES,
    SPREAD,
    UNSUPPORTED,
    WEAK,
    AgentApiDecision,
    parse_decision,
    read_evidence,
    resolve,
)

from helpers import SAMPLE_FORMATTED, SAMPLE_REQUEST

# 本番の最初の要求（フォームの欄に書かれた文面そのまま。`Capabilities:` の行はない）。
ACTUAL = (
    "「公的支援制度のための Plaid」を作ってください。市民が Muse 等のパーソナルAIに「転入したい」「出産に関する手続きをしたい」と言うと、"
    "そのAIがサービスのAPIから必要な手続きを調べ、本人の確認後に架空データを模擬窓口に提出し、受付番号と結果を同じAIに返せるようにしてください。"
    "架空の住民データを永続保存し、次の手続きでは本人が同意した項目だけを再利用できるようにしてください。"
    "別の住民にはデータが見えず、同じ申請を再送しても受付は1件です。実証は転入と出産の2手続きに限定します。"
)
SHORT = (
    "公的支援制度のための Plaid。Muse 等のパーソナルAIからAPIを使って転入と出産を模擬窓口に申請し結果を返す。"
    "架空データを永続保存し、本人の同意範囲で再利用する"
)
MOVE_IN_ONLY = "パーソナルAIからAPIを使って転入を模擬窓口に申請できるようにしてください。出産は対象外です。"
MCP_PAGE = (
    "MCPとは何かを住民に説明するページを作ってほしい。"
    "パーソナルAIがAPIで転入を申請する仕組みを図で紹介する。APIそのものは作らない。"
)
UI_ONLY = "転入と出産の手続きに必要な持ち物を一覧にするページを作ってほしい。窓口の場所も載せる。"

BOTH = {"decision": "build", "procedures": ["move-in", "childbirth"]}
NO = {"decision": "none", "procedures": []}
# #52 の実装側が経路を読む形（runner/service_contract.py と同じ）: 1 行だけ・1 回だけ。
CONSUMER_MARKER = re.compile(r"^<!-- intake-capabilities-v1:([^\s<>]{0,1600}) -->[ \t]*$", re.M)


def consumer_ids(body):
    found = CONSUMER_MARKER.findall(body)
    assert len(found) == body.count("intake-capabilities-v1:") <= 1, body
    return tuple(i for i in found[0].split(",") if i) if found else ()


class DecidingFormatter:
    """整形係の差し替え。判定は実物と同じ検査（validate_formatted）を通る。"""

    def __init__(self, agent_api=NO):
        self.agent_api, self.calls = agent_api, []

    def format(self, request_text):
        self.calls.append(request_text)
        output = dict(SAMPLE_FORMATTED, verify=["手続きの受付"])
        if self.agent_api is not None:
            output["agent_api"] = self.agent_api
        return validate_formatted(output, need_verify=True, need_routing=self.agent_api is not None)


class EvidenceTest(unittest.TestCase):
    def level(self, text):
        return read_evidence(text).level

    def test_the_actual_request_is_a_request_to_build_the_api_for_both_procedures(self):
        for text in (ACTUAL, SHORT):
            self.assertEqual(read_evidence(text), type(read_evidence(text))(POSITIVE, PROCEDURES, PROCEDURES))

    def test_requirements_phrased_negatively_do_not_negate_the_api(self):
        text = "個人のAIがMCPで出産の届出を提出できるようにし、別の住民にはデータが見えないようにする。窓口に行かないで済むこと。"
        self.assertEqual(read_evidence(text), type(read_evidence(text))(POSITIVE, ("childbirth",), ("childbirth",)))

    def test_ordinary_requests_have_no_evidence(self):
        for text in (SAMPLE_REQUEST, UI_ONLY, "住民向けの申請ページを作ってほしい。状況を確認できること。"):
            self.assertEqual(self.level(text), NONE, text)

    def test_explaining_asking_and_negating_are_not_requests_to_build(self):
        for text in (
            MCP_PAGE,
            "MCPとは何かを解説する記事を載せる。",
            "パーソナルAIからAPIで転入を申請できますか？",
            "個人のAIがAPIで出産を申請できるかどうか。",
            "転入の申請フォームを作る。APIやMCPは不要。",
            "転入の届出ページを作る。AIエージェントには対応しない。",
            "A page about how a personal AI agent could submit move-in forms through an API.",
            "A move-in form page. No API, no agents.",
        ):
            self.assertEqual(self.level(text), EXCLUDED, text)

    def test_a_mention_that_is_not_a_request_is_weak(self):
        for text in ("天気APIから取得した気温を表示するページを作る。", "「MCPとは」という見出しのページを作る。",
                     "AIエージェントが使える窓口がほしい。"):
            self.assertEqual(self.level(text), WEAK, text)

    def test_a_request_spread_over_sentences_is_its_own_level(self):
        text = "住民の個人AIから使えるAPIを作ってください。転入と出産を申請できるようにします。別の住民のデータは見せません。"
        self.assertEqual(read_evidence(text), type(read_evidence(text))(SPREAD, (), PROCEDURES))
        # 同じ形でも、ふつうの画面のことがある。規則だけでは決めない（下の RouteTest）。
        self.assertEqual(self.level("AIエージェント風のキャラクターが案内する転入の申請ページ。郵便番号APIで住所を補完する。"), SPREAD)

    def test_a_dropped_procedure_is_not_offered(self):
        self.assertEqual(read_evidence(MOVE_IN_ONLY).allowed, ("move-in",))
        only = read_evidence("パーソナルAIからAPIで出産を申請できるようにする。出産以外は対象外。")
        self.assertEqual((only.level, only.allowed), (POSITIVE, ("childbirth",)))

    def test_unsupported_and_contradicting_requests_are_named(self):
        self.assertEqual(self.level("パーソナルAIからAPIを使って婚姻届を申請できるようにする。"), UNSUPPORTED)
        self.assertEqual(self.level("パーソナルAIからAPIで転入を申請できるようにする。ただしAPIは公開しない。"), CONFLICT)

    def test_quoted_words_do_not_count_as_questions_or_explanations(self):
        text = "住民がパーソナルAIに「転入できますか？」「出産について知りたい」と言うと、そのAIがAPIで手続きを申請する。"
        self.assertEqual(read_evidence(text).level, POSITIVE)


class DecisionShapeTest(unittest.TestCase):
    def test_schema_offers_only_enumerated_values(self):
        schema = OUTPUT_SCHEMA["properties"]["agent_api"]
        self.assertIn("agent_api", OUTPUT_SCHEMA["required"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["decision"]["enum"], ["none", "build", "unclear"])
        self.assertEqual(schema["properties"]["procedures"]["items"]["enum"], ["move-in", "childbirth", "other"])
        self.assertIn("agent_api", SYSTEM_PROMPT)
        # モデルが書けるのは列挙値だけ。capability の ID・コマンド・基盤の名前を入れる場所はない。
        self.assertNotIn(API_CAPABILITY, json.dumps(OUTPUT_SCHEMA))

    def test_anything_outside_the_shape_is_rejected_not_repaired(self):
        for bad in (
            None, "build", [], {"decision": "build"},
            {"decision": "yes", "procedures": []},
            {"decision": "build", "procedures": ["marriage"]},
            {"decision": "build", "procedures": ["move-in", "move-in"]},
            {"decision": "build", "procedures": "move-in"},
            {"decision": "none", "procedures": ["move-in"]},
            {"decision": "build", "procedures": ["move-in"], "capabilities": ["identity-link"]},
            {"decision": "build", "procedures": ["move-in"], "command": "wrangler deploy"},
        ):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_decision(bad)
        self.assertEqual(parse_decision({"decision": "build", "procedures": ["other", "childbirth", "move-in"]}),
                         AgentApiDecision("build", PROCEDURES, True))

    def test_the_real_formatter_requires_the_decision(self):
        def run(structured):
            out = json.dumps({"is_error": False, "structured_output": structured, "permission_denials": []})
            runner = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")  # noqa: E731
            return ClaudeFormatter(runner=runner, environ={}).format(SHORT)

        base = dict(SAMPLE_FORMATTED, verify=["手続きの受付"])
        self.assertEqual(run(dict(base, agent_api=BOTH)).agent_api, AgentApiDecision("build", PROCEDURES))
        for bad in (base, dict(base, agent_api={"decision": "build", "procedures": ["tax"]})):
            with self.assertRaises(IntakeError) as ctx:
                run(bad)
            self.assertEqual(ctx.exception.code, "agent_bad_output")

    def test_the_decision_is_not_part_of_the_stored_spec(self):
        formatted = validate_formatted(dict(SAMPLE_FORMATTED, agent_api=BOTH))
        self.assertEqual(set(formatted.to_dict()), {"title", "goal", "spec", "done"})


class ResolveTest(unittest.TestCase):
    def decide(self, text, agent_api, explicit=()):
        decision = None if agent_api is None else parse_decision(agent_api)
        return resolve(read_evidence(text), decision, explicit)

    def refused(self, text, agent_api, code):
        with self.assertRaises(IntakeError) as ctx:
            self.decide(text, agent_api)
        self.assertEqual(ctx.exception.code, code, text)

    def test_both_keys_select_the_one_catalog_id(self):
        self.assertEqual(self.decide(ACTUAL, BOTH), ((API_CAPABILITY,), PROCEDURES))
        self.assertIn(API_CAPABILITY, capability_index(load_catalog()))

    def test_the_model_alone_never_selects(self):
        for text in (SAMPLE_REQUEST, UI_ONLY):
            self.assertEqual(self.decide(text, BOTH), ((), ()))  # 原文に何もない
        for text in (MCP_PAGE, "天気APIから取得した気温を表示するページを作る。"):
            self.refused(text, BOTH, "agent_api_unclear")  # 断る。静的にも API にも黙って倒さない

    def test_the_rules_alone_never_select(self):
        for agent_api in (NO, None, {"decision": "unclear", "procedures": []}):
            self.refused(ACTUAL, agent_api, "agent_api_unclear")

    def test_requests_that_are_not_for_the_api_stay_ordinary(self):
        for text in (MCP_PAGE, UI_ONLY, SAMPLE_REQUEST, "天気APIから取得した気温を表示するページを作る。",
                     "AIエージェント風のキャラクターが案内する転入の申請ページ。郵便番号APIで住所を補完する。"):
            for agent_api in (NO, None):
                self.assertEqual(self.decide(text, agent_api), ((), ()), text)

    def test_a_request_spread_over_sentences_follows_the_decision(self):
        text = "住民の個人AIから使えるAPIを作ってください。転入と出産を申請できるようにします。"
        self.assertEqual(self.decide(text, BOTH), ((API_CAPABILITY,), PROCEDURES))
        self.refused(text, {"decision": "unclear", "procedures": []}, "agent_api_unclear")

    def test_subset_or_both_follows_the_request(self):
        only = {"decision": "build", "procedures": ["move-in"]}
        self.assertEqual(self.decide(MOVE_IN_ONLY, only), ((API_CAPABILITY,), ("move-in",)))
        self.refused(MOVE_IN_ONLY, BOTH, "agent_api_unclear")  # 外された手続きを足さない
        self.refused(ACTUAL, only, "agent_api_unclear")  # 求められた手続きを落とさない
        self.refused(ACTUAL, {"decision": "build", "procedures": []}, "agent_api_unclear")

    def test_unsupported_procedures_are_refused_not_substituted(self):
        marriage = "パーソナルAIからAPIを使って婚姻届を申請できるようにする。"
        for agent_api in (BOTH, NO, None):
            self.refused(marriage, agent_api, "agent_api_unsupported")
        mixed = "パーソナルAIからAPIを使って転入と婚姻届を申請できるようにする。"
        self.refused(mixed, {"decision": "build", "procedures": ["move-in", "other"]}, "agent_api_unsupported")

    def test_explicit_selection_is_kept_as_selected(self):
        for text in (UI_ONLY, MCP_PAGE, "パーソナルAIからAPIを使って婚姻届を申請できるようにする。"):
            for agent_api in (NO, None, BOTH):
                added, _ = self.decide(text, agent_api, (API_CAPABILITY,))
                self.assertEqual(added, ())  # すでに選ばれている。足さず、断らない
        self.assertEqual(self.decide(ACTUAL, BOTH, (API_CAPABILITY, "consent-ledger")), ((), PROCEDURES))
        self.assertEqual(self.decide(ACTUAL, BOTH, ("consent-ledger",)), ((API_CAPABILITY,), PROCEDURES))


class FormRouteTest(unittest.TestCase):
    """フォームの本文 → 読み取り → 受付（検査・整形・振り分け）→ 仕様の本文。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def normalize(self, text, agent_api, issue=7):
        request = parse_form_body(f"{FORM_HEADING}\n\n{text}")
        self.formatter = DecidingFormatter(agent_api)
        service = form_service(self.formatter, self._tmp.name, "Example-Org/Example-Repo", issue)
        return service.prepare(request.text, True, list(request.capabilities))

    def test_the_actual_prose_reaches_the_marker_the_implementation_reads(self):
        for issue, text in ((7, ACTUAL), (8, SHORT)):
            self.assertEqual(parse_form_body(f"{FORM_HEADING}\n\n{text}").capabilities, ())  # 目印の行はない
            view = self.normalize(text, BOTH, issue)
            self.assertEqual(consumer_ids(view["body"]), (API_CAPABILITY,))
            self.assertEqual(parse_capability_ids_from_body(view["body"]), (API_CAPABILITY,))
            self.assertEqual(view["capabilities"], [API_CAPABILITY])
            self.assertIn(CAPABILITIES_HEADING + "\n", view["body"])
            self.assertIn("<!-- intake-agent-procedures-v1:move-in,childbirth -->\n", view["body"])
            self.assertIn("- 個人のAIが API で申請する手続き: 転入（`move-in`）、出産（`childbirth`）\n", view["body"])
            self.assertEqual(self.formatter.calls, [text])  # 整形係が受け取るのは要求文だけ

    def test_a_requested_subset_is_recorded_as_a_subset(self):
        view = self.normalize(MOVE_IN_ONLY, {"decision": "build", "procedures": ["move-in"]})
        self.assertEqual(consumer_ids(view["body"]), (API_CAPABILITY,))
        self.assertIn("<!-- intake-agent-procedures-v1:move-in -->\n", view["body"])
        self.assertNotIn("childbirth", view["body"])

    def test_ui_only_requests_keep_zero_capabilities(self):
        for issue, (text, agent_api) in enumerate(((UI_ONLY, NO), (MCP_PAGE, NO), (SAMPLE_REQUEST, NO), (UI_ONLY, BOTH),
                                                   (SAMPLE_REQUEST, None)), 1):
            view = self.normalize(text, agent_api, issue)
            self.assertEqual((view["capabilities"], consumer_ids(view["body"])), ([], ()), text)
            self.assertNotIn("Government capabilities", view["body"])
            self.assertNotIn("intake-agent-procedures", view["body"])

    def test_an_api_request_that_cannot_be_settled_is_refused_and_nothing_is_kept(self):
        cases = (
            (ACTUAL, NO, "agent_api_unclear", 1),
            (MCP_PAGE, BOTH, "agent_api_unclear", 1),
            ("パーソナルAIからAPIを使って婚姻届を申請できるようにする。", BOTH, "agent_api_unsupported", 0),
            ("パーソナルAIからAPIで転入を申請できるようにする。ただしAPIは公開しない。", BOTH, "agent_api_unclear", 0),
        )
        for issue, (text, agent_api, code, calls) in enumerate(cases, 1):
            with self.assertRaises(IntakeError) as ctx:
                self.normalize(text, agent_api, issue)
            self.assertEqual((ctx.exception.code, ctx.exception.status), (code, 400), text)
            self.assertIn("画面だけの要求として進めることはしません", ctx.exception.message)
            self.assertEqual(len(self.formatter.calls), calls, text)  # 原文だけで決まる断りは整形係を呼ばない
            # 何も保存していないので、直した判定でやり直せる。
            if code == "agent_api_unclear" and text == ACTUAL:
                self.assertEqual(consumer_ids(self.normalize(text, BOTH, issue)["body"]), (API_CAPABILITY,))

    def test_the_explicit_line_still_selects_and_keeps_its_request_id(self):
        line = "住民向けの申請ページを作ってほしい。\n状況を確認できること。\nCapabilities: citizen-agent-mcp, consent-ledger"
        view = self.normalize(line, None)  # 判定を返さない整形係（従来の差し替え）でも同じ
        self.assertEqual(consumer_ids(view["body"]), ("citizen-agent-mcp", "consent-ledger"))
        self.assertNotIn("intake-agent-procedures", view["body"])
        self.assertEqual(self.normalize(line, NO)["request_id"], view["request_id"])

        with_line = self.normalize(ACTUAL + "\n\nCapabilities: resident-prefill,consent-ledger,citizen-agent-mcp", BOTH, 9)
        self.assertEqual(consumer_ids(with_line["body"]), ("citizen-agent-mcp", "consent-ledger", "resident-prefill"))
        self.assertIn("<!-- intake-agent-procedures-v1:move-in,childbirth -->\n", with_line["body"])

    def test_a_spec_stored_before_routing_existed_is_served_unchanged(self):
        view = self.normalize(SAMPLE_REQUEST, None)
        again = self.normalize(SAMPLE_REQUEST, BOTH)
        self.assertEqual((again["body"], again["duplicate"]), (view["body"], True))
        self.assertEqual(self.formatter.calls, [])


if __name__ == "__main__":
    unittest.main()
