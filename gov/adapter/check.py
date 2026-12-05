from __future__ import annotations

import sys
import tempfile
from argparse import Namespace
from pathlib import Path
from typing import Any

from .config import config_is_identity, load_config
from .events import EventSink
from .formats import format_results
from .normalize import build_view, materialize
from .probes import probe_g8_agent, probe_g1_http
from .remote import materialize_from_url

_GOV = Path(__file__).resolve().parents[1]
_GATES = _GOV / "gates"
if str(_GATES) not in sys.path:
    sys.path.insert(0, str(_GATES))

from run_all import DEFAULT_ORDER, gates_from_profile, run_gate  # noqa: E402
from gate.cli import GATES  # noqa: E402
from gate.result import Finding, GateResult  # noqa: E402

PROFILE_TO_CLI = {
    "G1": "g1_pii",
    "G2": "g2_oracle",
    "G3": "g3_consent",
    "G4": "g4_audit",
    "G6": "g6_reuse_provenance",
    "G7": "g7_purpose_limitation",
    "G8": "g8_agent_interface",
    "G9": "g9_accountability",
}


def _gate_target(source: Path, config_path: Path | None, cfg: dict) -> tuple[Path, Any, tempfile.TemporaryDirectory | None]:
    view = build_view(source, config_path)
    if view.errors and config_path is not None:
        return source, view, None
    if config_is_identity(cfg) and (source / "gov-manifest.json").exists():
        return source.resolve(), view, None
    if config_is_identity(cfg) and config_path is None and not (cfg.get("logs") or {}).get("field_map"):
        sources = (cfg.get("logs") or {}).get("sources") or []
        if not sources or sources == [{"glob": "logs/*.jsonl", "format": "jsonl"}]:
            if not any((source / "logs").glob("*.jsonl")):
                return source.resolve(), view, None
    td = tempfile.TemporaryDirectory(prefix="gov-canonical-")
    dest, view = materialize(source, Path(td.name), config_path)
    return dest, view, td


def _result_dict(result: GateResult, profile_gate: str) -> dict[str, Any]:
    return {
        "ts": result.ts,
        "type": "gate_result",
        "gate": profile_gate,
        "status": "pass" if result.passed else "fail",
        "findings": [
            {"path": f.path, "line": f.line, "kind": f.kind, "detail": f.detail} for f in result.findings
        ],
    }


def _merge_probe(result: GateResult, extra: list[Finding]) -> GateResult:
    if not extra:
        return result
    return GateResult(result.gate, list(result.findings) + extra, result.ts)


def _load_manifest_at(root: Path) -> dict | None:
    p = root / "gov-manifest.json"
    if not p.is_file():
        return None
    import json

    return json.loads(p.read_text(encoding="utf-8"))


def check(
    target: str | Path | None = None,
    url: str | None = None,
    config_path: Path | None = None,
    profile_path: Path | None = None,
    output_format: str = "jsonl",
    sink: EventSink | None = None,
) -> dict[str, Any]:
    if bool(target) == bool(url):
        return {
            "ok": False,
            "exit_code": 2,
            "error": "provide exactly one of target or url",
            "results": [],
            "view": None,
        }

    try:
        cfg = load_config(config_path)
    except (FileNotFoundError, ValueError) as e:
        return {"ok": False, "exit_code": 2, "error": str(e), "results": [], "view": None}

    prof = profile_path or (_GOV / "profile" / "gov_baseline.yaml")
    outer_tmp: tempfile.TemporaryDirectory | None = None
    source: Path

    if url:
        outer_tmp = tempfile.TemporaryDirectory(prefix="gov-remote-")
        source = Path(outer_tmp.name)
        remote_errors = materialize_from_url(url, source, cfg)
        if remote_errors and (cfg.get("remote") or {}).get("require_fetch_ok", True):
            return {
                "ok": False,
                "exit_code": 2,
                "error": "; ".join(remote_errors),
                "results": [],
                "view": None,
            }
        # Apply disk mapping if provided (local_export_dir)
        if not (source / "gov-manifest.json").is_file():
            view_err = remote_errors
        else:
            view_err = remote_errors
    else:
        source = Path(target).resolve()
        if not source.exists():
            return {
                "ok": False,
                "exit_code": 2,
                "error": f"target not found: {source}",
                "results": [],
                "view": None,
            }
        view_err = []

    view_pre = build_view(source, config_path)
    if view_pre.errors and config_path is not None and not url:
        return {
            "ok": False,
            "exit_code": 2,
            "error": "; ".join(view_pre.errors),
            "results": [],
            "view": view_pre.to_dict(),
        }

    gate_tmp: tempfile.TemporaryDirectory | None = None
    try:
        gate_root, view, gate_tmp = _gate_target(source, config_path, cfg)
        gate_ids = gates_from_profile(prof)
        if not gate_ids:
            gate_ids = DEFAULT_ORDER

        manifest = _load_manifest_at(gate_root)
        probe_g1: list[Finding] = []
        probe_g8: list[Finding] = []
        if url:
            probe_g1 = probe_g1_http(url, cfg)
            probe_g8 = probe_g8_agent(url, cfg, manifest)

        results: list[dict] = []
        exit_code = 0
        for gid in gate_ids:
            cli = PROFILE_TO_CLI.get(gid)
            if not cli or cli not in GATES:
                continue
            result = run_gate(cli, str(gate_root))
            if gid == "G1" and probe_g1:
                result = _merge_probe(result, probe_g1)
            if gid == "G8" and probe_g8:
                result = _merge_probe(result, probe_g8)
            row = _result_dict(result, gid)
            results.append(row)
            if sink:
                sink.gate_result(gid, row["status"], row["findings"])
            if not result.passed:
                exit_code = 1

        formatted = format_results(results, output_format)
        out = {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "results": results,
            "formatted": formatted,
            "view": view.to_dict() if view else None,
            "gate_target": str(gate_root),
            "url": url,
            "remote_warnings": view_err,
        }
        return out
    finally:
        if gate_tmp is not None:
            gate_tmp.cleanup()
        if outer_tmp is not None:
            outer_tmp.cleanup()