# Setting up generation with a model provider

The code is in `GENERATION_SPEC.md`, `EXPLAIN_SPEC.md` and `ANALYSIS_SPEC.md`; this is what a person
does once per environment. One provider serves all three: drafting steps, explaining a version and
the advisory safety review.

| | Where it goes | Secret? |
|---|---|---|
| `GENERATION_PROVIDER=openai` | `.env` locally, `deploy/.env.prod` on the server | no |
| `GENERATION_BASE_URL` | the same | no |
| `GENERATION_MODEL` | the same | no |
| the API key | the file `secrets/generation_api_key` | yes |

`openai` means any OpenAI-compatible endpoint. `make secrets` (and `deploy/deploy.sh`) create the key
file **empty**; with an empty file `openai` refuses to start, which is the point - a missing key must
fail at startup, not on the first request.

## OpenRouter

1. openrouter.ai -> **Keys** -> **Create key**. Give it a credit limit: the platform's own daily
   allowances (`GENERATION_DAILY_LIMIT`, `ANALYSIS_DAILY_LIMIT`) bound requests, not money.
2. `printf '%s' '<key>' > secrets/generation_api_key` - from the repository root, so the key never
   lands in shell history as an argument to anything else and never in `.env`.
3. In `.env`:

   ```
   GENERATION_PROVIDER=openai
   GENERATION_BASE_URL=https://openrouter.ai/api/v1
   GENERATION_MODEL=anthropic/claude-haiku-5.5
   ```

   The model must support **structured outputs** (`response_format` with a JSON schema): the
   generator asks for one and the gate re-checks every answer. OpenRouter's model list marks it
   under *supported parameters*.
4. `docker compose up -d api`, then `GET /api/v1/generation` answers `available: true`, and the
   editor shows the "describe it" panel.

## The assistant's free allowance

The web assistant may run on the platform's key (`ASSISTANT1_SPEC.md` O1, A26-A28). It needs
`GENERATION_PROVIDER=openai` with **prices**, or `fake` (offline, no allowance):

| Variable | Meaning |
|---|---|
| `PLATFORM_AI_INPUT_USD_PER_MTOK`, `PLATFORM_AI_OUTPUT_USD_PER_MTOK` | the model's prices; without them (and not `fake`) the assistant has no platform route |
| `PLATFORM_AI_FALLBACK_AGENT` | `true` by default; `false` stops the platform route for the assistant without a deploy |
| `ASSISTANT_DAILY_LIMIT_USD` | `0.50` by default, per person per UTC day across workspaces; `0` turns the free tier off. Measured in dollars by the usage ledger in Redis and **fails closed** |

A workspace with its own `agent` assignment uses its own key and budget and is not bound by the
allowance; a budget is the hard bound for an organisation.

## When it does not work

| What you see | Why |
|---|---|
| The API does not start: "requires GENERATION_API_KEY" | the key file is empty or missing, or the API was not restarted |
| `503 generation_unavailable` | the provider refused or timed out: a wrong key, no credit, or a model without structured outputs |
| `429` on generation | the platform's daily allowance per account is spent (`GENERATION_DAILY_LIMIT`) |
