#!/usr/bin/env python3
"""Write markdown gate findings to GITHUB_STEP_SUMMARY from promotion-decision.json."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT.parent))

from adapter.formats import format_results  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    path = Path(sys.argv[1])
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary:
        return 0
    data = json.loads(path.read_text(encoding="utf-8"))
    results = (data.get("check") or {}).get("results") or []
    Path(summary).write_text(format_results(results, "markdown"), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())