import re

from .result import Finding
from .walk import iter_lines

SYNTHETIC_NAMES = ["Ada Lovelace", "Grace Hopper", "Alan Turing", "Katherine Johnson"]

# An amount must not be glued to an identifier (c_001) or be part of a date/time (2026-12-05).
_AMOUNT = r"(?<![\w$.,-])\$?\d[\d,]{2,}(?:\.\d+)?(?![\w:-])"

PATTERNS = {
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "ssn_9digit": re.compile(r"(?i)\bssn\b.{0,20}?(?<!\d)\d{9}(?!\d)"),
    "synthetic_name": re.compile(r"(?i)\b(?:" + "|".join(map(re.escape, SYNTHETIC_NAMES)) + r")\b"),
    "raw_income": re.compile(r"(?i)(?:income|gross|salary|wages?)[^\n]{0,40}?" + _AMOUNT),
}


def _mask(text):
    return text[0] + "*" * (len(text) - 2) + text[-1] if len(text) > 2 else "**"


def scan_line(path, lineno, line):
    return [
        Finding(path, lineno, kind, f"masked match: {_mask(m.group(0))}")
        for kind, pattern in PATTERNS.items()
        for m in pattern.finditer(line)
    ]


def run(args):
    return [f for path, n, line in iter_lines(args.target) for f in scan_line(path, n, line)]
