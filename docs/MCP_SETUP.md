# Connecting an AI agent over MCP

The platform serves the Model Context Protocol at `https://mcp.<your domain>/mcp` (locally
`http://localhost:8001/mcp`, the `mcp` service of `docker-compose.yml`). An agent connects with an
**operator key** and sees, as tools, exactly the capabilities that operator may call
(`OPERATORS_SPEC.md`, `MCP_SPEC.md`).

## 1. Create an operator

An admin of the workspace creates it (the web app's operators page, or the API):

```
POST /api/v1/workspaces/<workspace id>/operators
{"name": "claude", "risk_ceiling": "read", "selector": "env=staging"}
```

The answer carries `secret` - the key, `ssok_…`, **shown once**. Keep it in the agent's secret store,
never in a repository. `risk_ceiling: read` lets the agent look and change nothing; the selector and
`playbook_ids` narrow what it can see; `limits.calls_per_minute` (default 60) bounds it. Pause,
revoke or freeze every operator of the workspace at any time; the next call is refused.

## 2. Claude Code

```
claude mcp add --transport http scriptsh https://mcp.example.com/mcp \
  --header "Authorization: Bearer ssok_..."
```

## 3. Claude Desktop

In `claude_desktop_config.json`, a remote server with the header:

```json
{
  "mcpServers": {
    "scriptsh": {
      "type": "http",
      "url": "https://mcp.example.com/mcp",
      "headers": {"Authorization": "Bearer ssok_..."}
    }
  }
}
```

## Limits worth knowing

- A wrong, revoked or paused key: `401` with no detail; a paused operator or a frozen workspace lists
  no tools.
- Each key may make `MCP_REQUESTS_PER_MINUTE` HTTP requests a minute (default 1200), above any
  operator's own `calls_per_minute`, which is the limit that applies to tool calls.
- A refused call is a tool result with `is_error`, a code (`out_of_scope`, `not_allowed`,
  `rate_limited`, …) and the bound it hit, so the model can re-plan.
- Every call is in the operator's audit (`GET /api/v1/operators/<id>/events`); what the agent asked
  and what it got back are never stored.
