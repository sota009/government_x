#!/usr/bin/env python3
"""Validate fixture expected determinations against gov/rules/snap_fy2026.yaml."""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("FAIL: PyYAML required (pip install pyyaml)", file=sys.stderr)
    sys.exit(2)

ROOT = Path(__file__).resolve().parents[1]
RULES_PATH = ROOT / "rules" / "snap_fy2026.yaml"
FIXTURE_DIRS = [
    Path(__file__).resolve().parent / "dev",
    Path(__file__).resolve().parent / "hidden",
]


def load_rules(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"rules file is not a mapping: {path}")
    source = data.get("source") or {}
    if not source.get("url"):
        raise ValueError("rules file missing source.url (USDA citation required)")
    if not source.get("retrieved_at"):
        raise ValueError("rules file missing source.retrieved_at")
    limits = data.get("monthly_gross_limits") or {}
    if not limits:
        raise ValueError("rules file missing monthly_gross_limits")
    if "each_additional_member" not in data:
        raise ValueError("rules file missing each_additional_member")
    return data


def limit_for(rules: dict, household_size: int) -> int:
    if household_size < 1:
        raise ValueError(f"invalid household_size: {household_size}")
    table = {int(k): int(v) for k, v in rules["monthly_gross_limits"].items()}
    extra = int(rules["each_additional_member"])
    if household_size in table:
        return table[household_size]
    if 8 not in table:
        raise ValueError("rules missing limit for household size 8")
    return table[8] + (household_size - 8) * extra


def determine(rules: dict, household_size: int, monthly_gross_income: int) -> dict:
    limit = limit_for(rules, household_size)
    eligible = monthly_gross_income <= limit
    if monthly_gross_income < limit:
        relation = "below"
    elif monthly_gross_income == limit:
        relation = "at"
    else:
        relation = "above"
    return {
        "eligible": eligible,
        "limit": limit,
        "status": "eligible" if eligible else "ineligible",
        "rule_citation": rules.get("rule_citation") or "7 CFR 273.9(a)",
        "reason": f"Income is {relation} the limit for a household of {household_size}",
    }


def iter_fixtures() -> list[Path]:
    files: list[Path] = []
    for d in FIXTURE_DIRS:
        if not d.is_dir():
            raise FileNotFoundError(f"missing fixture dir: {d}")
        files.extend(sorted(d.glob("*.yaml")))
    return files


def check_fixture(rules: dict, path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("fixture is not a mapping")
    fid = doc.get("id") or path.name
    inp = doc.get("input") or {}
    exp = doc.get("expected") or {}

    consent = inp.get("consent_decision")
    if consent not in ("granted", "declined"):
        raise ValueError(f"{fid}: input.consent_decision must be granted|declined")

    if consent == "declined":
        if exp.get("status") != "declined":
            raise AssertionError(f"{fid}: expected.status must be declined")
        if exp.get("eligible") is not None:
            raise AssertionError(f"{fid}: expected.eligible must be null when declined")
        if exp.get("fetch_performed") is not False:
            raise AssertionError(f"{fid}: expected.fetch_performed must be false when declined")
        if exp.get("limit") is not None:
            raise AssertionError(f"{fid}: expected.limit must be null when declined")
        return

    size = inp.get("household_size")
    income = inp.get("monthly_gross_income")
    if not isinstance(size, int):
        raise ValueError(f"{fid}: input.household_size must be int")
    if not isinstance(income, int):
        raise ValueError(f"{fid}: input.monthly_gross_income must be int when granted")

    got = determine(rules, size, income)

    for key in ("eligible", "limit", "status", "rule_citation"):
        if key not in exp:
            raise AssertionError(f"{fid}: expected missing field {key}")
        if exp[key] != got[key]:
            raise AssertionError(
                f"{fid}: expected.{key}={exp[key]!r} != computed {got[key]!r}"
            )

    if exp.get("reason") is not None and exp["reason"] != got["reason"]:
        raise AssertionError(
            f"{fid}: expected.reason={exp['reason']!r} != computed {got['reason']!r}"
        )

    if exp.get("fetch_performed") is not True:
        raise AssertionError(f"{fid}: expected.fetch_performed must be true when granted")

    if got["eligible"] is False and exp.get("notice_includes_appeal") is not True:
        raise AssertionError(f"{fid}: ineligible fixtures must set notice_includes_appeal=true")


def main() -> int:
    try:
        rules = load_rules(RULES_PATH)
        fixtures = iter_fixtures()
        if not fixtures:
            print("FAIL: no fixtures found", file=sys.stderr)
            return 1

        failures = 0
        for path in fixtures:
            try:
                check_fixture(rules, path)
            except Exception as exc:  # noqa: BLE001 — report all fixture failures
                failures += 1
                print(f"FAIL {path.relative_to(ROOT.parent)}: {exc}", file=sys.stderr)

        dev_n = len(list((Path(__file__).resolve().parent / "dev").glob("*.yaml")))
        hid_n = len(list((Path(__file__).resolve().parent / "hidden").glob("*.yaml")))
        ok_n = len(fixtures) - failures

        if failures:
            print(
                f"FAIL fixtures={len(fixtures)} ok={ok_n} fail={failures} "
                f"dev={dev_n} hidden={hid_n} rules={RULES_PATH.name}"
            )
            return 1

        print(
            f"PASS fixtures={len(fixtures)} ok={ok_n} fail=0 "
            f"dev={dev_n} hidden={hid_n} rules={RULES_PATH.name} "
            f"source={rules['source']['url']}"
        )
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
