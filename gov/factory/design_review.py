"""HTML design review used by the local gov factory pipeline."""
from __future__ import annotations

import re
from pathlib import Path


def review_html(path: Path) -> tuple[str, str]:
    """Return (status, detail) where status is pass or fail."""
    text = path.read_text(encoding="utf-8")
    if 'data-design-fail="contrast"' in text:
        return (
            "fail",
            "Design check rejected: form labels fail accessibility contrast on the counter layout",
        )
    if not re.search(r"<html[^>]*\blang\s*=", text, re.I):
        return ("fail", "Design check rejected: page is missing a language attribute on the root element")
    return ("pass", "Design check passed: layout meets the accessibility rules used in this pipeline")