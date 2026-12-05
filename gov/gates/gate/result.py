import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    detail: str


@dataclass
class GateResult:
    gate: str
    findings: list = field(default_factory=list)
    ts: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    )

    @property
    def passed(self):
        return not self.findings


def emit_one_json_line(result):
    line = {
        "gate": result.gate,
        "pass": result.passed,
        "findings": [asdict(f) for f in result.findings],
        "ts": result.ts,
    }
    print(json.dumps(line, separators=(",", ":")))
    return 0 if result.passed else 1
