"""Parse a development issue body into a spec.

The body is untrusted text. Parsing only extracts three fixed sections and
never interprets their content.
"""

import re
from dataclasses import dataclass, field

from .errors import IssueFormatError

GOAL = "達成したいこと"
CONSTRAINTS = "仕様・制約"
CRITERIA = "完了条件"
REQUIRED_SECTIONS = (GOAL, CONSTRAINTS, CRITERIA)
# The headings intake/formatter.py writes for an English request (#85). A body is read with one set:
# the Japanese one whenever any of its headings is present, so every existing issue parses as before.
SECTIONS_EN = ("Goal", "Specification and constraints", "Acceptance criteria")

MAX_BODY_CHARS = 20_000
MAX_CRITERIA = 30

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^\s{0,3}(```+|~~~+)")
_NUMBERED = re.compile(r"^\s*(?:[-*+]\s+)?(?:\[[ xX]\]\s+)?(\d{1,3})[.)、．:：]\s*(.+)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(?:\[[ xX]\]\s+)?(.+)$")
_URL = re.compile(r"https?://[^\s<>()\[\]\"'`]+")
_ISSUE_REF = re.compile(r"(?<![\w/])#(\d{1,7})\b")


@dataclass
class Criterion:
    number: int
    text: str
    links: list = field(default_factory=list)

    def to_dict(self):
        return {"number": self.number, "text": self.text, "links": self.links}


@dataclass
class IssueSpec:
    goal: str
    constraints: str
    criteria: list
    lang: str = "ja"  # "en" when the issue uses the English headings; decides the language of generated text

    def to_dict(self):
        return {
            "goal": self.goal,
            "constraints": self.constraints,
            "criteria": [c.to_dict() for c in self.criteria],
        }


def _split_sections(body):
    """Return {heading: text} for level-2 headings, skipping fenced code."""
    sections = {}
    duplicates = set()
    current = None
    fence = None
    for line in body.splitlines():
        m = _FENCE.match(line)
        if m:
            marker = m.group(1)[0]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
        elif fence is None:
            h = _HEADING.match(line)
            if h:
                level, title = len(h.group(1)), h.group(2).strip()
                if level <= 2:
                    current = title if level == 2 else None
                    if current is not None:
                        if current in sections:
                            duplicates.add(current)
                        sections[current] = []
                    continue
        if current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}, duplicates


def _links(text):
    found = []
    for m in _URL.finditer(text):
        url = m.group(0).rstrip(".,;:、。")
        if url not in found:
            found.append(url)
    for m in _ISSUE_REF.finditer(text):
        ref = "#" + m.group(1)
        if ref not in found:
            found.append(ref)
    return found


def parse_criteria(text):
    """Numbered completion criteria. Bullets without a number get the next one."""
    items = []
    used = set()
    current = None
    for line in text.splitlines():
        if not line.strip():
            current = None
            continue
        m = _NUMBERED.match(line)
        if m:
            number = int(m.group(1))
            if number in used:
                raise IssueFormatError(f"完了条件の番号 {number} が重複しています")
            current = Criterion(number, m.group(2).strip())
        else:
            b = _BULLET.match(line)
            if b:
                current = Criterion(max(used, default=0) + 1, b.group(1).strip())
            elif current is not None and line[:1] in (" ", "\t"):
                current.text += " " + line.strip()
                continue
            else:
                current = None
                continue
        used.add(current.number)
        items.append(current)
    if not items:
        raise IssueFormatError("「## 完了条件」に番号付きの条件がありません")
    if len(items) > MAX_CRITERIA:
        raise IssueFormatError(f"完了条件が多すぎます（上限 {MAX_CRITERIA}）")
    for c in items:
        c.links = _links(c.text)
    return sorted(items, key=lambda c: c.number)


def parse_issue_body(body):
    if not isinstance(body, str) or not body.strip():
        raise IssueFormatError("Issue 本文が空です")
    if len(body) > MAX_BODY_CHARS:
        raise IssueFormatError(f"Issue 本文が長すぎます（上限 {MAX_BODY_CHARS} 文字）")
    if "\x00" in body:
        raise IssueFormatError("Issue 本文に NUL 文字があります")
    sections, duplicates = _split_sections(body.replace("\r\n", "\n"))
    english = not any(name in sections for name in REQUIRED_SECTIONS) and any(name in sections for name in SECTIONS_EN)
    goal, constraints, criteria = SECTIONS_EN if english else REQUIRED_SECTIONS
    for name in (goal, constraints, criteria):
        if name in duplicates:
            raise IssueFormatError(f"「## {name}」が複数あります")
        if not sections.get(name):
            raise IssueFormatError(f"「## {name}」がないか空です")
    return IssueSpec(
        goal=sections[goal],
        constraints=sections[constraints],
        criteria=parse_criteria(sections[criteria]),
        lang="en" if english else "ja",
    )
