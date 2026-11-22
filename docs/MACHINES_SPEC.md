# Machine tokens, the pull audit and the Machines tab

**Written:** 2026-10-31. **Status: built** 2026-10-31 (migration `e6b3a9d2c7f1`). **Governs:** `ORGS_WAVE.md` W4 (second half), W5,
W11, W12 (PR 2 of the wave). **Builds on:** `WORKSPACES_SPEC.md`, `ACCESS_TOKENS_SPEC.md`,
`RUN_HISTORY_SPEC.md`.

A personal token says *which person* is pulling. A server is not a person: when the person who
set it up leaves, the server must keep working, and when the server is retired, nobody's personal
token should have to change. A **machine token** belongs to the workspace. The **pull audit**
records who actually pulled, and the **Machines** tab answers the author's question "which of my
servers run which version, and did it work?".

## Decisions

| # | Decision | Reason |
|---|---|---|
| **M1** | A machine token is `ssmt_` + 43 url-safe characters (32 random bytes), shown **once**, stored as sha256 hex (unique) plus the first 12 characters for display | Same reasoning as T1–T2; a distinct prefix tells a secret scanner, and a reader, which kind leaked |
| **M2** | `machine_tokens(id, workspace_id, name, prefix, token_hash, all_playbooks, created_by, created_at, expires_at, last_used_at, revoked_at)`. `workspace_id` cascades; `created_by` is set null when that user is purged | W4: the token is the workspace's and outlives the person who made it |
| **M3** | A token covers **every** playbook of its workspace (`all_playbooks`) or a chosen list (`machine_token_playbooks(token_id, playbook_id)`, both cascade). The flag is explicit: an emptied list never widens into "all" | A scoped token whose only playbook was deleted must open nothing, not everything |
| **M4** | A machine token opens a playbook when it is live (not revoked, not expired), the playbook is in the token's workspace **now**, and is in its scope. A deny rule still wins. Read on every pull, never cached | W11. Moving a playbook out of the workspace closes it to that workspace's tokens on the next pull |
| **M5** | Moving a playbook deletes its scope rows | Moving it back must not silently reopen it to tokens nobody re-granted |
| **M6** | A machine token is for `/pull` and run reports only; it is never an API credential | T6, unchanged for the new kind |
| **M7** | Creating, listing and revoking machine tokens needs **manage** in the workspace. A personal workspace may have them too | W2 puts tokens with Admin; a solo user's CI is a machine as well |
| **M8** | Name 1–60 characters. Expiry optional: `expires_in_days` 1–365, or none. At most **50** active tokens per workspace. A chosen list names 1–100 playbooks, each in the workspace, else `422 invalid_token_scope` | Bounded rows; an expiry is a choice, not a rule (an org-wide "must expire" is a PR 3 policy) |
| **M9** | Revoking sets `revoked_at`; the list keeps revoked and expired tokens | T7: the list is the record of what existed |
| **M10** | An unknown, revoked, expired or out-of-scope token is **no token at all**: the pull answers what it would answer without one | T5: `/pull` must not become a token oracle |
| **M11** | **Pull audit:** every counted pull (GET answering 200 or 304; HEAD is not a run) writes a `pull_events` row: playbook, version, when, identity, address, User-Agent (first 200 characters), cached (a 304). Its own session, failing open, like the pull counter | W5. Bookkeeping never costs a response |
| **M12** | An **identity** is what granted the pull: a machine token (`machine:<id>`), a member's personal token (`token:<id>`, with the user), or nobody (`ip:<address>`). A token that granted nothing - a non-member's PAT, another workspace's machine token - is recorded as nobody | A stranger's token on a public playbook must not reveal their account to its author |
| **M13** | An anonymous pull or run report of a **public** playbook stores the **network**, not the address: /24 for IPv4, /48 for IPv6. Anything identified, and anything on a private playbook, stores the full address. Decided at write time, so the full address of a stranger is never stored | W5, and the answer to "public playbooks hide their users". Deciding at read time would keep the data that should not exist |
| **M14** | Run reports carry the same identity columns. The migration keys existing reports by their address and truncates the addresses of reports on playbooks that are public today | One timeline joins pulls and runs by identity, with no time-window guessing (W12) |
| **M15** | Pull events are kept **90 days**: `python -m src.app.jobs prune-pulls`, batched under an advisory lock. Run reports keep their own cap (100 per version) | W5 |
| **M16** | `GET /playbooks/{id}/machines` needs **view**: one row per identity seen in 90 days (pulls or reports), at most 200, most recent first: kind, label, address, pull count, last pull (when, version), last report (status, step, total, OS, when). Labels are read at answer time: a member token shows `username` and token name, a machine token its name; a purged user or deleted token shows none | W12. View, like run history, which already shows the same addresses |
| **M17** | `GET /playbooks/{id}/machines/timeline?identity=<key>` needs **view**: that identity's pulls and reports interleaved, newest first, at most 200 | W12: a row opens its full timeline |

## Endpoints `A`

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/machine-tokens` | manage | `{items: [{id, name, prefix, all_playbooks, playbooks: [{id, title}], created_by, created_at, expires_at, last_used_at, revoked_at}]}`, newest first |
| `POST` | `/api/v1/workspaces/{id}/machine-tokens` `{name, playbook_ids?, expires_in_days?}` | manage | `201` the token plus `token` (the only time it appears); `409 token_limit`, `422 invalid_token_scope` |
| `DELETE` | `/api/v1/workspaces/{id}/machine-tokens/{token_id}` | manage | `204`; `404 token_not_found` |
| `GET` | `/api/v1/playbooks/{id}/machines` | view | `{items: [{identity, kind, label, username, token_name, address, pulls, last_pulled_at, last_version, last_run, last_seen_at}]}` |
| `GET` | `/api/v1/playbooks/{id}/machines/timeline?identity=` | view | `{items: [{type: pull\|run, at, version_id, version_number, cached, user_agent, address, status, step, total, exit_code, seconds, os}]}` |

`playbook_ids` omitted or null means every playbook. `/pull` and run reports accept
`Authorization: Bearer ssmt_…` exactly as they accept `sspat_…`.

## As built

- `PullIdentity.resolve(bearer, playbook, client_ip)` answers a `PresentedToken` with the
  member's role, whether a machine token covers the playbook, and the `Origin` the audit
  records. `PullContext.machine_token` is the one new input to `can_pull`; a deny rule is still
  evaluated first.
- `pull_events` is written through the `PullAudit` port, a session of its own per pull. The
  router passes the User-Agent and the hash inside `If-None-Match`, so the use case knows a 304
  before the router answers it.
- `identity_key` is computed once at write time (`Origin.key`) and stored; the foreign keys to
  users and tokens are `SET NULL` and only feed the labels, so a purged member's history keeps
  its row and loses its name.
- `MovePlaybook` calls `MachineTokenRepository.unscope` in the same transaction.
- Mutation-checked: the unscope on move.

## The onboarding token and the enrolment window (ONBOARDING_PLAN O1, 2026-11-22; review r1)

Migration `f3b7d1a9c5e2` (on `d2f6a9c3e7b1`), expand only. A machine pulls **as the token it enrolled
with**, read live (`FLEET_SPEC.md` E3, `live_machine`), so an expiry on a used token would switch off
every machine it enrolled; an unused one, though, must not outlive the hour it was made for.

| # | Decision | Reason |
|---|---|---|
| **M18** | `machine_tokens` gains `enroll_until timestamptz NULL`, `enrollments_left smallint NULL` (`>= 0`) and `purpose` (`'manual' \| 'onboarding'`, default `'manual'`). NULL is no limit, so every existing token is unchanged | Expand only: the previous image never names them |
| **M19** | `POST /agent/enroll` spends one enrolment with one conditional `UPDATE … SET enrollments_left = enrollments_left - 1, expires_at = CASE WHEN purpose = 'onboarding' THEN NULL ELSE expires_at END WHERE id = :id AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()) AND (enroll_until IS NULL OR enroll_until > now()) AND (enrollments_left IS NULL OR enrollments_left > 0) RETURNING id`, after the machine limit and in the transaction that inserts the machine; no row is `401 enrolment_refused`, the answer of a revoked token. Pulls, reports, heartbeats and jobs never read the window | The row lock settles two enrolments on the last one; the database clock decides the window; the first enrolment makes the token permanent because a machine now pulls as it |
| **M20** | `POST /workspaces/{id}/machine-tokens/onboarding` (manage) mints `Onboarding`, every playbook, `expires_at = enroll_until = now + 1 h`, `enrollments_left = 5`, `purpose = 'onboarding'`, the secret once. In the same transaction, on the database clock, it locks the caller's live onboarding tokens of the workspace, **revokes** those with no live (unrevoked) machine and **closes the window** (`enroll_until = now()`) of the others | Reopening the screen never piles up live tokens; the lock makes an enrolment in flight finish first, so a token that just enrolled is never revoked; a token whose machines were all revoked is as unused as one that never enrolled |
| **M21** | The list returns `enroll_until`, `enrollments_left` and `purpose`. The activity log records the mint (`machine_token.created`), each revoke (`machine_token.revoked`) and each window it closed (`machine_token.enrolment_closed`), all with `purpose`. An onboarding token whose window is closed does not count toward the 50 active tokens | The UI shows "enrolment closed"; a person who connects a server every week must not hit `409 token_limit` from tokens that enrol nothing |
| **M22** | **Residual, accepted:** the one-liner `curl … \| sudo sh -s -- --token ssmt_…` puts the token in the argv of `sudo` and `sh` for the whole install (any local user's `ps`), in sudo's log (`/var/log/auth.log` or the journal) and in the person's shell history. An unused token is dead an hour after the mint (M20) and enrols at most five machines; a **used** token that leaked stays valid as a read credential for every playbook of the workspace until it is revoked, which also stops its machines | The cost of one pasted command. Reading the token from `/dev/tty` or exchanging a one-time install code would remove it, at the price of an interactive step or a second endpoint |

Tests: `tests/e2e/test_onboarding_tokens.py` - an unused token dies with its window (refused on
`/pull` and on enrol); past its window a used token enrols nothing while its machine keeps pulling and
heartbeating; concurrent enrolments on the last one give one machine, and a spend racing one in flight
waits for it and refuses; a new mint revokes the unused token, keeps the used one live with its window
closed and records both; a token whose only machine was revoked counts as unused; closed onboarding
tokens do not count toward the limit, and the onboarding endpoint answers `409 token_limit` at fifty.
Mutation-checked: the window clause, the count clause, a read-then-write spend, a window that closes
the token itself, the revoke ignoring machines, a re-mint that leaves earlier windows open, a spend
that keeps the expiry, a mint without expiry, revoked machines counted as live, closed onboarding
tokens counted toward the limit.

## Out of scope

The workspace activity log of token creation and revocation (PR 3), notifications on token
creation (PR 5), an org-wide "machine tokens must expire" policy (PR 3), rotating a token in place.

## Tests that must exist

- A machine token opens a private playbook of its workspace; a scoped token opens only its
  playbooks; a revoked or expired token is no token; another workspace's token is no token; a
  deny rule beats it.
- A scoped token whose last playbook was deleted opens nothing (M3); moving a playbook out closes
  it, and moving it back does not reopen it (M5).
- Only manage creates, lists or revokes; a viewer and an editor get 403. The secret is returned
  once and never listed.
- The audit: a GET writes one event, a HEAD none, a 304 one marked cached; an anonymous pull of a
  public playbook stores the /24 (and /48), of a private one the full address; a non-member's PAT
  on a public playbook is recorded as anonymous; an outage of the audit store still serves the
  script.
- Machines: pulls and reports of one identity land on one row with the latest of each; the
  timeline interleaves them; a stranger to the workspace gets 403.
- The prune deletes events older than 90 days and nothing younger.
