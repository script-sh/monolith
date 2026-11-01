# Agent wave - a control plane for AI agents on servers

**Written:** 2026-11-01. **Status:** A1 and A2 built; A0 (foundation) next, then A3. How A0-A5 and the planner are built:
`AGENT_PLATFORM.md`.

## Why

Writing a script is a commodity: any assistant writes bash. What nobody gives a team is a way to let an
AI agent **change servers without handing it a root shell**. An agent that runs commands over SSH
leaves no reviewed desired state, no approval, no idempotency, no drift check, no rollback and no
record of who allowed what. script.sh already has the pieces of that loop - a typed, gated IR,
policies, four-eyes, signed scripts, a pulling agent, run reports and drift checks. This wave closes
the loop so an agent can act through it.

**Positioning:** let AI operate your servers; nothing runs without being checked, approved and
recorded. The agent proposes typed steps; the platform gates them, a person approves, the platform
signs, the machine's own agent applies, and the result - per step - comes back to the agent and to
the audit trail. Every change can be rolled back.

Terraform provisions the machines and is a neighbour, not a competitor. Ansible configures them but
is written for people, with an open-ended surface (`shell`, Jinja) nobody can bound for an agent.
An assistant with SSH is fast and unbounded. The typed IR is what makes an agent's change checkable.

## Order

| # | Item | What it gives an agent |
|---|---|---|
| **A0** | **Foundation** (`AGENT_PLATFORM.md`): an event bus, a durable task queue and `app.worker`, a content-addressed blob store, the `/pull` byte cache, PgBouncer, OpenTelemetry | The channel, the MCP process and the planner stand on it |
| **A1** | **Rollback**: restore an earlier version as a new one (`ROLLBACK_SPEC.md`) | Any change can be undone in one call, through the same gate and approval |
| **A2** | **Machines as entities**: enrolment with a per-machine credential, labels and groups, heartbeat, **facts** (OS, arch, packages, services, disk, memory) | It sees the fleet and plans against what is there |
| **A3** | **Command channel**: jobs - apply a version, check for drift - addressed to a machine or a group, taken by `scriptsh agent` over a long poll, results per step | It acts on machines instead of only publishing |
| **A4** | **Operators as principals** (`AGENT_PLATFORM.md` G12): workspace-scoped operator keys that may **propose** but never approve; a change request = proposed version + target machines -> approval -> jobs | Nothing it proposes runs until a person says so |
| **A5** | **MCP server** over A1-A4: machines and facts, propose and validate, request approval, apply, read results and drift, roll back | Claude, GPT or any MCP client can use the platform |
| **A6** | **Module registry** (one place per module: schema, gate rules, per-family bodies, drift guards, label), **handlers** (run a step only when another changed), **changed/unchanged per step** in reports, frontend types generated from `openapi.json` | A richer vocabulary, exact feedback, cheaper growth |

Each item gets its own spec before code, in the format of the other `*_SPEC.md` files, and ships
backend, frontend and CLI together when it touches them. Our own agent, the **planner**, comes after A5
as one more MCP client, once workspaces can bring their own model key (`AI_PROVIDERS_PLAN.md` steps 1-3).

## Out of scope for the wave

Windows, Kubernetes, a hosted
agent runtime, pricing.
