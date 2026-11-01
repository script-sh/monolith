# AI providers - a workspace brings its own key, provider and model

**Written:** 2026-11-01. **Status: plan** (not specified, not built). The spec, `AI_PROVIDERS_SPEC.md`,
is written from this plan when the work starts. **Builds on:** `GENERATION_SPEC.md`, `EXPLAIN_SPEC.md`,
`ANALYSIS_SPEC.md`, `GENERATION_SETUP.md`, `NOTIFICATIONS_SPEC.md` (outbound URL safety),
`MFA_SPEC.md` (sealing secrets at rest), `AGENT_WAVE.md` (the agent will be the biggest consumer).
**Amended by** `AGENT_PLATFORM.md` ("Providers"): P6 is built on LangChain, P7 is dropped, a `funding`
notion and a balance check are added, and the planner runs on a workspace's own key only.

## Why

Today one deployment-wide key (`secrets/generation_api_key`) pays for every account's drafts,
explanations and reviews, bounded only by per-account daily counts. That is right for a single owner
and wrong for anybody else:

- whoever runs the platform pays for everybody, and a daily *count* is not a *budget*;
- a team cannot use the provider its company already has a contract with, or keep its descriptions
  and steps away from a provider it has not approved;
- one model for every purpose: the agent of `AGENT_WAVE.md` will want a stronger model than a review.

## What the plan settles

### The model

| # | Decision | Why |
|---|---|---|
| **P1** | A workspace has **providers**: `ai_providers(id, workspace_id, kind, name, base_url, key_sealed, key_hint, created_by, created_at, last_used_at, last_error, disabled_at)`. `kind` is `openrouter`, `openai`, `anthropic` or `openai_compatible`; only the last takes a free `base_url` | The four cover nearly every team; a fixed URL for the first three removes a whole class of mistakes and of SSRF |
| **P2** | The key is **sealed** with AES-GCM under a new secret file `secrets/provider_key` (64 hex, made by `make secrets`), the same construction as MFA (`aes_secret_box.py`), never returned, never logged; responses show the last four characters (`key_hint`) | A provider key spends money; a database dump must not hand it over |
| **P3** | **Assignments** per purpose: `ai_assignments(workspace_id, purpose, provider_id, model, max_output_tokens)` with purpose `generate`, `explain`, `analyze`, `agent` | A review is cheap and frequent, the agent is expensive and rare; one model for both overpays or underperforms |
| **P4** | **Resolution** for a request: the workspace's assignment for the purpose, else the **platform default** (today's `GENERATION_*` settings) when the deployment allows it (`PLATFORM_AI_FALLBACK=true`), else `503 generation_disabled` | The platform key becomes the free tier, or nothing - the operator decides |
| **P5** | Only workspace **admins and owners** add, change, test or remove providers and assignments; every change is a `workspace_events` row (`POLICIES_SPEC.md`) | The same rank that controls money elsewhere (machine tokens, channels) |

### Calling a provider

| # | Decision | Why |
|---|---|---|
| **P6** | The three ports (`StepGenerator`, `ScriptExplainer`, `VersionAnalyzer`) stop being singletons built from settings: a `ModelClients` factory returns the configured adapter for `(workspace, purpose)`. The `fake` provider stays for tests and local runs | One switch point; the use cases do not learn about keys |
| **P7** | `openrouter`, `openai`, `openai_compatible` share the existing OpenAI-compatible adapter; `anthropic` gets its own adapter (Messages API, tool-forced JSON) | Anthropic's API is not OpenAI-compatible; OpenRouter already covers Anthropic models for those who prefer one bill |
| **P8** | A `base_url` is `https://` and resolves to public addresses only, checked when saved and again, with the address pinned, on every call - the webhook rule (`NOTIFICATIONS_SPEC.md`). `WEBHOOK_ALLOW_PRIVATE` (local development) relaxes it here too | A free URL plus a server that calls it is an SSRF; the fix already exists |
| **P9** | Only models that support **structured outputs** can be assigned to `generate` and `analyze`. The model list comes from the provider (`GET /models`; OpenRouter returns `supported_parameters` and prices), cached an hour | The gate re-checks every answer, but a model that cannot return the schema fails three attempts and costs three times |
| **P10** | **Test connection**: one tiny structured request, answering latency, the model's reply and its cost | A wrong key or model is found when saved, not on the first real draft |

### Money

| # | Decision | Why |
|---|---|---|
| **P11** | Every call records `ai_usage(workspace_id, user_id, purpose, provider_id, model, input_tokens, output_tokens, cost_usd, at)`. OpenRouter returns the cost (`usage: {include: true}`); elsewhere it is computed from the cached model prices, or left null | A budget needs a meter |
| **P12** | A workspace **budget**: a monthly cap in dollars and an optional daily cap, checked before a call; over it, `402 ai_budget_exceeded` (fails **closed**, like the generation quota). The per-account daily counts stay for the platform default | A count cannot stop a long prompt to an expensive model; a sum can |
| **P13** | Settings show usage for the last 30 days by purpose and model, and what is left of the budget | People change models when they see what they cost |

### Privacy

| # | Decision | Why |
|---|---|---|
| **P14** | The UI says, where a request is made, which provider and model it goes to; a workspace with no provider and no fallback shows no AI controls (`FRONTEND CLAUDE.md` rule 3) | The descriptions and steps leave the platform; people must know where to |
| **P15** | Facts of the fleet (`FLEET_SPEC.md`) are sent to a model only by the agent and only when the workspace assigned one to `agent` | The broadest data the platform holds goes nowhere by default |

## Frontend

Workspace settings -> **AI**: providers (add: kind, key, base URL for a compatible one; **Test**;
remove), assignments per purpose with a model picker showing price per million tokens and whether it
supports structured outputs, the budget, and usage. The editor's generation panel names the model it
uses.

## Build order (each a PR, backend and frontend together where both change)

1. **Providers** - tables, sealing, CRUD, the URL check, test connection, activity events.
2. **Resolution** - `ModelClients`, assignments, the platform fallback switch; the three ports through it.
3. **Metering and budgets** - `ai_usage`, caps, `402`, the usage view.
4. **Model catalogue** - the provider's model list with prices and capabilities, the picker.
5. **Anthropic adapter.**
6. The agent (`AGENT_WAVE.md` A5+) uses the `agent` assignment from the start.

## Tests that must exist (for the spec)

- A sealed key is not readable in the database and is never in a response or a log line.
- Resolution: assignment, then fallback when allowed, then `503`; a disabled provider is skipped.
- A private or non-https `base_url` is refused at save and at call (DNS rebinding included).
- A call over the monthly budget is refused before any request leaves; usage is recorded per call.
- A viewer or editor cannot see or change providers.

## Until then

The deployment's own key (`GENERATION_SETUP.md`) serves everybody, bounded by `GENERATION_DAILY_LIMIT`
and `ANALYSIS_DAILY_LIMIT` per account. With one owner that is fine; before anybody else signs up, set
a **credit limit on the key** at the provider, keep the daily limits low, and ship steps 1-3 above
before opening registration.

## Open questions for the owner

- Is there a free tier on the platform's key (P4 fallback on) or does every workspace bring its own?
- Should personal workspaces be allowed a provider, or only organisations?
