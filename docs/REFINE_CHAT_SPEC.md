# Refining a playbook by chat

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `ORGS_WAVE.md` W7 (refine-by-chat), PR 6
of the wave. **Builds on:** `GENERATION_SPEC.md` (D1, D2).

`POST /playbooks/generate` already refines: send the current draft and say what to change. Each
call stands alone, so "now make that port 8443" means nothing to the model - it never saw
"open a port". A chat keeps the earlier turns in view.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **C1** | The request takes an optional `history`: the earlier turns, oldest first, each `{role: "user" \| "assistant", content}` | The conversation is what makes "that port" mean something |
| **C2** | **The client keeps the conversation**; the server stores nothing, as before | D1: a draft, never a version. A chat that lives in the editor dies with the draft, which is what a draft is |
| **C3** | At most 12 turns and 2000 characters each (`422` otherwise); the model sees them as earlier messages, never as instructions above its rules | Bounded cost; user text stays user text |
| **C4** | An assistant turn is what the client showed: the notes it got back, or a short summary it wrote. The **current draft** remains the single source of truth for the steps | The steps are sent anyway; repeating old step lists in the history would only spend tokens |
| **C5** | Each turn is one generation and counts against the daily quota, like any other call | D6, D7 unchanged |

## As built

- `GenerationRequest.history` carries `Turn(role, content)`; the OpenAI adapter sends the turns
  as ordinary messages between the system prompt and the request, and the request still carries
  the current draft. The fake adapter ignores the history.
- Bounds live in the request schema (`MAX_CHAT_TURNS = 12`, each turn as long as a
  description), so a refusal never reaches the quota.
- Mutation-checked: the turns sitting below the rules.

## Out of scope

Storing conversations, sharing them, streaming answers.

## Tests that must exist

- The history reaches the provider in order, after the rules, and the current draft still does.
- A thirteenth turn or an over-long one is refused before the quota is spent.
