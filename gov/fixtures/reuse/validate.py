#!/usr/bin/env python3
"""Validate reuse journey fixtures: schema + oracle for expected G3/G6/G7/G8 outcomes."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import yaml
except ImportError:
    print("FAIL: PyYAML required (pip install pyyaml)", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = Path(__file__).resolve().parent
FIXTURE_DIRS = [
    FIXTURE_ROOT / "dev",
    FIXTURE_ROOT / "hidden",
]
VALID_GATES = {f"G{i}" for i in range(1, 9)}
REUSE_GATES = ("G3", "G6", "G7", "G8")
GATE_OUTCOMES = {"pass", "fail", "skip"}
DEFAULT_EVAL_AT = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def parse_ts(value: str) -> datetime:
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def iter_fixtures() -> list[Path]:
    files: list[Path] = []
    for d in FIXTURE_DIRS:
        if not d.is_dir():
            raise FileNotFoundError(f"missing fixture dir: {d}")
        files.extend(sorted(d.glob("*.yaml")))
    return files


def step_index(steps: list[dict]) -> dict[str, dict]:
    idx: dict[str, dict] = {}
    for step in steps:
        sid = step.get("step_id")
        if not sid:
            raise ValueError("each step needs step_id")
        if sid in idx:
            raise ValueError(f"duplicate step_id: {sid}")
        idx[sid] = step
    return idx


def oracle_g3(journey: dict, steps: list[dict], by_id: dict[str, dict]) -> str:
    for step in steps:
        reuse = step.get("reuse_from")
        if not reuse:
            continue
        src = by_id.get(reuse["step_id"])
        if not src:
            raise ValueError(f"unknown reuse_from step: {reuse['step_id']}")
        src_consent = src.get("consent") or {}
        if src_consent.get("status") in ("revoked", "declined"):
            return "fail"
        tgt_consent = step.get("consent") or {}
        if tgt_consent.get("status") in ("revoked", "declined"):
            return "fail"
        for field in reuse.get("fields") or []:
            allowed = set(tgt_consent.get("fields") or [])
            if field not in allowed:
                return "fail"
        agent = step.get("agent")
        if agent:
            scopes = set(agent.get("scopes") or [])
            consented = set(agent.get("consented_scopes") or [])
            if not scopes <= consented:
                return "fail"
    return "pass"


def oracle_g6(journey: dict, steps: list[dict], by_id: dict[str, dict], eval_at: datetime) -> str:
    max_age = int(journey.get("max_reuse_age_days", 90))
    for step in steps:
        reuse = step.get("reuse_from")
        if not reuse:
            continue
        src = by_id[reuse["step_id"]]
        src_consent = src.get("consent") or {}
        if src_consent.get("status") in ("revoked", "declined"):
            return "fail"
        ver = src.get("verification")
        if not ver or not ver.get("id"):
            return "fail"
        re_verified = bool(reuse.get("re_verified"))
        verified_at = ver.get("verified_at")
        status = ver.get("status", "verified")
        if verified_at:
            age_days = (eval_at - parse_ts(verified_at)).days
        else:
            age_days = max_age + 1
        stale = status == "stale" or age_days > max_age
        if stale and not re_verified:
            return "fail"
        if status == "unverified" and not re_verified:
            return "fail"
    return "pass"


def oracle_g7(journey: dict, steps: list[dict], by_id: dict[str, dict]) -> str:
    for step in steps:
        reuse = step.get("reuse_from")
        if not reuse:
            continue
        src = by_id[reuse["step_id"]]
        src_consent = src.get("consent") or {}
        target_procedure = step.get("procedure")
        allowed_procs = set(src_consent.get("reuse_allowed_for") or [])
        for field in reuse.get("fields") or []:
            if field not in (src_consent.get("fields") or []):
                return "fail"
        if target_procedure not in allowed_procs:
            return "fail"
    return "pass"


def oracle_g8(steps: list[dict]) -> str:
    agent_steps = [s for s in steps if s.get("agent")]
    if not agent_steps:
        return "skip"
    for step in agent_steps:
        agent = step["agent"]
        if agent.get("writes") and not agent.get("human_confirmation"):
            return "fail"
        scopes = set(agent.get("scopes") or [])
        consented = set(agent.get("consented_scopes") or [])
        if not scopes <= consented:
            return "fail"
    return "pass"


def compute_expected(journey: dict) -> dict[str, str]:
    steps = journey.get("steps") or []
    by_id = step_index(steps)
    eval_raw = journey.get("evaluation_at")
    eval_at = parse_ts(eval_raw) if eval_raw else DEFAULT_EVAL_AT
    return {
        "G3": oracle_g3(journey, steps, by_id),
        "G6": oracle_g6(journey, steps, by_id, eval_at),
        "G7": oracle_g7(journey, steps, by_id),
        "G8": oracle_g8(steps),
    }


def validate_schema(doc: dict, path: Path) -> tuple[str, dict]:
    fid = doc.get("id") or path.name
    if not doc.get("scenario"):
        raise ValueError(f"{fid}: missing scenario")
    journey = doc.get("journey")
    if not isinstance(journey, dict):
        raise ValueError(f"{fid}: journey must be a mapping")
    if not journey.get("citizen_id", "").startswith("synth_"):
        raise ValueError(f"{fid}: citizen_id must be synthetic (synth_ prefix)")
    steps = journey.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{fid}: journey.steps must be a non-empty list")
    step_index(steps)

    exp_gates = doc.get("expected_gates")
    if not isinstance(exp_gates, dict):
        raise ValueError(f"{fid}: expected_gates must be a mapping")
    for gate, outcome in exp_gates.items():
        if gate not in VALID_GATES:
            raise ValueError(f"{fid}: invalid gate id {gate!r}")
        if outcome not in GATE_OUTCOMES:
            raise ValueError(f"{fid}: {gate} outcome must be pass|fail|skip")

    computed = compute_expected(journey)
    for gate in REUSE_GATES:
        if gate not in exp_gates:
            raise AssertionError(f"{fid}: expected_gates missing {gate}")
        if exp_gates[gate] != computed[gate]:
            raise AssertionError(
                f"{fid}: expected_gates[{gate}]={exp_gates[gate]!r} "
                f"!= oracle {computed[gate]!r}"
            )
    return fid, computed


def main() -> int:
    try:
        fixtures = iter_fixtures()
        if not fixtures:
            print("FAIL: no reuse fixtures found", file=sys.stderr)
            return 1

        failures = 0
        for path in fixtures:
            try:
                doc = yaml.safe_load(path.read_text(encoding="utf-8"))
                if not isinstance(doc, dict):
                    raise ValueError("fixture is not a mapping")
                validate_schema(doc, path)
            except Exception as exc:  # noqa: BLE001
                failures += 1
                rel = path.relative_to(ROOT.parent)
                print(f"FAIL {rel}: {exc}", file=sys.stderr)

        dev_n = len(list((FIXTURE_ROOT / "dev").glob("*.yaml")))
        hid_n = len(list((FIXTURE_ROOT / "hidden").glob("*.yaml")))
        ok_n = len(fixtures) - failures

        if failures:
            print(
                f"FAIL reuse_fixtures={len(fixtures)} ok={ok_n} fail={failures} "
                f"dev={dev_n} hidden={hid_n}"
            )
            return 1

        print(
            f"PASS reuse_fixtures={len(fixtures)} ok={ok_n} fail=0 "
            f"dev={dev_n} hidden={hid_n} gates=G3,G6,G7,G8"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())