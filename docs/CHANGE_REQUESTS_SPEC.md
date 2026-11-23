# Change requests - an agent proposes, a person decides

**Written:** 2026-11-03. **Status: approved** by spec-critic on round 3 (round 2 rejected: the freeze lock on an optional row, no re-check after
the gate; round 1 rejected: lock order, dispatching inside
the approval transaction, the deferred rollout's failure modes, freeze not re-checked, the rollback
contract, refusal codes, missing tests). **Governs:** `AGENT_PLATFORM.md` A4.2 (build order line 8) and
the propose capabilities of the A5 table. **Builds on:** `OPERATORS_SPEC.md`, `MCP_SPEC.md` (on its
branch), `COMMAND_CHANNEL_SPEC.md`, `TASK_QUEUE_SPEC.md`, `FOUR_EYES_SPEC.md`, `ROLLBACK_SPEC.md`,
`GROUNDWORK_SPEC.md`, `NOTIFICATIONS_SPEC.md`.

An operator can read the fleet. This spec lets it **propose**: new steps for a playbook, optionally
with the machines to apply them to. Nothing it proposes becomes a version or touches a server until a
person approves - and then it goes through exactly the path a person's own edit would: the gate, the
denylist, four-eyes, the analysis, the jobs.

## Amendments to `AGENT_PLATFORM.md`

| Plan | Here | Why |
|---|---|---|
| a request may create a playbook | changes to **existing** playbooks only | The plan left it open; a new playbook has no admin-chosen scope yet |
| `revise_change_request` | `open_change_request` with `supersedes` | One capability, one path |
| `retry_failed`, `cancel_jobs` (act) | not here | They act without a new approval; nothing in A4.2 needs `act` |
| `targets`, `expanded_machines` | `rollout`: machines expanded **at open**, stored as ids | `COMMAND_CHANNEL_SPEC.md` C8: the person approves the exact machines |
| steps manifest as CAS hashes | the proposed steps inline (`jsonb`), hashed when minted | Nothing is stored in the CAS for a proposal that may never be approved |
| `gate_result jsonb` | not stored: a request that fails the gate is refused (R2) | A person never reviews steps the platform would refuse |
| `decided_by` polymorphic (G13) | `decided_by_user_id`; a policy column arrives with auto-approval | Only people decide now |
| "jobs per day" limit (G12) | `checks_per_day` for drift checks; rollouts are bounded by `max_machines` and need a person each | Every rollout already passes a person |
| `change_request.finished` | not here | Needs per-machine completion tracking; the operator reads it with `get_change_request` |
| four-eyes and requests (open question) | the approver **is the publisher**; under four-eyes the version waits for a second admin, and the rollout waits with it | An operator is not a pair of eyes (G9) |

## Facts (verified in the code, 2026-11-03)

- `MintVersion.execute(actor, playbook_id, command)` (`mint_version.py:65`) locks the playbook
  (`:74`, "playbook-first on every write path", `:72-73`), checks `EDIT`, the denylist and
  `VersionUnchangedError`, runs the gate, accepts `restored_from` (`:103`), requests four-eyes `by` the
  actor, schedules the analysis, and **commits** (`:130`).
- `DecideApproval` (`approvals.py:87-126`): `MANAGE`, `OwnVersionError` for the requester, a
  conditional decision, commit. Turning four-eyes off serves pending versions at once
  (`FOUR_EYES_SPEC.md` F7).
- `DispatchJobs` (`machine_jobs/use_cases.py`): `execute` retries a lost dispatch race with a **full
  rollback** (`:160-164`), refuses when every machine is skipped (`NoMachinesError`, `:210-211`), and
  refuses a revoked version (`:169-170`); the supersede `UPDATE` runs outside the insert's savepoint
  (`job_repository.py:146-164`). `jobs.requested_by_user_id` is the only requester column.
- `RestoreVersion` refuses a revoked version and another playbook's (`restore_version.py:51-55`) and
  passes `restored_from` (`:70`) - `ROLLBACK_SPEC.md` B3, B5.
- `ValidateSteps.run` is unthrottled, "for a caller that meters itself" (`validate_steps.py:52-59`).
- `InvokeCapability` owns the transaction; refusal codes are the closed list of `OPERATORS_SPEC.md`
  O16, and `CallResult.refused` carries `bound`, `reason`, `retry_after`, `errors` (`pipeline.py:55`).
  O10 promised that A4.2's writes re-check inside their own transaction.
- `Limits.parse` fills missing keys with defaults (`operator.py:71-79`); `PATCH` replaces the whole
  limits document (`operators/use_cases.py:280`).

## Decisions

### The request

| # | Decision | Reason |
|---|---|---|
| **R1** | `change_requests(id uuid v7, workspace_id CASCADE, operator_id → operators CASCADE, playbook_id → playbooks CASCADE, base_version_id → playbook_versions, restored_from_version_id → playbook_versions SET NULL, steps jsonb {schema: 1, targets, context, items: [{payload, context}]}, rollout jsonb null {kind: apply, machine_ids, skipped: [{machine_id, reason}]}, rationale ≤ 2000, state pending\|approved\|rejected\|withdrawn\|superseded, superseded_by → change_requests SET NULL, decided_by_user_id → users SET NULL, decided_at, reason ≤ 500, version_id → playbook_versions SET NULL, rollout_state none\|waiting\|dispatched\|cancelled\|failed, rollout_reason ≤ 200, dispatch_id null, created_at)`; indexes `(workspace_id, state, created_at desc)`, `(operator_id, state)`, `(version_id) WHERE rollout_state = 'waiting'` | One row is what a person reviews and what an operator asks about |
| **R2** | Opening runs the **workspace denylist** and the **whole gate** on the steps, after rolling back the pipeline's read transaction (nothing written yet), so no server connection is held through the checker. A failure is refused `invalid_input` with `reason: gate_failed` or `reason: policy_violation` and the findings as `errors: [{loc, msg}]`; nothing is stored. Steps equal to the base (`VersionUnchangedError`) are refused `conflict`, `reason: unchanged` | A person never reviews what cannot be published; a request that can never be approved must not take a slot |
| **R3** | `base_version_id` is the playbook's current version at open; approval compares it **under the playbook lock** (R7) | The person judges the change against what is live |
| **R4** | Scope at open, through `assert_operator_can`: the playbook within the operator's list (`out_of_scope`, `bound: playbook_ids`); the rollout's machines live machines of the workspace within the selector (`out_of_scope`, `bound: selector …`); at most `limits.max_machines` (`conflict`, `bound: max_machines`); at most `limits.open_change_requests` **pending** requests of the operator on live playbooks (`conflict`, `bound: open_change_requests`), counted with the **operator row locked**. Under that lock (and the workspace row `FOR SHARE`, R15) the open **re-reads** the operator's state, its calling key and `operators_frozen`, refusing `operator_paused`, `unauthenticated` or `workspace_frozen` before any write; `request_drift_check` does the same | G12: a typed refusal naming the bound; a locked count does not overshoot; R2's rollback dropped the pipeline's own checks, so they are made again where the write happens (O10) |
| **R5** | `supersedes`: a conditional `UPDATE … WHERE id = :old AND state = 'pending' AND operator_id = :operator AND playbook_id = :playbook` to `superseded`, `superseded_by` set; no row is `conflict`, `reason: not_supersedable` | Revising is opening again, atomically |
| **R6** | `withdraw` is the same conditional update to `withdrawn` (`conflict`, `reason: decided` otherwise). **Revoking an operator withdraws its pending requests** and cancels its waiting rollouts in the revoke's transaction; **deleting a playbook** withdraws its pending requests | A request nobody can stand behind must not wait for a decision |
| **R7** | `propose_rollback(playbook_id, to_version_id, …)`: the version must be the playbook's (`not_found`) and not revoked (`conflict`, `reason: version_revoked`); the request carries that version's steps, targets and context and `restored_from_version_id`, which the mint passes on (`ROLLBACK_SPEC.md` B3, B5) | The forward rollback, contract included |

### The decision

| # | Decision | Reason |
|---|---|---|
| **R8** | `POST /change-requests/{id}/approve {reason?}`, **admins only** through `assert_can` (`MANAGE`; another workspace's member `403`, unknown `404 change_request_not_found`, an operator key `401` like every person endpoint). One transaction, **in this order**: lock the playbook; compare its current version with `base_version_id` (`409 change_request_stale`); the conditional `UPDATE … WHERE state = 'pending'` to `approved` (`409 change_request_decided` on no row); `MintVersion.mint(...)` - the commit-less core `execute` now calls - with the approver as actor and `restored_from`; set `version_id`; a rollout gets `rollout_state = waiting` and the task `change_requests.rollout {id}` is **enqueued**; `workspace_events` `change_request.approved`; the notification; commit | Playbook first, as every write path; the request is never approved without its version; the rollout is decided by the worker (G21), outside the person's transaction |
| **R9** | `reject {reason?}`, admins only as R8: the conditional update to `rejected`, the `workspace_events` row and the notification; no version. A mint refused at approval (unchanged, a gate or policy failure that appeared since open) rolls back and answers that error; the request stays `pending` | "A rejected request leaves no version" |
| **R10** | The person's bounds are not the operator's: approval does **not** re-check the operator's scope - a person chose to publish this. The rollout re-checks it (R12) | The machines are the operator's reach; the steps are the person's decision |

### The rollout

| # | Decision | Reason |
|---|---|---|
| **R11** | The handler of `change_requests.rollout` (idempotent, `dedupe_key` = the request id) runs in its own transaction: the **workspace row** `FOR SHARE`, operator row `FOR SHARE`, then the request with `rollout_state = 'waiting'` (nothing to do otherwise). It decides, in order: the version revoked or rejected → `cancelled` (`version revoked` / `version rejected`); the version waiting for four-eyes while four-eyes is on → nothing (stays `waiting`); the version no longer the playbook's current one → `cancelled` (`version superseded`: applying older steps would undo a later change); operators frozen → `cancelled` (`operators frozen`); the operator paused or revoked → `cancelled` (`operator paused` / `operator revoked`); the playbook outside the operator's current list → `cancelled` (`out of scope`); else dispatch | One place decides every case, after every check, on the database's state at that moment |
| **R12** | The dispatch re-expands nothing: the stored `machine_ids`, each skipped when revoked, out of its token's scope, without a job channel, **or outside the operator's current selector** (`out_of_scope`); skipped machines are written to `rollout.skipped`. Nothing left → `failed` (`no machine could take it`); else `dispatched` with `dispatch_id`. The state update is conditional on `rollout_state = 'waiting'` | A failed rollout never fails anything else; the operator's narrowed reach still holds |
| **R13** | The task is enqueued by: approval (R8); `DecideApproval` when it approves **or rejects** a version that has waiting rollouts; the policy change that turns four-eyes **off** (F7 serves waiting versions); and the worker's reaper, every 30 s, for requests `waiting` longer than a minute **whose version is no longer pending approval or whose workspace has four-eyes off** (a lost enqueue costs a minute; a rollout rightly waiting for a second admin is not re-run) | Every event that can unblock or end a rollout reaches the one handler |
| **R14** | `DispatchJobs` gains `dispatch(version, kind, machine_ids, requester, *, supersede)` without commit or permission check, its race retried **inside a savepoint** and never rolling back the outer transaction; `execute` keeps its behaviour on top of it. `jobs` gains `requested_by_operator_id → operators SET NULL` and `change_request_id → change_requests SET NULL`, `CHECK (num_nonnulls(requested_by_user_id, requested_by_operator_id) <= 1)` (`<=` because both are `SET NULL`). `jobs.dispatched` rows of an operator carry actor `null` and `operator_id`, `change_request_id` in their details; the `Job` response gains `requested_by_operator: {id, name} \| null` and `change_request_id` | One dispatch path, safe inside another transaction |
| **R14a** | Signing v2: a rollout's jobs are **signed at dispatch** in the worker, like a person's (`COMMAND_CHANNEL_SPEC.md` C-S1); an operator's drift-check rows are inserted unsigned by `mcp` and signed by the worker's `machine_jobs.sign_checks` task after it re-runs every check of the request, or cancelled (C-S2) | `mcp` holds no signing key; a check row is runnable only once a process that does has re-checked it |
| **R15** | **Freeze, completed** (G12, O7): `set_frozen(true)` locks the **workspace row** `FOR UPDATE` (`lock_workspace`; the policy row may not exist yet), upserts the flag, then cancels the operators' waiting rollouts and their queued jobs (`operators frozen`). Every operator-attributed write (R4 opens, R11, `request_drift_check`) holds the workspace row `FOR SHARE` and reads the flag under it, so a freeze and a dispatch serialise in every workspace | O10's promise kept; the workspaces row always exists |

**Lock order, everywhere:** playbook → workspace row → operator row → change requests (several, in id
order) → jobs. Approval takes playbook then request; open takes workspace (share), operator, request;
the rollout handler and drift checks take workspace (share), operator, request (or none), jobs; freeze
takes workspace, requests, jobs; revoke takes operator, requests, jobs; `DecideApproval` decides the
approval row and only enqueues.

### Capabilities

| Name | Risk | Input | Does |
|---|---|---|---|
| `validate_steps` | propose | `targets?`, `context?`, `steps` | the gate on proposed steps (R2's checks, nothing stored): `{ok, findings, script, required_variables}` |
| `open_change_request` | propose | `playbook_id`, `steps`, `targets?`, `context?`, `rationale`, `rollout?: {machine_ids \| selector}`, `supersedes?` | R1-R5 |
| `propose_rollback` | propose | `playbook_id`, `to_version_id`, `rationale`, `rollout?`, `supersedes?` | R7 |
| `get_change_request` | read | `change_request_id` | the request, its state, version, rollout state, skipped machines, and per machine its job's state, outcome and steps |
| `list_change_requests` | read | `state?`, `limit` (1-100) | the operator's own requests, newest first |
| `withdraw_change_request` | propose | `change_request_id` | R6 |
| `request_drift_check` | propose | `version_id`, `machine_ids \| selector` | **check** jobs at once, no approval (G9), scoped and capped like a rollout, **never superseding** a queued check (a machine with one is skipped `already_queued`), at most `limits.checks_per_day` check jobs a day (`rate_limited`, `bound: checks_per_day`, `retry_after` to the oldest's expiry), counted on `jobs (requested_by_operator_id, created_at)` with the operator row locked. The rows are inserted **unsigned** and become claimable when the worker signs them (R14a) |

`validate_steps` and the openers are `propose`, so the pipeline's limit fails **closed** for them: each
runs the shell checker. An operator sees only its own requests; another's is `not_found`.

### Limits

`limits` gains `max_machines` (default 20, 1-500), `open_change_requests` (default 5, 1-50) and
`checks_per_day` (default 50, 0-1000); existing rows read the defaults. The admin API's `limits`
object gains the three fields; a `PATCH` sends the **whole** object, a field left out returns to its
default.

### What people use

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/change-requests?state=&limit=&offset=` | view | `{items: [ChangeRequest], total}`, newest first |
| `GET` | `/api/v1/change-requests/{id}` | view | `ChangeRequest` + `base_steps`, `proposed_steps`, and its jobs |
| `POST` | `/api/v1/change-requests/{id}/approve` · `/reject` `{reason?}` | manage | `ChangeRequest` |

Errors: `404 change_request_not_found`, `403` outside the workspace, `409 change_request_stale`,
`409 change_request_decided`, and the mint's own (`version_unchanged`, `gate_failed`,
`policy_violation`).

### Notifications and audit

`NotificationEvent` gains `change_request.opened` `{change_request_id, playbook_id, title, operator,
rationale}` and `change_request.decided` `{change_request_id, decision, version_id, by}`;
`workspace_events` gains `change_request.approved` and `.rejected`.

## Rollout and rollback

- One migration, additive: `change_requests`, the two `jobs` columns and their check. The previous
  release ignores them; `MintVersion.execute`, `DispatchJobs.execute` and `DecideApproval` keep their
  answers.
- The task kind `change_requests.rollout` is new; an older worker never claims it (TQ9), so a rolled
  back worker leaves rollouts `waiting` until the roll forward.
- Rollback is image first; downgrade drops the table and the columns: lossy.
- `docs/openapi.json`, `FRONTEND_INTEGRATION.md`, `MCP_SETUP.md` updated.

## As built

- `domain/change_requests/` (the request, its two states, the port, three errors),
  `application/change_requests/use_cases.py` (`ProposeChanges`, `DriftChecks`, `ReadChangeRequests`,
  `DecideChangeRequest`, `RunRollout` behind the task `change_requests.rollout`, `SweepRollouts`,
  `wake_rollouts`), `application/capabilities/proposals.py` (the seven capabilities),
  `routers/change_requests.py`; the providers are in `core/di/operator_providers.py`.
- Approval answers `change_request_decided` before `change_request_stale`: a request already decided
  says so whatever the playbook did since.
- The rollout also cancels with `playbook moved` when its playbook left the workspace; moving a
  playbook withdraws its pending requests as deleting does.
- The worker's reaper loop runs `SweepRollouts` beside `ReapJobs`.
- Mutation-checked: the stale and decided checks, supersede by another operator, the rollout's
  selector, the operator lock around the pending count (caught only once two opens met at the count),
  the playbook list, a superseded or rejected version, the four-eyes wait, the sweep's pending
  filter, the daily check count, a check superseding a queued one, the three wakes, the withdraw on
  delete and revoke, the freeze's job cancel and lock, the gate. Survives: dropping the revoked-state
  re-check at open, because revoking an operator also revokes its keys.

## Security findings B5 (2026-11-22, `.plans/security/AUDIT-assistant.md`)

- **C-B1 provenance (F1a).** `change_requests.provenance jsonb` (nullable, expand-only): for a request opened
  in an assistant chat, `{capabilities, machines: [{id, name}], more_machines}` - what that turn read
  successfully (`ASSISTANT1_SPEC.md` A57). `null` for an external operator. Returned on every
  `ChangeRequest`.
- **C-B2 typed confirmation (F1c).** `domain/change_requests/impact.py`: a pending request with
  `requested_for_user_id` whose rollout covers more than 5 machines (`"<N> machines"`), or with a `raw_shell`,
  `command`, `download` or `user` step or a `file` / `line_in_file` / `template` under `/root/.ssh`,
  `/home/*/.ssh`, `/etc/ssh`, `/etc/sudoers*` or with a `${…}` placeholder (the playbook's title), is approved
  only with `confirm` equal to that phrase (case and whitespace folded); else `409 confirmation_required`,
  `error.details.expected`. Four-eyes applies on top. `confirm_phrase` is on the response while pending.
- **C-B3 privacy until decided (F2).** `can_read_change_request` (the access policy): a request with
  `requested_for_user_id` that is not `approved` or `rejected` is seen only by that person and by managers -
  the inbox filters it in SQL (`hidden_from_user_id`) and `GET` answers `404`. Its `change_request.opened`
  notification has no `rationale`.
- **C-B4 a chat's reach (F3).** See `ASSISTANT1_SPEC.md` A55.

## Out of scope

Requests that create a playbook; `act` capabilities; auto-approval; the inbox page (A4.3);
`change_request.finished`; editing a request in place.

## Tests that must exist

- **R2** gate-refused steps: `invalid_input`, `reason: gate_failed`, findings in `errors`, nothing
  stored; steps equal to the base: `conflict`, `reason: unchanged`.
- **R4** a rollout machine outside the selector refuses the whole request naming the selector; the
  sixth pending request and too many machines are refused naming `open_change_requests` and
  `max_machines`; two opens at once cannot both take the last slot.
- **R3 / R8** approving after the playbook moved on is `409 change_request_stale`, mints nothing; an
  approval and a supersede of the same request at once: exactly one wins.
- **R8 / R9** approval mints one version with the steps, the approver as publisher and `version_id`;
  a gate failure at approval leaves it `pending` with no version; **a rejected request leaves no
  version**.
- **R7 / R8** an operator key cannot approve (`401`); a viewer gets `403`; approving twice is `409`.
- **R11 / R13** without four-eyes the rollout is dispatched by the worker with jobs requested by the
  operator and the request's id; with four-eyes nothing runs until a **second** admin approves, a
  rejected version cancels it, and turning four-eyes off dispatches it; a revoked version, a paused or
  revoked operator, a frozen workspace, a newer current version and a playbook taken out of the
  operator's list each cancel it with their reason; the reaper leaves a rollout waiting for a second
  admin alone.
- **R12** every rollout machine revoked between open and approval: `failed` with the skipped list,
  and the approval itself succeeded; a machine outside the operator's narrowed selector is skipped.
- **R14** a dispatch race inside the rollout handler keeps the handler's transaction.
- **R15** a freeze cancels the operator's queued jobs and waiting rollouts; a drift check after a
  freeze is refused; a freeze racing a drift check in a workspace **without a policy row** leaves no
  operator job queued.
- **R4** a revoke that commits while an open is in its gate leaves no pending request.
- **R5 / R6** superseding another operator's request is refused; withdrawing a decided one is
  refused; revoking the operator withdraws its pending requests.
- **R7** `propose_rollback` of another playbook's version is `not_found`, of a revoked one `conflict`;
  approved, the version records `restored_from_version_id`.
- **Capabilities** `request_drift_check` skips a machine with a queued check and respects
  `checks_per_day` naming it; another operator's request is `not_found`.
- **Live** an MCP client opens a request; a person approves it; `get_change_request` shows the jobs.
