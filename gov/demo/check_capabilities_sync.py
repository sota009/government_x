#!/usr/bin/env python3
"""Ensure demo capabilities catalog ids match gov/capabilities/catalog.json."""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "capabilities" / "catalog.json"
DEMO = HERE / "data" / "capabilities-catalog.json"


def main() -> int:
    src = json.loads(SOURCE.read_text(encoding="utf-8"))
    demo = json.loads(DEMO.read_text(encoding="utf-8"))
    src_ids = {c["id"] for c in src.get("capabilities", [])}
    demo_ids = {c["id"] for c in demo.get("capabilities", [])}
    if src_ids != demo_ids:
        missing = sorted(src_ids - demo_ids)
        extra = sorted(demo_ids - src_ids)
        print("capability id mismatch between source and demo catalog", file=sys.stderr)
        if missing:
            print("  missing in demo:", ", ".join(missing), file=sys.stderr)
        if extra:
            print("  extra in demo:", ", ".join(extra), file=sys.stderr)
        return 1
    print(f"ok capabilities catalog sync ({len(src_ids)} ids)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())