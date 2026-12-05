"""The one place that calls into the government pack (gov/).

gov.adapter is the pack's own entry point: `inject` for stage instructions, `check` for the gates.
It needs PyYAML (pinned in ci/requirements-ci.txt). Without it nothing here answers "no rules" or
"passed": PackUnavailable is raised and the caller fails.
"""
from __future__ import annotations

import importlib
import tempfile
from pathlib import Path
from typing import Any, Iterable

from .selection import GOV, REPO, profile

SETUP = "python3 -m ci.bootstrap"


class PackUnavailable(RuntimeError):
    """The pack cannot be used from this interpreter or checkout."""


def _yaml() -> Any:
    try:
        return importlib.import_module("yaml")
    except ImportError:
        raise PackUnavailable(f"行政パックの読み込みに必要な PyYAML がこの Python にありません。`{SETUP}` を実行してください") from None


def _adapter() -> Any:
    _yaml()
    try:
        return importlib.import_module("gov.adapter")
    except Exception as exc:  # the pack's own import failed: never a pass
        raise PackUnavailable(f"行政パック gov.adapter を読み込めません: {type(exc).__name__}: {exc}") from None


def base_profile_path() -> Path:
    return REPO / profile()["base_profile"]


def _scoped_profile(gates: Iterable[str], directory: str) -> Path:
    """The pack's baseline profile, cut down to the requirements of `gates` (and its manifest requirement).

    The adapter runs every gate a profile names, so the scope is given to it as a profile."""
    yaml = _yaml()
    try:
        base = yaml.safe_load(base_profile_path().read_text(encoding="utf-8"))
        requirements = base["requirements"]
    except Exception as exc:
        raise PackUnavailable(f"行政パックのプロファイルを読めません: {type(exc).__name__}: {exc}") from None
    wanted = list(dict.fromkeys(gates))
    kept = [r for r in requirements if isinstance(r, dict) and (r.get("gate") in wanted or r.get("id") == "GOV-001")]
    missing = [g for g in wanted if g not in {r.get("gate") for r in kept}]
    if missing:  # a gate the trusted profile does not know is not silently dropped
        raise PackUnavailable("行政パックのプロファイルにないゲートです: " + ", ".join(missing))
    path = Path(directory) / "profile.yaml"
    path.write_text(yaml.safe_dump(dict(base, requirements=kept), allow_unicode=True, sort_keys=False),
                    encoding="utf-8")
    return path


def run_gates(target: Path, gates: list[str]) -> list[dict[str, Any]]:
    """The pack's gate results ({gate, status, findings}) for a directory in the pack's default layout."""
    adapter = _adapter()
    with tempfile.TemporaryDirectory(prefix="gov-gate-profile-") as tmp:
        out = adapter.check(target=str(target), profile_path=_scoped_profile(gates, tmp), output_format="json")
    if out.get("exit_code") not in (0, 1) or not isinstance(out.get("results"), list):
        raise PackUnavailable(f"行政パックの検査を実行できません: {out.get('error') or out.get('exit_code')}")
    results = {r["gate"]: r for r in out["results"]}  # one row per gate
    absent = [g for g in gates if g not in results]
    if absent:
        raise PackUnavailable("行政パックがゲートを実行しませんでした: " + ", ".join(absent))
    return [results[g] for g in gates]


def manifest_findings(manifest: dict[str, Any], path: str) -> list[Any]:
    """The pack's own rules for the capability blocks of a manifest (gov/gates/gate/capability_contracts.py)."""
    _adapter()  # puts gov/gates on the import path, as the adapter itself does
    module = importlib.import_module("gate.capability_contracts")
    return list(module.capability_manifest_findings(manifest, path))


def stage_text(stage: str, ids: Iterable[str], gates: Iterable[str]) -> str:
    """gov.adapter.inject for one stage, for these capabilities and the requirements of their gates."""
    adapter = _adapter()
    with tempfile.TemporaryDirectory(prefix="gov-gate-inject-") as tmp:
        request = Path(tmp) / "request.md"
        request.write_text("---\ncapabilities:\n" + "".join(f"  - {i}\n" for i in ids) + "---\n", encoding="utf-8")
        try:
            payload = adapter.inject(stage, profile_path=_scoped_profile(gates, tmp), request_path=request)
        except ValueError as exc:
            raise PackUnavailable(f"行政パックの指示を作れません: {exc}") from None
    return str(payload["text"])


__all__ = ["GOV", "PackUnavailable", "SETUP", "base_profile_path", "manifest_findings", "run_gates", "stage_text"]
