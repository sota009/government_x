"""The API declaration of a generated app, and the one route that asks for it.

Two fixed, machine-checkable things (standard library only; shared by the
runner, the repair loop, the reviewer prompt, ci/ and deploy/release.py):

  route        The spec issue carries the capability marker the intake writes
               (`<!-- intake-capabilities-v1:id1,id2 -->`: from the form's final
               line `Capabilities: id1,id2`, or from the intake's own reading of
               a prose request). Only the id `citizen-agent-mcp` selects the
               government API. Free text in the issue never does. When the
               intake also names the procedures the request asks for
               (`<!-- intake-agent-procedures-v1:move-in,childbirth -->`), the
               declaration must offer exactly those. Nobody types either marker.
  declaration  `app/service.json`: the procedures the app offers through the
               reviewed shared runtime (gov_api/) and, per procedure, the
               workflow the app defines within the runtime's limits (its name,
               the scopes of the resident record it reuses, the fields an
               accepted submission stores). It is data: the app ships no API
               code, URL or token. A newly generated declaration is version 2
               (with workflows); the release still deploys a version 1 file
               that an earlier app carries.
               Its shape has one definition, gov_api/contract.py (kept in step
               with the Worker and gov_api/service.schema.json by tests). This
               module only adds what concerns the file a model wrote: size in
               bytes, UTF-8 and a regular file.

An app whose issue selected the route must carry a valid declaration; an app
whose issue did not may not create or change one. Nothing is inferred and
there is no fallback: a missing or malformed declaration is refused.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from typing import Any, Iterable

from gov_api.contract import (
    MANDATORY_SCOPE,
    MAX_CONFIG_CHARS,
    MAX_TITLE_CHARS,
    PROCEDURE_IDS,
    WORKFLOW_CONTRACT_VERSION,
    WORKFLOW_LIMITS,
    parse_service_config,
)

API_CAPABILITY = "citizen-agent-mcp"
SERVICE_FILE = "service.json"  # below app/
SERVICE_PATH = "app/" + SERVICE_FILE
SERVICE_VERSION = WORKFLOW_CONTRACT_VERSION  # what a generated declaration must be (the release also takes 1)
KNOWN_PROCEDURES = PROCEDURE_IDS  # stable identifiers the shared runtime implements
MAX_SERVICE_BYTES = MAX_CONFIG_CHARS
MAX_CAPABILITIES = 24

_MARKER_TOKEN = "intake-capabilities-v1:"
_MARKER_LINE = re.compile(r"^<!-- intake-capabilities-v1:([^\s<>]{0,1600}) -->[ \t]*$", re.M)
_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
_PROCEDURES_TOKEN = "intake-agent-procedures-v1:"
_PROCEDURES_LINE = re.compile(r"^<!-- intake-agent-procedures-v1:([^\s<>]{0,200}) -->[ \t]*$", re.M)


class ContractError(ValueError):
    """The declaration or the route marker is not in the fixed shape."""


def selected_capabilities(body: object) -> tuple[str, ...]:
    """Capability ids of a spec issue body: () when it has no marker.

    The marker counts only alone on a line, once, in the exact form the intake
    writes. Anything that merely resembles it is an error rather than a guess."""
    text = (body if isinstance(body, str) else "").replace("\r\n", "\n").replace("\r", "\n")
    found = _MARKER_LINE.findall(text)
    if len(found) != text.count(_MARKER_TOKEN):
        raise ContractError("capability の指定（intake-capabilities-v1）が決められた形ではありません")
    if not found:
        return ()
    if len(found) > 1:
        raise ContractError("capability の指定（intake-capabilities-v1）が複数あります")
    ids = [item for item in found[0].split(",") if item]
    if len(ids) > MAX_CAPABILITIES or len(set(ids)) != len(ids) or not all(_CAPABILITY_ID.match(i) for i in ids):
        raise ContractError("capability の指定（intake-capabilities-v1）に不正な ID があります")
    return tuple(ids)


def api_selected(body: object) -> bool:
    """True when the spec issue selected the government API route."""
    return API_CAPABILITY in selected_capabilities(body)


def requested_procedures(body: object) -> tuple[str, ...] | None:
    """The procedures the request asks the API for, in canonical order; None when the issue does not name them
    (the API was selected by capability only: then any valid declaration satisfies the route)."""
    text = (body if isinstance(body, str) else "").replace("\r\n", "\n").replace("\r", "\n")
    found = _PROCEDURES_LINE.findall(text)
    if len(found) != text.count(_PROCEDURES_TOKEN) or len(found) > 1:
        raise ContractError("手続きの指定（intake-agent-procedures-v1）が決められた形ではありません")
    if not found:
        return None
    ids = found[0].split(",")
    if len(set(ids)) != len(ids) or not all(item in KNOWN_PROCEDURES for item in ids):
        raise ContractError("手続きの指定（intake-agent-procedures-v1）に不正な ID があります")
    return tuple(p for p in KNOWN_PROCEDURES if p in ids)


@dataclass(frozen=True)
class Route:
    """What one spec issue asks of the declaration. Falsy when the API was not selected."""

    api: bool = False
    procedures: tuple[str, ...] | None = None  # exactly these, when the issue names them

    def __bool__(self) -> bool:
        return self.api


def read_route(body: object) -> Route:
    """The route of a spec issue body, or ContractError when a marker is not in the fixed form."""
    api, procedures = api_selected(body), requested_procedures(body)
    if procedures is not None and not api:
        raise ContractError(f"手続きの指定がありますが、capability {API_CAPABILITY} が選択されていません")
    return Route(api, procedures)


def parse_service(raw: bytes) -> dict[str, Any]:
    """The declaration as gov_api/contract.py accepts it, or ContractError. Nothing is repaired or defaulted."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > MAX_SERVICE_BYTES:
        raise ContractError(f"{MAX_SERVICE_BYTES} バイト以下の JSON にしてください")
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError:
        raise ContractError("UTF-8 の JSON として読めません") from None
    try:
        return parse_service_config(text)
    except ValueError as error:
        raise ContractError(f"宣言の形が違います（{error}）") from None


def read_service(app_dir: str | os.PathLike[str]) -> dict[str, Any] | None:
    """The declaration of an app directory: None when there is none, ContractError when it is not valid."""
    path = os.path.join(os.fspath(app_dir), SERVICE_FILE)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        raise ContractError("読めません") from None
    if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SERVICE_BYTES:
        raise ContractError(f"{MAX_SERVICE_BYTES} バイト以下の通常ファイルにしてください")
    try:
        with open(path, "rb") as handle:
            return parse_service(handle.read(MAX_SERVICE_BYTES + 1))
    except OSError:
        raise ContractError("読めません") from None


def declaration_findings(app_dir: str | os.PathLike[str], route: Route | bool, written: Iterable[str] = ()) -> list[str]:
    """What is wrong with the declaration of one generated change ([] = nothing).

    `route`: what the issue selected (read_route; a bare True/False means the
    API with no named procedures / no API). `written`: the paths this change
    wrote (repository-relative). A static page can therefore never stand in for
    a requested API, a declaration cannot offer fewer or other procedures than
    the request names, a generated app defines its own workflows (version 2:
    a bare list of procedure ids is not enough), and an app cannot switch the
    API on itself."""
    route = route if isinstance(route, Route) else Route(bool(route))
    try:
        config = read_service(app_dir)
    except ContractError as error:
        return [f"[service-contract] {SERVICE_PATH}: {error}"]
    if route and config is None:
        return [f"[service-contract] {SERVICE_PATH}: この Issue は行政手続き API（{API_CAPABILITY}）を選択していますが、"
                "宣言ファイルがありません。静的な画面だけでは要求を満たしません"]
    if route and config is not None and config["version"] != SERVICE_VERSION:
        return [f"[service-contract] {SERVICE_PATH}: 宣言は version {SERVICE_VERSION}（手続きごとの workflows つき）で書いてください。"
                "手続きの ID を並べただけの宣言では、このアプリの手続きの内容を定義したことになりません"]
    if route and config is not None and route.procedures is not None and set(config["procedures"]) != set(route.procedures):
        return [f"[service-contract] {SERVICE_PATH}: 宣言の procedures が、Issue の求める手続き"
                f"（{', '.join(route.procedures)}）と一致しません"]
    if not route and SERVICE_PATH in set(written):
        return [f"[service-contract] {SERVICE_PATH}: この Issue は行政手続き API（{API_CAPABILITY}）を選択していないため、"
                "宣言ファイルを作成・変更できません"]
    return []


def _limits_text() -> str:
    """The runtime's limits per procedure, as fixed text (from gov_api/contract.py, never from an issue)."""
    lines = []
    for procedure in KNOWN_PROCEDURES:
        limits = WORKFLOW_LIMITS[procedure]
        fields = "、".join(f'"{field}"（"{scope}" が reuse に必要）' for field, scope in limits["persist"].items())
        scopes = "、".join(f'"{scope}"' for scope in limits["reuse"])
        lines.append(f'  - "{procedure}": reuse に書ける範囲は {scopes}。persist に書ける項目は {fields}。')
    return "\n".join(lines)


# Trusted, fixed text for the model (never built from issue text).
API_RULES = f"""\
この Issue は行政手続き API（capability `{API_CAPABILITY}`）を選択しています。
- `{SERVICE_PATH}` を必ず `files` に含める。キーは "version"（値は整数の {SERVICE_VERSION}）、"procedures"、"workflows" の 3 つだけの JSON にする。
- `procedures` には、Issue が求める手続きの ID を 1 つ以上、重複なく書く。使える ID は "move-in"（転入）と "childbirth"（出産）だけ。
- `workflows` には、`procedures` に書いた ID ごとに 1 つ、"title"・"reuse"・"persist" の 3 つのキーだけのオブジェクトを書く。これがこのアプリの手続きの定義で、API はこのとおりに動く。
  - "title": この手続きにアプリが付ける短い名前（1〜{MAX_TITLE_CHARS} 文字。英字・ひらがな・カタカナ・漢字・半角スペース・ハイフン・丸括弧だけ。数字やほかの記号は使えない）。Issue の内容に合った名前にする。
  - "reuse": この手続きで再利用する住民情報の範囲の配列。"{MANDATORY_SCOPE}" は必ず含める。
  - "persist": 受理された申請が次の手続きのために保存する項目の配列（保存しないなら空の配列）。
- 手続きごとに書ける範囲と項目（これ以外は書けない）:
{_limits_text()}
- "reuse" と "persist" は Issue が求める再利用と保存の内容に合わせて決める。求められている再利用・保存を省かない。求められていない範囲や項目を足さない。
- 画面（HTML）に書く手続きの名前、再利用する情報、保存する情報は、この宣言と一致させる。
- JSON は素直に書く（同じキーを繰り返さない、`\\u` などのエスケープを使わない）。ほかのキー、URL、トークン、設定値は書かない。API の実装・通信コード・接続先は app/ に書かない（審査済みの共通実装が配備時に提供する）。
- 宣言できない要求（上の ID・範囲・項目にないものなど）は、近いもので代用せず `criteria` の `how` に満たせないと書く。
"""
NO_API_RULES = f"""\
- `{SERVICE_PATH}` は作成も変更もしない（行政手続き API は、Issue が capability として選択したときだけ宣言できる）。
"""


def route_rules(route: Route | bool) -> str:
    """The rule block for one issue. Built only from fixed text and the enumerated procedure ids."""
    if not route:
        return NO_API_RULES
    procedures = route.procedures if isinstance(route, Route) else None
    if procedures is None:
        return API_RULES
    exact = "、".join(f'"{p}"' for p in procedures)
    return API_RULES + f"- この Issue が求める手続きは {exact} です。`procedures` にはちょうどこの ID を書く（増やさない・減らさない）。\n"
