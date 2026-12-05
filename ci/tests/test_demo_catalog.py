"""Demo capabilities catalog stays aligned with gov/capabilities/catalog.json."""
from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


class DemoCatalogSyncTest(unittest.TestCase):
    def test_capabilities_catalog_ids_match(self):
        proc = subprocess.run(
            [sys.executable, str(REPO / "gov" / "demo" / "check_capabilities_sync.py")],
            cwd=REPO,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


if __name__ == "__main__":
    unittest.main()