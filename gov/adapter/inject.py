from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

_GOV = Path(__file__).resolve().parents[1]
INSTRUCTIONS_PATH = _GOV / "factory" / "instructions.md"
CONTRACTS = [
    "gov/contracts/gov-manifest.schema.json",
    "gov/contracts/accountability-record.schema.json",
]

STAGE_SECTIONS = {
    "plan": ["## Shared context", "## Planner section"],
    "build": ["## Shared context", "## Worker section"],
    "review": ["## Shared context", "## Reviewer section"],
    "repair": ["## Shared context", "## Worker section", "## Factory operator section (vendor-run pipeline)"],
}


def _extract_sections(text: str, headers: list[str]) -> str:
    parts: list[str] = []
    for header in headers:
        pat = re.escape(header) + r"\s*\n(.*?)(?=\n## |\Z)"
        m = re.search(pat, text, re.DOTALL)
        if m:
            parts.append(m.group(0).strip())
    return "\n\n---\n\n".join(parts)


def _profile_instructions(profile_path: Path, stage: str) -> str:
    if not profile_path.is_file():
        return ""
    doc = yaml.safe_load(profile_path.read_text(encoding="utf-8")) or {}
    lines = []
    for req in doc.get("requirements") or []:
        if not isinstance(req, dict):
            continue
        instr = (req.get("factory_instruction") or "").strip()
        if not instr:
            continue
        gate = req.get("gate")
        label = req.get("id", "")
        gate_s = f" (gate {gate})" if gate else ""
        lines.append(f"- **{label}**{gate_s}: {instr}")
    if not lines:
        return ""
    title = {
        "plan": "Profile requirements (plan all gates)",
        "build": "Profile requirements (implement)",
        "review": "Profile requirements (verify)",
        "repair": "Profile requirements (fix failures)",
    }.get(stage, "Profile requirements")
    return f"## {title}\n\n" + "\n".join(lines)


def inject(stage: str, profile_path: Path | None = None, fmt: str = "text") -> dict[str, Any]:
    stage = stage.lower().strip()
    if stage not in STAGE_SECTIONS:
        raise ValueError(f"unknown stage {stage!r}; use plan|build|review|repair")

    text = INSTRUCTIONS_PATH.read_text(encoding="utf-8")
    body = _extract_sections(text, STAGE_SECTIONS[stage])
    prof = profile_path or (_GOV / "profile" / "gov_baseline.yaml")
    body = body + "\n\n" + _profile_instructions(prof, stage)

    if stage == "repair":
        body += (
            "\n\n## Repair loop\n\n"
            "Run `python3 -m gov.adapter check --target <app_dir> --format markdown` and apply each finding. "
            "Re-run check until exit 0.\n"
        )

    contracts_block = "\n".join(f"- `{c}`" for c in CONTRACTS)
    body += f"\n\n## Contracts\n\n{contracts_block}\n"

    payload: dict[str, Any] = {
        "stage": stage,
        "text": body.strip(),
        "contracts": CONTRACTS,
    }
    if fmt == "text":
        payload["output"] = body.strip()
    return payload