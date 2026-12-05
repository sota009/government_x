#!/usr/bin/env python3
"""Core pipeline: SPEC → DEVELOP → REVIEW on dev, then promote-check before production."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

DEV_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765"
APP_ID = "once-only-demo"
VERSION = "deadbeef"


def inject(stage: str) -> str:
    return subprocess.check_output(
        [sys.executable, "-m", "gov.adapter", "inject", "--stage", stage],
        text=True,
    )


def check_dev() -> tuple[int, str]:
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "gov.adapter",
            "check",
            "--url",
            DEV_URL,
            "--format",
            "markdown",
        ],
        capture_output=True,
        text=True,
    )
    return p.returncode, p.stdout + p.stderr


def promote() -> tuple[int, dict]:
    p = subprocess.run(
        [
            sys.executable,
            "-m",
            "gov.adapter",
            "promote-check",
            "--url",
            DEV_URL,
            "--app",
            APP_ID,
            "--version",
            VERSION,
        ],
        capture_output=True,
        text=True,
    )
    decision = {}
    for line in p.stdout.splitlines():
        if line.strip().startswith("{"):
            decision = json.loads(line)
            break
    return p.returncode, decision


for stage in ("spec", "develop", "review"):
    sys.stdout.write(inject(stage)[:240] + "…\n")

code, _ = check_dev()
if code != 0:
    sys.stderr.write(inject("repair")[:240] + "…\n")
    sys.exit(code)

promo_code, decision = promote()
print(json.dumps({"promote_exit": promo_code, "decision": decision.get("decision")}))
sys.exit(promo_code)