"""Which government capabilities a spec issue selected, and what the factory knows about each.

The ids come from the marker the intake writes (read by runner.service_contract, the one reader of
that marker) and count only when the catalog of this checkout lists them. Issue text never adds one.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
GOV = REPO / "gov"
CATALOG = GOV / "capabilities" / "catalog.json"
PROFILE = Path(__file__).resolve().parent / "profile.json"


class SelectionError(ValueError):
    """The selection of an issue cannot be trusted as written (bad marker or unknown id)."""


@dataclass(frozen=True)
class Capability:
    id: str
    name: str
    manifest_key: str
    contract: dict[str, Any]  # the object required under manifest_key
    observe: tuple[str, ...]  # gates of the pack that judge this capability's behaviour: they need observed records
    source: str | None  # where such records can be observed (profile "sources"); None: nowhere in this factory
    why: str


@lru_cache(maxsize=1)
def profile() -> dict[str, Any]:
    """The factory's own mapping: capability -> the pack's gates that judge its behaviour, and where that
    behaviour can be observed."""
    return json.loads(PROFILE.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def capabilities() -> dict[str, Capability]:
    """Every capability of the pack's catalog, with its manifest contract and its place in the profile."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    mapped = profile()["capabilities"]
    out = {}
    for item in catalog["capabilities"]:
        cid, key = item["id"], item["manifest_key"]
        contract = json.loads((CATALOG.parent / cid / "manifest-contract.json").read_text(encoding="utf-8"))
        scope = mapped[cid]  # a capability the profile does not justify is an error, not an unchecked one
        out[cid] = Capability(cid, str(item.get("name") or cid), key, contract[key], tuple(scope["observe"]),
                              scope["source"], str(scope["why"]))
    return out


def known(ids: Any) -> tuple[str, ...]:
    """`ids` as a tuple when every one is a catalog id; SelectionError otherwise."""
    listed = capabilities()
    bad = [str(i) for i in ids if i not in listed]
    if bad:
        raise SelectionError("カタログにない行政機能の ID です: " + ", ".join(sorted(bad)[:5]))
    return tuple(dict.fromkeys(ids))


def selected_ids(issue_body: object) -> tuple[str, ...]:
    """Capability ids of a spec issue body; () when the issue selected none (no marker)."""
    from runner.service_contract import ContractError, selected_capabilities

    try:
        return known(selected_capabilities(issue_body))
    except ContractError as exc:
        raise SelectionError(str(exc)) from None


def not_observable(cap: Capability, available: Any) -> str:
    """Why the behaviour of `cap` cannot be observed when the sources in `available` exist; "" when it can."""
    gates = "・".join(cap.observe)
    if cap.source is None:
        return (f"機能 {cap.id} は、ゲート {gates}（{cap.why}）が見る実行時の記録を必要とします。"
                "それを記録するランタイムがこのファクトリーにはなく、観測できないため合格にできません")
    if cap.source not in available:
        need = profile()["sources"][cap.source]["capability"]
        return (f"機能 {cap.id} は、ゲート {gates}（{cap.why}）が見る実行時の記録を必要とします。"
                f"観測できるのは {need}（app/service.json が宣言する行政手続き API）があるときだけです")
    return ""


def not_verifiable(ids: Any) -> list[str]:
    """Reasons a selection can never pass ci-gov: a capability whose behaviour this factory cannot observe."""
    listed, sources = capabilities(), profile()["sources"]
    available = {name for name, source in sources.items() if source["capability"] in ids}
    return [reason for reason in (not_observable(listed[cid], available) for cid in ids) if reason]
