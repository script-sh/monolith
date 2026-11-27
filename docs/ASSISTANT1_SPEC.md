# Assistant.1 - the assistant operator, chats, the gate, the model gateway, `app.assistant`

**Written:** 2026-11-15. **Status:** approved by spec-critic on round 2; r2 advisories folded in (r1 rejected:
the model gateway admitted external, frozen and paused operators, and the assistant process could rewrite the
session, spend and allowance state it is bounded by). Stage 5 of `ASSISTANT_SPEC.md` (build-order row
"Assistant.1: `kind`, the assistant operator, sessions (T1-T4), `app.assistant`, `show()`, S2's gate, S4"),
backend only; stage 6 is the chat panel. **Amends** `ASSISTANT_SPEC.md` (O1 replaced by a free daily allowance;
S1 the assistant exists in every workspace without enabling; S5 personal workspaces; S6 navigation executed by
the browser; S15 no separate Resume - a message continues a paused chat; T2 connection; the planner graph
becomes a supervisor with specialists), `AI_PROVIDERS_SPEC.md` (AP16 `agent` platform route; AP22 two columns;
AP30 inside a session; its Q7 answered), `OPERATORS_SPEC.md` (`kind`; the 20-operator count; the live-name
index; per-person limits for the assistant), `CHANGE_REQUESTS_SPEC.md` (`requested_for_user_id`; the pending
limit per person for the assistant), `MCP_SPEC.md` (the session header, a second route, the production router
rule, allowed hosts), `CAPABILITIES_WAVE2_SPEC.md` (`list_machines` and the Fleet list gain `playbook_id`;
`request_drift_check`'s `job_ids` typed as ids), `SPEED_AND_SIGHT_SPEC.md` (a third direct-to-`db` process).
**Builds on** `AGENT_PLATFORM.md` (G3, G7, G12, G14-G22, the planner), `OPERATORS_SPEC.md`, `MCP_SPEC.md`,
`AI_PROVIDERS_SPEC.md` 4a-4d, `TASK_QUEUE_SPEC.md`, `COMMAND_CHANNEL_SPEC.md` (the long-poll pattern).

## Why

Stages 1-4 built everything the assistant calls: capabilities, MCP, change requests, providers, metering.
Nothing yet lets a **person** talk to an agent that uses them under that person's rights. This stage adds the
agent - one supervisor and four specialists in a LangGraph process that is a strict MCP client - the chats it
lives in, and the gate rule that keeps it from doing anything the person could not. The chat is the
platform's main surface: every user has it, in their personal workspace and in each organisation.

## Owner decisions (answers of 2026-11-15)

| # | Decision |
|---|---|
| **O1** (amended) | The assistant may run on the **platform's key** for any person within a **free daily allowance of $0.50 per person**, counted in dollars by the ledger, in Redis, failing closed. A workspace with its own `agent` assignment uses its own key and budget and is not bound by the allowance. The deployment can turn the platform route off for the assistant (`PLATFORM_AI_FALLBACK_AGENT`, default **true**). Platform-route calls are metered (`source = 'platform'`) so the free tier's real cost is visible. The allowance also applies in organisations without an `agent` assignment |
| **O2** | On the platform route machine facts may reach the model (S16) |
| **O4** | Chats are kept **90 days**; admins cannot read members' chats |
| O3, O5 | Standing approvals / `act` (stage 7) and triage with its system session (stage 8) are out of scope |
| **Everyone** | The assistant **appears immediately** in every workspace, personal and organisation, with no admin enabling it. Admins **tune** it on the Operators tab - ceiling, allowlist, selector, playbook list, pause, and an off switch - in personal workspaces too (the owner is the admin). Its key endpoints stay refused (S1) |
| **Chats** | A session **is** a chat, as in Claude: a list of chats, continue one or start a new one. A message to a paused chat **continues it** with a fresh per-chat allotment (no separate Resume). A chat has a **title** (renamable) and its person may **delete** it; audit rows stay |
| **Multi-agent** | A supervisor hands a request to specialists, each with its own prompt and a narrow set of capabilities; a navigation specialist moves the person's UI through typed, allow-listed destinations |
| **Defaults** | Per-chat allotment $1.00 and 500 000 tokens; the assistant operator's default ceiling `propose` |
| **Harness** | The chat will grow a harness of tools and integrations; the extension rule is H1-H3 below |

## Facts (verified in the code, 2026-11-15)

- `authenticate` checks only the key, the operator not revoked and the workspace alive
  (`application/capabilities/pipeline.py:80-93`); frozen and paused are checked only inside `refusal(operator,
  frozen, name, cls)` (`:96-121`), the one predicate for `InvokeCapability._run` and `CapabilityGate.listable`
  (`gate.py:77-89`); `execute(bearer, name, raw)` takes no session (`pipeline.py:143`); the limiter key is
  `operator:calls:<operator_id>` (`:199-220`). `OperatorPrincipal` has no session field
  (`common/policies/access_policy.py:74-81`); `assert_operator_can` has `workspace_id`, `playbook_id`,
  `machines`, `creates_playbook` (`:98-105`).
- MCP: `BearerGate` admits in its own request scope (`mcp/app.py:121-146`); handlers call `listable(admission)`
  and `execute(admission.key, name, args)` (`:61-63`, `:80-84`); routes `/health`, `/mcp` (`:179-181`).
  Production routes the whole host `Host(mcp.${DOMAIN})` (`deploy/compose.prod.yml:61`), `MCP_ALLOWED_HOSTS:
  mcp.${DOMAIN}` (`:58`); development publishes `mcp` on `127.0.0.1:8001` (`docker-compose.yml:245`).
- `ResolveModel.resolve` returns `None` for `Purpose.AGENT` before the platform (`application/ai/resolve.py:75`);
  a platform `Route` carries no prices (`:111-124`), so `LedgerCallback` prices it at nothing and reserves only on
  a workspace route (`infrastructure/ai/ledger.py:72-77`, `:120-136`). `ModelClients.for_` unseals the provider
  key in infrastructure (`model_clients.py:63-101`); AP18's `for_workspace` was not built.
- `AiSettings` (`core/config/settings.py:471-478`); the generation quota is a per-user Redis count failing
  closed (`playbooks/services/generation_quota.py`).
- Operators: live-name index `(workspace_id, lower(name)) WHERE revoked_at IS NULL` (`models/operator_model.py:29-35`);
  operators cascade with their workspace (`:40`); `count_live` counts every live operator
  (`operators/use_cases.py:111`); `_submit` counts pending requests per operator (`change_requests/use_cases.py:263-265`)
  and re-checks operator state under the row lock after the gate (`:255-262`); `withdraw` and `supersedes` move by
  `operator_id` only (`:299-312`, `:361-370`). Nothing in `application/` refuses a personal workspace except
  renaming it (`workspaces/use_cases.py:115`). `workspace_events.actor_id` is nullable (`models/policy_model.py:117`).
- The frontend shows Operators, AI and Requests **only for organisations** (`frontend/src/features/workspaces/ui/workspace-settings.tsx:486-491`,
  `widgets/app-shell/app-shell.tsx:118`). `/fleet` takes `q`, `selector`, `status`, `page` (`shared/config/routes.ts:19-24`);
  the Fleet REST list takes `selector`, `q`, `status`, `limit`, `offset` (`routers/fleet.py:191-206`) - no playbook
  filter. Workspace tabs (`workspace-settings.tsx:368-392`), machine tabs (`fleet/ui/machine-detail.tsx:45-47`).
- `get_machine` outputs `facts: dict | None` (`capabilities/reads.py:163`); `request_drift_check` outputs
  `job_ids: list[str]` (`capabilities/proposals.py:352`); `CAPABILITIES` holds 23 entries (`capabilities/__init__.py:53-79`).
- `Signal` is `tasks`, `notifications`, `jobs` (`common/ports/event_bus.py:11-14`); channels
  `scriptsh:signal:<signal>[:<key>]` (`infrastructure/messaging/redis_event_bus.py:20-28`). Redis (`redis:8-alpine`)
  runs with one password user through `--requirepass` (`docker-compose.yml:66-67`).
- The runtime role is DML-only on `public`, `USAGE` on `public` revoked from `PUBLIC`, default privileges only in
  `public` (`docker/postgres-init/10-app-role.sh:22-31`).
- import-linter (`pyproject.toml:168-212`); the MCP contract uses `allow_indirect_imports = "True"` (`:196`).
  `langgraph` is **not** a dependency (`uv.lock`: `langchain-core 1.7.6`, `mcp 2.3.0`, `psycopg 3.3.4`).
- Not verifiable offline at writing: the current `langgraph` / `langgraph-checkpoint-postgres` releases and their
  source. Statements about them are marked **(verify)** and each has a test or a fallback.

## Harness principle

| # | Rule |
|---|---|
| **H1** | **A new tool is a new capability** (G3): one class in `CAPABILITIES`; the gate, the session cap, the limits, `operator_events` and MCP come with it. The assistant process never gets a tool that reaches the platform any other way; its only local tools produce parts (`show`, `navigate`) or route (`route`, `reply`) |
| **H2** | **A new integration is a capability or a specialist.** A specialist is a roster entry - name, prompt file, capability names, local tools - not a code path |
| **H3** | **The roster is data**: `src/app/assistant/roster.py` holds one immutable table; the supervisor's `route` enum, its routing description and each specialist's tool list are derived from it; the graph is built by one loop over it. Adding a specialist or a capability to one changes that table and a prompt, never the turn loop, the gate or the gateway. A test builds the graph from a roster with a sixth entry |

## Decisions

### Identity - the assistant operator (S1)

| # | Decision | Reason |
|---|---|---|
| **A1** | `operators.kind varchar(10) NOT NULL DEFAULT 'external' CHECK IN ('external','assistant')`. `uq_operators_live_name` gains `AND kind = 'external'`; new `uq_operators_live_assistant (workspace_id) WHERE kind = 'assistant' AND revoked_at IS NULL`. `count_live` counts `kind = 'external'` only. Name fixed: `Assistant` | One per workspace, never counted, never colliding with an operator an admin named "Assistant" |
| **A2** | **It exists in every live workspace.** Created in the transaction that creates a workspace (a user's personal one at sign-up, an organisation at creation) and by 5a's migration for every existing live workspace; `workspace_events` `assistant.created` (actor null for the backfill). `EnsureAssistant` runs on every chat creation: it first reads the live assistant operator and its sealed key **without a lock**, and only when one is missing takes the workspace row lock, re-checks and creates - a missed path heals itself without serialising chat starts. Default bounds: ceiling **`propose`**, no allowlist, selector or playbook list, `limits.calls_per_minute = 60` and `open_change_requests = 5`, **per person** (A50) | The owner: it appears immediately; admins tune, they do not enable |
| **A3** | The operator lists on the Operators tab like any other, with `kind` in `Operator`; `PATCH`, pause, resume and freeze work unchanged; `DELETE /operators/{id}` on it and `PUT /workspaces/{id}/assistant {enabled: false}` (MANAGE) both mean **off**: `workspace_policies.assistant_off = true` (its own upsert, the O8 rule), the operator and its key revoked, its sealed key deleted, every active chat `ended`. `{enabled: true}` clears the flag and creates a new operator at once. `GET /workspaces/{id}/assistant` (VIEW) answers `{enabled, operator_id, usable, source: workspace\|platform\|none, model, allowance: {limit_usd, spent_usd}\|null}` | Revoke must stay off; a personal workspace's owner is its admin |
| **A4** | The key: an ordinary `ssok_` key (sha256 in `operator_keys`, so `authenticate` is unchanged) **plus** `assistant.operator_keys(workspace_id uuid PK REFERENCES workspaces ON DELETE CASCADE, operator_id uuid NOT NULL, sealed bytea NOT NULL, created_at)`, sealed with AES-GCM (`SecretBox`) under `ASSISTANT_KEY` (`secrets/assistant_key`, 64 hex, `make secrets`), context `b"assistant_key:" + operator_id.bytes`. Minted **at first chat** by `EnsureAssistant` (the migrator has no `ASSISTANT_KEY`, so the backfill makes operators without keys). Mounted on `api` and `assistant` only, not in the shared `api_secrets` anchor. Unset on `api`: chat creation answers `503 assistant_unavailable` | S1; a purged workspace takes its sealed key with it; honest limit: the API holds the sealing key, so "unsealed only by `app.assistant`" is a property of the code |
| **A5** | The REST key endpoints refuse an `assistant` operator: `POST /operators/{id}/keys`, `DELETE …/keys/{key_id}` → `409 operator_kind` | S1 |
| **A6** | **The unsealed key never leaves the process's memory of one turn**: it is not in graph state, a checkpoint, a part, a log record, an exception message or an OTel attribute; the MCP client and the gateway client receive it as a header value only | Retention and traces must not hold a credential |

### Chats - sessions, messages, wake-ups (T1, T3, S13)

| # | Decision | Reason |
|---|---|---|
| **A7** | Schema **`assistant`**, owned by the schema owner, our tables in our models (`schema="assistant"`) under Alembic. `assistant.sessions(id uuid v7, workspace_id → workspaces ON DELETE CASCADE, user_id bigint → users ON DELETE CASCADE, operator_id uuid NOT NULL, title varchar(200) NOT NULL, title_set_by_person bool NOT NULL DEFAULT false, state varchar(10) CHECK IN ('active','paused','ended'), pause_reason varchar(40) NULL, paused_at_seq bigint NULL, stop_requested_at NULL, deleted_at NULL, last_seq bigint NOT NULL DEFAULT 0, spent_input_tokens bigint, spent_output_tokens bigint, spent_usd numeric(12,6), allotment_usd numeric(12,6), allotment_tokens bigint, created_at, last_activity_at, ended_at)`, index `(workspace_id, user_id, last_activity_at DESC) WHERE deleted_at IS NULL` | T1; caps live where the gateway and the gate read them |
| **A8** | **Title by truncation**, no model call: the first message's text, whitespace collapsed, cut at the last word boundary within 80 characters, `…` appended when cut. `PATCH {title}` (1-200) sets it and `title_set_by_person` | No money spent on a title; the person renames |
| **A9** | `assistant.messages` - append-only, **partitioned by month on `created_at`** (G22), PK `(session_id, seq, created_at)`, `workspace_id`, `turn_id uuid`, `role` (`person`, `assistant`), `agent varchar(20) NULL`, `kind varchar(20)` (A44's part kinds), `body jsonb` with `schema: 1`. No foreign keys. `seq` comes from `UPDATE sessions SET last_seq = last_seq + 1, last_activity_at = now() … RETURNING last_seq` **in the inserting transaction**: the row lock serialises a chat's writers, so commit order is `seq` order. `assistant.messages_maintain()` (SECURITY DEFINER, the `operator_events_maintain` construction) keeps three months ahead and drops partitions whose month ended more than 90 days ago | T3's cursor must be gap-free per chat |
| **A10** | `assistant.wakeups(id uuid v7, session_id → sessions ON DELETE CASCADE, workspace_id, user_id bigint, state CHECK IN ('queued','running','done','dead'), attempts int, lease_token uuid NULL, lease_until NULL, run_at, created_at)`; `uq_wakeups_queued (session_id) WHERE state = 'queued'` (a second message while one waits coalesces, `ON CONFLICT DO NOTHING`); `uq_wakeups_running (session_id) WHERE state = 'running'` (one turn per chat; a racing claim that violates it is skipped). **Only the API enqueues**, in the transaction of the person's message; `Signal.ASSISTANT` after commit | T1, T2 |
| **A11** | `Signal` gains `ASSISTANT` (unkeyed: a wake-up exists) and `ASSISTANT_SESSION` (keyed by chat id: a part was written). The process publishes with its own Redis client; a test compares its channel constants with `redis_event_bus.channel(...)` | It may not import infrastructure; a hint stays a hint (G19) |
| **A12** | **A message continues a paused chat** - one rule, `assistant.continue_paused(session_id) -> bool` (SECURITY DEFINER, owned by the schema owner, `EXECUTE` for `monolith_app` and `monolith_assistant`): when the chat is `paused` **and** a `person` message exists with `seq > paused_at_seq`, it sets `state = 'active'`, clears `pause_reason` and `paused_at_seq`, grants a fresh allotment (`allotment_usd = spent_usd + ASSISTANT_SESSION_USD`, `allotment_tokens = spent tokens + ASSISTANT_SESSION_TOKENS`) and returns true; otherwise it changes nothing. The API calls it in the transaction that appends a message to a paused chat; **the process calls it when it claims a wake-up for a paused chat** (a message that arrived while a turn was still running and then paused - F-r2-2): true → the turn runs, false → the wake-up is `done` and nothing is lost because no newer message exists. Each grant consumes a pause and needs a person message newer than it, which the process cannot write (A30). The process resumes the interrupted node with `Command(resume=…, update={"conversation": [new messages]})` **(verify: resume and update in one `Command`; fallback: the pending interrupt is dropped and the messages start a new turn on the same thread, losing only the interrupted node's in-flight scratch)**. The daily allowance and the budget still bound it; an organisation that wants a hard bound sets a budget (stated in `GENERATION_SETUP.md` and `FRONTEND_INTEGRATION.md`) | The owner's chat model: sending is consent to spend; no message is left unanswered |
| **A13** | **Delete**: `DELETE /assistant/sessions/{id}` sets `deleted_at` and `state = 'ended'` in one statement; from that commit the chat is invisible, the gate refuses it (A15) and the gateway too; the process's retention loop (A49) removes its messages, wake-ups, checkpoints and row within an hour. `operator_events` and `ai_usage` rows stay (their `session_id` is then a dangling id) | O4; audit outlives content |

**HTTP** - `/api/v1`, the person's JWT. A chat of another person, a deleted one, or one of a workspace the
caller no longer belongs to is `404`.

| PR | Method and path | Who | Body | Answer | Errors |
|---|---|---|---|---|---|
| 5a | `GET /workspaces/{id}/assistant` | VIEW | - | A3's shape | 403 |
| 5a | `PUT /workspaces/{id}/assistant` | MANAGE | `{enabled}` | the same | 403 |
| 5b | `POST /workspaces/{id}/assistant/sessions` | VIEW | `{text (1-4000), context?}` | `201 Session` (the first message appended, a wake-up queued) | 409 `assistant_disabled`; 503 `assistant_unavailable` |
| 5b | `GET /workspaces/{id}/assistant/sessions?limit=&before=` | VIEW | - | the caller's own chats, newest activity first | 403 |
| 5b | `GET /assistant/sessions/{id}` · `PATCH {title}` · `DELETE` | its person | - | `Session` · `Session` · `204` | 404 |
| 5b | `POST /assistant/sessions/{id}/messages` | its person, still VIEW | `{text (1-4000), context?}` | `202 {seq}` (A12 when paused; clears `stop_requested_at`) | 409 `session_ended`; 429 `assistant_rate_limited` (20 a minute per person, fails open) |
| 5b | `GET /assistant/sessions/{id}/messages?after=&limit=` | its person | - | `{items: [Part]}` by `seq` | 404 |
| 5b | `GET /assistant/sessions/{id}/stream?after=` (or `Last-Event-ID`) | its person | - | SSE: `id: <seq>`, `event: part`, `data: Part`; a comment every 15 s; closes after 5 min | 404 |
| 5b | `POST /assistant/sessions/{id}/stop` | its person | - | `202` | 404 |

`Session = {id, workspace_id, title, state, pause_reason, spent_usd, created_at, last_activity_at}`. `context` is
a destination (A43's shape and table), validated against that allow-list and given to the model as
**untrusted** text. The stream holds **no database connection while it waits** (`Signal.ASSISTANT_SESSION`,
keyed); **every wake and timeout re-reads with the ownership and membership join**, so a person removed from
the workspace or a deleted chat closes the stream at the next wake (≤ 15 s).

### The gate (S2, T4, S4, S16)

| # | Decision | Reason |
|---|---|---|
| **A14** | Port `AssistantSessions.live(session_id) -> LiveSession \| None` (`application/common/ports/assistant_sessions.py`), `LiveSession = {session_id, workspace_id, user_id, role, state, stop_requested, over_allotment}`, the role read live from `workspace_members`, the user not deleted, `deleted_at IS NULL`. Adapter in `infrastructure/persistence` over the monolith's own model | T4 |
| **A15** | **One shared function for standing** - `standing(holder, frozen, session) -> OperatorRefusedError \| None` in `pipeline.py`: frozen → `workspace_frozen`; paused → `operator_paused`; for `kind = 'assistant'`: no session, another workspace's, not `active`, deleted, `stop_requested`, or a person no longer a member → `session_required`. `refusal(holder, frozen, session, name, cls)` = `standing(...)` then unknown → ceiling ∩ cap → allowlist. `InvokeCapability`, `CapabilityGate.listable` **and** the model gateway (A20) call it; no second copy of these rules exists. The session part is ignored for `external` | F-r1-2; M2's one predicate |
| **A16** | The cap: **min(operator ceiling, grant cap)**, cap = `read` for VIEW, `propose` for EDIT and MANAGE (`act` only in stage 7). MCP passes `X-Assistant-Session` to `listable(admission, session_id)` and `execute(bearer, name, raw, *, session_id)`, so a viewer's chat lists no `propose` tool | S2 |
| **A17** | `OperatorPrincipal.session: SessionGrant \| None` (`session_id`, `user_id`, `manages`). `assert_operator_can` gains `requested_for_user_id`: given, with a session, without `manages`, and not the chat's person → `out_of_scope`, `bound: session`. `withdraw` and every `supersedes` read the target first and pass its (immutable) `requested_for_user_id`. `_submit`'s re-check under the operator row lock **also re-reads `AssistantSessions.live`** when `caller.session` is set and refuses `session_required` | S2; F-r1-11 |
| **A18** | `change_requests.requested_for_user_id bigint NULL REFERENCES users ON DELETE SET NULL`, set from the grant at open; REST `ChangeRequest` gains `requested_for: {user_id, username} \| null` (*Asked by*). `operator_events.session_id uuid NULL` (metadata-only add on the partitioned parent); `OperatorEvent` REST gains it | S4 |
| **A19** | **S16**: on a call with a grant, after output validation, every field a capability lists in `fact_fields: ClassVar[tuple[str, ...]]` (`get_machine`: `facts`) is set to `null` unless `ResolveModel.usable(workspace, agent, platform_allowed=PLATFORM_AI_FALLBACK_AGENT)` is a route. External operators are unaffected | P15 under O2; with the flag on this strips only when no model would read the output - kept as the guard behind O2 |
| **A50** | **Per-person limits under one operator**: for `kind = 'assistant'` the limiter key is `operator:calls:<operator_id>:user:<user_id>` and the pending-request limit counts `requested_for_user_id = <person>` (under the operator row lock, as today); the operator's `calls_per_minute` and `open_change_requests` are per person. The workspace's money stays bounded by its budget or each person's allowance | F-r1-10 |
| **A51** | Inside a chat, `generate_steps` / `explain_version` resolve as the person would: `platform_allowed = PLATFORM_AI_FALLBACK`, `Caller(user_id = person, operator_id, session_id)` - a platform route spends that person's generation quota; external operators keep AP30. With a grant, `InvokeCapability` refuses both with `session_cap` when `LiveSession.over_allotment`, and their settle adds to the chat's spend (A23) | `ASSISTANT_SPEC.md` "like its own model"; F-r1-14 |
| **A53** | **Every id a capability outputs is typed as one**: `request_drift_check`'s `job_ids` becomes `list[UUID]` (the JSON stays strings; the schema gains `format: uuid`). A test walks every output model in `CAPABILITIES` and requires every field named `id`, `*_id` or `*_ids` to declare `format: uuid` | F-r2-5: A42's `seen_ids` reads only typed positions |

### The model gateway - answering Q7

| # | Decision | Reason |
|---|---|---|
| **A20** | **`app.assistant` never holds a provider key and never talks to a provider.** It calls `POST /assistant/model` on the **`mcp` process** with its key and `X-Assistant-Session`. Order: (1) `authenticate` (else `401`); (2) **`kind != 'assistant'` → `403 operator_kind`**, before anything else is read; (3) `standing(...)` (A15) → `409 workspace_frozen` / `operator_paused`, `403 session_required`; (4) allotment (A21); (5) `ResolveModel.resolve(ws, AGENT, platform_allowed = PLATFORM_AI_FALLBACK_AGENT)`; (6) `unit_of_work.rollback()`; (7) port `AgentModel.complete(route, caller, request)` through `ModelClients.for_` and the unchanged `LedgerCallback`. Rejected: a shared LangChain package (`ModelClients` needs `PROVIDER_KEY`, and the ledger writes `ai_budgets`, `ai_reservations`, `ai_usage`, `ai_providers` - outside T2's role); a route on the API (a model call holds a worker for up to `3 × GENERATION_TIMEOUT_SECONDS`, which M3 moved agent traffic out of the API to avoid). Cost: one internal hop per call and no token streaming | T2 physical; F-r1-1, F-r1-2; metering unchanged (G16) |
| **A21** | Before the call, from the chat row in the request's session: `spent_usd ≥ allotment_usd` or tokens over theirs → `409 session_cap`. Settle adds tokens and cost to the chat (A23). Specialists bind tools with `parallel_tool_calls=False` and the tool node runs calls one at a time, so a chat's calls are sequential and the overshoot is at most one call | S15 where the money is |
| **A22** | Layering: `AssistantModelGate` in `application/capabilities/assistant.py` (the one package `mcp` may import); the port's wire shape is plain JSON (OpenAI chat-message dicts, OpenAI function tools, `tool_choice: auto \| required \| <name>`), so `application` names no LangChain type; adapter `infrastructure/ai/agent_model.py` (`convert_to_messages`, `bind_tools`, `ainvoke`, `convert_to_openai_messages`). **R1 and R27 hold**: one connection at a time per request, none during the call | G20, R18, R1, R27 |
| **A23** | `Caller` gains `session_id`; `ai_usage` gains `session_id uuid NULL`, `agent varchar(20) NULL` (additive on the partitioned parent); settle runs `UPDATE assistant.sessions SET spent_* = spent_* + …` in its transaction **as `monolith_app`**. Every model call of every agent is one `ai_usage` row, `purpose = 'agent'`, `source` `workspace` or `platform`, `user_id` the person, `operator_id` the assistant | Per-call metering; the free tier's cost visible per agent |
| **A24** | Request `{agent (a roster name), messages (≤ 2 MB), tools (≤ 64), tool_choice}`; answer `200 {message, usage: {input_tokens, output_tokens, cost_usd \| null}}`. Errors `{error: {code, message}}`: `401`; `403 operator_kind` / `session_required`; `409 workspace_frozen` / `operator_paused` / `session_cap`; `402 ai_budget_exceeded` / `ai_insufficient_funds` / `ai_cost_unknown` / `ai_allowance_spent`; `503 ai_unassigned` / `ai_invalid_key` / `ai_provider_disabled` / `ai_providers_disabled` / `ai_allowance_unavailable` / `ai_provider_down`; `429 ai_rate_limited` + `Retry-After` - our sentences, never the provider's | The agent pauses on a code |
| **A25** | Reachable **only on the compose network** in production (router `Host(mcp.${DOMAIN}) && Path(/mcp)`); `MCP_ALLOWED_HOSTS` gains `mcp:8001`; M6's per-key limit applies. In development the port is published on loopback - which is why A20 (2) is in the code, not the network | Defence in depth, not the defence |

### The platform route and the free allowance (O1, O2)

| # | Decision | Reason |
|---|---|---|
| **A26** | **Amends AP16**: `agent` without an assignment resolves to the platform route when `platform_allowed` and `PLATFORM_AI_FALLBACK_AGENT` (default true) and either `GENERATION_PROVIDER = openai` with platform prices (A27) or `GENERATION_PROVIDER = fake`; `PLATFORM_AI_FALLBACK` keeps governing the other purposes. Only the gateway passes `platform_allowed = True` for `agent`, after A20 (2). An assignment never falls back | O1 |
| **A27** | **The unit is dollars**, measured by the ledger: a turn makes several calls, so a turn count would be dishonest and a call count would favour long prompts. `PLATFORM_AI_INPUT_USD_PER_MTOK`, `PLATFORM_AI_OUTPUT_USD_PER_MTOK` price the platform `Route`; without them (and not `fake`) the assistant's platform route is `none`. Model: `GENERATION_MODEL`. `fake` is a platform route with **zero prices that skips the allowance** and answers offline with no tool calls (local runs, tests) | AP24: a cap that cannot be measured is not a cap |
| **A28** | `ASSISTANT_DAILY_LIMIT_USD` (default **0.50**, `0` turns the free tier off) per person per UTC day across all workspaces, platform route only. Redis key `ai:allowance:<user_id>:<YYYYMMDD>` in micro-dollars, TTL 48 h. `LedgerCallback.on_chat_model_start` on a platform `agent` route reserves the R11 estimate with one Lua script (refuse when `spent + estimate > limit`, else `INCRBY`) → `402 ai_allowance_spent`; Redis down → `503 ai_allowance_unavailable` (**fails closed**); settle adds `actual − estimate`. Only `api`, `mcp`, `worker` reach these keys (A31's ACL) | O1 |

### `app.assistant` - the process and its rights (T2)

| # | Decision | Reason |
|---|---|---|
| **A29** | `python -m src.app.assistant`: an asyncio loop claiming `assistant.wakeups` (`FOR UPDATE SKIP LOCKED`, lease 120 s extended every 30 s on the database clock), `ASSISTANT_CONCURRENCY` turns per process (default 4); the claim **skips a wake-up whose person already has `ASSISTANT_TURNS_PER_PERSON` (default 1) running**, so one person's chats cannot hold every slot; capacity scales by `assistant` replicas (`SKIP LOCKED` already shares the queue). It waits on `Signal.ASSISTANT` with a 10 s timeout and polls regardless (G19). A lapsed lease is requeued up to 3 attempts - **or marked `done` when the chat already has a queued wake-up**, which carries on from the checkpoint (`uq_wakeups_queued` holds) - then `dead` and the chat paused (`failed`). **Every write of a turn** (a part, a session update, a pause, the wake-up's end) runs in a transaction that first locks its wake-up `WHERE id = :w AND lease_token = :t AND state = 'running'`; no row → the turn aborts without writing, and a failed lease extension aborts it too. `/health` on 8002, internal | No duplicate turns; fair slots; F-r2-3, F-r2-6 |
| **A30** | **Database role `monolith_assistant`** (secret `postgres_assistant_password`; `ALTER ROLE … SET search_path = assistant`). `CONNECT`; `USAGE` on schema `assistant` only - **none on `public`**. **No default privileges in `assistant`**: every grant is explicit, so a new table is closed until something grants it. The grants are **one idempotent SQL file**, `docker/postgres-init/assistant-grants.sql`, applied by the 5a/5b migrations when the role exists **and** by `docker/postgres-init/20-assistant-role.sh` / `make assistant-role` after creating the role, so the order of role creation and migration does not matter:<br>• `sessions`: `SELECT`, `DELETE`, `UPDATE (last_seq, last_activity_at)` - **no `INSERT`**; `state`, `pause_reason`, `paused_at_seq`, `stop_requested_at`, `user_id`, `workspace_id`, `operator_id`, `title`, `deleted_at`, `allotment_*`, `spent_*` are not writable by it. It pauses only through `assistant.pause(session_id, reason)` (SECURITY DEFINER: `state = 'paused'`, the reason, `paused_at_seq = last_seq`) and continues only through A12's `continue_paused`<br>• `messages`: `SELECT`, `INSERT`, `DELETE`, with **row-level security**: a policy `FOR INSERT TO monolith_assistant WITH CHECK (role = 'assistant')`, `USING (true)` for select and delete, and a permissive all-rows policy for `monolith_app` - the process cannot write a message as the person<br>• `wakeups`: `SELECT`, `UPDATE (state, attempts, lease_token, lease_until, run_at)` - **no `INSERT`**<br>• `operator_keys`: `SELECT` only<br>• `EXECUTE` on `assistant.messages_maintain()`, `assistant.pause`, `assistant.continue_paused`<br>• checkpoint tables: A32's explicit grants<br>`monolith_app` gets DML on `sessions`, `messages`, `wakeups`, `operator_keys` (API, MCP, ledger, the T4 adapter), `EXECUTE` on `continue_paused`, and nothing on the checkpoint tables | F-r1-3, F-r2-1, F-r2-4: the process cannot make a chat, raise its allotment, zero its spend, clear the person's Stop, un-pause a chat without a newer person message, or speak as the person |
| **A31** | **Redis ACL**: Redis starts with `--aclfile /run/redis/users.acl` and **no `--requirepass`**; its entrypoint writes the file from secrets with two lines: `user default on >${REDIS_PASSWORD} ~* &* +@all` (the existing clients and the healthcheck keep authenticating as the default user with the same password) and `user assistant on >${REDIS_ASSISTANT_PASSWORD} resetkeys resetchannels &scriptsh:signal:* -@all +publish +subscribe +psubscribe +unsubscribe +punsubscribe +ping +hello +auth`. The process's settings carry only the `assistant` user | F-r1-3(c), F-r2-9: config users and an ACL file cannot be mixed |
| **A32** | Connects **directly to `db`**, like `jobs` and `migrator`, with a `psycopg_pool.AsyncConnectionPool` (4 + 2) of `autocommit=True`, `row_factory=dict_row`, `prepare_threshold=None` connections **(verify: the checkpointer's requirements)**: `AsyncPostgresSaver` may pipeline statements and its `setup()` uses `CREATE INDEX CONCURRENTLY` **(verify)**; whether those survive transaction pooling across releases is not ours to keep proving, and the process holds at most 6 server connections. Checkpoint tables are created by `python -m src.app.assistant setup` (the library's `setup()` on an autocommit connection as the schema owner, `search_path = assistant`), run by `migrator` after `alembic upgrade head`; that command then grants `SELECT, INSERT, UPDATE, DELETE` on each checkpoint table to `monolith_assistant` by an explicit list, and a test compares the list with the catalog. `env.py`'s `include_object` skips `assistant.checkpoint*` and `assistant.messages_YYYY_MM` | `SPEED_AND_SIGHT_SPEC.md` SS5; F-r1-7 |
| **A33** | Its own `settings.py` (`ASSISTANT_DATABASE_*`, `ASSISTANT_KEY`, the Redis user, `MCP_INTERNAL_URL`, caps), its own logging and OTel setup (`scriptsh-assistant`, no part body, header or tool input recorded); LangSmith switches stop startup as AP34. Its own persistence module (`store.py`) of raw SQL; a contract test runs every statement against the migrated database **as `monolith_assistant`** | It may not import our models or `core.config` (which requires `JWT_SECRET_KEY`) |
| **A34** | **Packages** (pinned by `uv.lock`, latest at implementation): `langgraph` (1.x), `langgraph-checkpoint-postgres` (3.x), `psycopg-pool`. Tools through our own thin adapter over the `mcp` SDK client already locked at 2.3.0 (`tools/list` → `StructuredTool` per JSON schema; `tools/call` → the structured result or the `is_error` result as a `ToolMessage`), unless `langchain-mcp-adapters`' `mcp` pin admits 2.3 **(verify)**. Not `langchain` (`create_agent`), not `langgraph-supervisor` (A36) | Fewer moving pins |
| **A35** | import-linter: contract "The assistant process is a strict MCP client": `source_modules = ["src.app.assistant"]`, `forbidden_modules = ["src.app.domain", "src.app.application", "src.app.infrastructure", "src.app.presentation", "src.app.mcp", "src.app.worker", "src.app.jobs", "src.app.core"]`, **`allow_indirect_imports = "False"`** - it imports nothing of ours outside `src.app.assistant` (A33 is why it can). A second contract forbids every other `src.app` package to import `src.app.assistant`. The inner-layer contract gains `langgraph`, `psycopg_pool` | F-r1-17; G7 at full strength |

### The agents - a supervisor and specialists

| # | Decision | Reason |
|---|---|---|
| **A36** | **A hand-built supervisor `StateGraph`**, built by one loop over the roster (H3): node `supervisor`, one node per specialist (a compiled subgraph of one builder: a model node and a tool node in a loop); every specialist **returns to the supervisor**, never to another. Chosen over handoff tools (swarm) because a route is then one typed choice from a closed enum made by the node that never sees tool output (A41), hops are counted in one place, and no prebuilt package whose API has moved is needed | Bounded, auditable routing |
| **A37** | The supervisor has **no capabilities**; each call is forced to `route(agent: <roster enum>, task ≤ 1000)` or `reply(text)` | A forced tool works on every provider (R28) |
| **A38** | **Rights never come from the agent.** At a turn's start `tools/list` is read once with the chat header - the gate's list for this person (A16); a specialist binds the **intersection** with its roster entry; every call still goes through `tools/call` and the gate | The gate is the only authority |
| **A39** | **Bounds per turn**, checked **before each execution**: `ASSISTANT_HOPS_PER_TURN = 4` specialist runs; `ASSISTANT_TOOL_CALLS_PER_TURN = 40` tool calls - **every** call counts, capabilities and local tools (`show`, `navigate`, `route`, `reply`) alike, each call of a message with several counted one by one. Reaching either raises `interrupt({"reason": "hops" \| "tool_calls"})` like A46, so a message continues from that node (A12) with the counters reset. `recursion_limit = 200` as the backstop | F-r1-5, F-r1-6 |
| **A40** | **State**: one thread per chat (`thread_id = chat id`), one checkpointer; the specialist subgraphs compile without their own and share it **(verify: subgraph inherits the parent's checkpointer)**. Channels: `conversation` (person messages and named final texts, its reducer keeping the last 100), `scratch` (the current specialist's tool loop, replaced at each hop), `route`, `hops`, `tool_calls`, `seen_ids` (kept across turns), `pause`. A specialist's input is its prompt + `conversation` + the supervisor's `task` + `scratch`, trimmed to `ASSISTANT_CONTEXT_CHARS` (120 000) | Bounded checkpoints; no specialist sees another's raw tool output |
| **A41** | Tool output enters only the calling specialist's `scratch`; the supervisor sees person messages and specialists' final texts | Narrows what injected text can steer |
| **A42** | **`show(card)`** - local tool. Kinds (S6): `machines {machine_ids \| selector}`, `playbook {playbook_id}`, `version {version_id}`, `diff {base_version_id, head_version_id} \| {change_request_id}`, `stats {playbook_id, days 1-90}`, `jobs {machine_id \| change_request_id \| playbook_id \| job_ids}`, `change_request {change_request_id}`. **`seen_ids` holds only values found at positions the tool's `output_schema` (from `tools/list`) declares `format: uuid`** in successful capability results - never parsed from strings (A53 makes every id such a position). Every id in a card must be in it, else the card is dropped and the model gets `card_dropped` | S7; F-r1-4 |
| **A43** | **`navigate(destination, params, label)`** - the navigator's local tool; a part of kind `navigate`, never a URL; destinations by the table below, every id param in `seen_ids`, within the chat's workspace. **Amends S6**: the browser executes a `navigate` part that arrives live in answer to the person's newest message, and shows it as a button otherwise | The owner's navigation agent; capability outputs are workspace-scoped, so a seen id is one of this workspace's |
| **A44** | Every part carries `agent`; kinds: `text {text}`, `handoff {to, task}` (the person sees who answers), `tool {capability, input, outcome, code?}` (S8; output not stored), `card`, `navigate`, `paused {reason}`, `stopped`, `error {code}`, `done`. **The process validates `text`**: any absolute URL or `www.` link is replaced by `[link removed]`; a relative link survives only when it matches a destination's route pattern; no HTML (escaped by the frontend anyway). Parts are written as each node ends, then `ASSISTANT_SESSION` is published | T3, S8; F-r1-18 |

**The roster** (data, H3; a test checks every capability is in at least one entry, every entry names a
capability, no specialist has more than 14):

| Agent | Prompt's job | Capabilities | Local tools |
|---|---|---|---|
| **supervisor** | understand, route, summarise | none | `route`, `reply` |
| **navigator** | find the thing and open its page | `list_playbooks`, `get_playbook`, `list_versions`, `list_machines`, `get_machine`, `list_change_requests`, `get_change_request` | `navigate`, `show` |
| **playbooks** | draft, refine, check, explain, propose | `list_modules`, `get_playbook`, `get_version`, `list_versions`, `generate_steps`, `validate_steps`, `explain_version`, `propose_playbook`, `open_change_request`, `propose_rollback`, `withdraw_change_request`, `list_change_requests`, `get_change_request` | `show` |
| **fleet** | machines, jobs, drift, rollouts | `list_machines`, `get_machine`, `list_playbook_machines`, `list_jobs`, `get_job`, `request_drift_check`, `list_change_requests`, `get_change_request` | `show` |
| **insights** | usage, safety, vulnerabilities | `list_playbooks`, `get_playbook`, `get_version`, `list_versions`, `get_playbook_stats`, `get_analysis`, `list_vulnerabilities`, `explain_version` | `show` |

**Navigation destinations** (stage 6 executes them; the work it must add is marked):

| Destination | Params | Page | Work |
|---|---|---|---|
| `playbooks` | `q?`, `tag?` | `/` | exists |
| `playbook` | `playbook_id`, `tab?` (steps, script, versions, machines, activity, run, settings) | `/playbooks/[id]/…` | exists |
| `version` · `compare` | `playbook_id`, `version_id` · `base_version_id`, `head_version_id` | exists | exists |
| `new_playbook` | - | `/playbooks/new` | exists (no prefill) |
| `fleet` | `selector?`, `status?`, `q?`, **`playbook_id?`** | `/fleet` | **new**: `?playbook=` on `/fleet`; backend A45 |
| `machine` | `machine_id`, `tab?` (overview, packages, services, jobs) | `/fleet/[id]?tab=` | exists |
| `requests` · `request` | `state?` · `change_request_id` | `/requests…` | **new for personal workspaces** |
| `workspace_settings` | `tab` (members, general, machines, operators, policy, notifications, ai, activity) | `/workspaces/[id]?tab=` | **new for personal workspaces**: at least operators (the assistant, A3) and ai |
| `operator` | `operator_id` | `/workspaces/[id]/operators/[operatorId]` | exists; for the assistant it hides keys (A5) |
| `account_settings` | - | `/settings` | exists |

Before navigating, the browser switches the current workspace to the chat's. A tab the role cannot see falls
back to the page's default, as today.

| # | Decision | Reason |
|---|---|---|
| **A45** | `GET /workspaces/{id}/machines` and `list_machines` gain `playbook_id` - machines whose `MachinePlaybooks` (30 days) include it, **in SQL before the page and the 200 cap** | The owner's own example |

### Pausing (S15, G15)

| # | Decision | Reason |
|---|---|---|
| **A46** | On `session_cap`, `ai_allowance_spent`, `ai_budget_exceeded`, `ai_insufficient_funds`, `ai_cost_unknown`, `ai_invalid_key`, `ai_unassigned`, `ai_provider_disabled`, `ai_providers_disabled`, **`workspace_frozen`, `operator_paused`** (gateway or tool) the node calls `interrupt({"reason": code})`; the process calls `assistant.pause(session_id, code)` and writes a `paused` part. `ai_rate_limited`, `ai_provider_down`, `ai_allowance_unavailable` retry 3 times (`Retry-After`, else 2 s, 10 s, 30 s), then pause. `session_required`, `operator_kind` end the turn with `error`. A message continues (A12) | G15; F-r1-2 |
| **A47** | **Stop** sets `stop_requested_at` (API only); `standing` refuses the next tool and model call (A15), the turn ends with `stopped`; the **API** clears it in the transaction of the next message - the process never writes the column (A30) | The person's brake reaches both paths and only the person releases it |
| **A48** | No notification event for a pause in this stage; it is a part and the chat's state | Notifications must not carry chat data |

### Retention (S13, O4)

| # | Decision | Reason |
|---|---|---|
| **A49** | Hourly in the process under `pg_try_advisory_xact_lock`: chats with `deleted_at` set, or `last_activity_at` older than **90 days**, lose their messages, wake-ups, checkpoints (`adelete_thread`) and row; checkpoint threads and `messages` rows whose chat no longer exists (a purged user or workspace) likewise; `assistant.messages_maintain()`. After a turn **ends `done`**, checkpoints are pruned **per `(thread_id, checkpoint_ns)` keeping the latest of each**, never for a `paused` chat or a running turn (the library's prune at the pinned version if implemented for Postgres, else SQL against the pinned schema with a test - **(verify)**) | O4; F-r1-8, F-r1-9 |
| **A52** | No endpoint returns another person's chat, admins included; `operator_events` show the chat id and the capability, never content; `GET …/ai/usage` does not group by chat | O4 |

### Prompt injection

Everything a tool returns - facts, titles, steps, rationales, job results - and the page `context` is untrusted
(S9). The design relies on: **the gate** (A15-A17) deciding every call on the person's live role; **proposals
only** - the assistant cannot publish, run a change or approve (S3; no approval capability exists); **money and
call bounds** (A21, A28, A39, the budget); **no outbound channel** - no web fetch, `text` parts carry no foreign
link (A44); **references, not data** in cards and navigation, limited to schema-typed ids already returned
(A42, A43, A53); tool output kept from the router (A41). A route steered by injected text selects a specialist
whose tools are still the gate's.

## Security findings B5 (2026-11-22, `.plans/security/AUDIT-assistant.md`; override the decisions they name)

| # | Decision | Overrides |
|---|---|---|
| **A54** | **The lease binds a call to a turn (F10).** For `kind = 'assistant'`, `live_session` needs the wake-up's `lease_token` (header `X-Assistant-Lease`) beside `X-Assistant-Session`, on `tools/list`, `tools/call` and the model gateway: `AssistantSessions.live(session_id, lease_token)` joins a `running` wake-up of that chat with that token and `lease_until > now()`, else the call is `session_required`. The process sends the token of the wake-up it holds. The worker's re-check of an operator drift check (`background_session`) and the re-check under the operator row lock within the same request keep using the chat alone or the request's lease | A17 (re-check), A33 |
| **A55** | **A chat changes only its person's requests (F3).** `SessionGrant` loses `manages`; `assert_chat_owns_request` refuses `withdraw_change_request` and every `supersedes` whose `requested_for_user_id` is not the chat's person, admins included (they use the inbox); in a chat `list_change_requests` and `get_change_request` see only the person's own | A17 |
| **A56** | **Facts reach the model as a projection (F1b).** After output validation, a chat's `fact_fields` go through `chat_view` (`domain/fleet/facts.py`): OS id and version, kernel and arch matching `^[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,127}$`, cpus, memory, disks with a plain mount path, uptime, `collected_at`, package names matching `^[a-z0-9][a-z0-9.+:@_-]{0,127}$` (500 at most, the version kept only in the token charset) and service names alike (200 at most), with `dropped` and `omitted` counts. Hostname, pretty name and any other free text never reach it; people's REST views are unchanged. Still `null` without an `agent` route | A19 |
| **A57** | **Provenance (F1a).** A successful call in a chat records on its `operator_events` row the machines its output reported on (`Capability.machine_paths`: `get_machine`, `list_machines`, `list_playbook_machines`, `list_jobs`, `get_job`, `list_vulnerabilities`, `get_change_request`). Opening a request from a chat stores `provenance {capabilities, machines [{id, name}], more_machines}`: the capabilities that succeeded and the machines read since the running wake-up was queued (`turn_started_at`, its `created_at`), at most 50 named | - |
| **A58** | **Refusals are visible (F8, F9).** `called` (a chart's or table's `sources`) gains a capability only when its call succeeded. A local refusal of `show`, `navigate`, `chart` or `table` is written as a `tool` part `{capability, input, outcome: refused, code, local: true}`; `GET /operators/{id}/events` counts `id_not_seen` per chat. Prompts no longer tell the model to hide refusals | A40, A42 |
| **A59** | **Navigation to settings is never automatic (F5).** A `navigate` part carries `auto`: `false` for `workspace_settings`, `account_settings`, `operator` and a playbook's `settings` tab. The model's focus set no longer has `danger_zone`, `access_tokens`, `two_factor`, `machine_tokens`, `invitations`, `members`, `ip_rules` or `access`. `clean_text` applies to the label, text params, card text params and the handoff `task` (F12) | A43 |
| **A60** | **One tool call per answer (F11).** OpenAI-compatible kinds bind tools with `parallel_tool_calls=False`; the process runs only the first call of an answer and answers the others `one_call_per_answer` without counting them | A21, A39 |
| **A61** | **The gateway's body is bounded in depth (F12).** JSON nested deeper than 64, or deep enough to raise `RecursionError`, is `400 invalid_body` | A22 |

## Shipping order

Four monolith PRs; stage 6 (frontend) after 5b.

1. **5a - the operator and the gate** (migration 1: `operators.kind` and its indexes, `workspace_policies.assistant_off`,
   `change_requests.requested_for_user_id`, `operator_events.session_id`, schema `assistant` with `sessions` and
   `operator_keys`, `pause` / `continue_paused`, the grants file, the operator backfill): A1-A6, A14-A19, A45,
   A50, A51, A53, `GET/PUT …/assistant`.
2. **5b - chats over REST** (migration 2: `messages` with RLS and its function, `wakeups`, the grants file again):
   A7-A13, the chat endpoints, SSE.
3. **5c - the model gateway** (migration 3: `ai_usage.session_id`, `ai_usage.agent`): A20-A28.
4. **5d - `app.assistant`**: A29-A44, A46-A49, A52, H1-H3, the role script, the Redis ACL file and entrypoint,
   `setup`, compose (`assistant`: the API image, `entrypoint: [python, -m, src.app.assistant]`, `POSTGRES_HOST:
   db`, its secrets, depends on `migrator`, `mcp`, `redis`), `deploy.sh`, `make secrets` / `make assistant-role`.

## Docs

`openapi.json` per PR; `FRONTEND_INTEGRATION.md` - a section *Assistant* (endpoints, chats, part kinds,
destinations, the stream and its cursor, privacy, the codes and what the panel shows for each; the assistant on
the Operators tab; that an organisation wanting a hard money bound sets a budget); `MCP_SETUP.md` (the header is
ignored for external keys); `DEPLOY_SPEC.md` (the service, the role and its grants file, the Redis ACL file, the
secrets, the router rule, scaling by replicas, the rollback order below); `GENERATION_SETUP.md` (platform prices,
`PLATFORM_AI_FALLBACK_AGENT`, `ASSISTANT_DAILY_LIMIT_USD`, the budget as the hard bound); `ASSISTANT_SPEC.md`,
`AI_PROVIDERS_SPEC.md` marked amended; `CLAUDE.md`.

## Rollout and rollback

Every migration is expand-only. **Rollback order: stop `assistant` (or roll 5d back) before rolling `mcp` or
`api` below 5a** - an older gate would treat the assistant key as an ordinary `propose` operator, with no
person cap. Below 5a the previous release also lists the assistant operator as external and counts it toward 20
(harmless in a rollback window). Rolling back 5c with 5d running pauses every turn at its first model call
(`404` mapped to `ai_provider_down`, retried, then paused). Rolling 5d back keeps the Redis ACL file (the default
user is unchanged). `PLATFORM_AI_FALLBACK_AGENT=false` or `ASSISTANT_DAILY_LIMIT_USD=0` stops platform spending
without a deploy. Downgrades drop the schema and columns (lossy: chats); production never needs them before the
image.

## Out of scope

Standing approvals and `act` (stage 7); triage and the system session (stage 8); the panel, card rendering, the
navigation executor and the frontend work above (stage 6); token streaming; a model per specialist;
per-workspace caps; LangSmith (G18); handing a chat to another person; a pause notification (A48); a generated
title; prefilled New playbook.

## Changed in r2

| Finding | Where |
|---|---|
| F-r1-1 external key at the gateway | A20 (2), A24, A25, test |
| F-r1-2 freeze and pause at the gateway | A15 `standing`, A20 (3), A46, tests |
| F-r1-3 process rights | A30 column grants, RLS and definer functions, A31 Redis ACL, A23 spend written by `monolith_app`, tests |
| F-r1-4 `seen_ids` | A42, A53 |
| F-r1-5, F-r1-6 bounds | A39, A12, tests |
| F-r1-7 checkpoint privileges | A32 explicit grants (contest accepted in r2 review) |
| F-r1-8, F-r1-9 pruning, orphans | A49 |
| F-r1-10 shared limits | A50 |
| F-r1-11 `_recheck` | A17 |
| F-r1-12 stream membership | HTTP notes |
| F-r1-13 rollback order | Rollout |
| F-r1-14 AI capabilities and the allotment; parallel calls | A51, A21 |
| F-r1-15 `fake` | A26, A27 |
| F-r1-16 key hygiene | A6, test |
| F-r1-17 import-linter | A35 |
| F-r1-18 PR placement, references, duplicate turns, links | Shipping order, HTTP table, A29, A44 |
| Owner 2026-11-15 | O1 $0.50; A2-A3 always present and tunable; A8, A12, A13 chats; H1-H3 |

## Folded in after the r2 review

| Finding | Where |
|---|---|
| F-r2-1 the process could clear Stop | A30 (no `stop_requested_at`, and `state` only through `pause` / `continue_paused`), A47, test |
| F-r2-2 a message raced with a pause | A12 `continue_paused` called by the API and at claim, test |
| F-r2-3 requeue against `uq_wakeups_queued` | A29 |
| F-r2-4 role created after the migrations | A30 one grants file applied by both, test |
| F-r2-5 `job_ids` untyped | A53, A42, test |
| F-r2-6 one person holding every slot | A29 `ASSISTANT_TURNS_PER_PERSON`, replicas |
| F-r2-7 lock on every chat start | A2 lock-free check first |
| F-r2-8 sealed key outliving its workspace | A4 foreign key |
| F-r2-9 Redis default user | A31 two-line ACL file, no `--requirepass`, test |

## Tests that must exist

- **F-r1-1 / A20** an external key, with and without `X-Assistant-Session`, gets `403 operator_kind` on
  `/assistant/model`; respx sees zero outbound requests and no `ai_usage` row is written.
- **F-r1-2 / A15, A46** with the workspace frozen, and separately with the assistant paused, the gateway makes
  zero outbound requests, the tool call is refused by the same function (one mutation of `standing` fails both),
  and the chat pauses `workspace_frozen` / `operator_paused`.
- **F-r1-3, F-r2-1 / A30-A31** as `monolith_assistant`: `INSERT INTO assistant.sessions`, `UPDATE … SET
  allotment_usd`, `SET spent_usd`, `SET user_id`, `SET stop_requested_at`, `SET state`, `INSERT INTO
  assistant.wakeups`, `UPDATE assistant.operator_keys` and `INSERT INTO assistant.messages (role = 'person')` each
  fail; `continue_paused` on a paused chat with no newer person message changes nothing; `SELECT 1 FROM
  public.machines` fails with insufficient privilege; as the Redis user `assistant`, `GET` and `DEL` of
  `ai:allowance:*` are `NOPERM` and `PUBLISH scriptsh:signal:assistant` succeeds; the checkpointer writes and
  resumes a thread **connected as `monolith_assistant`** (A32).
- **F-r2-4** on a database where the role is created after the 5a/5b migrations, `make assistant-role` leaves the
  same privileges as the migration path (compared through the catalog).
- **F-r2-9** with the ACL file, the API's Redis operations (rate limiter, quota, event bus) and the healthcheck
  still work as the default user.
- **S2 / A15-A16** an assistant key with no header, another workspace's chat, an ended or deleted chat, or a chat
  whose person left is `session_required` on `tools/list` (empty) and `tools/call`; a viewer's chat lists and
  calls no `propose` capability, an editor's does; the header on an external key changes nothing; demoting the
  person mid-chat caps the next call.
- **A17, A55** no chat - an admin's included - can withdraw or supersede a request asked by another person (`bound: session`), an
  admin's can; a person removed during the gate run of `open_change_request` gets `session_required` and nothing
  is opened.
- **A50** one person's chat at its per-minute limit does not refuse another person's call; open requests count
  per person.
- **A1-A5** every existing workspace has one assistant operator after the migration, and a new personal and a new
  organisation workspace each get one; it is not counted toward 20 and an external operator may be named
  "Assistant"; the key endpoints refuse it; revoking it sets `assistant_off` and the next chat is
  `409 assistant_disabled`; `{enabled: true}` makes a new one; purging a workspace removes its sealed key.
- **A6** after a turn no `checkpoint*` or `messages` row and no captured log line or span attribute contains `ssok_`.
- **A19 (S16)** with no `agent` assignment and the platform route off, `get_machine` in a chat returns
  `facts: null`; an external operator still gets them.
- **A22** no connection is checked out while the gateway's fake model call is in progress.
- **A26-A28** with no assignment the gateway uses the platform route and writes `ai_usage` with `source =
  'platform'`, the person, the chat and the agent, priced; two concurrent calls with room for one estimate -
  exactly one reaches the provider; Redis down refuses before any request leaves; a workspace with an `agent`
  assignment never touches the allowance.
- **A21, A46, A12 (S15)** a chat over its allotment pauses at its checkpoint; a message continues it **from the
  same node** (tool calls before it are not repeated - counted on the fake MCP server) with a fresh allotment;
  in-chat `generate_steps` over the allotment is `session_cap`. **F-r2-2**: a message sent while a turn runs,
  which then pauses on its allotment, is answered - the claimed wake-up continues the chat with a fresh allotment.
- **A39, A47** a fake model emitting 50 tool calls in one message runs 40 and pauses `tool_calls`; a fake supervisor
  routing every time ends after 4 hops paused `hops`; Stop mid-turn yields `stopped` and no further provider
  request, and the chat stays stopped until the person's next message.
- **A9** a reader after cursor N sees every later part exactly once while the API and the process write to one
  chat concurrently.
- **A10, A29** a second message while a turn runs leaves one queued wake-up; two processes never run one chat at
  once; a turn whose lease was taken over writes nothing more; a lapsed lease with a queued wake-up present ends
  `done`; a person with two chats waiting holds one slot while another person's chat runs.
- **A42-A43, A53 (S7)** a card or navigation naming a machine the chat never read is dropped; a playbook title
  containing a UUID does not make that UUID showable or navigable; a `jobs` card after `request_drift_check` shows;
  every `id` / `*_id` / `*_ids` output field in `CAPABILITIES` declares `format: uuid`; a destination outside the
  allow-list fails validation.
- **A44** a `text` part with `https://evil.example` stores `[link removed]`.
- **A35 (T2)** import-linter fails when `src.app.assistant` imports `src.app.application`, `src.app.infrastructure`
  or `src.app.core`.
- **A13, A49 (S13)** a deleted chat is `404` at once and gone from messages and checkpoints within the loop; a chat
  91 days idle is removed, 89 days idle is kept; pruning after a finished turn keeps the latest checkpoint of every
  namespace; another person, an admin included, gets `404` for any chat.
- **H3** the graph builds from a roster with a sixth specialist with no change outside the roster; every capability
  is in a roster entry and every entry exists in `CAPABILITIES`.

## Open questions

None for the owner; the **(verify)** items are implementation checks with stated fallbacks.

## Security gaps S6, S7 (2026-11-27)

- **S6 streams per person.** `StreamChat.open` takes a slot in `StreamSlots` (Redis counter
  `assistant:streams:<user>` through `Cache.adjust`: `INCRBY`, never below zero, expiry set again on every
  change to the stream length + 30 s, so a process that died holding slots gives them back on its own). Past
  `ASSISTANT_STREAMS_PER_PERSON` (default **6**) the slot is given back and the open is **`429
  too_many_streams`** (`Retry-After: 10`); the stream gives its slot back when it ends however it ends (the
  router closes the generator with `aclosing`). A cache that cannot answer lets the stream through
  uncounted. Test: `test_assistant_chat_connections.py` (mutation-checked: without the give-back the seventh
  stays refused).
- **S7 turn deadline.** `ASSISTANT_TURN_SECONDS` (default **300**) bounds `graph.ainvoke` in
  `TurnRunner._drive` (`asyncio.timeout`; only its own expiry counts, a provider's `TimeoutError` keeps its
  old path). On expiry the chat is paused with reason `deadline` (`assistant.pause`), a `paused {reason:
  deadline}` part is written and the wake-up finishes; the next message continues the chat like any pause.
  Test: `test_assistant_process_turn.py::test_a_turn_past_its_deadline_is_paused_with_the_reason_deadline`.
