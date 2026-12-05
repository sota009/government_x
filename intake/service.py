"""受付の本体: 要求 → 整形（Claude Code）→ 確認 → GitHub Issue 作成。

重複防止:
- 要求の識別子は「作成先 + 正規化した要求文」のハッシュ。同じ要求は同じ識別子になる。
- 識別子ごとのロックの中で状態を見てから動くので、並行送信でも整形・作成は1回だけ。
- Issue 本文に識別子のマーカーを入れる。作成の結果が分からないまま失敗した場合
  （タイムアウトなど）は、次の試行でまず GitHub 側を、最初の試行以降の Issue を
  最後のページまで辿ってマーカーで探し、あればそれを使う。確認しきれなければ作成しない。
"""
from __future__ import annotations

import threading
import time
from typing import Protocol

from .capabilities import (
    append_capabilities_to_body,
    capabilities_digest,
    capability_index,
    catalog_for_client,
    load_catalog,
    normalize_capability_ids,
)
from .errors import IntakeError
from .formatter import Formatted, marker_for, render_issue_body
from .github_client import IssueRef
from .lang import EN, JA, localized, request_language
from .routing import API_CAPABILITY, read_evidence, refuse_early, resolve
from .safety import (
    MAX_REQUEST_CHARS,
    MIN_REQUEST_CHARS,
    find_secret_kinds,
    normalize_request,
    request_id_for,
)
from .store import Store, is_request_id


class FormatterLike(Protocol):
    def format(self, request_text: str) -> Formatted: ...


class IssueClientLike(Protocol):
    def create_issue(self, title: str, body: str) -> IssueRef: ...
    def find_issue_by_marker(self, marker: str, since_epoch: float): ...


class IntakeService:
    def __init__(self, formatter: FormatterLike, issue_client: IssueClientLike, store: Store, scope: str,
                 max_parallel_agents: int = 2):
        self._formatter = formatter
        self._client = issue_client
        self._store = store
        self._scope = scope  # 作成先を表す文字列（識別子の一部になる。ブラウザへは返さない）
        self._agent_slots = threading.BoundedSemaphore(max_parallel_agents)

    def catalog(self) -> dict:
        return catalog_for_client(load_catalog())

    # --- 1. 整形 -----------------------------------------------------------
    def prepare(self, text: object, public_ok: object, capabilities: object = None) -> dict:
        """英語の要求（intake.lang）には、断りの文面も仕様も英語で返す。日本語の要求は従来どおり。"""
        lang = request_language(text) if isinstance(text, str) else JA
        try:
            return self._prepare(text, public_ok, capabilities, lang)
        except IntakeError as exc:
            raise localized(exc, lang) from exc

    def _prepare(self, text: object, public_ok: object, capabilities: object, lang: str) -> dict:
        if public_ok is not True:
            raise IntakeError("not_public", "公開してよい内容であることを確認し、チェックを入れてください。")
        if not isinstance(text, str):
            raise IntakeError("bad_request", "開発要求を入力してください。")
        normalized = normalize_request(text)
        if len(normalized) < MIN_REQUEST_CHARS:
            raise IntakeError("too_short", f"開発要求は{MIN_REQUEST_CHARS}文字以上で入力してください。")
        if len(normalized) > MAX_REQUEST_CHARS:
            raise IntakeError("too_long", f"開発要求は{MAX_REQUEST_CHARS}文字以内で入力してください。")
        kinds = find_secret_kinds(normalized)
        if kinds:
            raise IntakeError(
                "secret_detected",
                "資格情報らしき文字列（" + "・".join(kinds) + "）が含まれているため受け付けません。"
                "公開可能な開発要求だけを入力してください。",
            )
        catalog = load_catalog()
        cap_ids = normalize_capability_ids(capabilities, catalog)
        cap_key = capabilities_digest(cap_ids)
        # 識別子は従来どおり「要求文 + 投稿者が選んだ機能」。文章から足す機能は整形の結果なので含めない。
        request_id = request_id_for(self._scope, normalized, cap_key)
        evidence = read_evidence(normalized)
        if API_CAPABILITY not in cap_ids:
            refuse_early(evidence)  # 原文だけで断ると決まる要求は、整形係を呼ばない
        with self._store.lock(request_id):
            record = self._store.get(request_id)
            reused = record is not None
            if record is None:
                with self._agent_slots:
                    formatted = self._format(normalized, cap_ids)
                # 文章だけの要求の振り分け。確定できない API の要求はここで断り、何も保存しない。
                added, procedures = resolve(evidence, formatted.agent_api, cap_ids)
                if added and not set(added) <= set(capability_index(catalog)):
                    raise IntakeError("catalog_bad", "Capability catalog is missing or invalid.", 503)
                record = {
                    "status": "formatted",
                    "formatted": formatted.to_dict(),
                    "capabilities": [*cap_ids, *added],
                }
                if procedures:
                    record["procedures"] = list(procedures)
                if lang == EN:  # 無い記録は日本語（この項目ができる前の記録を含む）
                    record["lang"] = EN
                self._store.put(request_id, record)
        return self._view(request_id, record, reused, catalog)

    def _format(self, normalized: str, cap_ids: tuple[str, ...]) -> Formatted:
        """整形する。行政機能が選ばれた要求では、行政パックの仕様化の規則（gov_gate）を整形係に渡す。"""
        with_rules = getattr(self._formatter, "format_with_rules", None)
        if not cap_ids or with_rules is None:
            return self._formatter.format(normalized)
        from gov_gate import hooks as gov_hooks  # 行政機能を選んだ要求だけが行政パックを読む

        try:
            rules = gov_hooks.spec_rules(cap_ids)
        except Exception as exc:  # 規則なしでは整形しない
            raise IntakeError("gov_pack_unavailable", "行政機能の規則を読み込めませんでした。", 503, str(exc)) from exc
        return with_rules(normalized, rules)

    # --- 1回の送信で Issue まで（通常運転） -----------------------------------
    def submit(self, text: object, public_ok: object, capabilities: object = None) -> dict:
        """整形と Issue 作成を続けて行う。公開可の確認・資格情報の検査・重複防止は
        prepare / create と同じものを通る（下書きを確かめたいときは prepare だけを使う）。"""
        view = self.prepare(text, public_ok, capabilities)
        return view if view["issue"] else self.create(view["request_id"])

    # --- 2. Issue 作成 -----------------------------------------------------
    def create(self, request_id: object) -> dict:
        if not isinstance(request_id, str) or not is_request_id(request_id):
            raise IntakeError("bad_request", "受付番号が正しくありません。もう一度整形からやり直してください。")
        with self._store.lock(request_id):
            record = self._store.get(request_id)
            if record is None:
                raise IntakeError("unknown_request", "この要求はまだ整形されていません。整形からやり直してください。", 404)
            if record["status"] == "created":
                return self._view(request_id, record, reused=True)
            formatted = Formatted.from_dict(record["formatted"])
            catalog = load_catalog()
            body = self._issue_body(formatted, request_id, record, catalog)
            marker = marker_for(request_id)
            issue = None
            if record["status"] == "creating":
                # 前回の試行の結果が分からない。先に GitHub 側を確認して二重作成を避ける。
                # 確認できなければ例外になり、作成には進まない。
                issue = self._client.find_issue_by_marker(marker, record["creating_since"])
            recovered = issue is not None
            if issue is None:
                # 最初の試行の時刻を残す（後の確認はこの時刻以降の Issue を全部見る）。
                record = dict(record, status="creating", creating_since=record.get("creating_since") or time.time())
                self._store.put(request_id, record)
                # 本文はサーバに保存した整形結果から組み立てる（ブラウザから本文は受け取らない）。
                issue = self._client.create_issue(formatted.title, body)
            record = dict(record, status="created", issue=issue.to_dict())
            self._store.put(request_id, record)
        catalog = load_catalog()
        return self._view(request_id, record, reused=recovered, catalog=catalog)

    def _issue_body(self, formatted: Formatted, request_id: str, record: dict, catalog: dict) -> str:
        cap_ids = tuple(record.get("capabilities") or ())
        procedures = tuple(record.get("procedures") or ())
        lang = EN if record.get("lang") == EN else JA
        return append_capabilities_to_body(render_issue_body(formatted, request_id, lang), cap_ids, catalog,
                                           procedures, lang)

    def _view(self, request_id: str, record: dict, reused: bool, catalog: dict | None = None) -> dict:
        formatted = Formatted.from_dict(record["formatted"])
        catalog = catalog or load_catalog()
        cap_ids = list(record.get("capabilities") or [])
        view = {
            "request_id": request_id,
            "status": "created" if record["status"] == "created" else "formatted",
            "duplicate": reused,
            "title": formatted.title,
            "sections": {"goal": list(formatted.goal), "spec": list(formatted.spec), "done": list(formatted.done)},
            "capabilities": cap_ids,
            "lang": EN if record.get("lang") == EN else JA,
            "body": self._issue_body(formatted, request_id, record, catalog),
            "issue": None,
        }
        if record["status"] == "created":
            view["issue"] = IssueRef.from_dict(record["issue"]).to_dict()
        return view
