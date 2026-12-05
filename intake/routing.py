"""文章だけの要求を、行政手続き API（個人AI向け）の経路へ振り分ける。

フォームの欄は「何を作ってほしいか」1 つで、`Capabilities:` の行を書く人はいない。
要求が「個人のAIが API で手続きを申請する仕組み」を求めているかどうかは、次の 2 つが
一致したときだけ決まる。どちらか一方だけでは経路は選ばれない。

  1. 整形係（モデル）の型付きの判定 `agent_api`（スキーマで列挙値だけ）
  2. 要求の原文に対する、このファイルの決まった規則（正規表現と文の構造だけ）

選ばれるものは、チェックイン済みのカタログ ID `citizen-agent-mcp` 1 つと、列挙された手続き
（`move-in` / `childbirth`）だけ。モデルは ID・コマンド・基盤を自由に書けない。
要求が API を求めているのに確定できないとき（対象外の手続き、打ち消しとの混在、判定の不一致）は、
静的な画面で済ませずに、決まった文言で断る。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Mapping, Sequence

from .errors import IntakeError

API_CAPABILITY = "citizen-agent-mcp"  # gov/capabilities/catalog.json の ID。経路を選ぶのはこの 1 つだけ
# 共通実装（#52）が提供する手続き。この順が正規の順。
PROCEDURES = ("move-in", "childbirth")
PROCEDURE_LABELS = {"move-in": "転入", "childbirth": "出産"}
OTHER_PROCEDURE = "other"  # モデル専用: 上の 2 つ以外の手続きも求められている
DECISIONS = ("none", "build", "unclear")
PROCEDURES_MARKER_PREFIX = "intake-agent-procedures-v1:"

AGENT_API_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": list(DECISIONS)},
        "procedures": {"type": "array", "items": {"type": "string", "enum": [*PROCEDURES, OTHER_PROCEDURE]}},
    },
    "required": ["decision", "procedures"],
    "additionalProperties": False,
}

# 整形係への固定の説明（要求文からは組み立てない）。
PROMPT_RULES = """  - agent_api: 要求が「住民の個人AI・AIエージェントなど外部のAIが、APIやMCPを通じて行政手続きを申請・届出する仕組み」を作ることを求めているかの判定。
    - decision: 作ることをはっきり求めていれば "build"。求めていなければ "none"。どちらとも決められなければ "unclear"。
      APIやMCPや個人AIを説明・紹介・案内するだけのページ、それらについての質問、「APIは不要」「使わない」のような打ち消し、人が画面から入力するだけのフォーム、外部のAPIからデータを取得して表示するだけの画面は "none"。
    - procedures: decision が "build" のとき、そのAIが申請する手続き。転入は "move-in"、出産・出生は "childbirth"、それ以外の手続きが1つでも含まれれば "other" も入れる。要求が対象から外した手続きは入れない。"build" 以外では空の配列。
"""

PROMPT_RULES_EN = """  - agent_api: whether the request asks to build "a way for an external AI, such as a resident's personal AI or an AI agent, to file or submit administrative procedures through an API or MCP".
    - decision: "build" if it clearly asks for that to be built. "none" if it does not. "unclear" if you cannot decide.
      A page that only explains, introduces or guides people about APIs, MCP or personal AI, a question about them, a negation such as "no API needed" or "do not use", a form that people fill in on screen, and a screen that only fetches data from an external API and displays it are all "none".
    - procedures: when decision is "build", the procedures that AI files. Moving in is "move-in", childbirth or birth registration is "childbirth", and add "other" if any other procedure is included. Leave out procedures the request excludes. An empty array unless decision is "build".
"""

MSG_UNCLEAR = (
    "個人のAIが API で手続きを申請する仕組みを求めているのかどうかを確定できませんでした。"
    "画面だけの要求として進めることはしません。作る場合は「個人のAIが API を使って転入（または出産）を申請できるようにする」のように"
    "1 つの文で書き、作らない場合は API やAIエージェントに触れる文を外してください。"
)
MSG_UNSUPPORTED = (
    "個人のAIが API で申請する手続きとして用意があるのは、転入と出産だけです。"
    "画面だけの要求として進めることはしません。対象の手続きを転入・出産から選んで書き直してください。"
)


@dataclass(frozen=True)
class AgentApiDecision:
    """モデルの判定（検査済みの形）。これだけでは何も選ばれない。"""

    decision: str
    procedures: tuple[str, ...] = ()
    other: bool = False


def parse_decision(raw: object) -> AgentApiDecision:
    """モデルの出力の `agent_api` を検査する。形が違えば ValueError（直さない）。"""
    if not isinstance(raw, Mapping) or set(raw) != {"decision", "procedures"}:
        raise ValueError("agent_api の形が違います")
    decision, items = raw["decision"], raw["procedures"]
    if decision not in DECISIONS or not isinstance(items, (list, tuple)) or len(items) > len(PROCEDURES) + 1:
        raise ValueError("agent_api の値が違います")
    if not all(isinstance(i, str) and i in (*PROCEDURES, OTHER_PROCEDURE) for i in items) or len(set(items)) != len(items):
        raise ValueError("agent_api の手続きが違います")
    if decision != "build" and items:
        raise ValueError("agent_api: build 以外で手続きが指定されています")
    return AgentApiDecision(decision, tuple(p for p in PROCEDURES if p in items), OTHER_PROCEDURE in items)


# --- 原文に対する規則 ------------------------------------------------------
# 文は NFKC・小文字にしてから見る。「」などの引用の中（住民がAIに言う言葉、画面の文言）は、
# 打ち消し・説明・質問の判定からは外す（用語と手続きの検出には使う）。
_AGENT = re.compile(
    r"パーソナル\s*ai|個人(?:の|用の|向けの|用|向け)?\s*ai|ai\s*(?:エージェント|アシスタント)|エージェント"
    r"|外部(?:の)?\s*ai|personal\s+ai|ai\s+agents?|external\s+agents?|(?<![a-z])muse(?![a-z])"
)
_IFACE = re.compile(r"(?<![a-z])(?:apis?|mcp)(?![a-z])")
_ACTION = re.compile(r"申請|届出|届け出|届を出|提出|手続|(?<![a-z])(?:submit|apply|file)(?:s|ing)?(?![a-z])")
_NOT = (r"(?:不要|いらな|要らな|なし|無し|対象外|除く|除外|除い|やめ|禁止|ではな|じゃな|しない|しません|せず"
        r"|(?:使わ|作ら|設け|含め|含ま|扱わ|提供し|公開し|実装し|対応し)(?:な|ず))")
_TERM = r"(?:apis?|mcp|ai|エージェント|アシスタント)"
# 打ち消しは、API・AI を指しているものだけを数える（「別の住民には見えない」のような要件は打ち消しではない）。
_API_NEGATED = re.compile(
    _TERM + r"[^、,。.]{0,12}?" + _NOT
    + r"|(?<![a-z])(?:no|not|never|without)(?![a-z])\W+(?:\w+\W+){0,3}?(?:apis?|mcp|agents?)(?![a-z])"
    + r"|(?:don't|doesn't|won't)\W+(?:\w+\W+){0,4}?(?:apis?|mcp|agents?)(?![a-z])"
)
# 作るものが「説明」である文（API を作る依頼ではない）。
_ABOUT = re.compile(
    r"説明|解説|紹介|とは(?:何|なに|どう|[、,])|について(?:の|書|まとめ|知)|に関する(?:ページ|記事|情報|読み物)"
    r"|記事|ドキュメント|用語|ヘルプ|読み物|コラム"
    r"|faq|(?<![a-z])(?:explain\w*|about|documentation|docs?|article|describ\w*|overview)(?![a-z])"
)
_QUESTION = re.compile(r"[?]$|ですか|ますか|でしょうか|だろうか|かどうか|か[。.]?$")
_PROCEDURE = {
    "move-in": r"(?:転入|引っ?越し?|(?<![a-z])mov(?:e|ing)[\s-]*in(?![a-z]))",
    "childbirth": r"(?:出産|出生|child\s*birth)",
}
_PROCEDURE_RE = {pid: re.compile(pattern) for pid, pattern in _PROCEDURE.items()}
# 「出産は対象外」のように、その手続きを外す書き方（「転入以外は対象外」は転入を外さない）。
_PROCEDURE_DROPPED = {
    pid: re.compile(pattern + r"(?!以外)[^、,。.]{0,10}?" + _NOT + r"|(?<![a-z])(?:no|not|without|except)(?![a-z])\W+(?:\w+\W+){0,2}?" + pattern)
    for pid, pattern in _PROCEDURE.items()
}
_QUOTED = re.compile(r"「[^「」]*」|『[^『』]*』|\"[^\"\n]*\"|“[^“”\n]*”")
_SENTENCE_END = re.compile(r"(?<=[。!?])|\n|(?<=\.)\s")  # NFKC の後なので全角の ！？．は半角になっている

NONE, EXCLUDED, WEAK, SPREAD, POSITIVE, CONFLICT, UNSUPPORTED = (
    "none", "excluded", "weak", "spread", "positive", "conflict", "unsupported")


@dataclass(frozen=True)
class Evidence:
    """原文から規則だけで分かること。

    level:
      none         個人AI・API・MCP に触れる文がない（ふつうの要求）
      excluded     触れる文はあるが、すべて説明・質問・API の打ち消し
      weak         触れる文はあるが、作る依頼の形ではない（外部の API を表示に使う、など）
      spread       AI・API/MCP・申請と対象の手続きが、複数の文に分かれて書かれている
      positive     1 つの文に AI + API/MCP + 申請 があり、対象の手続きが書かれている
      conflict     positive の文と、API を打ち消す文の両方がある
      unsupported  positive の文があるが、用意のある手続きが書かれていない
    required: positive の文に書かれた手続き。 allowed: 外されていない手続き（原文に書かれたもの）。
    """

    level: str
    required: tuple[str, ...] = ()
    allowed: tuple[str, ...] = ()


def _sentences(text: str) -> list[tuple[str, str]]:
    """(文, 引用の中を伏せた同じ文) の並び。文の区切りは引用の外だけで見る。"""
    folded = unicodedata.normalize("NFKC", text).lower()
    masked = _QUOTED.sub(lambda m: m.group(0)[0] + "□" * (len(m.group(0)) - 2) + m.group(0)[-1], folded)
    out, start = [], 0
    for cut in [m.end() for m in _SENTENCE_END.finditer(masked)] + [len(masked)]:
        if folded[start:cut].strip():
            out.append((folded[start:cut].strip(), masked[start:cut].strip()))
        start = cut
    return out


def read_evidence(text: str) -> Evidence:
    positive = weak = excluded = negated = False
    agent_seen = iface_seen = action_seen = False
    required: set[str] = set()
    found: set[str] = set()
    dropped: set[str] = set()
    for sentence, outside in _sentences(text):
        here = {pid for pid, pattern in _PROCEDURE_RE.items() if pattern.search(sentence)}
        dropped |= {pid for pid in here if _PROCEDURE_DROPPED[pid].search(outside)}
        found |= here
        agent, iface, action = (bool(p.search(sentence)) for p in (_AGENT, _IFACE, _ACTION))
        if not (agent or iface):
            action_seen = action_seen or (action and bool(here))
            continue
        no_api = bool(_API_NEGATED.search(outside))
        if no_api or _ABOUT.search(outside) or _QUESTION.search(outside):
            excluded, negated = True, negated or no_api
            continue
        agent_seen, iface_seen, action_seen = agent_seen or agent, iface_seen or iface, action_seen or action
        if agent and iface and action:
            positive = True
            required |= here
        else:
            weak = True
    allowed = tuple(p for p in PROCEDURES if p in found - dropped)
    if positive:
        if negated:
            return Evidence(CONFLICT)
        if not allowed:
            return Evidence(UNSUPPORTED)
        return Evidence(POSITIVE, tuple(p for p in allowed if p in required), allowed)
    if weak and agent_seen and iface_seen and action_seen and allowed and not negated:
        return Evidence(SPREAD, (), allowed)
    if weak:
        return Evidence(WEAK, (), allowed)
    return Evidence(EXCLUDED if excluded else NONE, (), allowed)


def refuse_early(evidence: Evidence) -> None:
    """モデルを呼ぶ前に決まる断り。"""
    if evidence.level == UNSUPPORTED:
        raise IntakeError("agent_api_unsupported", MSG_UNSUPPORTED)
    if evidence.level == CONFLICT:
        raise IntakeError("agent_api_unclear", MSG_UNCLEAR)


def resolve(evidence: Evidence, decision: AgentApiDecision | None, explicit: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(足す capability の ID, 手続き) を返す。確定できない API の要求は IntakeError。

    `explicit` は投稿者が自分で選んだ ID（`Capabilities:` の行・画面の選択）。そこに API の ID があれば
    経路はすでに選ばれているので、文章からは判定しない（手続きは、原文の裏付けがあるときだけ添える）。
    `decision` が None（判定を返さない整形係）は「判定なし」で、API を選ぶ根拠にはならない。
    """
    build = decision if decision is not None and decision.decision == "build" else None  # 「作る」という判定
    backed = build is not None and bool(build.procedures) and set(build.procedures) <= set(evidence.allowed)
    if API_CAPABILITY in explicit:
        return (), (build.procedures if build is not None and backed and not build.other else ())
    refuse_early(evidence)
    if evidence.level == NONE:
        return (), ()  # 原文に何もなければ、モデルが何を返しても選ばない
    no = decision is None or decision.decision == "none"
    if evidence.level in (EXCLUDED, WEAK):
        if no:
            return (), ()
        raise IntakeError("agent_api_unclear", MSG_UNCLEAR)
    if evidence.level == SPREAD and no:
        return (), ()  # 文をまたぐ書き方は、規則だけでは依頼と断定しない
    if build is None:
        raise IntakeError("agent_api_unclear", MSG_UNCLEAR)
    if build.other:
        raise IntakeError("agent_api_unsupported", MSG_UNSUPPORTED)
    if not backed or not set(evidence.required) <= set(build.procedures):
        raise IntakeError("agent_api_unclear", MSG_UNCLEAR)
    return (API_CAPABILITY,), build.procedures


def render_procedures(procedures: Sequence[str], lang: str = "ja") -> list[str]:
    """Government capabilities の節に足す、サーバが組み立てる行（モデルの文は入らない）。"""
    ids = [p for p in PROCEDURES if p in procedures]
    if not ids:
        return []
    if lang == "en":
        listed = ", ".join(f"{p} (`{p}`)" for p in ids)
        return [f"<!-- {PROCEDURES_MARKER_PREFIX}{','.join(ids)} -->",
                f"- Procedures a personal AI files through the API: {listed}", ""]
    listed = "、".join(f"{PROCEDURE_LABELS[p]}（`{p}`）" for p in ids)
    return [f"<!-- {PROCEDURES_MARKER_PREFIX}{','.join(ids)} -->", f"- 個人のAIが API で申請する手続き: {listed}", ""]
