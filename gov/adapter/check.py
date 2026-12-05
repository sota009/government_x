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

_GOV = Path(__file__).resolve().parents[1]
_GATES = _GOV / "gates"
if str(_GATES) not in sys.path:
    sys.path.insert(0, str(_GATES))

from run_all import DEFAULT_ORDER, gates_from_profile, run_gate  # noqa: E402
from gate.cli import GATES  # noqa: E402
from gate.result import GateResult  # noqa: E402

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
        # G1-only layouts without manifest (e.g. g1 testdata)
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


def check(
    target: str | Path,
    config_path: Path | None = None,
    profile_path: Path | None = None,
    output_format: str = "jsonl",
    sink: EventSink | None = None,
) -> dict[str, Any]:
    source = Path(target).resolve()
    if not source.exists():
        return {
            "ok": False,
            "exit_code": 2,
            "error": f"target not found: {source}",
            "results": [],
            "view": None,
        }

    try:
        cfg = load_config(config_path)
    except (FileNotFoundError, ValueError) as e:
        return {"ok": False, "exit_code": 2, "error": str(e), "results": [], "view": None}

    prof = profile_path or (_GOV / "profile" / "gov_baseline.yaml")

    view_pre = build_view(source, config_path)
    if view_pre.errors and config_path is not None:
        return {
            "ok": False,
            "exit_code": 2,
            "error": "; ".join(view_pre.errors),
            "results": [],
            "view": view_pre.to_dict(),
        }

    tmp: tempfile.TemporaryDirectory | None = None
    try:
        gate_root, view, tmp = _gate_target(source, config_path, cfg)
        gate_ids = gates_from_profile(prof)
        if not gate_ids:
            gate_ids = DEFAULT_ORDER + ["G9"]

        results: list[dict] = []
        exit_code = 0
        for gid in gate_ids:
            cli = PROFILE_TO_CLI.get(gid)
            if not cli or cli not in GATES:
                continue
            result = run_gate(cli, str(gate_root))
            row = _result_dict(result, gid)
            results.append(row)
            if sink:
                sink.gate_result(gid, row["status"], row["findings"])
            if not result.passed:
                exit_code = 1

        formatted = format_results(results, output_format)
        return {
            "ok": exit_code == 0,
            "exit_code": exit_code,
            "results": results,
            "formatted": formatted,
            "view": view.to_dict(),
            "gate_target": str(gate_root),
        }
    finally:
        if tmp is not None:
            tmp.cleanup()