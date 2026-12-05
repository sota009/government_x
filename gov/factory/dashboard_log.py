"""Emit factory dashboard JSONL (gov/demo schema) from a live pipeline run."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _null_gate() -> None:
    return None


@dataclass
class DashboardLog:
    run_id: str
    path: Path
    lines: list[dict[str, Any]] = field(default_factory=list)

    def emit(
        self,
        *,
        task_id: str,
        event: str,
        actor: str,
        status: str,
        detail: str,
        attempt: int | None = None,
        gate: str | None = None,
        stage: str | None = None,
        pipeline_loop: str | None = None,
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "ts": _ts(),
            "run_id": self.run_id,
            "task_id": task_id,
            "event": event,
            "actor": actor,
            "status": status,
            "detail": detail[:500],
            "attempt": attempt,
            "gate": gate,
        }
        if stage is not None:
            row["stage"] = stage
        if pipeline_loop is not None:
            row["pipeline_loop"] = pipeline_loop
        line = json.dumps(row, separators=(",", ":"))
        self.lines.append(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return row

    def gate_from_check(self, task_id: str, gate: str, passed: bool, findings: list[dict], attempt: int) -> None:
        if findings:
            first = findings[0]
            detail = f"Government check {'passed' if passed else 'failed'}: {first.get('kind') or gate} — {first.get('detail', '')[:120]}"
        else:
            detail = f"Government check {'passed' if passed else 'failed'} ({gate})"
        self.emit(
            task_id=task_id,
            event="gate_result",
            actor="factory",
            status="pass" if passed else "fail",
            detail=detail,
            attempt=attempt,
            gate=gate,
            stage="gov_check",
        )