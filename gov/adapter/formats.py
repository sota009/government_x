from __future__ import annotations

import json
from typing import Any


def format_results(results: list[dict[str, Any]], fmt: str) -> str:
    fmt = fmt.lower()
    if fmt == "json":
        return json.dumps({"results": results}, indent=2) + "\n"
    if fmt == "jsonl":
        return "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in results)
    if fmt == "markdown":
        return _markdown(results)
    if fmt == "junit":
        return _junit(results)
    if fmt == "sarif":
        return json.dumps(_sarif(results), indent=2) + "\n"
    raise ValueError(f"unknown format {fmt!r}")


def _markdown(results: list[dict]) -> str:
    lines = ["# Gov gate findings", ""]
    failed = [r for r in results if r.get("status") == "fail"]
    if not failed:
        lines.append("All gates passed.")
        return "\n".join(lines) + "\n"
    for r in failed:
        lines.append(f"## {r.get('gate')} — FAIL")
        for f in r.get("findings") or []:
            path = f.get("path", "")
            line = f.get("line", 0)
            kind = f.get("kind", "")
            detail = f.get("detail", "")
            lines.append(f"- `{kind}` at {path}:{line} — {detail}")
        lines.append("")
    lines.append("Fix the items above, then re-run `gov.adapter check`.")
    return "\n".join(lines) + "\n"


def _junit(results: list[dict]) -> str:
    n = len(results)
    fails = sum(1 for r in results if r.get("status") == "fail")
    cases = []
    for r in results:
        name = r.get("gate", "gate")
        if r.get("status") == "fail":
            msg = "; ".join(
                f"{f.get('kind')}: {f.get('detail')}" for f in (r.get("findings") or [])[:5]
            )
            cases.append(
                f'  <testcase name="{_xml(name)}"><failure message="{_xml(msg)}"/></testcase>'
            )
        else:
            cases.append(f'  <testcase name="{_xml(name)}"/>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<testsuite tests="{n}" failures="{fails}">\n'
        + "\n".join(cases)
        + "\n</testsuite>\n"
    )


def _xml(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _sarif(results: list[dict]) -> dict:
    rules: dict[str, dict] = {}
    artifacts: list[dict] = []
    runs = []
    for r in results:
        gid = str(r.get("gate", "gate"))
        for f in r.get("findings") or []:
            kind = f.get("kind", "finding")
            rule_id = f"{gid}/{kind}"
            if rule_id not in rules:
                rules[rule_id] = {
                    "id": rule_id,
                    "shortDescription": {"text": kind},
                }
    results_sarif = []
    for r in results:
        for f in r.get("findings") or []:
            kind = f.get("kind", "finding")
            rule_id = f"{r.get('gate')}/{kind}"
            results_sarif.append(
                {
                    "ruleId": rule_id,
                    "level": "error",
                    "message": {"text": f.get("detail", "")},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": f.get("path", "")},
                                "region": {"startLine": int(f.get("line") or 1)},
                            }
                        }
                    ],
                }
            )
    return {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {"driver": {"name": "gov-adapter", "rules": list(rules.values())}},
                "results": results_sarif,
            }
        ],
    }