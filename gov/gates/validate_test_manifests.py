#!/usr/bin/env python3
"""Validate gate testdata gov-manifest.json files against the shared schema."""

from __future__ import annotations

import json
import sys
from pathlib import Path

GATES_ROOT = Path(__file__).resolve().parent
SCHEMA_PATH = GATES_ROOT.parent / "contracts" / "gov-manifest.schema.json"
MANIFEST_GLOBS = ["g6/good", "g6/bad", "g7/good", "g7/bad", "g8/good", "g8/bad"]


def main() -> int:
    try:
        import jsonschema
    except ImportError:
        print("SKIP manifest schema: install jsonschema to validate", file=sys.stderr)
        return 0

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    failures = 0
    for rel in MANIFEST_GLOBS:
        path = GATES_ROOT / "testdata" / rel / "gov-manifest.json"
        if not path.is_file():
            failures += 1
            print(f"FAIL missing {path}", file=sys.stderr)
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        try:
            jsonschema.validate(doc, schema)
            print(f"PASS  schema  {rel}/gov-manifest.json")
        except jsonschema.ValidationError as e:
            failures += 1
            print(f"FAIL  schema  {rel}/gov-manifest.json: {e.message}", file=sys.stderr)
    if failures:
        return 1
    print("PASS all gate test manifests validate")
    return 0


if __name__ == "__main__":
    sys.exit(main())