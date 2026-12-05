from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_CATALOG_PATH = _ROOT / "catalog.json"
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_CAP_LIST = re.compile(
    r"^##\s+Selected capabilities\s*\n((?:- [^\n]+\n)+)",
    re.MULTILINE | re.IGNORECASE,
)


@lru_cache(maxsize=1)
def load_catalog() -> dict:
    return json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))


def catalog_by_id() -> dict[str, dict]:
    doc = load_catalog()
    return {c["id"]: c for c in doc.get("capabilities") or [] if isinstance(c, dict) and c.get("id")}


def manifest_capability_ids(manifest: dict) -> set[str]:
    out: set[str] = set()
    for item in manifest.get("capabilities") or []:
        if isinstance(item, str) and item.strip():
            out.add(item.strip())
        elif isinstance(item, dict) and item.get("id"):
            out.add(str(item["id"]))
    return out


def parse_request_capabilities(request_path: Path) -> list[str]:
    text = request_path.read_text(encoding="utf-8")
    ids: list[str] = []
    m = _FRONTMATTER.match(text)
    if m:
        try:
            import yaml
        except ImportError:
            yaml = None  # type: ignore
        if yaml is not None:
            doc = yaml.safe_load(m.group(1)) or {}
            raw = doc.get("capabilities")
            if isinstance(raw, list):
                ids = [str(x).strip() for x in raw if str(x).strip()]
    if not ids:
        m2 = _CAP_LIST.search(text)
        if m2:
            for line in m2.group(1).splitlines():
                line = line.strip()
                if line.startswith("- "):
                    ids.append(line[2:].strip())
    known = catalog_by_id()
    bad = [i for i in ids if i not in known]
    if bad:
        raise ValueError(f"unknown capabilities in request: {', '.join(bad)}")
    return ids


def capability_inject_text(capability_id: str, stage: str) -> str:
    stage_key = stage.lower().strip()
    if stage_key not in {"spec", "develop", "review"}:
        return ""
    path = _ROOT / capability_id / "inject.md"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    header = f"## {stage_key.capitalize()}"
    pat = re.escape(header) + r"\s*\n(.*?)(?=\n## |\Z)"
    m = re.search(pat, text, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""


def build_capability_inject_block(capability_ids: list[str], stage: str) -> str:
    if not capability_ids:
        return ""
    lines = ["## Selected capabilities — factory instructions", ""]
    meta = catalog_by_id()
    for cid in capability_ids:
        cap = meta.get(cid, {})
        name = cap.get("name", cid)
        block = capability_inject_text(cid, stage)
        lines.append(f"### {name} (`{cid}`)")
        lines.append("")
        if block:
            lines.append(block)
        else:
            lines.append(f"(No {stage} instructions for this capability.)")
        lines.append("")
    return "\n".join(lines).strip()