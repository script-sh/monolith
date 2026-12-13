# AI providers - a workspace's own key, model and budget

**Written:** 2026-11-08. **Status:** r3 - r2 rejected on one item, closed by R21 as the critic prescribed; 4a-4d built (4c deviation: `ai_reservations` also carries `purpose`, `provider_id`, `provider_kind`, `model`, `user_id` and `operator_id`, because R3(a) converts an expired reservation into an `ai_usage` row and could not say what it paid for otherwise; the test and save-test usage rows are written by their use cases through the ledger port, not inside the probe, so a replaced probe cannot skip them; 4b deviations: `ai_assignments` already carries the nullable AP23 price columns and their CHECK, so 4c adds no second migration of that table; a provider error on a **platform** route stays `generation_unavailable` whatever its reason, since the deployment's own account state is not the caller's to read; AP10's status transitions caused by a *call* are left to the 4c ledger callback, as AP26 places them - a test or save test already applies them) (r1 rejected: transactions held across model calls, the ledger not told who pays, spend lost on crash or timeout). Stage 4 of `ASSISTANT_SPEC.md`: build steps 1-3
of `AI_PROVIDERS_PLAN.md` (providers, resolution, metering and budgets) and the capabilities
`generate_steps` / `explain_version`. **Amends** `AI_PROVIDERS_PLAN.md` (P1-P13 made precise; P7 dropped and
P9 deferred, as `AGENT_PLATFORM.md` already says), `GENERATION_SPEC.md` (D7 quota only on the platform
route; `remaining` nullable), `EXPLAIN_SPEC.md` (cache key), `ANALYSIS_SPEC.md` (V5 analyzer identity,
budget outcomes), `OPERATORS_SPEC.md` (two capabilities). **Builds on** `AGENT_PLATFORM.md` ("Providers",
G14, G15, G16, G18), `NOTIFICATIONS_SPEC.md` (N7 outbound URL rule), `MFA_SPEC.md` (M2 sealing),
`POLICIES_SPEC.md` (P11 activity), `TASK_QUEUE_SPEC.md`, `SPEED_AND_SIGHT_SPEC.md`, `MCP_SPEC.md`,
`CAPABILITIES_WAVE2_SPEC.md` (W5 scope-free cores).

## Why

One deployment key (`secrets/generation_api_key`) pays for every account, bounded by a daily *count*.
A workspace must be able to bring its own provider and model per purpose, be stopped by a *dollar*
budget before a call leaves, and know where its text goes. The assistant (stage 5) and operators over
MCP are the next and biggest consumers; G14 says neither may spend the platform's key by default.

## Facts (verified in the code, 2026-11-08)

- The three ports are **APP-scoped singletons built from settings**: `AppProvider.step_generator`,
  `script_explainer`, `version_analyzer` (`core/di/providers.py:413-438`) all go through
  `_openai_client(settings)` (`:342-351`), which reads `GENERATION_PROVIDER/API_KEY/BASE_URL/MODEL/TIMEOUT`
  (`core/config/settings.py:377-417`). `fake` and `disabled` adapters exist (`infrastructure/generation/`).
- `OpenAiClient` calls Chat Completions with `response_format: json_schema, strict: False`,
  `max_tokens=4096`, `temperature=0.2`, `max_retries=1`, and maps every SDK error to
  `GeneratorUnavailableError(status code or type name)` - never the provider's text
  (`infrastructure/generation/openai_generator.py:41-87`).
- Ports: `StepGenerator.available/generate` (`application/common/ports/step_generator.py:59-66`);
  `ScriptExplainer.identity` "provider and model, so a cached explanation is never served by a different
  one" (`script_explainer.py:40-43`); `VersionAnalyzer.identity` is part of what makes two analyses
  interchangeable (`version_analyzer.py:39-42`). The OpenAI adapters answer `identity = f"openai:{model}"`
  (`openai_explainer.py:31-32`, `openai_analyzer.py:46-47`) - **no base URL, no account**.
- `GenerateSteps.execute(actor: UserId, …)` has **no workspace** (`playbooks/use_cases/generate_steps.py:91-99`);
  nor does `POST /playbooks/generate` or `GET /generation` (`presentation/api/v1/routers/generation.py:29-60`).
  It consumes the per-user quota once before up to three attempts (`:104`, `:111`). `GenerateResponse.remaining`
  and `GenerationStatusResponse.daily_limit/used` are non-null `int` (`schemas/playbook_schemas.py:334-341`).
- `GenerationQuota` fails closed, keyed `generate:user:<id>` (`playbooks/services/generation_quota.py:32-47`).
- `ExplainVersion` checks VIEW through `GetVersion` (`read_playbooks.py:191`), caches under
  `explain:{explainer.identity}:{version_id}` for 30 days (`explain_version.py:74`, `:39`) and consumes the
  quota only on a miss (`:79`). It holds the request session's transaction open across the provider call.
- `AnalyzeVersion.execute(version_id)` (`analyze_version.py:123-164`) runs in the worker from the task
  `analysis.analyze`, whose payload is only `version_id` (`playbooks/tasks.py:15-27`); the workspace comes from
  `versions.get_with_playbook` (`:126`). It claims the row `FOR UPDATE SKIP LOCKED`
  (`analysis_repository.py:66-83`) and **calls the provider while holding that claim**; shares a completed
  judgement by `completed_with(content_key, analyzer.identity)` **across all workspaces**
  (`analysis_repository.py:104-114`); spends the author's 50/day allowance and answers `skipped` when it is
  spent or Redis is down (`:145`, `:166-174`). `version_analyses.analyzer` is `String(80)`
  (`models/analysis_model.py:50`). `GetAnalysis` / `RetryAnalysis` answer `unavailable` from the singleton's
  `available` (`:245`, `:273`).
- Outbound URL rule: at creation a webhook URL must be `https` (or `http` with `WEBHOOK_ALLOW_PRIVATE`), have
  a host and no credentials, and a **literal** IP must be public - names are **not resolved at creation**
  (`application/workspaces/notifications.py:147-162`). At delivery `HttpxWebhookSender` resolves the name,
  refuses if **any** address is not public, and connects to the first address with the original `Host`
  header and `extensions={"sni_hostname": host}` (`infrastructure/external/webhook_sender.py:22-71`).
  `is_public_address` refuses loopback, private, link-local, CGNAT, multicast, reserved, unspecified and
  v4-mapped forms (`domain/workspaces/notifications.py:83-101`). `WEBHOOK_ALLOW_PRIVATE` is
  `settings.platform.webhook_allow_private` (`settings.py:335`).
- `SecretBox.seal/open(plaintext, context)` binds a context into AES-256-GCM (`common/ports/secret_box.py`,
  `infrastructure/security/aes_secret_box.py:15-36`); DI provides **one** `SecretBox`, keyed to `MFA_KEY`
  (`providers.py:507-509`). `_hex_key` validates a 64-hex secret (`settings.py:420-427`).
- Capabilities: `Capability[In, Out]` with `name/summary/risk/input_model/output_model`
  (`capabilities/base.py`); explicit `CAPABILITIES` registry (`capabilities/__init__.py:52-76`); DI in
  `core/di/operator_providers.py`. `InvokeCapability` owns the transaction, rolls back on refusal and still
  commits the `operator_events` row (`capabilities/pipeline.py:124-166`); the rate limiter fails open only for
  `read` (`:199-220`). `validate_steps` rolls the session back before the gate so no connection is held
  (`proposals.py:65-72`). `assert_operator_can(caller, workspace_id=…, playbook_id=…)` answers `not_found` for
  another workspace (`common/policies/access_policy.py:98-121`).
- Activity: `Action` enum (`domain/workspaces/activity.py:21-57`), `workspace_events.action` is `String(40)`
  with no CHECK (`models/policy_model.py:120`); `ActivityLog.record` writes in the caller's transaction.
- Errors: the envelope is `{error: {code, message, fields?}}`; statuses are mapped by base class and there
  is **no 402** (`presentation/api/errors/handlers.py:28-36`). `generation_disabled` /
  `generation_unavailable` are 503 (`domain/playbooks/errors/generation_errors.py:8-19`).
- Dependencies: `openai>=2.45.0` only; no LangChain (`pyproject.toml:16`). The inner-layer import-linter
  contract forbids `openai`, `httpx`, … but not `langchain*` (`:164-181`); the MCP contract lists every
  application package by name (`:183-202`).
- Secrets: `Makefile:5,7`; `api_secrets` is shared by `api`, `mcp` and `worker` (`docker-compose.yml:197-217,
  248, 281`). A test pins the set of APP-scoped dependencies (`tests/unit/test_blob_lru.py:30-76`).
- Partitioned logs: `operator_events_maintain()` (SECURITY DEFINER) in `b5d2e8f1c7a9_operators.py:22-172`, run
  by `python -m src.app.jobs operator-events` (`jobs/__main__.py:120-123`); `partitions.py:4` hides
  `operator_events_YYYY_MM` from autogenerate. Migration head: `e8b1c4d7a2f6`.

## Decisions

### 4a - providers

| # | Decision | Reason |
|---|---|---|
| **AP1** | Table `ai_providers`: `id uuid` (v7) PK; `workspace_id uuid NOT NULL REFERENCES workspaces ON DELETE CASCADE`; `kind varchar(20) CHECK IN ('openrouter','openai','anthropic','openai_compatible')`; `funding varchar(10) NOT NULL DEFAULT 'byok' CHECK (funding = 'byok')`; `name varchar(100) NOT NULL`; `base_url varchar(500) NULL`, `CHECK ((kind = 'openai_compatible') = (base_url IS NOT NULL))`; `key_sealed bytea NOT NULL`; `key_hint varchar(4) NOT NULL`; `status varchar(10) NOT NULL DEFAULT 'ok' CHECK IN ('ok','unfunded','invalid','down')`; `last_error varchar(40) NULL` (our code, never provider text); `last_error_at`, `last_used_at`, `last_tested_at`, `disabled_at timestamptz NULL`; `created_by bigint REFERENCES users ON DELETE SET NULL`; `created_at`, `updated_at`. `UNIQUE (workspace_id, name)`, `UNIQUE (id, workspace_id)` (target of AP12's composite key). At most **10** per workspace, counted under the workspace row lock | P1 + G14 (`funding` exists so `platform_credits` is a later CHECK widening, not a rewrite) + G15 |
| **AP2** | Fixed endpoints for three kinds: `openrouter` → `https://openrouter.ai/api/v1`, `openai` → `https://api.openai.com/v1`, `anthropic` → the SDK default. Only `openai_compatible` stores `base_url` | P1: a fixed URL removes a class of mistakes and SSRF |
| **AP3** | **Sealing**: new setting `PROVIDER_KEY` (secret file `secrets/provider_key`, 64 hex, `_hex_key`, added to `make secrets`, `api_secrets`, `deploy.sh`). DI provides it as a distinct dependency `ProviderKeyBox = NewType("ProviderKeyBox", SecretBox)` (an `AesSecretBox`, or `NoSecretBox` when unset) so the MFA box is untouched. Context = `b"ai_provider.v2\0" + provider_id.bytes + b"\0" + kind + b"\0" + base_url` (`AUTH_HARDENING.md` D25): a key sealed for one endpoint opens for no other, and changing `base_url` needs `api_key` again (`422 ai_key_required`); rows sealed under the first context, `b"ai_provider:" + provider_id.bytes`, still open and are re-sealed when their key is next sent. The id is minted before sealing, so a sealed key copied to another row does not open. `PROVIDER_KEY` unset: every provider/assignment write answers `503 ai_providers_disabled`, and a resolution that lands on a workspace assignment answers the same (AP16) | P2; context binding is the MFA construction |
| **AP4** | The key is **write-only**: accepted on create and on change, never returned, never logged, never in an activity row, never in an exception message. `key_hint` = the last four characters when the key is ≥ 16 characters, else `""` (a short local key would be half disclosed). Key input: 1-500 characters after stripping, no internal whitespace | P2 |
| **AP5** | **Base URL rule** = the webhook rule (N7), made stricter at save: `https` only (`http` too with `WEBHOOK_ALLOW_PRIVATE`), a host, no userinfo, no query or fragment, ≤ 500 chars, a literal IP must be public - **and the name is resolved at save** through a new port `OutboundAddresses.check(url) -> ok \| not_https \| blocked_address \| unresolvable_host` (infrastructure: the same `getaddrinfo` + `is_public_address`-on-every-address function the transport uses). Anything but `ok` is `422 ai_invalid_base_url` (field `base_url`). The webhook path does not resolve at creation; this one does because P8 asks for it and a save is not hot | P8 |
| **AP6** | **At call, the address is pinned** with a custom httpx transport `PinnedTransport(AsyncHTTPTransport)` (`infrastructure/ai/pinned_transport.py`): for **every** request it resolves `request.url.host`, refuses (raises `BlockedAddress`, mapped to `provider_down` + log `blocked_address`) unless every address is public, rewrites the URL's host to the first address and sets `extensions["sni_hostname"]` to the name, keeping the `Host` header (httpx set it from the original URL) - exactly `HttpxWebhookSender`'s mechanism, so TLS still verifies the certificate for the name. The `httpx.AsyncClient` handed to `ChatOpenAI(http_async_client=…)` has `follow_redirects=False` and `trust_env=False` (an `HTTPS_PROXY` in the environment must not bypass the check). Because the check sits in the transport, the SDK's retry and any redirect go through it too. **Honest limit:** `ChatAnthropic` does not expose an httpx client in a supported way; it is only ever used against the fixed Anthropic host (AP2), so it needs no pin | P8; DNS rebinding is answered per request, not per client |
| **AP7** | (`ORGANIZATIONS_SPEC` r5: a provider has a **scope**, a workspace's own or an organisation's (`ai_providers.organization_id`, exactly one of the two columns set). Every provider read and every assignment or chat-model reference joins through the workspace's scope, so a reference outside it is a miss and never the platform. **One wallet (D11, D12):** a team inside an organisation has no providers of its own and reads the organisation's; the organisation's **owner** alone adds, changes, disables, removes and tests them, on `/organizations/{oid}/ai/providers` (admins list, browse the catalogue and ask for a refresh), and the team's own provider routes answer `409 organization_managed` to every write and test, the scope re-read under the workspace row lock. Moving a team in re-homes its providers to the organisation under the same ids (a clashing name becomes `name (8-char id)`, logged), so every allow-list and assignment row keeps resolving; detaching deletes the team's chat-model and assignment rows that point at the organisation's providers and leaves the platform model as the default - inserted when the team had removed it.) Otherwise only workspace admins and owners (`Permission.MANAGE`) list, add, change, test, disable or remove a workspace's own providers. **Personal workspaces may have providers** (their owner is the admin) - a default the owner may override (Q1) | P5; the same rank as machine tokens and channels |
| **AP8** | (Provider tests are limited per **scope**: `ai:test:{workspace}`, `ai:test:org:{organization}` for an organisation's key, so every probe of one key shares one `TESTS_PER_MINUTE`. A test or save probe takes the **workspace row lock first** in its second transaction, before the provider row, so every team path locks workspace then provider. `ai_usage` carries `organization_id` beside a now-nullable `workspace_id`, at least one set: an organisation owner's test of its key is one row with `organization_id` set and `workspace_id` NULL, counting toward no team's budget (D15), while a team admin's save probe on an organisation key (`SetAssignment`, `AddChatModel`) is recorded to the team.) The organisation routes write the same actions to `organization_events` (`ai_provider.added|changed|removed|tested`; a disable or enable is a `changed` with `disabled` / `enabled` in `fields`), never a key or a hint. Every admin change writes `workspace_events` in its transaction: `ai_provider.added` `{provider_id, kind, name}`, `ai_provider.changed` `{provider_id, fields: [...]}` (names of changed fields; a key change adds the new `key_hint`), `ai_provider.disabled` / `.enabled`, `ai_provider.removed` `{provider_id, name}`, `ai_provider.tested` `{provider_id, model, outcome}`. A status change caused by a call is not an admin change and writes none | `POLICIES_SPEC.md` P11 |
| **AP9** | **Test connection** (P10): one call with a tiny structured schema `{reply: string}` (prompt "answer with reply = pong"), `max_output_tokens = 32`, through the same client, transport and error mapping as a real call. For `openrouter` it also reads `GET /api/v1/key` (`limit_remaining`). Answers `200 {ok, outcome, latency_ms, reply, cost_usd, balance_usd, status}` - `reply` ≤ 200 chars of the model's own field (untrusted text), `outcome` one of `ok`, `insufficient_funds`, `invalid_key`, `rate_limited`, `provider_down`, `model_rejected` (400/404/422 for that model), `no_structured_output` (an answer that is not the schema). A test never answers an error status for a provider failure. Limited to 10 per minute per workspace (`RateLimiter`, fails closed → `429`) | A wrong key or model is found when saved (P10) |
| **AP10** | **Provider status** (G15), all transitions conditional updates in their own short transaction: a passing test → `ok` (from anything); `insufficient_funds` (call, test or a `limit_remaining ≤ 0`) → `unfunded`; `invalid_key` → `invalid`; `provider_down` → `down`; a successful call → `ok` **only from `down`** (`WHERE status = 'down'`); `rate_limited` and `model_rejected` change nothing. Replacing the key resets to `ok` with `last_tested_at = NULL`. A new provider starts `ok`, `last_tested_at NULL`; the UI asks for a test | G15: `unfunded` / `invalid` start no call until a test passes |
| **AP11** | **Typed provider errors** (`application/common/ports/ai_models.py`): `ProviderError(reason, retry_after)` subclassing `GeneratorUnavailableError` (so untouched callers keep working), `reason ∈ insufficient_funds \| invalid_key \| rate_limited \| provider_down`. Mapping in `infrastructure/ai/errors.py`: 401/403 → `invalid_key`; 402, OpenAI 429 with `code = insufficient_quota`, Anthropic 400 whose error says the credit balance is too low → `insufficient_funds`; other 429 → `rate_limited` (`Retry-After` clamped 1-60 s, default 10); 5xx, Anthropic 529, timeout, connection error, blocked address, an answer that is not a JSON object → `provider_down`; 400/404/422 at call time → `provider_down` without a status change. The provider's text is read only to classify; it is never shown, stored or logged - the log line is `kind`, status code and our reason | G15, D10 |

**HTTP (4a)** - all under `/api/v1/workspaces/{workspace_id}/ai`, `MANAGE`, deleted workspace `410` as elsewhere:

| Method and path | Body | Answer | Errors |
|---|---|---|---|
| `GET /providers` | - | `{items: [Provider]}` | 403 |
| `POST /providers` | `{kind, name (1-100), api_key, base_url?}` | `201 Provider` | 422 `validation_error` / `ai_invalid_base_url`; 409 `ai_provider_name_taken`; 409 `ai_provider_limit`; 503 `ai_providers_disabled` |
| `PATCH /providers/{id}` | `{name?, api_key?, base_url?, disabled?}` (`base_url` only for `openai_compatible`) | `Provider` | as above; 404 `ai_provider_not_found` |
| `DELETE /providers/{id}` | - | `204` | 404; 409 `ai_provider_in_use` (an assignment points at it, AP12's `RESTRICT`) |
| `POST /providers/{id}/test` | `{model (1-120)}` | `200 TestResult` (AP9) | 404; 429; 503 `ai_providers_disabled` |

`Provider = {id, kind, funding: "byok", name, base_url, key_hint, status, last_error, last_error_at,
last_used_at, last_tested_at, disabled, created_by (username or null), created_at}`. A provider of another
workspace is `404`, never `403`.

### 4b - resolution

| # | Decision | Reason |
|---|---|---|
| **AP12** | Table `ai_assignments`: `workspace_id uuid REFERENCES workspaces ON DELETE CASCADE`, `purpose varchar(10) CHECK IN ('generate','explain','analyze','agent')`, `provider_id uuid NOT NULL`, `model varchar(120) NOT NULL CHECK (length(model) > 0)`, `max_output_tokens int NOT NULL DEFAULT 4096 CHECK BETWEEN 256 AND 32000`, `updated_by bigint REFERENCES users ON DELETE SET NULL`, `updated_at`; PK `(workspace_id, purpose)`; `FOREIGN KEY (provider_id, workspace_id) REFERENCES ai_providers (id, workspace_id) ON DELETE RESTRICT` - the database itself refuses an assignment to another workspace's provider; index `(provider_id)`. `agent` may be set now and has no consumer until stage 5 | P3 |
| **AP13** | `PUT /assignments/{purpose}` **runs the AP9 test with that model first** (no transaction open during the call), and refuses anything but `outcome = ok` with `422 ai_test_failed` (`fields: [{field: model, code: <outcome>}]`); then upserts in a short transaction, re-reading the provider in the workspace. Without the catalogue (P9 deferred) this is what proves the model returns structured output. Alternative: save without a call and let the first draft fail (Q4) | P9's intent without the catalogue |
| **AP14** | Application port `AiRouting.assignment(workspace_id, purpose) -> AssignedModel \| None` (provider id, kind, status, disabled, model, max tokens; **no key**), implemented over the session factory in its **own short transaction** - resolution never opens the request's transaction, so nothing is held through a model call | PgBouncer transaction mode (`SPEED_AND_SIGHT_SPEC.md`) |
| **AP15** | Service `ResolveModel.resolve(workspace_id, purpose, *, platform_allowed: bool) -> Route \| None` in `application/ai/resolve.py`, framework-free. `Route = {source: workspace \| platform, provider_id?, kind, model, max_output_tokens, identity}` | One decision point, testable without LangChain |
| **AP16** | **Algorithm.** (1) An assignment: its provider **disabled** → `AiProviderDisabledError` (503 `ai_provider_disabled`) - no fallback, the workspace chose its own provider and its text must not quietly go to the deployment's; to return to the platform key an admin removes the assignment. `PROVIDER_KEY` unset → `AiProvidersDisabledError` (503); status `unfunded` → `InsufficientFundsError` (402); `invalid` → `InvalidKeyError` (503); else the workspace route (`down` is still tried - it is transient). **No fallback from here**: an unfunded or broken key is not a choice to send the text elsewhere. (2) No assignment: `platform_allowed` false → `None`; purpose `agent` → `None` (stage 5 decides `PLATFORM_AI_FALLBACK_AGENT`, O1/O2 - **not decided here**); `PLATFORM_AI_FALLBACK` false → `None`; else the platform route from `GENERATION_PROVIDER` (`openai` → model `GENERATION_MODEL`, `fake` → the fake adapters, `disabled` → `None`). `platform_allowed` is true for people and the worker, **false for operators** | P4, G14 |
| **AP17** | **Identity** (cache and sharing key): platform routes keep today's strings (`openai:<model>`, `fake`, `offline-rules-v1`), so existing cache entries and shared analyses stay valid; a workspace route is `<kind>:<model>@<provider_id>`. Explain's cache key stays `explain:{identity}:{version_id}` and therefore now changes with **provider id and model**. `completed_with(content_key, identity)` therefore shares a BYOK judgement only within that provider (one workspace) and a platform judgement as today. `version_analyses.analyzer` widens to `varchar(200)`; the API's `analyzer` field answers the identity without its `@…` suffix, so its shape is unchanged | A new provider or model never serves the old one's text; one workspace's paid review never answers another's |
| **AP18** | **G16 on the hexagon.** Infrastructure `ModelClients.for_(route) -> BaseChatModel` (`infrastructure/ai/model_clients.py`, APP scope): unseals the key in its own short read, builds `ChatOpenAI(model, api_key, base_url, max_tokens, temperature=0.2, timeout=GENERATION_TIMEOUT_SECONDS, max_retries=1, http_async_client=<pinned>)` for `openrouter` / `openai` / `openai_compatible` and `ChatAnthropic(model, api_key, max_tokens, temperature=0.2, timeout, max_retries=1)` for `anthropic`, binds the AP26 callback, and keeps **no cache** of keys or clients (a changed key works on the next call; nothing correct lives in process memory). `ModelClients.for_workspace(workspace_id, purpose)` composes `ResolveModel` + `for_` for consumers outside a use case (the stage-5 planner) - the G16 signature. The application sees only port `AiAdapters`: `generator(route) -> StepGenerator`, `explainer(route) -> ScriptExplainer`, `analyzer(route) -> VersionAnalyzer` | The application layer must not import `langchain*` (G20) |
| **AP19** | The three ports keep their interfaces. `OpenAiStepGenerator/Explainer/Analyzer` and `OpenAiClient` are replaced by `LangChainStepGenerator/Explainer/Analyzer(model: BaseChatModel)` using `with_structured_output(schema, include_raw=True)` - `method="json_schema", strict=False` on `ChatOpenAI`, `method="function_calling"` (tool-forced) on `ChatAnthropic` - with the same prompts (`prompt.py`), the same parsing helpers (moved to `infrastructure/ai/answers.py`), and OpenAI's refusal read from the raw message's `additional_kwargs["refusal"]`. History turns stay between the system prompt and the request (`REFINE_CHAT_SPEC.md` C3). The platform `openai` route uses the same adapters; `fake` and `disabled` stay as they are | One adapter per port; P7 dropped |
| **AP20** | **Use cases resolve per call.** `GenerateSteps.execute(actor: Principal, workspace_id, …)` - `assert_can(EDIT)` on the workspace (a viewer does not spend its money) - and a scope-free core `generate(workspace_id, requester, *, platform_allowed, …)`; the per-user quota is consumed **only on a platform route**. `ExplainVersion.execute(actor, version_id)` reads the version (VIEW, unchanged), then the core `explain(version, workspace_id, requester, *, platform_allowed)`; the quota only on a platform route and a cache miss; it **rolls the request transaction back before the call**. `AnalyzeVersion` resolves with the playbook's `workspace_id` from `get_with_playbook` (`platform_allowed=True`); the author's 50/day allowance only on a platform route. `GetAnalysis` / `RetryAnalysis` answer `unavailable` when the version's workspace resolves to `None`; `GetGenerationStatus` resolves for the given workspace | The worker has no principal; the version's workspace pays |
| **AP21** | **The worker, by outcome.** No route → no row (as today's disabled). `InsufficientFunds`, `InvalidKey`, `AiProvidersDisabled`, `AiProviderDisabled`, budget (AP25) → `skipped` (the quota's outcome; `POST …/analysis` re-runs it after an admin fixes the provider). `rate_limited` / `provider_down` → `attempt_failed()` (pending, retried, `failed` after three) as today. It keeps holding its claim through the call, as today (`ANALYSIS_SPEC.md`); the budget and usage writes use their own connections, so no lock cycle exists | G15: a paid dependency failing is a state |

**HTTP (4b)**

| Method and path | Who | Body | Answer | Errors |
|---|---|---|---|---|
| `GET /workspaces/{id}/ai/assignments` | MANAGE | - | `{items: [{purpose, provider_id, provider_name, kind, model, max_output_tokens, updated_at}]}` | 403 |
| `PUT /workspaces/{id}/ai/assignments/{purpose}` | MANAGE | `{provider_id, model (1-120), max_output_tokens?}` | `Assignment` | 404 `ai_provider_not_found`; 422 `ai_test_failed`; 409 `ai_provider_disabled`; 503 `ai_providers_disabled` |
| `DELETE /workspaces/{id}/ai/assignments/{purpose}` | MANAGE | - | `204` (idempotent) | 403 |
| `GET /workspaces/{id}/ai/routes` | VIEW | - | `{items: [{purpose, source: workspace\|platform\|none, provider_kind, provider_name, model}]}` - no key hint, no status beyond `usable: bool` | 403 |
| `GET /generation?workspace=` | member | - | `{available, daily_limit: int\|null, used: int\|null, source, model}` (absent `workspace` = personal) | 403 |
| `POST /playbooks/generate` | EDIT | gains `workspace_id?` (absent = personal) | `remaining: int\|null` (null on a workspace route) | + 402 `ai_budget_exceeded` / `ai_insufficient_funds`; 503 `ai_invalid_key` / `ai_providers_disabled`; 429 `ai_rate_limited` |
| `POST /versions/{id}/explain` | VIEW | - | unchanged; `remaining` null on a workspace route | the same additions |

Activity: `ai_assignment.set {purpose, provider_id, model}`, `ai_assignment.removed {purpose}`.
`routes` is what P14 needs: the editor names the model it uses, and a workspace whose `generate` route is
`none` shows no generation controls.

### 4c - metering and budgets

| # | Decision | Reason |
|---|---|---|
| **AP22** | Table `ai_usage`, **partitioned by month on `at`** (G22): `id uuid` (v7), `at timestamptz NOT NULL`, PK `(id, at)`; `workspace_id uuid NOT NULL`; `purpose varchar(10)` (`generate`, `explain`, `analyze`, `agent`, `test`); `source varchar(10)` (`workspace`, `platform`); `provider_id uuid NULL`, `provider_kind varchar(20) NULL`, `model varchar(120)`; `user_id bigint NULL`, `operator_id uuid NULL`; `input_tokens int NULL`, `output_tokens int NULL`; `cost_usd numeric(12,6) NULL`, `cost_estimated bool NOT NULL DEFAULT false`; `outcome varchar(24)` (`ok` or an AP11 reason). No foreign keys (a log outlives its provider). Index `(workspace_id, at)`. `ai_usage_maintain()` SECURITY DEFINER keeps three months ahead and drops partitions older than twelve months; `python -m src.app.jobs ai-usage` (daily) runs it and deletes expired reservations; `partitions.py` hides `ai_usage_YYYY_MM` | P11 |
| **AP23** | Cost: `openrouter` sends `usage: {include: true}` (`extra_body`) and reads `cost` from the response's usage (`response_metadata["token_usage"]["cost"]`; a recorded-response test pins the path). Otherwise `tokens × the assignment's prices` when set; otherwise `NULL`. `ai_assignments` gains `input_usd_per_mtok numeric(10,4) NULL`, `output_usd_per_mtok numeric(10,4) NULL`, `CHECK ((input IS NULL) = (output IS NULL) AND input >= 0 AND output >= 0)` - entered by the admin until the catalogue (P9) fills them | P11 without the catalogue |
| **AP24** | Table `ai_budgets(workspace_id uuid PK REFERENCES workspaces ON DELETE CASCADE, monthly_usd numeric(12,2) NULL, daily_usd numeric(12,2) NULL, CHECK (monthly_usd IS NOT NULL OR daily_usd IS NOT NULL), CHECK (> 0), updated_by, updated_at)`. Month and day are **UTC calendar** periods (no project money/timezone policy exists; this one is stated here). A budget counts **workspace routes only**; platform routes stay under the per-account counts (P12). **A budget needs a cost source**: setting or keeping a budget while an assignment has none (`openrouter`, or prices set) is `422 ai_budget_needs_cost` (Q2, R22) | P12; a cap that cannot be measured is not a cap |
| **AP25** | **Reserve, then settle** - two calls cannot both pass the last dollar. Before a workspace-route call, in its **own** transaction holding nothing else: `SELECT … FROM ai_budgets WHERE workspace_id = :w FOR UPDATE`. No row → no reservation. Otherwise `spent = Σ ai_usage.cost_usd` over the period (index range, partition-pruned) + `Σ ai_reservations.amount_usd` (**every** reservation, expired or not - R21); refuse with `402 ai_budget_exceeded` when `spent + estimate > cap` for the month or the day; else insert the reservation, commit, then call. Settle (end or error) inserts the `ai_usage` row and deletes the reservation in one transaction. `ai_reservations(id uuid PK, workspace_id uuid NOT NULL, amount_usd numeric(12,6) NOT NULL, expires_at timestamptz NOT NULL)`, index `(workspace_id, expires_at)`; `expires_at = now() + 3 × GENERATION_TIMEOUT_SECONDS + 60 s`, so a crashed process frees its hold. **Estimate**, unknown cost up front: with prices, `ceil(prompt_chars / 3) × input + max_output_tokens × output`; without (OpenRouter), `max(AI_MIN_RESERVE_USD, the highest cost of the last 20 calls of that workspace, provider and model in 30 days)`. An OpenRouter answer without `cost` is recorded at the estimate with `cost_estimated = true`. Bound, stated: spending may exceed a cap by at most the actual-minus-estimate of calls already in flight. A generation stopped at attempt 2 or 3 by the budget answers `402` and returns no draft. The budget lock is taken alone, so it sits outside the house lock order | P12, fails closed |
| **AP26** | **One callback** (`infrastructure/ai/ledger.py`, `AsyncCallbackHandler`, `raise_error = True`) bound by `ModelClients.for_` to every model: `on_chat_model_start` reserves (AP25) and, for `openrouter`, reads the balance hint (AP27) - raising there aborts before any request leaves; `on_llm_end` reads `usage_metadata` (input/output tokens) and the cost and settles; `on_llm_error` settles with the mapped reason and no tokens, then applies AP10. Platform routes are recorded too (`source = platform`, never reserved). `test` is recorded and never reserved. The ledger is an APP-scoped adapter over the session factory, never the request's unit of work - a rolled-back request must not erase money spent | G16: metering and budgets work the same for every consumer, the planner included |
| **AP27** | **Balance pre-flight** (G15) for `openrouter` only: `GET /api/v1/key`, answer kept 60 s in Redis as a **hint** (`ai:balance:<provider_id>`); `limit_remaining` not null and ≤ 0 → status `unfunded`, reservation released, `402 ai_insufficient_funds`. The check fails **open** (the provider's own 402 is the backstop and is mapped). Other kinds expose no balance | G15; a cache is a hint (G19) |

**HTTP (4c)** - `MANAGE`:

| Method and path | Body | Answer | Errors |
|---|---|---|---|
| `GET /workspaces/{id}/ai/budget` | - | `{monthly_usd, daily_usd, spent_month_usd, spent_today_usd, held_usd}` (nulls when unset) | 403 |
| `PUT /workspaces/{id}/ai/budget` | `{monthly_usd: decimal\|null, daily_usd: decimal\|null}` (0.01-1 000 000; both null removes it) | the same | 422 `ai_budget_needs_cost` |
| `GET /workspaces/{id}/ai/usage?days=` (1-90, 30) | - | `{items: [{purpose, source, provider_id, provider_kind, model, calls, input_tokens, output_tokens, cost_usd, unknown_cost_calls}], total_cost_usd}` | 403 |

`PUT /assignments/{purpose}` gains `input_usd_per_mtok?`, `output_usd_per_mtok?`. Activity:
`ai_budget.set {monthly_usd, daily_usd}`. New base error `PaymentRequiredError` → 402 in `_STATUS_BY_ERROR`.

### 4d - capabilities

| # | Decision | Reason |
|---|---|---|
| **AP28** | `generate_steps` (risk **`propose`**: it spends money, so the limiter fails closed for it): input `{description (1-2000), targets? (≤3), steps? (≤256 payloads), history? (≤12 turns of {role, content ≤2000})}`; output `{ok, title, steps: [payload], notes, findings: [{field, code, message}], required_variables, attempts}`. Calls `GenerateSteps.generate(caller.workspace_id, requester=operator, platform_allowed=False)` after **rolling the session back** (as `validate_steps`). Stores nothing; the denylist applies when the draft is proposed | G14; a draft is not a change |
| **AP29** | `explain_version` (risk **`read`**, Q6): input `{version_id}`; the version's playbook goes through `assert_operator_can(playbook_id=…)` (another workspace or a deleted playbook `not_found`, outside the list `out_of_scope`); output `{summary, steps: [{index, text}], cautions, cached}`. Same cache as people (AP17): a cached answer costs nothing whoever asked | W5: one core, one answer |
| **AP30** | **Never the platform key.** Without a usable workspace assignment for the purpose (none, or its provider disabled) the call is refused `ai_unassigned`, `bound: ai_assignment`, message naming Settings → AI. Other refusals: `ai_budget_exceeded`, `ai_insufficient_funds`, `ai_invalid_key`, `ai_providers_disabled`, `rate_limited` (with `retry_after`), `ai_provider_down` - each our sentence, never the provider's. No per-person quota (an operator has none); `ai_usage.operator_id` is set | ASSISTANT_SPEC lines 96-100, G14 |
| **AP31** | Registered in `CAPABILITIES`, wired in `operator_providers.py`; the MCP import-linter contract gains `src.app.application.ai` (its test names every application package) | `MCP_SPEC.md` |

### Cross-cutting

| # | Decision | Reason |
|---|---|---|
| **AP32** | Settings: new `AiSettings` - `PROVIDER_KEY` (secret), `PLATFORM_AI_FALLBACK: bool = True` (today's behaviour: the deployment key serves `generate`, `explain`, `analyze` when no assignment exists, under the existing daily limits), `AI_MIN_RESERVE_USD: Decimal = 0.05` (4c). `GENERATION_*` keep their meaning as the platform route | P4 |
| **AP33** | Dependencies: `langchain-core`, `langchain-openai`, `langchain-anthropic` (current 1.x at implementation, pinned by `uv.lock`); `anthropic` declared directly because its exception classes are imported for AP11; `openai` stays (exception classes). Not `langchain`, `langgraph` or `langsmith` here. The inner-layer contract gains `langchain_core`, `langchain_openai`, `langchain_anthropic`, `anthropic` | G16, G20 |
| **AP34** | **LangSmith off** (G18 out of scope): startup fails if `LANGSMITH_TRACING` or `LANGCHAIN_TRACING_V2` is truthy - unmasked traces would ship workspace text to a third party | P15, G18 |
| **AP35** | DI: `AppProvider` gains `ProviderKeyBox`, `OutboundAddresses`, `AiRouting`, `ResolveModel`, `ModelClients`, `AiAdapters`, `AiLedger` (4c); it loses `StepGenerator`, `ScriptExplainer`, `VersionAnalyzer`. `test_blob_lru.py`'s `PROCESS_WIDE` changes accordingly (each is stateless or pool-backed). A new `AiProviderModule(Provider)` in `core/di/ai_providers.py` (REQUEST: the repositories and the admin use cases) is added to `make_container` | `SPEED_AND_SIGHT_SPEC.md` |
| **AP36** | Layout: `domain/ai/` (`ProviderKind`, `ProviderStatus`, `Funding`, `Purpose`, `key_hint`, errors); `application/ai/` (providers, assignments, resolve, budget, usage use cases); ports in `application/common/ports/ai_models.py` and `outbound_addresses.py`; `infrastructure/ai/` (model clients, pinned transport, adapters, ledger, error mapping, OpenRouter balance); `models/ai_model.py`, `repositories/ai_repository.py` | The hexagonal rule |

### 4e - dictation (`.plans/VOICE_SPEC.md` X4a)

A fifth purpose, `transcribe`, resolved like the others; the endpoint that uses it (X4b) is described below. Decisions of
`VOICE_SPEC.md` that live here:

| # | Decision | Reason |
|---|---|---|
| **AP37** | `Purpose.TRANSCRIBE = "transcribe"`; `TRANSCRIBING_KINDS` = `openai`, `openai_compatible`. Saving it on another kind is `422 ai_purpose_unsupported` (field `provider_id`) before any test call. A workspace assignment wins and never falls back | OpenRouter has no verified `/audio/transcriptions`; Anthropic has no speech-to-text |
| **AP38** | Priced per audio minute: `ai_assignments.usd_per_minute numeric(10,4)`, 0 to 999999.9999, four decimals. For `transcribe` the token prices and `max_output_tokens` must be absent (422); for any other purpose `usd_per_minute` must be absent. `has_cost_source` for `transcribe` is `usd_per_minute is not None`; `assignment_without_cost_source` is per purpose | No kind reports a transcription cost; the per-minute price is the workspace's own measure |
| **AP39** | The save test sends a generated one-second silent WAV (16 kHz, mono, 16-bit) straight to `/audio/transcriptions` through the pinned client, never through the chat probe; a `200` without a string `text` is `no_structured_output`. It is recorded as a `test` row with `audio_ms = 1000` and the cost of one second at the entered price | `OpenAiTranscriptionProbe`, the one model call outside LangChain |
| **AP40** | Platform route: `PLATFORM_TRANSCRIBE_PROVIDER = disabled \| fake` (default `disabled`), present only while `ASSISTANT_DICTATION` and `PLATFORM_AI_FALLBACK_AGENT` are on and the caller is a person. `ResolveModel` takes it as `PlatformTranscription` and never reads `GENERATION_*` or `PLATFORM_AI_FALLBACK` for `transcribe` | Audio never reaches the generation endpoint |
| **AP41** | `ai_usage.audio_ms` (nullable) and `GET …/ai/usage` lines carry `audio_seconds`, the sum rounded up. Rollback: delete `transcribe` rows from `ai_assignments` and `ai_reservations`, then roll the image back; the downgrade also deletes `transcribe` rows of `ai_usage` | The previous image builds `Purpose(row.purpose)` for every row |

| **AP42** | X4b: the money rules of `LedgerCallback` live in `infrastructure/ai/meter.py` (`CallMeter`: R12 reservation, allowance hold, R25 failure costing, R26 settle-once, provider status); `LedgerCallback` is a thin wrapper, and `OpenAiTranscriber` (`infrastructure/ai/transcriber.py`, the second model call outside LangChain) calls the meter directly. `AiLedger.reserve_amount` reserves a known amount under the same `FOR UPDATE`. The cost of a transcription is `ceil(billed_ms / 1000) x usd_per_minute / 60`, billed at the **server-measured** length, or the provider's when it reports a longer duration; tokens a provider reports are stored, not billed. The allowance draw covers a non-offline platform `transcribe` route (none exists yet) | One place for money rules |
| **AP43** | `ModelClients.spec_for` (the former `_spec`) refuses a non-offline platform `transcribe` route, so audio never reaches the `GENERATION_*` endpoint or key | Audio and the generation key never meet |

## Revisions r2 (override the decisions they name)

| # | Revision | Answers |
|---|---|---|
| **R1** | **No transaction across a model call - one rule.** Every scope-free core that calls a model - `generate`, `explain`, the provider test (AP9) and the save test (AP13) - calls `unit_of_work.rollback()` after its last read and before its first model call. The rollback lives in the **core**, so `generate_steps` / `explain_version` (AP28, AP29) get it without their own; `gate.preview` reads no rows, so one rollback before the first attempt covers all three generation attempts. The writes after a call (AP13's upsert, AP8's `ai_provider.tested`, AP10's status) are each a new short transaction. AP14's reason holds only with this rule | F-r1-1 |
| **R2** | **The ledger is told who pays.** `Route` gains `workspace_id`, `purpose`, `input_usd_per_mtok`, `output_usd_per_mtok`. A `Caller = {user_id: int \| None, operator_id: UUID \| None}` is passed to `AiAdapters.generator/explainer/analyzer(route, caller)` and `ModelClients.for_(route, caller)`; nothing is read from ambient state. The worker's analysis records `user_id = NULL` (the workspace pays; the author did not ask). The callback keys its in-flight reservation by LangChain's `run_id`, never by instance state - one adapter serves up to three attempts | F-r1-2 |
| **R3** | **Unsettled spend still counts (fails closed).** (a) The `ai-usage` job **converts** each expired reservation into an `ai_usage` row (`outcome = 'unsettled'`, `cost_usd = amount_usd`, `cost_estimated = true`) and deletes it in the same transaction; until then the reservation keeps counting. (b) A timeout or connection error **after the request left** settles at the reservation's amount with `cost_estimated = true`; an HTTP error answer (4xx/5xx) settles at 0; a call refused before it left (budget, balance) writes no row. (c) The bound is: over-spend ≤ Σ (actual − estimate) of calls in flight; an unsettled call counts at its estimate | F-r1-3 |
| **R4** | `PaymentRequiredError` → 402 ships in **4b** (with `ai_insufficient_funds`), not 4c | F-r1-4 |
| **R5** | `PUT /assignments` to a disabled provider is `409 ai_provider_is_disabled`; `ai_provider_disabled` stays the 503 of resolution. One code, one status | F-r1-5 |
| **R6** | AP30's provider throttle is `ai_rate_limited` (with `retry_after`); `rate_limited` keeps meaning the operator's own limiter | F-r1-6 |
| **R7** | **Every exception out of an adapter or `ModelClients` is mapped**: our own `AppError` subclasses (budget, balance, the R3 refusals) re-raise unchanged; anything else becomes `ProviderError(reason) from None`, so no provider text, key or chained context reaches `logger.exception`. A sealed key that does not open (`PROVIDER_KEY` changed) is `AiProvidersDisabledError` plus one log line naming the provider id. The leak test covers an unmapped exception and captures the callback's `serialized` / `kwargs` | F-r1-7 |
| **R8** | AP34 fails startup on any truthy `LANGSMITH_TRACING`, `LANGSMITH_TRACING_V2`, `LANGCHAIN_TRACING`, `LANGCHAIN_TRACING_V2` (the test parametrises all four). `langsmith` arrives transitively through `langchain-core` and is inert without them; AP33's "not `langsmith`" means not declared or configured | F-r1-8 |
| **R9** | `ChatAnthropic` gets `base_url="https://api.anthropic.com"` explicitly and `ChatOpenAI` no proxy; both clients are built with `trust_env=False`, so no environment variable redirects a workspace key. The **platform** route is the deployment's own configuration: it is not pinned (a private `GENERATION_BASE_URL` keeps working) but uses `trust_env=False` too. `ModelClients.for_` is an **async context manager**; the per-call `httpx.AsyncClient` is closed when it exits | F-r1-9 |
| **R10** | `PinnedTransport` takes its resolver as a constructor argument; tests inject one answering a public documentation address (e.g. `198.51.100.7`, allowed by an injected `is_public` in tests) and match respx on that address plus the `Host` header | F-r1-10 |
| **R11** | **Cost source, everywhere.** `PUT /budget` and `PUT /assignments` (including clearing prices) both lock the workspace row (house order) and refuse `422 ai_budget_needs_cost` when a budget would exist alongside an assignment with no cost source; at call time, a budget plus no cost source is `402 ai_cost_unknown` (fails closed). Estimate = `(ceil(prompt_chars / 3) × input_usd_per_mtok + max_output_tokens × output_usd_per_mtok) / 1e6`. AP25's sum counts `source = 'workspace'` only, and **includes** `purpose = 'test'` (a test spends the workspace's key) | F-r1-11 |
| **R12** | Only `on_chat_model_start` may raise (it refuses before anything leaves). A failure in settle is logged and leaves the reservation, which R3(a) converts; the caller still gets its answer | F-r1-12 |
| **R13** | The 4c migration creates the current month and three ahead of `ai_usage` (as `b5d2e8f1c7a9_operators` does); `deploy/crontab.example` gains the daily `ai-usage` line (Docs); `partitions.py`'s pattern becomes a union of `operator_events_` and `ai_usage_` | F-r1-13 |
| **R14** | AP12's foreign key to `ai_providers` is `ON DELETE NO ACTION` (checked after the cascade; a direct provider delete is still refused `409 ai_provider_in_use`). Test: purging a workspace with providers and assignments succeeds | F-r1-14 |
| **R15** | AP17's API `analyzer` strips with `rpartition("@")` (a model id may itself contain `@`; unit test). The 4b downgrade narrows `analyzer` with `left(analyzer, 80)` | F-r1-15 |
| **R16** | The save test (AP13) uses the assignment's own `max_output_tokens` (≥ 256); the provider test (AP9) uses 256. A 400 that names `temperature` is retried once without it, and a model that needs that is used without `temperature` from then on in that call | F-r1-16 |
| **R17** | `PUT /assignments` shares AP9's limiter key (10 per minute per workspace, fails closed) | F-r1-17 |
| **R18** | No `application` module mentions a LangChain or provider-SDK name, even under `TYPE_CHECKING`; a test greps `src/app/application` and `src/app/domain` for `langchain`, `openai`, `anthropic` imports | F-r1-18 |
| **R19** | Read paths (`GetAnalysis`, `GET /generation`, `GET …/routes`) use `AiRouting.assignment` with a **non-raising** predicate and answer `unavailable` / `usable: false`, never 402/503; one test | F-r1-19 |
| **R20** | `AnalyzeVersion._ask` catches the typed reasons (`insufficient_funds`, `invalid_key`, budget, providers disabled) **before** the `GeneratorUnavailableError` base, so they become `skipped`, not `attempt_failed()` | F-r1-20 |
| **R27** | **Overrides AP14**: `AiRouting` reads in the **request's session**, not a transaction of its own. A separate one takes a second pooled connection while the request still holds its first, so `pool size + overflow` concurrent requests (`GET /generation` runs on every editor page) each hold one and wait for another until the pool times out - measured at a peak of 2 per request. R1's rollback, which runs after resolution and before the model call, is what keeps a connection from being held through the call. `ModelClients` still reads the provider on its own connection, after that rollback, so a person's request holds one at a time; only the worker, which keeps its claim through the call (AP21), holds two | code review of 4b |
| **R28** | **Overrides AP19's method table**: every route first asks with `json_schema`, except `anthropic`, which starts with the forced tool. A `400` that is not about money is answered by asking **once** more with a forced tool, and that adapter stays on it for its remaining attempts. Reason, measured live on `anthropic/claude-haiku-5.5` through OpenRouter: the generation schema is refused first for `oneOf` and, once that is rewritten, as "the compiled grammar is too large", while the forced tool succeeds on all three schemas. A table of what each model can do cannot be kept, and a refused request is not billed. AP13's test uses a tiny schema and cannot prove this, so the fallback is what keeps a model that passed it working | live check of 4b |
| **R21** | AP25's sum counts **every** reservation, expired or not; an expired one keeps counting until the `ai-usage` job converts it (R3a), after which its `ai_usage` row counts once. AP25's test becomes "an expired, unconverted reservation still counts; after the job it counts once" | F-r2-1 |
| **R22** | Two codes for the cost source: saving a budget or an assignment that would leave a budget without one is `422 ai_budget_needs_cost`; a call refused for it is `402 ai_cost_unknown` | F-r2 advisory |
| **R23** | R7 maps `Exception` only; `asyncio.CancelledError` and other `BaseException`s pass through untouched | F-r2 advisory |
| **R24** | R9 restated: `ChatOpenAI` gets the pinned (workspace) or plain (platform) `httpx.AsyncClient` with `trust_env=False`; `ChatAnthropic` gets an explicit `base_url` and the Anthropic SDK's own client (langchain-anthropic exposes no httpx client), so an `ANTHROPIC_BASE_URL` cannot redirect it, while a proxy variable in the deployment's environment is the deployment's own choice and accepted | F-r2 advisory |
| **R25** | **"The request left"**, mechanically: an error raised before a connection carried the body - `httpx.ConnectError`, `httpx.ConnectTimeout`, `httpx.PoolTimeout`, `BlockedAddress`, and the SDKs' `APIConnectionError` whose cause is one of these - did **not** leave and settles at 0; any other timeout or transport error (`ReadTimeout`, `WriteTimeout`, `ReadError`, `RemoteProtocolError`, …) **did** and settles per R3(b). A call with no reservation (no budget, or a platform route) records its row with `cost_usd = NULL`, `outcome = provider_down` | F-r2 advisory |
| **R26** | Settle deletes its reservation with `DELETE … RETURNING`; when nothing comes back (the job already converted it), settle writes **no** `ai_usage` row and logs `ai_usage_already_converted` - the call counts once, at its estimate | F-r2 advisory |

Tests added by r2: a generation in workspace A by user U writes `ai_usage(workspace_id = A, user_id = U,
purpose = 'generate')` and an MCP call writes `operator_id`; a reservation past `expires_at` with the job
run is still counted at its amount; a timed-out call counts at its estimate; a settle that raises still
returns the draft; no connection is checked out while a fake model call is in progress (generate, explain,
provider test); purging a workspace with providers and assignments succeeds.

## Security findings B5 (2026-11-22, F4 of `.plans/security/AUDIT-assistant.md`)

- **AP44** A per-person daily cap on a workspace's **own** `agent` and `transcribe` models:
  `workspace_policies.assistant_person_daily_usd` (numeric, default 5.00, 0 = off), set by `PUT
  /workspaces/{id}/ai/person-limit` (admin, 0.01 to 1 000 000 in whole cents) and carried on the `Route`
  (`person_daily_usd`). `CallMeter.open` holds the estimate (priced, or the amount for audio, else 0.01)
  with the allowance's Lua reserve under `ai:person:<workspace>:<user>:<UTC day>` **before** the budget
  reservation, and settles it like the allowance; over the cap is `402 ai_person_limit_reached` (on the
  assistant's pausing list), Redis down is `503 ai_allowance_unavailable` - it fails closed. Dictation checks
  it at admission too.
- **AP45** `GET …/ai/usage` gains `people`: the window's spend on the workspace's own models per person.
- **AP46** (F6, F7, override AP42-43) A `TrackEntry` may hold only TrackNumber, TrackUID, TrackType, CodecID,
  CodecPrivate, CodecDelay, SeekPreRoll, Audio - and the recorder flags FlagLacing, FlagDefault and Language,
  which Chrome- and Firefox-like recordings carry - anything else (`ContentEncodings` 0x6D80 above all) is
  `415 unsupported_audio`. One dictation per person at a time across processes (`DictationLocks`, Redis `SET NX`,
  120 s, released in `finally`; `503 dictation_busy`, failing open when Redis is down); the body is read
  **before** a process slot is taken, and an upload below 16 KiB/s on average after its first 3 s is `408
  audio_upload_timeout`.

## Error contract (people)

| Situation | HTTP | `code` |
|---|---|---|
| No route (no assignment, no fallback / `GENERATION_PROVIDER=disabled`) | 503 | `generation_disabled` (unchanged) |
| Budget would be exceeded | 402 | `ai_budget_exceeded` |
| Provider `unfunded`, or its answer / balance says so | 402 | `ai_insufficient_funds` |
| Provider `invalid`, or its answer says so | 503 | `ai_invalid_key` |
| Provider rate limit | 429 + `Retry-After` | `ai_rate_limited` |
| Provider down, blocked address at call, unusable answer | 503 | `generation_unavailable` (unchanged) |
| `PROVIDER_KEY` unset and the route is the workspace's | 503 | `ai_providers_disabled` |
| The assignment's provider is disabled | 503 | `ai_provider_disabled` |
| A budget exists and the route has no cost source (R11, R22) | 402 | `ai_cost_unknown` |
| Saving would leave a budget without a cost source (R22) | 422 | `ai_budget_needs_cost` |
| `PUT /assignments` to a disabled provider (R5) | 409 | `ai_provider_is_disabled` |
| Per-account daily count (platform route) | 429 | unchanged |

## Shipping order

Four monolith PRs, each followed by its frontend PR (Settings → AI):

1. **4a providers** (AP1-AP11, migration 1). Frontend: Settings → AI → Providers (list, add, key once, Test,
   disable, remove), admin-only. Additive; backend first, frontend any time after.
2. **4b resolution** (AP12-AP21, migration 2). Frontend: assignments per purpose (free model string, the save
   runs the test), the generation panel and the explain button read `GET …/ai/routes` and name the model,
   and handle `remaining: null` and the new codes. **Backend and frontend merge together** (`remaining`
   becomes nullable).
3. **4c metering and budgets** (AP22-AP27, migration 3). Frontend: budget form, prices on an assignment, the
   30-day usage table, `402` copy. Additive.
4. **4d capabilities** (AP28-AP31, no migration). `MCP_SETUP.md` gains the tools; the Operators tab's
   capability picker lists them through its existing endpoint.

## Docs

`openapi.json` per PR; `FRONTEND_INTEGRATION.md` - a new section *AI providers, assignments, budget and usage
`A`* (endpoints, who may call them, that the key is write-only and `key_hint` may be empty, that a test answers
200 with an `outcome`, that `routes` decides whether AI controls show), amendments to *Generation*, *Explaining
a version* and *Safety review* (`workspace_id`, nullable counts, new codes, `skipped` for an unfunded provider),
and §4 (402); `GENERATION_SETUP.md` (`PROVIDER_KEY`, `PLATFORM_AI_FALLBACK`); `DEPLOY_SPEC.md` (the secret,
rollback notes below); `MCP_SETUP.md`; `AI_PROVIDERS_PLAN.md` status → specified; `CLAUDE.md`; compose,
`Makefile`, `deploy.sh`, `.env.example`.

## Rollout and rollback

Every migration is **expand only**; existing rows need no backfill (no workspace has an assignment, so every
call resolves to the platform route exactly as today, with the same identities and cache keys).

- **4a**: one new table. Rollback is image first; the table stays and nothing reads it.
- **4b**: one new table and `analyzer varchar(80) → varchar(200)` (a widening, no rewrite). Rollback is image
  first; the previous code ignores assignments and reads longer `analyzer` values fine. **Consequence to state
  in `DEPLOY_SPEC.md`**: after rolling back, workspaces that chose their own provider are served by the
  deployment's key again; if that is unacceptable, set `GENERATION_PROVIDER=disabled` with the rollback.
- **4c**: four additive objects (two columns, three tables, a function). Rollback is image first; budgets stop
  being enforced and usage stops being recorded.
- **4d**: code only.

Downgrades exist for tests; production never needs them before the image.

## Out of scope

The model catalogue and picker prices (plan step 4, P9, P13's prices) - an assignment takes a free string and
the save test verifies it; `platform_credits` funding; `PLATFORM_AI_FALLBACK_AGENT` and facts to the model
(O1, O2: stage 5); any consumer of the `agent` purpose; LangSmith (G18); notifying a workspace when its
provider becomes `unfunded` (G15's notice belongs with the assistant's paused sessions in stage 5; the status
shows on Settings → AI); per-member budgets; key rotation history.

## Open questions

| # | Question | Who answers | Blocking |
|---|---|---|---|
| Q1 | Personal workspaces may have providers - **decided yes** (AP7) | - | - |
| Q2 | A budget refuses assignments without a cost source (`ai_cost_unknown`, AP24) rather than counting unknown calls at an estimate | owner | no (4c) |
| Q3 | A disabled provider - **decided: refused, no fallback** (AP16); this amends the plan's test "a disabled provider is skipped" | - | - |
| Q4 | Saving an assignment makes one test call - **decided: kept** (AP13), the only proof of structured output until the catalogue | - | - |
| Q5 | Explain stays at VIEW, so a viewer spends the workspace's money (bounded by the budget); generation needs EDIT | owner | no |
| Q6 | `explain_version` is `read` (limiter fails open); `generate_steps` is `propose` | owner | no |
| Q7 | G16's `ModelClients` lives in infrastructure; `app.assistant` may not import infrastructure (T2). Stage 5 must move it to a LangChain-only package both may import, or expose it otherwise | stage 5 spec | no |
| Q8 | `remaining` / `daily_limit` / `used` become nullable - a contract change the frontend PR of 4b must ship with | owner | no |

## Tests that must exist

- **AP3/AP4** a stored key is not the plaintext in `ai_providers` (raw SQL); no response of any endpoint, no
  activity row and no log record (captured at DEBUG over create, change, test and a failing call whose 401 body
  echoes the key) contains it; a sealed value copied onto another provider row does not open; `key_hint` is
  `""` for a 12-character key.
- **AP5/AP6** `http://`, a literal `10.0.0.1`, `169.254.169.254`, `[::ffff:127.0.0.1]`, userinfo and a name
  resolving to a private address are refused at save; `WEBHOOK_ALLOW_PRIVATE` admits them. **DNS rebinding**:
  a name public at save and `127.0.0.1` at call never reaches a socket on the private address (the transport
  test asserts the connected address); a name with one private address among public ones is refused; the
  pinned request carries the original `Host` and SNI; `HTTPS_PROXY` in the environment is ignored; a redirect is
  not followed.
- **AP7** a viewer and an editor get 403 on every provider, assignment, budget and usage endpoint; another
  workspace's provider id is 404; an assignment to another workspace's provider fails at the database.
- **AP10/AP11** 401 → `invalid` and then no call leaves until a test passes; 402 → `unfunded`; 503 → `down`, the
  next success → `ok`; a success never lifts `unfunded`; no response or log contains the provider's message.
- **AP16 resolution order**: assignment → platform when allowed → none (`503 generation_disabled`); a
  disabled provider is refused `ai_provider_disabled`, never sent to the platform route; an `unfunded` assignment is refused, not fallen back;
  `agent` never falls back; `PLATFORM_AI_FALLBACK=false` gives none; an operator never gets a platform route.
- **AP17** an explanation cached under model A is not served after the assignment changes to model B, nor after
  it moves to another provider with the same model string; the platform route still hits a cache entry written
  before the release; a BYOK analysis is not shared with another workspace with identical content.
- **AP20/AP21** generation on a workspace route consumes no per-user quota and answers `remaining: null`; the
  worker resolves the version's workspace; an `unfunded` provider leaves the analysis `skipped`, a `down` one
  `pending` with an attempt counted; a generation with `workspace_id` of a workspace where the caller is viewer
  is 403.
- **AP25 budget race**: two concurrent calls with $0.06 left and a $0.05 estimate - exactly one reaches the
  provider (respx call count), the other is `402`; a refused call sends **no** HTTP request; usage is recorded
  per call, including a failed one; an expired, unconverted reservation still counts and after the job counts once; a day cap refuses while the month
  has room.
- **AP26** a request that rolls back after a successful model call still leaves its `ai_usage` row; OpenRouter's
  `cost` lands in `cost_usd` (recorded response); a missing `cost` is recorded estimated.
- **AP28-AP30** `generate_steps` / `explain_version` with no assignment answer `ai_unassigned` and the platform
  respx route sees zero calls even with `PLATFORM_AI_FALLBACK=true`; `explain_version` for a playbook outside the
  list is `out_of_scope`, of another workspace `not_found`; a refused call still writes its `operator_events` row.
- **AP34** startup fails with `LANGSMITH_TRACING=true`.
- **Migrations** upgrade on a database with existing analyses keeps their `analyzer` and sharing; the CHECKs
  refuse `base_url` on `openai` and a missing one on `openai_compatible`; `funding` other than `byok` is refused.
