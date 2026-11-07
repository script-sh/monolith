# The assistant - one AI that navigates, builds, checks and runs

**Written:** 2026-11-07. **Status:** approved by spec-critic on round 3 (r2 rejected: the assistant process able to reach the platform's tables, one session acting on another person's requests; r1 rejected: no owner of the person and the
session, a sessionless assistant key keeping full bounds, generation spending our model for external
agents, a diff that does not exist server-side, no machine → playbook data for the brief's own
example, no scoping rule for new reads, no enforcement point for P15). **Kind:** an umbrella spec - it
settles what the assistant is and how its parts fit; each stage still gets its own `*_SPEC.md` before
code. **Owner decisions** are marked **O1-O5**; the spec states a recommendation for each.

**Amends** `AGENT_PLATFORM.md`: G1 and G6 (naming), G7 (the assistant process and its import-linter
contract), G9 (adds standing approvals beside the approved-request path), G13 (built: standing
approvals), G14 (generation and explanation over MCP), the planner section (operator kind, tables, the
"AI agent" page become this spec's), the A5 capability row (`get_runs`, `get_drift`,
`revise_change_request` - see wave 2), and *Out of scope* (auto-approval moves in, as standing
approvals). **Amends** `AI_PROVIDERS_PLAN.md` P4 and P15 (O1, O2) and `OPERATORS_SPEC.md` (an operator
`kind`). **Builds on** `OPERATORS_SPEC.md`, `MCP_SPEC.md`, `CHANGE_REQUESTS_SPEC.md`,
`GENERATION_SPEC.md`, `EXPLAIN_SPEC.md`, `ANALYSIS_SPEC.md`, `PLAYBOOK_STATS_SPEC.md`,
`VULNERABILITIES_SPEC.md`, `COMMAND_CHANNEL_SPEC.md`, `FLEET_SPEC.md`.

## Why

The owner's brief (2026-11-07): the AI should be **multifunctional**, not a request inbox -

1. **navigate and answer**: "open the machines that are running now and which playbooks they use",
   "how many fetches did nginx have this month";
2. **build and examine**: generate a playbook, analyse each step, look at a machine's state;
3. **be usable from elsewhere**: other platforms drive it over MCP, up to running playbooks.

`AGENT_PLATFORM.md` already plans the planner - our own agent, a LangGraph process that is a strict MCP
client with its own operator key. This spec keeps that architecture and widens what it is for: it
becomes **the assistant**, a chat on every page whose answers are text **and live cards** (tables,
charts, change requests) the person can act on.

## The one idea

**The assistant is an operator, and its tools are capabilities.** Everything it can do, an external
agent can do over MCP under the same rules, and nothing more; everything added for it is one capability
class (G3), so brief point 3 is a property, not a feature.

## Topology

```
 browser ──REST + SSE──> app (API)                                   app.assistant (LangGraph)
   │  person's JWT        │ /assistant/* : assert_can, sessions,        │ reads/writes only its own
   │                      │ messages, wake-up (assistant.wakeups)       │ schema `assistant`
   │                      │ SSE = assistant.messages + EventBus hint    │ holds no person credential
   │                      v                                             │
   │                 Postgres ◄──────────────── assistant.messages ─────┤
   │                                                                    │ MCP: Bearer <assistant key>
   │  cards fetched over REST with the                                  │      + X-Assistant-Session
   │  person's own session (S6)                                         v
   └────────────────────────────────────────────────────────────── app.mcp ── capabilities
                                                      (gate reads the session through a port)
```

| # | Decision | Reason |
|---|---|---|
| **T1** | The **API** owns `/api/v1/assistant/*`: it authenticates the person, checks `assert_can(VIEW)` on the workspace, creates and lists `assistant.sessions`, appends the person's messages to `assistant.messages`, and writes a wake-up row to `assistant.wakeups` in the same transaction. It never calls a model | Person identity and membership are application logic; G7 keeps them out of the assistant process |
| **T2** | **`app.assistant`** (renamed from `app.planner`) claims rows of **its own** queue `assistant.wakeups` (`FOR UPDATE SKIP LOCKED`, a lease - the `tasks` pattern, in its schema), runs the LangGraph turn with the Postgres checkpointer in schema `assistant`, calls tools only through `/mcp` with the workspace's assistant key and the header `X-Assistant-Session: <id>`, and writes the answer's parts to `assistant.messages`. It holds no person credential. **Everything it touches lives in schema `assistant`** (sessions, messages, wake-ups, checkpoints, sealed keys); it connects as a Postgres role granted **only** that schema, and a test shows the role cannot read `machines`. Its import-linter contract forbids `src.app.domain`, `src.app.application`, `src.app.presentation` **and `src.app.infrastructure`**, as `src.app.mcp`'s does; it has its own small persistence module for the schema | G7 made physical: it can read nothing an external agent cannot, even by mistake |
| **T3** | The answer streams to the browser from the **API**: `GET /assistant/sessions/{id}/stream` (SSE) replays `assistant.messages` after a cursor and waits on an `EventBus` hint, re-reading the table on every wake and timeout (G19) | One process talks to people; a lost hint only delays |
| **T4** | `application.capabilities` reads a session through a **port**, `AssistantSessions.live(session_id) -> {workspace_id, user_id \| null, role \| null, state} \| None`, the role read live from `workspace_members` (null only for S17's system session) | The gate decides on the database's state at the call, not on a header's claim |

### Identity and rights

| # | Decision | Reason |
|---|---|---|
| **S1** | `operators` gains `kind` (`external` default, `assistant`) - an additive migration. One `assistant` operator per workspace, created when an admin enables the assistant, **not counted** in the 20 external operators. Its key is minted by the API when the assistant is enabled, sealed with AES-GCM (the `SecretBox` construction) under a new secret file `secrets/assistant_key` (64 hex, made by `make secrets`), stored in `assistant.operator_keys(workspace_id, sealed, created_at)`, unsealed only by `app.assistant`, and **never shown**: the REST key endpoints refuse an `assistant` operator (`409 operator_kind`); revoking it disables the assistant. Its bounds (G12) are edited, paused and frozen on the Operators tab like any other | One mechanism of control; a key nobody holds cannot leak through a person |
| **S2** | **Every call by an `assistant` operator needs a live session of its workspace**: missing, foreign, ended or with a person no longer a member is refused `session_required`. The cap is the **intersection** of the operator's bounds and the person's live permission - VIEW → `read`, EDIT → `propose`, MANAGE (admin or owner) → `propose`, or `act` under S12. Inside a session, `withdraw_change_request` and `open_change_request … supersedes` apply only to requests whose `requested_for_user_id` (S4) is that session's person, unless the person has MANAGE; otherwise `out_of_scope`, `bound: session` - every session runs as one operator, and one person must not withdraw or rewrite another's request through it. The one exception to "never without a person" is S17's **system session** (`user_id` null in T4), capped at `read` + `propose`, never `act`. `refusal()` takes the session cap as an input, so `tools/list` (`listable`) and `tools/call` (`execute`) stay one predicate. The header is ignored for `external` operators | The assistant never lets a person do through it what they could not do themselves, and is never usable without a person |
| **S3** | The assistant **never approves**. A change it proposes is an ordinary change request. In the chat its card shows the **rationale, the diff and the gate's result inline**, and **Approve** sits below the diff; a diff over 30 steps shows a summary and **Open request** instead. Approve calls the person's own REST endpoint and renders only where it would be accepted | G8: a person reads what they publish; injected persuasion beside a bare button is the risk |
| **S4** | `operator_events` gains `session_id` (nullable); a change request opened in a session records `requested_for_user_id`, shown as *Asked by <person>* beside the operator | "See" (G12) must answer who asked, not only which agent |

### What it can do - capabilities wave 2

**Scoping rule for every new capability:** a playbook or version input goes through
`assert_operator_can(playbook_id=…)`; any output that lists machines is filtered to **enrolled machines
inside the operator's selector** (as `reads.py`'s `_merged` does); pull identities that are addresses,
member tokens or access tokens never leave over MCP - only `host:<id>` machines. Each capability has a
test for its rule. A wrapped use case that calls `assert_can` gets an operator path beside it, as
change requests got `for_operator`.

| Capability | Risk | Wraps or adds |
|---|---|---|
| `list_machines` / `get_machine` gain **`playbooks: [{playbook_id, title, version_number, last_at}]`** per machine - what it fetched and ran, from `pull_events` keyed `host:<id>` and its jobs, the last 30 days; the Fleet REST list and machine response gain the same field (the `machines` card's column) | read | **new query** - answers brief point 1's own example |
| `get_version(version_id)` - steps, targets, context, approval, hold, compiler version | read | `GET /versions/{id}`, the approval and hold reads |
| `list_versions(playbook_id, limit)` | read | `GET /playbooks/{id}/versions` |
| `get_playbook_stats(playbook_id, days, tz)` | read | `PLAYBOOK_STATS_SPEC.md` |
| `list_playbook_machines(playbook_id)` - enrolled machines only (scoping rule) | read | `GET /playbooks/{id}/machines`, filtered |
| `list_jobs(playbook_id? \| machine_id?, kind?, limit)`, `get_job(job_id)` - per-step results, no log. `kind=check` is the plan's `get_drift` | read | the jobs reads, selector-filtered |
| `list_vulnerabilities(playbook_id)`, `get_analysis(version_id)`, `list_modules()` | read | `VULNERABILITIES_SPEC.md`, the stored review, `GET /modules` |
| `propose_playbook(title, steps, targets?, context?, rationale, rollout?)` - a change request that **creates** a playbook on approval | propose | `CHANGE_REQUESTS_SPEC.md` extended |

Not in wave 2: `compare_versions` (no server-side diff exists; the model reads two versions, the `diff`
card diffs in the browser); `get_runs` (run reports are claims keyed by address; jobs replace them
for enrolled machines); `revise_change_request` (it is `open_change_request` with `supersedes`).

**Generation and explanation over MCP** (`generate_steps`, `explain_version`) ship **after Providers
1-3** (stage 4), resolved through the workspace's `generate` / `explain` assignment with **no platform
fallback for external operators** (G14 kept for them), metered in `ai_usage` against the workspace's
budget (P12) - no per-person quota, which an operator does not have. An assistant session resolves
them like its own model (O1).

### The chat and its cards

| # | Decision | Reason |
|---|---|---|
| **S5** | A **side panel** on every signed-in page of an organisation, with the person's sessions (newest first) and **New chat**. Each message carries the page's **context** - route and ids (playbook, version, machine, change request) - so "what is wrong with this machine" needs no id | The assistant lives where the work is |
| **S6** | An answer is a list of **parts**: `text` (plain text with paragraphs, lists and inline code; no HTML; links only to our own routes) and **cards** - `machines` (a selector or ids), `playbook`, `version`, `diff` (two versions, or a request), `stats` (a playbook, days), `jobs` (a dispatch or a machine), `change_request`, `navigate` (a route and a label, a button - never an automatic navigation). A card carries **references, not data**; the web app fetches it through the **person's own REST session** | A card shows exactly what the person may see, live; a model cannot forge a figure into it |
| **S7** | Cards come from a tool of the assistant process, `show(card)`, validated against the card schema; an id in it must have appeared in this session's tool results, else the card is dropped | A model cannot point the UI at something it never read |
| **S8** | A tool call shows as a compact line (*Looking at machines…*) that expands to the capability, its input and its outcome code | The person sees what the agent did |
| **S9** | Everything read from the platform - facts, titles, steps others wrote, rationales, logs - is **untrusted** model input. The system prompt says so; what protects the platform is S2 and S3, not the prompt | Prompt injection is assumed and bounded by rights |

### Running things (brief point 3)

| # | Decision | Reason |
|---|---|---|
| **S10** | **Standing approvals** (O3): an admin grants an operator "may **apply** versions of *these playbooks* to machines matching *this selector*", optionally only versions whose safety review is at or below a level, with a daily job cap; recorded with who wrote it, in `workspace_events` | "Let it roll out to `env=dev` on its own"; G9 holds - a rule a person wrote approves, never the model |
| **S11** | `act` capabilities: `apply_version(version_id, machine_ids \| selector)` - a published, servable version, never steps - **only within a standing approval**; `retry_failed(dispatch_id, machine_ids?)` and `cancel_jobs(dispatch_id)` within a standing approval **or** inside an approved change request (G9's original path). Jobs gain `standing_approval_id` (expand migration); `requested_by_operator_id` is set as today and the one-requester check is unchanged. Outside both: `out_of_scope`, `bound: standing_approval` | Other platforms run what a person published, where a person allowed |
| **S12** | The assistant operator gets `act` only when an admin raises its ceiling **and** writes a standing approval for it; a session caps it at `propose` unless the person has MANAGE (admin or owner) | Running from a chat is the same decision as running from MCP |

### Sessions, money, privacy

| # | Decision | Reason |
|---|---|---|
| **S13** | `assistant.sessions` (mutable, not partitioned) and `assistant.messages` (append-only, partitioned by month, G22). A person reads only their own sessions; admins never read others' chats in the app. Retention **90 days**, covering the checkpointer's schema too (O4) | Long, audited work needs a record; colleagues' chats are not admins' reading |
| **S14** | Model, key and budget from **Providers 1-3**, purpose `agent`. **O1**: G14 says BYOK only. Recommended: BYOK in production; the platform key for `agent` only when the deployment sets `PLATFORM_AI_FALLBACK_AGENT=true` (self-hosted, local development) | Without a key nobody can try it locally; with the platform key in production the platform pays for everyone |
| **S15** | Per session: 40 tool calls per answer, a token cap, a dollar cap; over a cap the session **pauses** at its checkpoint with the reason, and **Resume** continues (G15) | Bounded by construction |
| **S16** | **P15 enforced in the gate**: for a call carrying an assistant session, `facts` are stripped from capability outputs unless the workspace has an `agent` assignment - or, **O2**, the deployment allows the platform fallback for `agent`. External operators are unaffected: their model is the customer's own. LangSmith traces masked (G18); full traces never for person sessions | The broadest data goes to a model only on a decision someone made |

### Proactive (later)

| # | Decision | Reason |
|---|---|---|
| **S17** | **Triage** (O5): a workspace may let the assistant open a session on `run.failed`, a failed job or `run.drift`. Its principal is the assistant operator with a **system session** (`started_by = triage`), capped at `read` + `propose`; it writes a summary and, if it has one, a change request, to the Requests inbox - and to notification channels **only** with a summary that names ids and outcomes, never facts or logs. Off by default; it spends the `agent` budget | Incidents are where an assistant saves the most time; never on by surprise, never shipping fleet data to a webhook |

## Owner decisions

| # | Question | Recommended |
|---|---|---|
| **O1** | May the assistant use the platform's own model key (`GENERATION_*`)? | BYOK in production; platform key only behind `PLATFORM_AI_FALLBACK_AGENT` |
| **O2** | Under that fallback, may fleet facts reach the model? | Yes - the deployment's owner chose it |
| **O3** | Standing approvals (external platforms running playbooks without a per-run approval) in this wave? | Yes, as stage 7, off until an admin writes one |
| **O4** | Chat retention, and whether admins may read members' chats | 90 days; no |
| **O5** | Triage, and what it may send to webhooks and email | Later stage; ids and outcomes only |

## Naming

The owner calls it **the assistant**; the UI says *Assistant* (*Ассистент*). In code: the process
`app.assistant`, the operator kind `assistant`, the schema and tables `assistant*`. "Operator" stays the
principal, "agent" stays the daemon (`scriptsh agent`).

## Build order (each a PR with its own spec)

| # | Stage | Repos | Usable on its own |
|---|---|---|---|
| 1 | **A4.3** Operators tab, change-request inbox and page (`OPERATORS_UI_SPEC.md`) | frontend | yes |
| 2 | **Capabilities wave 2** (reads, machine → playbooks, the scoping rule) | monolith + frontend (Fleet column) | yes, over MCP |
| 3 | **`propose_playbook`** | monolith + frontend | yes |
| 4 | **Providers 1-3**, then `generate_steps` / `explain_version` over MCP | monolith + frontend | yes |
| 5 | **Assistant.1**: `kind`, the assistant operator, sessions (T1-T4), `app.assistant`, `show()`, S2's gate, S4 | monolith | over the API |
| 6 | **Assistant.2**: the side panel, cards, context, Pause / Resume | frontend | yes |
| 7 | **Standing approvals and `act`** (S10-S12) | monolith + frontend | yes |
| 8 | **Triage** (S17) | monolith + frontend | yes |

## Tests that must exist (across the stage specs)

- **S2** an assistant key without a session, with another workspace's session, or after its person
  left the workspace is refused `session_required`; a viewer's session neither lists nor calls a
  `propose` capability; the session header from an external key changes nothing; an editor's session
  cannot withdraw or supersede a request another person asked for, an admin's can; a system session
  never reaches `act`.
- **S1** the REST key endpoints refuse an assistant operator; it does not count toward 20.
- **Scoping rule** a playbook outside the list is `out_of_scope` for every wave-2 read; a machine
  outside the selector appears in no output; `list_playbook_machines` returns no address, username or
  token name.
- **Machine → playbooks** a machine that fetched a playbook shows it with the version it fetched; a
  pull by an access token or an address appears on no machine.
- **S3** no capability and no assistant code path reaches an approval; Approve renders only where the
  REST endpoint would accept it and never above the diff.
- **S6/S7** a card naming a machine the session never read is dropped; a viewer's card never shows an
  admin-only field.
- **S16** with no `agent` assignment and no fallback, `get_machine` in a session returns no facts; an
  external operator still gets them.
- **S10/S11** `apply_version` outside every standing approval is refused naming the bound; a version
  above the rule's review level is refused; the daily cap holds under two calls at once; jobs carry the
  rule's id.
- **S13** a person cannot read another's session; pruning drops a partition and the matching
  checkpoints.
- **S15** a session over its cap pauses and Resume continues from the same step.
- **T2** import-linter fails the build when `app.assistant` imports the application layer or
  infrastructure; the assistant's database role cannot select from `machines`.

## Rollout and rollback

Each stage is additive and off until an admin enables it (the assistant, standing approvals, triage);
rolling a stage back is image first (`DEPLOY_SPEC.md`). Nothing here changes how a person publishes,
pulls or approves today.

## Out of scope

Voice; the assistant editing a playbook without a change request; approvals by a model; a hosted
runtime for customers' agents; platform credits and pricing; mobile.
