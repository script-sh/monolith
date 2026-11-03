# Change requests - an agent proposes, a person decides

**Written:** 2026-11-03. **Status: spec**, before review. **Governs:** `AGENT_PLATFORM.md` A4.2 (build
order line 8: change requests, approval -> mint -> dispatch, notifications) and the propose
capabilities of the A5 table. **Builds on:** `OPERATORS_SPEC.md` (operators, the pipeline, scope),
`MCP_SPEC.md` (the transport - built on its branch), `COMMAND_CHANNEL_SPEC.md` (jobs, dispatch),
`FOUR_EYES_SPEC.md`, `ROLLBACK_SPEC.md`, `GROUNDWORK_SPEC.md` (validate), `NOTIFICATIONS_SPEC.md`.

An operator can read the fleet. This spec lets it **propose**: new steps for a playbook, optionally
with the machines to apply them to. Nothing it proposes becomes a version or touches a server until a
person approves - and then it goes through exactly the path a person's own edit would: the gate, the
denylist, four-eyes, the analysis, the jobs.

## Amendments to `AGENT_PLATFORM.md`

| Plan | Here | Why |
|---|---|---|
| a request may create a playbook (`new_playbook jsonb`) | changes to **existing** playbooks only | A new playbook has no admin-chosen scope yet; the plan left it open, and creating is the rarer act. A later spec adds it |
| `revise_change_request` | `open_change_request` with `supersedes` | One capability, one path; the old request becomes `superseded` in the same transaction |
| `retry_failed`, `cancel_jobs` (act) | not here | They act without a new approval and need their own bounds; nothing in A4.2 needs `act` |
| `targets` and `expanded_machines` | `rollout`: a machine list or selector **expanded at open** and stored as ids | `COMMAND_CHANNEL_SPEC.md` C8 - an address that silently grows is a change nobody approved; the person approves the exact machines |
| four-eyes and requests (open question) | the person who approves a request **is the publisher**; under four-eyes the minted version still waits for a second admin, and the rollout waits with it | The operator is not a pair of eyes (G9: an operator never approves); four-eyes stays "two people" |

## Facts (verified in the code, 2026-11-03)

- `MintVersion.execute(actor: Principal, playbook_id, command)` (`use_cases/mint_version.py:65`)
  locks the playbook, checks `EDIT`, the denylist and `VersionUnchangedError`, runs the gate, stores
  the version, requests four-eyes approval `by=actor.user_id` when the policy says so, schedules the
  analysis - and **commits itself** (`:118`).
- `DecideApproval` (`use_cases/approvals.py:87-127`) needs `MANAGE`, refuses the requester
  (`OwnVersionError`), records the decision and commits.
- `DispatchJobs.execute(actor: Principal, version_id, kind, target)` (`machine_jobs/use_cases.py`)
  checks the version can run, expands the target, skips machines (revoked, out of scope, no job
  channel), supersedes, records `jobs.dispatched` and commits; `jobs.requested_by_user_id` is the only
  requester column (`job_model.py`).
- `ValidateSteps.run(targets, context, steps)` (`use_cases/validate_steps.py:52`) runs the whole
  gate, stores nothing, and answers `{ok, findings, script, required_variables}`.
- `InvokeCapability` owns the transaction of a capability (`OPERATORS_SPEC.md` O15); capabilities
  must not commit.
- `Notifier.emit(workspace_id, event, data)` writes the outbox in the caller's transaction;
  `NotificationEvent` is a closed enum (`domain/workspaces/notifications.py:35`).

## Decisions

### The request

| # | Decision | Reason |
|---|---|---|
| **R1** | `change_requests(id uuid v7, workspace_id CASCADE, operator_id → operators CASCADE, playbook_id → playbooks CASCADE, base_version_id → playbook_versions, steps jsonb {schema: 1, targets, context, items: [{payload, context}]}, rollout jsonb null {kind: apply, machine_ids: [...]}, rationale ≤ 2000, state pending\|approved\|rejected\|withdrawn\|superseded, superseded_by → change_requests null, decided_by_user_id → users SET NULL, decided_at, reason ≤ 500, version_id → playbook_versions null, rollout_state none\|waiting\|dispatched\|cancelled, dispatch_id null, created_at)`; index `(workspace_id, state, created_at desc)`, `(operator_id, state)` | One row is what a person reviews and what an operator asks about |
| **R2** | Opening runs the **whole gate** (`ValidateSteps.run`) and the **workspace denylist**; a failure is refused `gate_failed` with the findings (and `policy_violation` likewise) and stores nothing | A person should never review steps the platform would refuse to publish; the model fixes and retries |
| **R3** | `base_version_id` is the playbook's current version **at open**. A person approving a request whose base is no longer current gets `409 change_request_stale`; the operator then opens a fresh one | The person must judge the change against what is live, not against what was live when the agent looked |
| **R4** | Scope at open, through `assert_operator_can`: the playbook within the operator's list; the rollout's machines within its selector, all live machines of the workspace, at most `limits.max_machines` (default 20, 1-500). At most `limits.open_change_requests` (default 5, 1-50) **pending** requests per operator (`409 conflict` with `reason: open_change_requests`). Both new keys join `limits`; existing operators read the defaults | G12's "how much"; enforced now, so stored now |
| **R5** | `supersedes` (a pending request of the **same operator and playbook**) marks the old one `superseded` with `superseded_by` in the same transaction; anything else is refused | Revising is opening again; one live proposal per thought |
| **R6** | `withdraw` moves a pending request of the operator to `withdrawn`; a decided one is `conflict` | |

### The decision

| # | Decision | Reason |
|---|---|---|
| **R7** | `POST /change-requests/{id}/approve {reason?}` and `/reject {reason?}`, **admins only** (`MANAGE`, `assert_can` with a person `Principal`; an operator key is `401` there as on every person endpoint). Both are conditional on `state = 'pending'` (`409 change_request_decided` otherwise) | G9: nothing an agent proposes runs until a person says so |
| **R8** | Approval runs **one transaction**: the conditional update to `approved`; the mint through `MintVersion`'s path with the approver as the actor (gate, denylist, four-eyes request by the approver, analysis); `version_id` set; then the rollout (R10). `MintVersion` gains `mint(...)` without the commit, which `execute` and approval both call | A request is never approved without its version, and a version is never minted for a request that is not approved |
| **R9** | A mint refused at approval (`VersionUnchangedError`, a gate or policy failure that appeared since open) rolls everything back and answers the error; the request stays `pending` | The person sees why; the operator can revise |

### The rollout

| # | Decision | Reason |
|---|---|---|
| **R10** | A request with a rollout: when the minted version is servable at once (no four-eyes), its jobs are dispatched **in the approval transaction** (`rollout_state = dispatched`, `dispatch_id`); under four-eyes `rollout_state = waiting`, and **`DecideApproval`** dispatches the waiting rollouts of that version in its own transaction when it approves, or cancels them when it rejects | The person approved specific machines; four-eyes stays two people before anything runs |
| **R11** | `DispatchJobs` gains an internal `dispatch(version, kind, machine_ids, requester)` without the commit and the permission check, shared by the person path and the rollout; `requester` is a person or an operator (with its change request). `jobs` gains `requested_by_operator_id → operators SET NULL` and `change_request_id → change_requests SET NULL`, with `CHECK (num_nonnulls(requested_by_user_id, requested_by_operator_id) <= 1)` | `COMMAND_CHANNEL_SPEC.md` C5's second column; one dispatch path |
| **R12** | Freezing a workspace's operators (`OPERATORS_SPEC.md` O7) now also **cancels their queued jobs** (`error = 'operators frozen'`) and the waiting rollouts of their requests | G12's freeze, completed now that operator jobs exist |

### Capabilities

| Name | Risk | Input | Does |
|---|---|---|---|
| `validate_steps` | read | `targets?`, `context?`, `steps` | the gate on proposed steps: `{ok, findings, script, required_variables}`; stores nothing |
| `open_change_request` | propose | `playbook_id`, `steps`, `targets?`, `context?`, `rationale`, `rollout?: {machine_ids \| selector}`, `supersedes?` | R1-R5; answers the request |
| `propose_rollback` | propose | `playbook_id`, `to_version_id`, `rationale`, `rollout?` | an `open_change_request` whose steps, targets and context are that version's (`ROLLBACK_SPEC.md`: forward) |
| `get_change_request` | read | `change_request_id` | the request, its state, version, and per machine its job's state, outcome and steps |
| `list_change_requests` | read | `state?`, `limit` | the operator's own requests, newest first |
| `withdraw_change_request` | propose | `change_request_id` | R6 |
| `request_drift_check` | propose | `version_id`, `machine_ids \| selector` | dispatches **check** jobs at once, no approval (G9: a check changes nothing), scoped and capped like a rollout, at most `limits.checks_per_day` (default 50) jobs a day per operator |

An operator sees only its own requests; another operator's is `not_found`.

### What people use

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/change-requests?state=&limit=&offset=` | view | `{items: [ChangeRequest], total}` |
| `GET` | `/api/v1/change-requests/{id}` | view | `ChangeRequest` with `base_steps` and `proposed_steps` for a diff, and its jobs |
| `POST` | `/api/v1/change-requests/{id}/approve` · `/reject` `{reason?}` | manage | `ChangeRequest`; `409 change_request_stale`, `change_request_decided`; the mint's own errors |

### Notifications and audit

- `NotificationEvent` gains `change_request.opened` and `change_request.decided` (approved or rejected,
  with the version); both through the outbox in their transaction.
- `workspace_events`: `change_request.approved`, `change_request.rejected` (person); opening and
  withdrawing are in `operator_events` already.

## Rollout and rollback

- One migration, additive: `change_requests`, the two `jobs` columns and their check. The previous
  release ignores them. `MintVersion.execute` and `DispatchJobs.execute` keep their behaviour.
- Rolling back is image first. Pending requests stay; approved ones already minted their versions.
- Downgrade drops the table and the columns: lossy.
- `docs/openapi.json`, `FRONTEND_INTEGRATION.md`, `MCP_SETUP.md` (proposing) updated.

## Out of scope

Requests that create a playbook; `act` capabilities (retry, cancel); auto-approval policies (G13's
column is `decided_by_user_id` now, a policy column later); the inbox page (A4.3); `change_request.
finished` notifications; editing a request in place.

## Tests that must exist

- **R2** steps the gate refuses are refused `gate_failed` with findings and store nothing.
- **R4** a rollout machine outside the selector refuses the whole request; the sixth pending request
  is refused; more machines than `max_machines` is refused.
- **R3** approving after the playbook moved on is `409 change_request_stale` and mints nothing.
- **R8 / R9** approval mints exactly one version with the request's steps, the approver as publisher,
  and `version_id` set; a gate failure at approval leaves the request `pending` and no version.
- **R7** an operator key cannot approve (`401`); a viewer gets `403`; approving twice is `409`.
- **R10** without four-eyes the rollout's jobs exist after approval, requested by the operator with
  the request's id; with four-eyes they do not until a **second** admin approves the version, and a
  rejected version cancels the rollout.
- **R5 / R6** superseding marks the old request and refuses another operator's; withdrawing a decided
  request is refused.
- **R12** freezing cancels the operator's queued jobs and waiting rollouts.
- **Capabilities** `request_drift_check` dispatches check jobs without approval and respects
  `checks_per_day`; `propose_rollback` proposes the older version's steps; another operator's request
  is `not_found`.
- **Live** an MCP client opens a request; a person approves it over HTTP; the agent's
  `get_change_request` shows the jobs.
