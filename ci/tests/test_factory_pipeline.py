"""Ward local pipeline produces dashboard-valid JSONL (gov.factory)."""
from __future__ import annotations

import unittest

from gov.factory.tests.test_pipeline import WardPipelineTest


class FactoryPipelineCiTest(WardPipelineTest):
    pass


if __name__ == "__main__":
    unittest.main()