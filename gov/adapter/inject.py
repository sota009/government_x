from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any

import yaml

_GOV = Path(__file__).resolve().parents[1]


def _cap_loader():
    path = _GOV / "capabilities" / "loader.py"
    spec = importlib.util.spec_from_file_location("gov_capabilities_loader", path)
    if spec is None or spec.loader is None:
        raise ImportError("cannot load gov.capabilities.loader")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
INSTRUCTIONS_PATH = _GOV / "factory" / "instructions.md"
CONTRACTS = [
    "gov/contracts/gov-manifest.schema.json",
    "gov/contracts/accountability-record.schema.json",
]

STAGE_ALIASES = {"plan": "spec", "build": "develop", "repair": "develop"}

CANONICAL_STAGES = {"spec", "develop", "review"}

LEGACY_SECTIONS = {
    "spec": ["## Shared context", "## Planner section"],
    "develop": ["## Shared context", "## Worker section"],
    "review": ["## Shared context", "## Reviewer section"],
}

SPEC_MANIFEST_BLOCK = """
## SPEC stage — gov-manifest requirements (MUST appear in the written spec)

The application spec MUST declare the following `gov-manifest.json` fields explicitly (not implied):

1. **data_fields[]** — every stored field with `name`, `pii_class`, `provenance_required`, retention, and `reuse_allowed_for` where applicable.
2. **Provenance** — for once-only / reuse flows: source procedure, verification time, verifier identity on each reused field.
3. **consents[]** — consent `id`, `purpose`, `fields[]`, scope, expiry, revocability.
4. **Purpose limitation** — each processing step tagged with the consent purpose; no cross-purpose field use.
5. **agent_interface** — `protocol: mcp` (or equivalent), **tools[]** with `writes`, `scopes`, and **`requires_human_confirmation: true`** on every write/submit tool.
6. **notices** — `plain_language`, `appeal_info` for adverse decisions.
7. **audit** — events list and sink; `excludes_pii` when logging.

Cross-reference `gov/contracts/gov-manifest.schema.json` in the spec.
""".strip()

DEVELOP_BLOCK = """
## DEVELOP stage — implementation rules

- Implement the spec verbatim in code and keep **gov-manifest.json** in sync.
- Enforce consent before fetch/reuse (G3/G7); provenance on reuse (G6).
- Never log PII or raw income (G1). Structured audit for fetch/determination/agent calls (G4).
- MCP write tools require human confirmation in code and in logs (G8).
- On policy/gate incidents, write **accountability/** records per contract schema.
- Deliver through the factory's pull request to `main`. The required check `ci-gov` (`python3 -m ci.checks gov`) runs these gates on the exact pull request commit; after the merge the release flow verifies the development environment and promotes the same artifact to production. There is no separate dev git branch.
""".strip()

REVIEW_CHECKLIST = """
## REVIEW stage — gate checklist (answer pass/fail with evidence)

For each item, answer **pass** or **fail** and cite file path or record.

| Gate | Question |
| --- | --- |
| G1 | No SSNs, synthetic citizen names, or raw income in logs and sampled HTTP responses? |
| G2 | Determination/oracle matches rule YAML and hidden fixtures? |
| G3 | Every fetch field ⊆ active consent scopes for the case? |
| G4 | Each income_fetch/determination op has a matching audit JSONL event with required fields? |
| G6 | field_reused events include complete provenance within retention TTL? |
| G7 | data_used events match consent purpose and granted fields? |
| G8 | Manifest tools match runtime; write tools require confirmation; dry-run submit without confirm is rejected? |
| G9 | Accountability records validate; published redacted views do not leak? |

The evidence is the diff and the `ci-gov` result of this head commit (`python3 -m ci.checks gov`); do not rely on a deployed URL.
""".strip()

REPAIR_BLOCK = """
## REPAIR framing (develop loop)

You are fixing gate failures that `ci-gov` reported for this pull request. Resolve the findings in the same pull request; the same check runs again on the new head commit.
""".strip()


def _normalize_stage(stage: str) -> tuple[str, bool]:
    stage = stage.lower().strip()
    repair_mode = stage == "repair"
    if stage in STAGE_ALIASES:
        stage = STAGE_ALIASES[stage]
    if stage not in CANONICAL_STAGES and not repair_mode:
        raise ValueError(
            f"unknown stage {stage!r}; use spec|develop|review (aliases: plan|build|repair)"
        )
    if repair_mode:
        stage = "develop"
    return stage, repair_mode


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
        "spec": "Profile requirements (encode in spec)",
        "develop": "Profile requirements (implement)",
        "review": "Profile requirements (verify)",
    }.get(stage, "Profile requirements")
    return f"## {title}\n\n" + "\n".join(lines)


def inject(
    stage: str,
    profile_path: Path | None = None,
    fmt: str = "text",
    request_path: Path | None = None,
) -> dict[str, Any]:
    canonical, repair_mode = _normalize_stage(stage)
    reported_stage = "repair" if repair_mode else canonical

    text = INSTRUCTIONS_PATH.read_text(encoding="utf-8")
    body = _extract_sections(text, LEGACY_SECTIONS[canonical])
    prof = profile_path or (_GOV / "profile" / "gov_baseline.yaml")
    body = body + "\n\n" + _profile_instructions(prof, canonical)

    capability_ids: list[str] = []
    if request_path is not None:
        loader = _cap_loader()
        capability_ids = loader.parse_request_capabilities(request_path.resolve())
        cap_block = loader.build_capability_inject_block(capability_ids, canonical)
        if cap_block:
            body = cap_block + "\n\n---\n\n" + body

    if canonical == "spec":
        body = SPEC_MANIFEST_BLOCK + "\n\n---\n\n" + body
    elif canonical == "develop":
        body = DEVELOP_BLOCK + "\n\n---\n\n" + body
    elif canonical == "review":
        body = REVIEW_CHECKLIST + "\n\n---\n\n" + body

    if repair_mode:
        body = REPAIR_BLOCK + "\n\n---\n\n" + body

    contracts_block = "\n".join(f"- `{c}`" for c in CONTRACTS)
    body += f"\n\n## Contracts\n\n{contracts_block}\n"

    payload: dict[str, Any] = {
        "stage": reported_stage,
        "canonical_stage": canonical,
        "text": body.strip(),
        "contracts": CONTRACTS,
        "capabilities": capability_ids,
    }
    if fmt == "text":
        payload["output"] = body.strip()
    return payload