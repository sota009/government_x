#!/usr/bin/env python3
"""SPEC → DEVELOP → REVIEW on the dev branch, then promote-check before merge to prod."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
DEV_REF = sys.argv[2] if len(sys.argv) > 2 else "dev"
PROD_BASE = sys.argv[3] if len(sys.argv) > 3 else "main"
APP_DIR = "apps/generated"


def inject(stage: str) -> str:
    return subprocess.check_output(
        [sys.executable, "-m", "gov.adapter", "inject", "--stage", stage],
        text=True,
    )


def promote() -> tuple[int, dict]:
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "gov.adapter",
            "promote-check",
            "--repo",
            str(REPO),
            "--ref",
            DEV_REF,
            "--base",
            PROD_BASE,
            "--app-dir",
            APP_DIR,
            "--app",
            "generated-app",
        ],
        capture_output=True,
        text=True,
    )
    decision = {}
    for line in reversed(p.stdout.splitlines()):
        if line.strip().startswith("{"):
            decision = json.loads(line)
            break
    return p.returncode, decision


for stage in ("spec", "develop", "review"):
    sys.stdout.write(inject(stage)[:240] + "…\n")
    # Core commits factory output to DEV_REF after develop/review …

code, decision = promote()
print(json.dumps({"promote_exit": code, "decision": decision.get("decision")}))
sys.exit(code)