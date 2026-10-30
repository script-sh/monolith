# Explaining a version — what this script will do, in words

**Written:** 2026-10-30. **Status: built.** **Why:** the person who runs a script should be able to
read what it does before piping it into a shell. The steps are already typed and readable to someone
who knows the modules; this is for someone who does not, and for `raw_shell`, which no module
describes.

## D — decisions

| # | Decision |
|---|---|
| **E1** | **On demand, owner-only, per version.** `POST /api/v1/versions/{id}/explain`. The same policy as reading the version: 404 for an unknown or soft-deleted one, 403 for someone else's |
| **E2** | **Advisory and never stored in the database.** It does not block, change or annotate the version, and nobody but the owner sees it. It is not the asynchronous AI analysis of `DESIGN.md` §7, which is stored and shown with every version; that stays unbuilt |
| **E3** | **Cached for 30 days, keyed by version and by provider.** A version is immutable, so its explanation does not go stale; the key carries the provider and model so switching from the offline generator to a model never serves the offline text. A repeat request is instant and free (`cached: true`, `remaining: null`). Losing the cache only costs a fresh call: reads and writes fail open |
| **E4** | **The quota is generation's** (`GENERATION_SPEC.md` D7): one allowance for every call that costs money, counted only on a cache miss and before the provider is called. Fails closed |
| **E5** | **The input is the typed steps**, with their index, the target OS and the version's context — not the compiled script. The steps are the source of truth and an order of magnitude shorter; the compiled Bash is derived from them |
| **E6** | **The answer is held to the version.** `steps[].index` outside the version is dropped and a repeated index keeps its first text, so the client can render each explanation beside its step without checking. A step the model skipped has no explanation, not an invented one |
| **E7** | **Bounded:** summary ≤ 1000 characters, each step ≤ 600, at most 10 cautions of ≤ 300. An answer with no summary and no step is the provider's failure, `503 generation_unavailable` |
| **E8** | **Errors are generation's**: `503 generation_disabled` / `generation_unavailable`, `429` once the allowance is spent; a refusal is `422 explanation_refused` |

## API

`POST /api/v1/versions/{version_id}/explain`, no body. `200`:

```json
{
  "summary": "Installs nginx and starts it at boot on Ubuntu.",
  "steps": [{"index": 0, "text": "Installs the nginx package with apt."}],
  "cautions": ["Step 3 is a hand-written script; the checks prove it parses, not what it does."],
  "cached": false,
  "remaining": 28
}
```

## The offline explainer

Deterministic, per module: one sentence for each step from its payload, a summary that counts them
and names the target, and cautions for what deserves a second look — a `raw_shell` step, anything
that removes (a package, a user, a group, a directory, a file, a line), a service stopped, a
download and its host, a kernel setting. It is the honest floor: everything it says is true of the
payload.

## Out of scope

Explaining a draft that is not published (the dry run already shows its script), streaming, an
explanation in the reader's language (the model answers in English; the UI labels it as written by
the model), regenerating a cached explanation on demand.

## Tests

- unit: a cache hit costs no quota and calls no provider; the key carries the provider identity;
  indices outside the version and repeats are dropped; bounds are applied; an empty answer is
  unavailable; a refusal is `explanation_refused`; a broken cache is a miss, not an error
- unit: the offline explainer gives every step a sentence and flags `raw_shell` and removals
- unit: the OpenAI adapter sends the steps with their indices and parses the envelope (respx)
- e2e: explain a published version, then again from the cache with the quota unchanged; someone
  else's version is 403; without a provider 503
