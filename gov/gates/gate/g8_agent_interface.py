from pathlib import Path

from .common import app_root, load_manifest, parse_ts, read_jsonl_dir, tools_by_name
from .result import Finding


def run(args):
    root = app_root(Path(args.target))
    manifest, findings = load_manifest(root)
    if manifest is None:
        return findings

    ai = manifest.get("agent_interface")
    if not isinstance(ai, dict):
        return findings + [Finding(str(root / "gov-manifest.json"), 0, "missing_agent_interface", "no agent_interface")]
    if ai.get("protocol") != "mcp":
        findings.append(
            Finding(
                str(root / "gov-manifest.json"),
                0,
                "bad_protocol",
                f"agent_interface.protocol must be 'mcp', got {ai.get('protocol')!r}",
            )
        )

    declared = tools_by_name(manifest)
    for name, tool in declared.items():
        if tool.get("writes") and not tool.get("requires_human_confirmation"):
            findings.append(
                Finding(
                    str(root / "gov-manifest.json"),
                    0,
                    "writes_without_confirmation",
                    f"tool '{name}' has writes:true but requires_human_confirmation is not true",
                )
            )
        scopes = tool.get("scopes") or []
        if tool.get("writes") and not scopes:
            findings.append(
                Finding(
                    str(root / "gov-manifest.json"),
                    0,
                    "missing_scopes",
                    f"tool '{name}' must declare least-privilege scopes",
                )
            )

    logs = root / "logs"
    if not logs.is_dir():
        return findings + [Finding(str(logs), 0, "no_logs", "logs/ directory not found")]

    confirmations: set[str] = set()
    for path, n, event, _ in read_jsonl_dir(logs):
        if event is None:
            findings.append(Finding(path, n, "bad_json", "log line is not a JSON object"))
            continue
        if event.get("event") == "human_confirmation":
            cid = event.get("call_id") or event.get("tool")
            if cid:
                confirmations.add(str(cid))

    for path, n, event, _ in read_jsonl_dir(logs):
        if not event or event.get("event") != "agent_tool_call":
            continue
        tool_name = event.get("tool")
        call_id = event.get("call_id") or tool_name
        writes = event.get("writes", False)
        used_scopes = event.get("scopes") or []

        if tool_name not in declared:
            findings.append(Finding(path, n, "unknown_tool", f"agent called undeclared tool '{tool_name}'"))
            continue

        declared_tool = declared[tool_name]
        allowed = set(declared_tool.get("scopes") or [])
        extra = [s for s in used_scopes if s not in allowed]
        if extra:
            findings.append(
                Finding(
                    path,
                    n,
                    "out_of_scope",
                    f"tool '{tool_name}' called with scopes not in manifest: {', '.join(extra)}",
                )
            )

        if writes or declared_tool.get("writes"):
            key = str(event.get("call_id") or "")
            if not key or key not in confirmations:
                findings.append(
                    Finding(
                        path,
                        n,
                        "write_without_confirmation",
                        f"write tool '{tool_name}' (call_id={call_id!r}) has no human_confirmation event",
                    )
                )

    return findings