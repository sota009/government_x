"""ci-gov: the government pack on the app/ of one tree.

    python3 -m ci.checks gov [--root DIR]

Two things are checked, and they are kept apart.

  Declarations (read)   app/gov-manifest.json: "capabilities": [{"id": ...}] lists catalog ids. Every
                        id the issue selected must be listed, and every listed id is checked against
                        the pack's manifest-contract.json and the pack's own manifest rules.
  Behaviour (observed)  the gates of the pack that judge behaviour (gov_gate/profile.json: which gate
                        for which capability) read records. Those records are never files of the
                        candidate: gov_gate.observe runs the factory's own runtime (gov_api/) with the
                        app's declaration app/service.json and its smoke test, and the gates read the
                        audit rows that runtime wrote, next to the manifest.

A capability whose behaviour cannot be observed (no runtime in this factory records it, or the app
declares no app/service.json) is a finding "not-observed", never a pass. An observation that cannot
be made (no Node.js, the runtime fails) is a finding too. An app without a manifest and an issue
without a selection have nothing to check, and that is said in a note.

No file of the candidate is executed and no URL other than the loopback runtime is opened.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ci.common import Finding

from . import observe, pack
from .selection import Capability, SelectionError, capabilities, not_observable, profile, selected_ids

CHECK = "ci-gov"
APP_DIR = "app"
ISSUE_BODY_ENV = "GOVGATE_ISSUE_BODY_FILE"  # CI: file holding the body of the issue this pull request implements
REPORT_ENV = "GOVGATE_REPORT"  # CI: where to write the gate results as JSON (uploaded as an artifact)
MAX_BYTES = 400_000
_PLACEHOLDER = "example_"


@dataclass
class Outcome:
    findings: list[Finding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    selected: list[str] | None = None
    declared: list[str] = field(default_factory=list)
    gates: list[dict[str, Any]] = field(default_factory=list)  # the pack's rows: {gate, status, findings}
    observation: dict[str, Any] | None = None  # what the runtime recorded, when it was run

    def fail(self, rule: str, message: str, path: str = "") -> None:
        self.findings.append(Finding(CHECK, rule, message, path))


def _site(name: str) -> str:
    return f"{APP_DIR}/{name}"


def _read_json(path: Path) -> tuple[Any, str]:
    """(document, problem). Absent file: (None, ""). Only a regular UTF-8 JSON file of bounded size is read."""
    try:
        info = os.lstat(path)
    except OSError:
        return None, ""
    if not stat.S_ISREG(info.st_mode):
        return None, "通常のファイルではありません"
    if info.st_size > MAX_BYTES:
        return None, f"大きすぎます（上限 {MAX_BYTES} バイト）"
    try:
        return json.loads(path.read_bytes().decode("utf-8")), ""
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return None, f"JSON として読めません: {type(exc).__name__}"


def _declared(manifest: dict[str, Any], out: Outcome) -> list[str]:
    raw = manifest.get("capabilities")
    if raw is None:
        return []
    ids: list[str] = []
    if not isinstance(raw, list):
        out.fail("capabilities", '"capabilities" は {"id": ...} の配列にしてください', _site(profile()["manifest"]))
        return ids
    for item in raw:
        cid = item.get("id") if isinstance(item, dict) else item
        if not isinstance(cid, str) or cid not in capabilities():
            out.fail("capabilities", f'"capabilities" にカタログにない機能があります: {str(cid)[:60]}',
                     _site(profile()["manifest"]))
        elif cid not in ids:
            ids.append(cid)
    return ids


def contract_findings(cap: Capability, manifest: dict[str, Any]) -> list[str]:
    """Where the manifest block of one capability differs from the pack's manifest-contract.json."""
    key = cap.manifest_key
    block = manifest.get(key)
    if not isinstance(block, dict):
        return [f'機能 {cap.id} のブロック "{key}" がありません']
    free = set(profile()["free_scalars"])
    out = []
    for name, want in cap.contract.items():
        got = block.get(name)
        if isinstance(want, list):
            required = [x for x in want if not str(x).startswith(_PLACEHOLDER)]
            if not isinstance(got, list) or not got or not all(isinstance(x, str) and x.strip() for x in got):
                out.append(f'"{key}.{name}" は空でない文字列の配列にしてください')
                continue
            missing = [x for x in required if x not in got]
            if missing:
                out.append(f'"{key}.{name}" に契約の要素がありません: {", ".join(missing)}')
            left = [x for x in got if x.startswith(_PLACEHOLDER)]
            if left:
                out.append(f'"{key}.{name}" に見本の値が残っています: {", ".join(left[:3])}')
        elif f"{key}.{name}" in free:
            if not isinstance(got, str) or not got.strip():
                out.append(f'"{key}.{name}" は空でない文字列にしてください')
        elif type(got) is not type(want) or got != want:
            out.append(f'"{key}.{name}" は契約の値 {json.dumps(want, ensure_ascii=False)} にしてください')
    return out


class _Unreadable(Exception):
    """app/service.json is there and is not a valid declaration (the finding is already recorded)."""


def _service(app: Path, out: Outcome) -> dict[str, Any] | None:
    """The app's API declaration (app/service.json); None when the app has none."""
    from runner.service_contract import SERVICE_PATH, ContractError, read_service

    try:
        return read_service(app)
    except ContractError as exc:
        out.fail("observation", f"宣言を読めないため、動作を観測できません: {exc}", SERVICE_PATH)
        raise _Unreadable from None


def tool_findings(manifest: dict[str, Any], seen: observe.Observation) -> list[str]:
    """Where the manifest's agent_interface.tools say something else than the runtime's own tool list."""
    raw = (manifest.get("agent_interface") or {}).get("tools") if isinstance(manifest.get("agent_interface"), dict) else None
    declared = {str(t.get("name")): t for t in raw or [] if isinstance(t, dict)}
    real = {t["name"]: t for t in seen.tools}
    out = [f'"agent_interface.tools" の {name} は、ランタイムが提供するツールではありません'
           for name in declared if name not in real]
    for name, tool in real.items():
        if tool["confirms"] and not (declared.get(name) or {}).get("writes"):
            out.append(f'"agent_interface.tools" に {name} を "writes": true で宣言してください'
                       "（ランタイムはこのツールに住民本人の確認を要求します）")
        elif tool["read_only"] and (declared.get(name) or {}).get("writes"):
            out.append(f'"agent_interface.tools" の {name} は "writes": false にしてください（ランタイムでは読み取り専用です）')
    return out


def _observed(app: Path, manifest: dict[str, Any], caps: list[Capability], out: Outcome) -> None:
    """Run the behaviour gates of `caps` on what the runtime records for this app's declaration."""
    mpath = _site(profile()["manifest"])
    judged = [cap for cap in caps if cap.observe]
    if not judged:
        return
    try:
        config = _service(app, out)
    except _Unreadable:
        return
    sources = profile()["sources"]
    available = {name for name, src in sources.items()
                 if config is not None and src["capability"] in {cap.id for cap in caps}}
    gates: list[str] = []
    for cap in judged:
        reason = not_observable(cap, available)
        if reason:
            out.fail("not-observed", "未観測: " + reason, mpath)
        else:
            gates += cap.observe
    if not gates or config is None:
        return
    gates = list(dict.fromkeys([*profile()["with_observation"], *gates]))
    try:
        seen = observe.observe(config)
    except observe.ObservationFailed as exc:
        out.fail("observation", str(exc), _site("service.json"))
        return
    audit, everything = observe.events(seen, manifest)
    for message in tool_findings(manifest, seen):
        out.fail("tools", message, mpath)
    with tempfile.TemporaryDirectory(prefix="gov-gate-target-") as tmp:
        target = Path(tmp)
        (target / "gov-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (target / "logs").mkdir()
        (target / "logs" / "events.jsonl").write_text(_jsonl(everything), encoding="utf-8")
        (target / "audit.jsonl").write_text(_jsonl(audit), encoding="utf-8")
        out.gates = pack.run_gates(target, gates)
        found = set()
        for row in out.gates:
            for f in row.get("findings") or []:
                rel = f["path"] = Path(str(f.get("path") or "")).name  # the copy's name, not a temporary path
                lines = everything if rel == "events.jsonl" else audit if rel == "audit.jsonl" else None
                n = int(f.get("line") or 0)
                prefix = ""
                if lines is not None and 0 < n <= len(lines):
                    prefix = f"ランタイムの記録（{lines[n - 1]['event']}, tool={lines[n - 1]['tool']}）: "
                item = (f"{row['gate']}-{f.get('kind')}", prefix + str(f.get("detail") or ""), mpath)
                if item not in found:
                    found.add(item)
                    out.fail(*item)
    out.observation = {
        "source": "gov_api", "declaration": config, "runtime_release": seen.release, "smoke": seen.smoke,
        "procedures": list(seen.procedures), "tools": list(seen.tools),
        "audit_events": [{k: row[k] for k in ("id", "event", "tool", "procedure_id", "purpose", "human_confirmation", "at")}
                         for row in seen.audit],
    }
    out.notes.append(f"観測: このチェックアウトの gov_api/ を {_site('service.json')} の宣言で起動し、スモークテストが書いた監査記録 "
                     f"{len(seen.audit)} 件をゲートに渡しました（画面の操作そのものは観測していません）")
    out.notes.append("行政パックのゲート: " + " ".join(f"{row['gate']}={row['status']}" for row in out.gates))


def _jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows)


def check_app(app_dir: str | Path, selected: tuple[str, ...] | None = None) -> Outcome:
    """Check the app/ directory of a candidate. `selected`: the capability ids of the issue it implements,
    or None when no issue is known (then only what the manifest declares is checked)."""
    app = Path(app_dir)
    out = Outcome(selected=None if selected is None else list(selected))
    mname = profile()["manifest"]
    manifest, problem = _read_json(app / mname)
    if problem or (manifest is not None and not isinstance(manifest, dict)):
        out.fail("manifest", problem or "JSON オブジェクトにしてください", _site(mname))
        return out
    if manifest is None:
        if selected:
            out.fail("manifest", "選択された行政機能（" + ", ".join(selected) + f"）を宣言する {_site(mname)} がありません",
                     _site(mname))
        else:
            out.notes.append(f"行政機能の選択も {_site(mname)} もありません。検査する行政機能はありません")
        return out

    out.declared = _declared(manifest, out)
    for cid in selected or ():
        if cid not in out.declared:
            out.fail("capabilities", f'選択された機能 {cid} が "capabilities" に宣言されていません', _site(mname))
    listed = capabilities()
    caps = [listed[cid] for cid in out.declared]
    if not caps:
        out.notes.append(f"{_site(mname)} が宣言する行政機能はありません")
        return out
    for cap in caps:
        for message in contract_findings(cap, manifest):
            out.fail("contract", message, _site(mname))
    try:
        for f in pack.manifest_findings(manifest, _site(mname)):
            out.fail(f"manifest-{f.kind}", f.detail, _site(mname))
        _observed(app, manifest, caps, out)
    except pack.PackUnavailable as exc:
        out.fail("pack-unavailable", str(exc))
        return out
    unique: dict[tuple[str, str, str], Finding] = {(f.rule, f.message, f.path): f for f in out.findings}
    out.findings = list(unique.values())
    out.notes.insert(0, "検査した機能: " + ", ".join(cap.id for cap in caps))
    return out


def output_module() -> Any:
    """runner.gov_output (the rules of the generated manifest and screen), when this checkout has it."""
    import importlib
    import importlib.util

    if importlib.util.find_spec("runner.gov_output") is None:
        return None
    return importlib.import_module("runner.gov_output")


def candidate_findings(root: str | Path, selected: tuple[str, ...], procedures: Any = None, **output_args: Any) -> list[str]:
    """Findings for the runner and the repair loop, which know the issue: `selected` are its capability ids.

    An issue without a selection still has what its app/ declares checked (an earlier request may have
    added capabilities to the same app)."""
    app = Path(root) / APP_DIR
    findings = [f.render() for f in check_app(app, selected or None).findings]
    module = output_module()
    if module is not None:
        findings += [_output_finding(text).render()
                     for text in module.findings(str(app), tuple(selected), procedures, **output_args)]
    return findings


_OUTPUT_TEXT = re.compile(r"\[[a-z-]+\] (app/[^\s:]+): (.*)", re.S)


def _output_finding(text: object) -> Finding:
    """A finding of runner.gov_output ("[gov-output] app/<file>: message") as a finding of this check, so that
    the same finding reads the same wherever it is reported (pull request check, local gate, runner, repair)."""
    m = _OUTPUT_TEXT.fullmatch(str(text))
    return Finding(CHECK, "output", m.group(2), m.group(1)) if m else Finding(CHECK, "output", str(text), APP_DIR)


def _commit(root: Path) -> str:
    """HEAD of `root`, when app/ in the work tree is exactly that commit's."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=30)
        dirty = subprocess.run(["git", "status", "--porcelain", "--", APP_DIR], cwd=root, capture_output=True,
                               text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return head.stdout.strip() if head.returncode == 0 and dirty.returncode == 0 and not dirty.stdout.strip() else ""


def run(root: Path) -> tuple[list[Finding], list[str]]:
    """The check for ci.checks: (findings, notes) for the tree at `root`."""
    selected: tuple[str, ...] | None = None
    body_file = os.environ.get(ISSUE_BODY_ENV)
    if body_file:  # set by the workflow for a factory pull request; an unreadable selection is a failure
        try:
            selected = selected_ids(Path(body_file).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, SelectionError) as exc:
            return [Finding(CHECK, "selection", f"Issue の行政機能の選択を読めません: {exc}")], []
    out = check_app(root / APP_DIR, selected)
    module = output_module()
    if module is not None:
        out.findings += [_output_finding(text) for text in module.tree_findings(str(root / APP_DIR))]
    commit = _commit(root)
    notes = list(out.notes)
    if selected is not None:
        notes.append("Issue が選択した機能: " + (", ".join(selected) or "なし"))
    if commit:
        notes.append(f"対象コミット: {commit}")
    report = os.environ.get(REPORT_ENV)
    if report:
        Path(report).write_text(json.dumps({
            "check": CHECK, "commit": commit, "status": "fail" if out.findings else "pass",
            "selected": out.selected, "declared": out.declared, "gates": out.gates,
            "observation": out.observation,
            "findings": [f.render() for f in out.findings], "notes": notes,
        }, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return out.findings, notes
