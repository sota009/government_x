"""Observed behaviour: what the trusted runtime records when it runs with an app's declaration.

    observe(config)  ->  Observation

`config` is the parsed app/service.json (data, already validated by gov_api/contract.py). The code
that runs is this checkout's own: gov_api/worker.mjs on a fresh SQLite file (gov_api/local/serve.mjs),
driven by gov_api/smoke.mjs over loopback. Afterwards the rows the runtime itself wrote are read
from the database. Nothing a model wrote is executed, and nothing a model wrote is a record.

An observation that cannot be made (no Node.js, the runtime does not start, its smoke test fails)
raises ObservationFailed. It is never replaced by an assumed result.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from .selection import REPO

GOV_API = REPO / "gov_api"
TIMEOUT = 120
CONFIRM_ARGUMENT = "resident_confirmed"  # the argument by which the runtime demands the resident's confirmation
_ENV_PASS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT")


class ObservationFailed(RuntimeError):
    """The runtime could not be run or did not pass its own smoke test."""


@dataclass(frozen=True)
class Observation:
    release: str  # the RELEASE_SHA the runtime was started with: a fingerprint of the declaration
    procedures: tuple[dict[str, Any], ...]  # as list_procedures answered: procedure_id, purpose, scopes a consent may cover
    tools: tuple[dict[str, Any], ...]  # as tools/list answered: name, read_only, confirms (asks resident_confirmed)
    audit: tuple[dict[str, Any], ...]  # rows of audit_events, in the order the runtime wrote them
    consents: tuple[dict[str, Any], ...]  # rows of consents
    smoke: dict[str, Any] = field(default_factory=dict)  # the SMOKE_RESULT line


def _env(home: str, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k in _ENV_PASS}
    env.update(HOME=home, PYTHON=sys.executable, **extra)
    return env


def _rpc(url: str, token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    request = urllib.request.Request(url + "/mcp", method="POST", data=json.dumps(message).encode(), headers={
        "content-type": "application/json", "authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback only, never through a proxy
    try:
        with opener.open(request, timeout=30) as response:
            reply = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        error.close()
        raise ObservationFailed(f"ランタイムが {method} を HTTP {error.code} で拒否しました（宣言を受け付けていません）") from None
    if not isinstance(reply, dict) or "result" not in reply:
        raise ObservationFailed(f"ランタイムが {method} に答えませんでした")
    return reply["result"]


def _rows(db: str, table: str, columns: tuple[str, ...], order: str) -> tuple[dict[str, Any], ...]:
    conn = sqlite3.connect(db)
    try:
        cursor = conn.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}")
        return tuple(dict(zip(columns, row)) for row in cursor)
    finally:
        conn.close()


def _observe(text: str) -> Observation:
    node = shutil.which("node")
    if not node:
        raise ObservationFailed("Node.js（node コマンド）が見つからないため、行政手続き API のランタイムを実行できません")
    release = hashlib.sha1(text.encode("utf-8")).hexdigest()
    tokens = {"GOV_DEMO_AGENT_TOKEN_A": secrets.token_urlsafe(48), "GOV_DEMO_AGENT_TOKEN_B": secrets.token_urlsafe(48)}
    with tempfile.TemporaryDirectory(prefix="gov-gate-runtime-") as tmp:
        db = os.path.join(tmp, "gov.sqlite")
        env = _env(tmp, SERVICE_CONFIG=text, RELEASE_SHA=release, **tokens)
        server = subprocess.Popen([node, str(GOV_API / "local" / "serve.mjs"), "--db", db], cwd=tmp, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert server.stdout is not None and server.stderr is not None
            line = server.stdout.readline()
            if not line:
                raise ObservationFailed("行政手続き API のランタイムが起動しませんでした: " + server.stderr.read()[-300:])
            url = f"http://127.0.0.1:{int(json.loads(line)['listening'])}"
            token = tokens["GOV_DEMO_AGENT_TOKEN_A"]
            tools = tuple(
                {"name": str(t["name"]), "read_only": bool((t.get("annotations") or {}).get("readOnlyHint")),
                 "confirms": CONFIRM_ARGUMENT in ((t.get("inputSchema") or {}).get("properties") or {})}
                for t in _rpc(url, token, "tools/list")["tools"])
            listed = _rpc(url, token, "tools/call", {"name": "list_procedures", "arguments": {}})
            procedures = tuple(
                {"procedure_id": str(p["procedure_id"]), "purpose": str(p["consent"]["purpose"]),
                 "scopes": [str(s) for s in (*p["consent"]["required_scopes"], *(p["consent"].get("optional_scopes") or ()))]}
                for p in listed["structuredContent"]["procedures"])
            smoke = subprocess.run([node, str(GOV_API / "smoke.mjs")], cwd=tmp, env=dict(env, GOV_API_URL=url),
                                   capture_output=True, text=True, timeout=TIMEOUT)
        except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            raise ObservationFailed(f"行政手続き API のランタイムを観測できませんでした: {type(exc).__name__}") from None
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
            for stream in (server.stdout, server.stderr):
                if stream is not None:
                    stream.close()
        result: dict[str, Any] = {}
        for out_line in smoke.stdout.splitlines():
            if out_line.startswith("SMOKE_RESULT "):
                try:
                    result = json.loads(out_line[len("SMOKE_RESULT "):])
                except ValueError:
                    result = {}
        if smoke.returncode != 0 or result.get("ok") is not True:
            raise ObservationFailed("この宣言で起動したランタイムが、自身のスモークテスト（gov_api/smoke.mjs）に合格しませんでした: "
                                    + (smoke.stdout.strip().splitlines() or [""])[-1][:200])
        audit = _rows(db, "audit_events", ("id", "persona_id", "event", "tool", "procedure_id", "purpose", "ref",
                                           "human_confirmation", "at"), "id")
        consents = _rows(db, "consents", ("consent_id", "procedure_id", "purpose", "scopes", "granted_at", "revoked_at"),
                         "granted_at")
    if not audit:
        raise ObservationFailed("ランタイムは監査記録を 1 件も書きませんでした")
    return Observation(release, procedures, tools, audit, consents, result)


_cached = lru_cache(maxsize=8)(_observe)


def observe(config: dict[str, Any]) -> Observation:
    """Run the trusted runtime with this declaration and return what it recorded (cached per declaration
    within one process: the runtime's behaviour depends on nothing else of the candidate)."""
    return _cached(json.dumps(config, ensure_ascii=False, separators=(",", ":")))


def events(observation: Observation, manifest: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(audit events, all events) in the pack's event shape, from the observed rows.

    The mapping adds nothing the runtime did not record. One audit row is one tool call: it becomes
    the audit event itself, an `agent_tool_call` and, when the row says the resident confirmed, the
    `human_confirmation` of that call. `writes` of a call is the runtime's own statement that the tool
    demands the resident's confirmation; `scopes` are the scopes of the consent the call worked on.
    A consent is named by the id the manifest gives the same purpose, so the gates compare what the
    manifest declares with the purpose and scopes the runtime really used."""
    declared = {c.get("purpose"): str(c.get("id")) for c in manifest.get("consents") or []
                if isinstance(c, dict) and c.get("id") and c.get("purpose")}
    scopes = {c["consent_id"]: json.loads(c["scopes"]) for c in observation.consents}
    confirms = {t["name"]: bool(t["confirms"]) for t in observation.tools}
    audit, everything = [], []
    for row in observation.audit:
        base = {"ts": row["at"], "actor": row["persona_id"], "event": row["event"], "case_id": row["ref"],
                "result": "recorded", "tool": row["tool"], "procedure": row["procedure_id"], "purpose": row["purpose"]}
        if row["event"] in ("consent_granted", "consent_revoked", "data_used"):
            base["consent_id"] = declared.get(row["purpose"], f"purpose:{row['purpose']}")  # undeclared: a stable name
        if row["event"] == "data_used":
            base["fields"] = scopes.get(row["ref"], [])
        call_id = f"audit-{row['id']}"
        call = {"ts": row["at"], "actor": row["persona_id"], "event": "agent_tool_call", "case_id": row["ref"],
                "result": "recorded", "tool": row["tool"], "call_id": call_id,
                "writes": confirms.get(row["tool"], True), "scopes": scopes.get(row["ref"], [])}
        audit.append(base)
        everything += [base, call]
        if row["human_confirmation"]:
            everything.append(dict(call, event="human_confirmation"))
    return audit, everything


def offered(procedures: Any = None) -> Observation:
    """What the runtime offers for these procedure ids (all known ones when not named), each with its whole
    reviewed envelope (a version 1 declaration): the limits a prompt can state before an app exists."""
    from gov_api.contract import CONTRACT_VERSION, PROCEDURE_IDS

    wanted = [p for p in PROCEDURE_IDS if not procedures or p in procedures]
    return observe({"version": CONTRACT_VERSION, "procedures": wanted})


__all__ = ["CONFIRM_ARGUMENT", "Observation", "ObservationFailed", "events", "observe", "offered"]
