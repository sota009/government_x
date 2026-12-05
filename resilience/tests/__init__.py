"""Tests of resilience/. They start from "nothing is shared": the lessons this
checkout really shares (resilience/shared-lessons/) must not decide their outcome,
or the first promotion would change what they test. CHECKOUT is that real directory;
test_shared_policy.py checks it on purpose."""
from pathlib import Path

from resilience import shared

CHECKOUT = shared.DIRECTORY
shared.DIRECTORY = Path(__file__).resolve().parent / "no-shared-lessons"
