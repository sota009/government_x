from __future__ import annotations

import json
import sys
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

EventType = Literal[
    "gate_result",
    "incident_opened",
    "incident_status",
    "report_published",
    "promotion_decision",
]


def _ts() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class EventSink:
    """Emit canonical gov pack events for dashboards and pipeline loggers."""

    stream: Any = field(default_factory=lambda: sys.stdout)
    jsonl_path: Path | None = None
    webhook_url: str | None = None

    def emit(self, event_type: EventType, **fields: Any) -> dict[str, Any]:
        payload = {"ts": _ts(), "type": event_type, **fields}
        line = json.dumps(payload, separators=(",", ":"))
        if self.stream is not None:
            print(line, file=self.stream, flush=True)
        if self.jsonl_path is not None:
            self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)
            with self.jsonl_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        if self.webhook_url:
            req = urllib.request.Request(
                self.webhook_url,
                data=line.encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                urllib.request.urlopen(req, timeout=10)
            except Exception:
                pass
        return payload

    def gate_result(self, gate: str, status: str, findings: list[dict]) -> dict:
        return self.emit("gate_result", gate=gate, status=status, findings=findings)

    def to_dict(self) -> dict:
        return {
            "jsonl_path": str(self.jsonl_path) if self.jsonl_path else None,
            "webhook_url": self.webhook_url,
        }