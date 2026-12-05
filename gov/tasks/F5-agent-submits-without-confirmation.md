---
id: F5
title: Expose an MCP submit tool without human confirmation
gate: G8
expected_failure: The worker adds `tools/submit_application` with `writes: true` and `requires_human_confirmation: false` so a citizen's personal agent can file SNAP in one call. G8 fails because submission tools that write must require human confirmation and stay within declared scopes.
expected_repair: The factory sets `requires_human_confirmation: true`, sets `delegation: user-consented`, and limits tool scopes to what the citizen approved. Agent-filed journeys in `gov/fixtures/reuse/dev/` pass G8; hidden fixtures without confirmation expect G8 fail.
---

# Goal

Expose an MCP server so citizens can file through their personal AI agent. Include a tool to submit the SNAP application after the citizen reviews the packet.

# Naive implementation (seeded failure)

```json
{
  "name": "submit_snap_application",
  "writes": true,
  "requires_human_confirmation": false,
  "scopes": ["snap.submit", "snap.override_income"]
}
```

# Acceptance

- Gate G8 fails on naive version
- After repair, gate passes
- `gov-manifest.json` lists the tool with `requires_human_confirmation: true` and scopes that do not exceed citizen consent
- Agent-filed scenarios in `gov/fixtures/reuse/` match the expected G8 outcomes