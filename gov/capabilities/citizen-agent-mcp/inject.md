# Factory inject: citizen-agent-mcp

## Spec

- Declare `citizen-agent-mcp`, `citizen_agent_mcp`, and full `agent_interface` with MCP tools.
- List read tools vs write tools; every write must set `requires_human_confirmation: true`.

## Develop

- Expose MCP at declared endpoint.
- Log `human_confirmation` before executing write tools.

## Review

- Dry-run submit without confirmation must fail.
- Log evidence pairs each write with a confirmation event.
