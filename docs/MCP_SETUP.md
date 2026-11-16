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

## What an agent can do

- `risk_ceiling: read`: `list_machines` and `get_machine` (each machine with the playbooks it uses),
  `list_playbooks`, `get_playbook`, `get_version`, `list_versions`, `get_playbook_stats`,
  `list_playbook_machines`, `list_jobs`, `get_job` (per-step results, never the log),
  `list_vulnerabilities`, `get_analysis`, `list_modules`, and `explain_version` (the version in plain
  words, from the workspace's own `explain` model; a version that model already explained costs nothing).
- `risk_ceiling: propose` adds `validate_steps` (the publish gate on proposed steps, nothing stored),
  `open_change_request`, `propose_rollback` and `propose_playbook` (a new playbook; only an operator with
  every playbook may propose one) - a person approves before anything is published or
  run), `get_change_request`, `list_change_requests`, `withdraw_change_request`, and
  `request_drift_check` (check jobs that change nothing, at once, no approval), and `generate_steps` (a
  draft from a description with the workspace's own `generate` model, checked by the publish gate and
  stored nothing - pass its `steps` to `propose_playbook` or `open_change_request` to keep them).
- Both AI capabilities use **only the workspace's own model** and spend its AI budget; an operator never
  reaches the platform's model. Without a usable assignment they answer `ai_unassigned` (`bound:
  ai_assignment`); then `ai_budget_exceeded`, `ai_cost_unknown`, `ai_insufficient_funds`, `ai_invalid_key`,
  `ai_rate_limited` (the provider's throttle, with `retry_after` - not the operator's own `rate_limited`) and
  `ai_provider_down`.
- A proposal carries a `rollout` (`machine_ids` or a selector, within the operator's selector, at
  most `limits.max_machines`); approved, it is applied as the operator. An operator keeps at most
  `limits.open_change_requests` pending requests and starts at most `limits.checks_per_day` checks.

- `list_machines` also takes `playbook_id`: only the machines that pulled or applied that playbook in the
  last 30 days, decided before the `limit` is applied.
- Every workspace also has its own **assistant** operator (`kind: assistant`), which belongs to the web
  chat and has no keys to hand out (`409 operator_kind`). The `X-Assistant-Session` header it uses is
  **ignored for an external key**: sending it changes nothing about what an external operator sees or may
  call. The model gateway `POST /assistant/model` on the same process refuses an external key with
  `403 operator_kind` before reading anything else; in production it is reachable only on the compose
  network (`mcp:8001`), not at `mcp.$DOMAIN`, whose router serves `/mcp` alone.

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
