"""Entry point: python3 -m ci.checks {static|unit|e2e|site|all} [--root DIR]

Exit code 0 = pass, 1 = findings, 2 = usage error. Each check prints one
`CHECK_RESULT {json}` line so a repair loop can consume the outcome.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import site_check, static_check, suites
from .common import report, repo_root

CHECKS = {
    "static": ("ci-static", lambda root: static_check.run(root)),
    "unit": ("ci-unit", suites.run_unit),
    "e2e": ("ci-e2e", suites.run_e2e),
    "site": ("ci-site", site_check.run),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m ci.checks", description=__doc__)
    parser.add_argument("check", choices=[*CHECKS, "all"])
    parser.add_argument("--root", type=Path, default=repo_root())
    args = parser.parse_args(argv)
    root = args.root.resolve()
    names = list(CHECKS) if args.check == "all" else [args.check]
    worst = 0
    for name in names:
        check_name, fn = CHECKS[name]
        findings, notes = fn(root)
        worst = max(worst, report(check_name, findings, notes))
    return worst


if __name__ == "__main__":
    sys.exit(main())
