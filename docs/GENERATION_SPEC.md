# AI generation — a description in, a checked draft out

**Written:** 2026-10-30. **Status: built.** **Answers:** `PIPELINE_SPEC.md` §12. **Why:** the
pipeline, the gate, the catalog and the dry run all exist; this is the first thing that writes
steps on the owner's behalf.

The value is not the model. Generation is a way to fill the editor, and everything it produces
goes through the same Pydantic models and the same gate a hand-written step does. The model never
sees anybody else's data, nothing it produces is stored, and nothing it produces runs on our side.

## D — decisions

| # | Decision |
|---|---|
| **D1** | **A draft, never a version.** The answer is `{title, steps, notes, ...}` for the editor to load; the owner reviews and publishes through the existing create/mint path. A generated version nobody read is exactly what the product exists to prevent |
| **D2** | **Create and refine are one endpoint.** `steps` in the request is the current draft; the description then says what to change ("also open port 443"). Without it the model starts from nothing |
| **D3** | **Produce, check, repair.** Each attempt is parsed step by step against `StepPayload`; a schema-valid attempt then runs the whole gate in memory (`ValidateSteps` without its throttle). Findings go back to the model as the next attempt's feedback. At most **3** attempts |
| **D4** | **The best attempt is returned even when it still fails the gate**, with `ok: false` and the findings, because a draft with one shellcheck warning is more useful in the editor than an error. An attempt that never produced schema-valid steps is `422 generation_failed`: there is nothing typed to hand back |
| **D5** | **A refusal is `422 generation_refused`** with the model's own sentence as the message. Not retried — asking again does not change a refusal |
| **D6** | **Not idempotent, not cached.** The same description may produce different steps; each call is a fresh call and counts against the quota |
| **D7** | **Quota: 30 generations per user per rolling 24 hours** (`GENERATION_DAILY_LIMIT`), Redis sliding window, counted **before** the provider is called, one per request (not per attempt). **Fails closed**: unlike the dry-run throttle, losing Redis must not turn an endpoint that costs money into an unmetered one — `503 generation_unavailable` |
| **D8** | **Provider is a port.** `StepGenerator.generate(request) -> GeneratorAnswer`. Adapters: `disabled` (the default — the endpoint answers `503 generation_disabled`), `fake` (deterministic, keyword-driven, for local runs and the tests), `openai` (any OpenAI-compatible Chat Completions endpoint) |
| **D9** | **The default is `disabled`, not `fake`.** A deployment that forgot its key must not quietly serve canned output as if a model wrote it |
| **D10** | **Provider failures are `503 generation_unavailable`** — timeout, transport error, 5xx, 401 from the provider, an answer that is not JSON. The provider's own message is logged and never returned: it can carry account details |
| **D11** | **Budget per attempt:** 30 s timeout, 4096 output tokens, one transport retry inside the SDK. The whole request is therefore bounded at roughly 3 × 30 s |
| **D12** | **The description is 1–2000 characters.** It is user text sent to a model on that user's behalf; the output is held to the same gate as typing, so a prompt injection can at worst produce a draft the owner then reads. It is never logged — only its length and the attempt count are |
| **D13** | **The model sees the catalog**, not a hand-written list: each module's summary, example and JSON Schema come from `CATALOG`, so a module added there is generatable without touching the prompt |
| **D14** | **Per-step context is not generated.** Steps come back with payloads only. `${NAME}` placeholders go in `template` content and `raw_shell`, and the answer lists them in `required_variables` as the dry run does |
| **D15** | **A chat refines across turns** (`REFINE_CHAT_SPEC.md`): an optional `history` of earlier turns, kept by the client, at most 12. | Each call standing alone made "now change that" meaningless |

## API

### `GET /api/v1/generation`

Owner-authenticated. `{available: bool, daily_limit: int, used: int}`. `used` counts the caller's
last 24 hours; it is a read, never a hit. When the limiter is down, `used` is `0` and `available`
reflects only the provider — the page should still render.

### `POST /api/v1/playbooks/generate`

Owner-authenticated. Body:

```json
{"description": "nginx behind ufw, only 22 and 443 open", "os_target": "ubuntu", "steps": []}
```

`steps` is optional and has the create shape (`[{payload, context?}]`, at most 256).

`200`:

```json
{
  "ok": true,
  "title": "Nginx behind a firewall",
  "steps": [{"payload": {"module": "package", "name": "nginx", "state": "present"}, "context": null}],
  "notes": ["Port 22 stays open so the session that runs this is not cut off."],
  "findings": [],
  "required_variables": [],
  "attempts": 1,
  "remaining": 29
}
```

| Status | `code` | When |
|---|---|---|
| 401 | `unauthorized` | no or bad access token |
| 422 | `validation_error` | shape of the request |
| 422 | `generation_refused` | the model refused (D5) |
| 422 | `generation_failed` | no attempt produced schema-valid steps (D4) |
| 429 | `too_many_requests` | quota spent, `Retry-After` set |
| 503 | `generation_disabled` | no provider configured (D9) |
| 503 | `generation_unavailable` | provider or quota store down (D7, D10) |
| 503 | `gate_unavailable` | shellcheck is down, as on publish |

## Configuration

| Variable | Default | |
|---|---|---|
| `GENERATION_PROVIDER` | `disabled` | `disabled` \| `fake` \| `openai` |
| `GENERATION_API_KEY` | — | required when the provider is `openai`; startup fails without it |
| `GENERATION_BASE_URL` | — | unset means OpenAI itself; any compatible endpoint otherwise |
| `GENERATION_MODEL` | `gpt-4o-mini` | `DESIGN.md` §1 |
| `GENERATION_TIMEOUT_SECONDS` | `30` | per attempt |
| `GENERATION_DAILY_LIMIT` | `30` | per user per rolling 24 h |

## The OpenAI adapter

Chat Completions with `response_format: {type: "json_schema", strict: false}` over an envelope
`{title, notes, steps, refusal}` whose `steps.items` is the `StepPayload` union's JSON Schema.
Strict mode is not used: it requires every property to be required and forbids defaults, which
would mean a second, hand-maintained copy of every module schema. The schema is guidance; our own
validation is the check, and D3 is the repair. A `message.refusal` from the API and a non-null
`refusal` in the envelope both map to D5.

Verified against a mocked transport (respx) only: no key exists in any environment yet. The first
real call is the first live verification.

## The fake adapter

Recognises a fixed vocabulary in the description — common packages (nginx, docker, postgresql,
redis, git, curl, ufw, fail2ban, htop, ...), "user NAME", "directory /path", "port N" — and emits
`assert`/`package`/`service`/`user`/`directory`/`command` steps for them. With feedback it drops
the steps the findings name, so the repair loop is exercised end to end. Anything it does not
recognise becomes a note, never a guess. The words "refuse" and "malformed" in a description
trigger a refusal and an unparseable answer, so the tests reach D4 and D5 without a model.

## Out of scope

Explaining an existing script, generated tags, streaming partial answers, per-plan quotas, the
advisory AI analysis of `DESIGN.md` §7, bring-your-own-key.

## Tests

- unit: the repair loop (refusal, schema-invalid then valid, gate findings fed back, best attempt
  returned at the cap, quota counted once per request and before the provider, fail-closed quota)
- unit: the OpenAI adapter against respx — request carries the model, schema and description;
  refusal, non-JSON and 5xx map as specified; the key never appears in a raised message
- unit: the fake adapter is deterministic and every answer it gives passes the payload models
- e2e: generate → publish the returned steps unchanged → pull serves them; `disabled` answers 503;
  the quota's 31st call answers 429; `GET /generation` reports `used` without consuming
