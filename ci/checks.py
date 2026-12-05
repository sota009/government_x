"""Entry point: python3 -m ci.checks {static|unit|e2e|site|gov|all|app} [--root DIR]

`all` is the five checks GitHub Actions runs. `gov` is the government pack's gates on app/
(gov_gate/check.py); it passes with a note when app/ declares no government capability. `app` is the subset that only reads
files (repository hygiene and the publishability of app/): what the factory runs
on every candidate, and not a substitute for `all`.

Exit code 0 = pass, 1 = findings, 2 = usage error. Each check prints one
`CHECK_RESULT {json}` line so a repair loop can consume the outcome.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from gov_gate import check as gov_check

from . import site_check, static_check, suites
from .common import report, repo_root

CHECKS = {
    "static": ("ci-static", lambda root: static_check.run(root)),
    "unit": ("ci-unit", suites.run_unit),
    "e2e": ("ci-e2e", suites.run_e2e),
    "site": ("ci-site", site_check.run),
    "gov": (gov_check.CHECK, gov_check.run),
}
APP_CHECKS = (("ci-hygiene", static_check.run_hygiene), ("ci-site", site_check.run), (gov_check.CHECK, gov_check.run))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m ci.checks", description=__doc__)
    parser.add_argument("check", choices=[*CHECKS, "all", "app"])
    parser.add_argument("--root", type=Path, default=repo_root())
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.check == "app":
        selected = list(APP_CHECKS)
    else:
        selected = [CHECKS[name] for name in (CHECKS if args.check == "all" else [args.check])]
    worst = 0
    for check_name, fn in selected:
        findings, notes = fn(root)
        worst = max(worst, report(check_name, findings, notes))
    return worst


if __name__ == "__main__":
    sys.exit(main())
