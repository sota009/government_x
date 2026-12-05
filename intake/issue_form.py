"""GitHub の Issue フォーム「App request」（.github/ISSUE_TEMPLATE/app-request.yml）で作られた Issue の読み取り。

フォームの欄は必須の本文「What should be built」1 つだけ。GitHub はこの欄を次の本文にする。

    ### What should be built

    <書かれた要求>

#85 より前のフォーム（見出し `### 何を作ってほしいか`）で出された要求も、同じように読む。

Issue の本文は信頼できない入力として扱う。ここでは形を照合して要求文を取り出すだけで、
本文に書かれた指示・アカウント名・機械用の目印（HTML コメントなど）は何の権限にもならない。
誰の要求として扱うかは、GitHub が記録した Issue の作成者だけで決める（factory/rules.py）。

GitHub の公開 REST API は「どのテンプレートから作られたか」を返さない。フォーム由来かどうかは
テンプレートが付けるラベルと、この本文の形で判定する。同じラベル・同じ形の Issue を許可された
作成者が手で作った場合は、フォームからの投稿と区別できない（区別できるとは主張しない）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .errors import IntakeError
from .lang import JA, localized, request_language
from .service import IntakeService
from .store import Store

FORM_FIELD_ID = "request"
FORM_LABEL = "What should be built"  # いまのテンプレートの欄の見出し（#85 で英語にした）
FORM_LABEL_JA = "何を作ってほしいか"  # #85 より前のテンプレート。この形で出された要求も同じように読む
FORM_HEADING = "### " + FORM_LABEL
FORM_HEADINGS = (FORM_HEADING, "### " + FORM_LABEL_JA)
FORM_TITLE = "[App request]"  # 題名の初期値。そのまま送信できる（判定には使わない）
LABEL_TARGET_APP = "target:app"
LABEL_FORM = "intake:request"
FORM_LABELS = (LABEL_TARGET_APP, LABEL_FORM)
# 公開の入力なので、整形へ渡す前に本文全体の大きさで切る（要求文の上限は intake.safety.MAX_REQUEST_CHARS）。
MAX_FORM_BODY_CHARS = 8000
NO_RESPONSE = "_No response_"  # 必須でない欄を空で送ったときに GitHub が入れる文言

_PREFIXES = tuple(heading + "\n\n" for heading in FORM_HEADINGS)
# 改行とタブ以外の制御文字、および表示を偽装できる双方向制御文字は受け付けない。
_BAD_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f‪-‮⁦-⁩]")
# Pages 側の画面が要求の末尾に足す 1 行。値はカタログの ID だけ（照合は intake.capabilities）。
_CAPABILITIES_LINE = re.compile(r"^Capabilities:[ \t]*((?:[a-z][a-z0-9-]{0,63})(?:[ \t]*,[ \t]*[a-z][a-z0-9-]{0,63})*)?[ \t]*$")


@dataclass(frozen=True)
class FormRequest:
    text: str
    capabilities: tuple[str, ...]


def _unix_newlines(body: str) -> str:
    return body.replace("\r\n", "\n").replace("\r", "\n")


def is_form_body(body: object) -> bool:
    """フォームが作る形（見出し 1 つと、その下の本文）かどうか。中身の妥当性は見ない。"""
    return isinstance(body, str) and _unix_newlines(body).startswith(_PREFIXES)


def form_language(body: object) -> str:
    """断りの文面に使う言語。フォームの本文（見出しを除く）に日本語が 1 文字でもあれば日本語。"""
    if not is_form_body(body):
        return JA
    assert isinstance(body, str)
    return request_language(_content(body))


def _content(body: str) -> str:
    unix = _unix_newlines(body)
    return unix[len(next(prefix for prefix in _PREFIXES if unix.startswith(prefix))):]


def parse_form_body(body: object) -> FormRequest:
    """フォームの本文から要求文と、選ばれた機能の ID を取り出す。

    形が違えば ValueError（フォームの Issue ではない）。形は合うが受け付けられない内容は IntakeError。
    最後の行が `Capabilities: id1,id2` のときだけ、その行を要求文から外して ID の候補にする
    （カタログにあるかどうかは IntakeService が確かめる）。
    """
    if not is_form_body(body):
        raise ValueError("Issue フォームの形ではありません")
    assert isinstance(body, str)
    content = _content(body)
    lang = request_language(content)
    if len(body) > MAX_FORM_BODY_CHARS:
        raise localized(IntakeError("too_long", "開発要求が長すぎます。短くして書き直してください。"), lang)
    if _BAD_CHARS.search(content):
        raise localized(IntakeError("bad_characters", "開発要求に扱えない制御文字が含まれています。"), lang)
    lines = content.strip().split("\n")
    capabilities: tuple[str, ...] = ()
    match = _CAPABILITIES_LINE.match(lines[-1].strip())
    if match and len(lines) > 1:
        capabilities = tuple(part.strip() for part in (match.group(1) or "").split(",") if part.strip())
        lines = lines[:-1]
    text = "\n".join(lines).strip()
    if not text or text == NO_RESPONSE:
        raise localized(IntakeError("too_short", "開発要求が書かれていません。"), lang)
    return FormRequest(text, capabilities)


def form_scope(repo: str, issue_number: int) -> str:
    """要求の識別子の材料。元の Issue ごとに別になるので、同じ文面の別の Issue と混ざらない。"""
    return f"github-form:{repo.lower()}#{int(issue_number)}"


class _NoIssueClient:
    """フォームの経路は Issue を新しく作らない（元の Issue をそのまま使う）。"""

    def create_issue(self, title: str, body: str):
        raise RuntimeError("the issue-form path never creates an issue")

    def find_issue_by_marker(self, marker: str, since_epoch: float):
        raise RuntimeError("the issue-form path never looks an issue up")


def form_service(formatter, state_dir: str | Path, repo: str, issue_number: int) -> IntakeService:
    """元の Issue 1 件のための受付。検査・整形・整形結果の保持は既存の IntakeService をそのまま使う。"""
    return IntakeService(formatter, _NoIssueClient(), Store(Path(state_dir)), form_scope(repo, issue_number))
