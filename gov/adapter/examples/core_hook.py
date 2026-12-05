#!/usr/bin/env python3
"""Minimal pattern: inject before each stage, check after build, markdown → repair."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

APP = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("generated_app")
STAGES = ("plan", "build", "review")


def inject(stage: str) -> str:
    out = subprocess.check_output(
        [sys.executable, "-m", "gov.adapter", "inject", "--stage", stage],
        text=True,
    )
    return out


def check_markdown() -> tuple[int, str]:
    p = subprocess.run(
        [sys.executable, "-m", "gov.adapter", "check", "--target", str(APP), "--format", "markdown"],
        capture_output=True,
        text=True,
    )
    return p.returncode, p.stdout + p.stderr


for stage in STAGES:
    sys.stdout.write(inject(stage)[:200] + "…\n")  # prepend full text in a real core
code, findings = check_markdown()
if code != 0:
    repair = inject("repair")
    sys.stderr.write(findings)
    sys.stderr.write(repair[:200] + "…\n")
    sys.exit(code)
print("gates OK")