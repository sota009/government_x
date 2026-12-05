#!/usr/bin/env python3
"""Validate contracts/examples against gov-manifest.schema.json (stdlib + jsonschema)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEMA = ROOT / "gov-manifest.schema.json"
EXAMPLE = ROOT / "examples" / "once-only-app.gov-manifest.json"


def main() -> int:
    try:
        import jsonschema
    except ImportError:
        print("jsonschema required: pip install jsonschema", file=sys.stderr)
        return 2

    schema = json.loads(SCHEMA.read_text())
    doc = json.loads(EXAMPLE.read_text())
    jsonschema.validate(doc, schema)
    print(json.dumps({"ok": True, "example": str(EXAMPLE)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())