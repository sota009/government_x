import re
from pathlib import Path

from .capability_contracts import manifest_capability_ids
from .common import app_root, load_manifest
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


def scan_line(path, lineno, line, extra_patterns=None):
    patterns = dict(PATTERNS)
    if extra_patterns:
        patterns.update(extra_patterns)
    return [
        Finding(path, lineno, kind, f"masked match: {_mask(m.group(0))}")
        for kind, pattern in patterns.items()
        for m in pattern.finditer(line)
    ]


def _capability_patterns(manifest: dict) -> dict:
    caps = manifest_capability_ids(manifest)
    extra = {}
    if "identity-link" in caps:
        extra["national_id_12"] = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
        extra["national_id_labeled"] = re.compile(r"(?i)(?:my\s*number|ssn|social\s*security).{0,24}\d{3,}")
    if "fee-payment" in caps:
        extra["payment_card"] = re.compile(r"\b(?:\d{4}[- ]?){3}\d{4}\b")
    return extra


def run(args):
    root = app_root(Path(args.target))
    manifest, _ = load_manifest(root)
    extra = _capability_patterns(manifest) if manifest else {}
    return [f for path, n, line in iter_lines(args.target) for f in scan_line(path, n, line, extra)]
