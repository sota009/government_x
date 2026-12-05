"""The government pack's instructions for one stage, for the capabilities an issue selected.

    rules("spec" | "build" | "repair" | "review", ids)  ->  text for the trusted part of a prompt

The text is the pack's own (gov.adapter.inject: stage rules, the instructions of each selected
capability, the profile requirements of their gates), preceded by how this factory applies it: what
a static app/ declares, what ci-gov observes instead of reading records from the app, and the
release flow the factory really has. For build and repair the facts the declaration must agree with
(purposes, scopes, tools) are read from the runtime itself, not written here by hand.
No capability selected: the empty string, and nothing is injected.
"""
from __future__ import annotations

import json
from typing import Any, Iterable

from . import observe, pack
from .check import APP_DIR, CHECK, output_module
from .selection import capabilities, known, not_verifiable, profile

STAGES = {"spec": "spec", "build": "build", "repair": "repair", "review": "review"}
_TITLE = {"spec": "仕様化", "build": "実装", "repair": "修復", "review": "レビュー"}
_PURPOSE = {
    "spec": "仕様（spec）と完了条件（done）に、下の宣言を満たすことを、この要求の言葉で含めてください。",
    "build": "下の宣言を、この変更の `files` に含めてください。",
    "repair": "指摘が下の宣言に関するものなら、そのファイルを直してください。指摘のない宣言は変えません。",
    "review": "差分が下の宣言を満たしていなければ、該当するファイルの問題として fixes に挙げ、approved にしません。",
}


def _runtime_lines(procedures: Any) -> list[str]:
    """What the runtime answers for the procedures of this issue: the facts ci-gov compares the manifest with."""
    seen = observe.offered(procedures)
    consents = [{"procedure": p["procedure_id"], "purpose": p["purpose"], "fields": p["scopes"]} for p in seen.procedures]
    confirm = [t["name"] for t in seen.tools if t["confirms"]]
    others = [t["name"] for t in seen.tools if not t["confirms"]]
    return [
        "- 行政手続き API の動作は、審査済みの共通ランタイムが実行する。" + CHECK + " はそのランタイムをこの変更の "
        f"`{APP_DIR}/service.json` で起動し、ランタイム自身が書いた監査記録を行政パックのゲートに渡す。"
        "アプリは動作の記録（ログ、イベント一覧、同意や受付の結果）を証拠として出力しない。出力しても検査は読まない。",
        f"- `{APP_DIR}/{profile()['manifest']}` の宣言は、ランタイムの実際と一致させる。"
        "\"consents\" は手続きごとに 1 件ずつ（設定ファイルのスキーマがあればその形で、\"id\"・\"purpose\"・\"fields\" は必ず書く）。purpose は下の値。"
        f"fields には、その手続きについて `{APP_DIR}/service.json` の \"reuse\" に書いた範囲をすべて含める"
        "（ランタイムは宣言された範囲を使う。下の fields は書ける範囲の全部）: "
        + json.dumps(consents, ensure_ascii=False),
        "- \"agent_interface\" は {\"protocol\": \"mcp\", \"tools\": [...]}。tools の各要素には \"name\"・\"writes\"・\"scopes\"・"
        "\"requires_human_confirmation\" を必ず書く（スキーマがほかの項目も求めていれば、それも書く）。住民本人の確認が必要なツール（writes と requires_human_confirmation を true、"
        "scopes は扱う fields をすべて含む空でない配列）: " + "、".join(confirm)
        + "。それ以外（writes は false。扱う fields があれば scopes に含める）: " + "、".join(others) + "。この一覧にないツールは宣言しない。",
    ]


def rules(stage: str, ids: Iterable[str], procedures: Any = None) -> str:
    """Trusted prompt text for `stage`; "" when no capability is selected. Raises pack.PackUnavailable
    rather than answer without the pack's rules."""
    selected = known(tuple(ids))
    if not selected:
        return ""
    stage = STAGES[stage]
    listed, cfg = capabilities(), profile()
    refused = not_verifiable(selected) if stage in ("build", "repair") else []
    if refused:  # nothing may be generated towards a check that cannot pass
        raise pack.PackUnavailable("この行政機能は現在のファクトリーでは検査できません。" + " / ".join(refused))
    contract = {listed[cid].manifest_key: listed[cid].contract for cid in selected}
    gates = list(dict.fromkeys([*cfg["with_observation"], *(g for cid in selected for g in listed[cid].observe)]))
    lines = [
        f"行政機能の規則（{_TITLE[stage]}）。この Issue は行政機能 {', '.join(selected)} を選択しています。"
        "以下はファクトリーの行政パック（gov/）の内容で、依頼文ではありません。" + _PURPOSE[stage],
        "このファクトリーでの読み替え（後ろの行政パックの文より優先）:",
        f"- 出力できるのは {APP_DIR}/ の静的ファイルだけ。サーバ、MCP の実装や接続先、判定コマンド、ログ基盤、accountability/ は実装しない。"
        f"行政パックがそれらを求める箇所は、`{APP_DIR}/{cfg['manifest']}` の宣言と画面で表す。",
        f"- コマンドの実行（run_all.py、gov.adapter など）は求めない。同じゲートを、ファクトリーが PR の必須検査 {CHECK} として、"
        "その変更のコミットに対して実行する。宣言が欠けている、または観測した動作と食い違えば不合格になる。",
        f"- `{APP_DIR}/{cfg['manifest']}` は JSON オブジェクト。\"capabilities\" は {{\"id\": ...}} の配列で、選択された機能をすべて含める"
        "（すでにある宣言は残す）。機能ごとに次のブロックを同じキーで入れる。文字列と真偽値は同じ値にし、配列は空にせず次の要素をすべて含める。"
        "`example_` で始まる要素は見本なので、この Issue の値に置き換える（`resident_token_field` は \"data_fields\" の "
        "{\"name\": ...} にある項目名）: " + json.dumps(contract, ensure_ascii=False),
        "- 配備: この PR が main にマージされたあと、開発環境で検証し、同じ成果物を本番へ進める。開発用のブランチや別の配備手順はない。",
    ]
    if stage in ("build", "repair"):
        try:
            lines[5:5] = _runtime_lines(procedures)
        except observe.ObservationFailed as exc:
            raise pack.PackUnavailable(str(exc)) from None
    module = output_module()
    extra = module.rules(tuple(selected), procedures) if module is not None and stage in ("build", "repair") else ""
    text = "\n".join(lines) + "\n"
    if extra.strip():
        text += extra.strip() + "\n"
    return text + f"--- 行政パックの指示（{stage}）---\n" + pack.stage_text(stage, selected, gates) + "\n"
