# Proposing a new playbook

**Written:** 2026-11-08. **Status:** approved by spec-critic on round 2 (r1 rejected: the rollback story, the notification payloads of a create, the title checked only at approval, the frontend shipping order). Stage 3 of `ASSISTANT_SPEC.md`. **Amends**
`CHANGE_REQUESTS_SPEC.md` (a request may create a playbook; it answered the plan's open A4 question
"only change existing ones" for that stage only). **Builds on** `CHANGE_REQUESTS_SPEC.md`,
`OPERATORS_SPEC.md`, `FOUR_EYES_SPEC.md`, `POLICIES_SPEC.md`.

## Why

The owner's brief, point 2: *"help generate a playbook"*. Today an agent can only change a playbook a
person already made. Asked "set up nginx on the web servers" with no such playbook, it has nowhere to
put the answer. A **creating** change request closes that: the agent proposes a title and steps, a
person approves, and the playbook exists - under the same gate, denylist, four-eyes and approval as
every other change.

## Facts (verified in the code, 2026-11-08)

- `change_requests.playbook_id` and `base_version_id` are `NOT NULL` with `ON DELETE CASCADE`
  (`models/change_request_model.py:49-54` before this change); the repository's reads `JOIN playbooks` (inner) for the
  title (`repositories/change_request_repository.py:26-31`) and `count_pending` joins it too (`:125-136`).
- `CreatePlaybook.publish(actor, command, *, forked_from, private)` checks `EDIT`, the denylist and the
  gate, writes the playbook and version 1, requests four-eyes approval when it is on, schedules the
  analysis and **commits** (`playbooks/use_cases/create_playbook.py`, `publish`, before this change).
- `DecideChangeRequest.approve` locks the playbook, checks stale against `base_version_id`, and calls
  `MintVersion.mint` (`change_requests/use_cases.py`); `RunRollout` reads the version and its playbook.
- `ProposeChanges.open` runs scope, the unchanged check, the denylist, the rollout machines, the gate
  and the recheck before writing (`change_requests/use_cases.py`, `open`).

## Decisions

| # | Decision | Reason |
|---|---|---|
| **N1** | `change_requests` gains `kind` (`change` default, `create`) and `title` (≤ the playbook title limit, required for `create`, null otherwise). `playbook_id` and `base_version_id` become **nullable**, with `CHECK (kind = 'change' AND playbook_id IS NOT NULL AND base_version_id IS NOT NULL) OR (kind = 'create' AND base_version_id IS NULL AND title IS NOT NULL)`. A creating request's `playbook_id` is null until approval writes the playbook it created. One expand migration; existing rows read `change` | One table, one inbox, one state machine; the check keeps a change request from losing its playbook |
| **N2** | Capability `propose_playbook(title (1-200), steps, targets?, context?, rationale, rollout?, supersedes?)` (propose). The title is checked with `PlaybookTitle` **at open** - a blank or too long title is `invalid_input`, `reason: invalid_title`, and takes no slot. It runs `open`'s pipeline (one shared `_submit`) minus what needs a playbook: no scope check on a playbook, no unchanged check; the denylist, the rollout machines, the gate, the recheck under the operator lock, the pending limit and the notification are the same code. Targets default to all three systems, context to none | Generation without approval is what the product exists to prevent; one pipeline, so a create cannot be weaker than a change |
| **N3** | An operator whose **playbook list is set** is refused `out_of_scope`, `bound: playbook_ids`, by `assert_operator_can(…, creates_playbook=True)` - the one policy function: a bounded agent must not widen its own reach by creating playbooks. Only an operator with every playbook may propose one | The list is a ceiling an admin chose |
| **N4** | `supersedes` on a create replaces only a pending **create** request of the same operator (`kind = 'create'`), else `conflict`, `reason: not_supersedable`; `open_change_request` cannot supersede a create, nor `propose_playbook` a change | Revising a proposal stays within its kind |
| **N5** | Approval of a create: no playbook lock and no stale check (there is no base). It calls the **commit-less core** of `CreatePlaybook` - `create(actor, command, *, forked_from)` split out of `publish`, which keeps its behaviour on top - in the request's workspace, with the **approver as author**, **private** (as every new playbook is), through the denylist, the gate and four-eyes exactly as a person's create; then the conditional decision, `playbook_id` and `version_id` set, the rollout enqueued, the activity row and the notification, one commit | The person who approves is the author, as with a change; an agent's playbook never starts public |
| **N6** | The rollout of a create is the rollout of a change: `RunRollout` reads the version and the playbook it now has. The operator had every playbook at open (N3); if an admin narrows its list before the rollout, the rollout is cancelled `out of scope` as any other | No second rollout path |
| **N7** | Reads join `playbooks` **left**: `playbook_title` is the playbook's title, or the request's `title` while there is none; `count_pending` counts a pending create whatever its playbook (it has none), and a change only while its playbook lives. The REST `ChangeRequest` and the MCP `RequestSummary` gain `kind` and `title`; `playbook_id` and `base_version_id` are nullable | The inbox lists both kinds; the pending limit counts both |
| **N9** | Payloads: `change_request.opened` and `.decided` gain `kind`; for a create, `opened` carries `playbook_id: null` and the proposed `title`; `decided` carries the new playbook's id when approved and `null` when rejected. The activity rows the same | A webhook can tell a new playbook from a change and never sees the string "None" |
| **N8** | Approval answers for a create: the gate, policy and title errors of the create path (`gate_failed`, `policy_violation`, `invalid_title`), the request staying pending; `change_request_decided` as before; never `change_request_stale` | Same error contract, minus what cannot happen |

## The frontend (same stage, its own PR)

The inbox row and the request page read `title` for a create and say **New playbook**; *What changes*
shows every proposed step as added (no base); the decision copy says it creates a **private**
playbook with you as its author. Nothing else changes.

## Shipping order

The backend PR and the frontend PR merge **together** (backend first, frontend minutes after), so the
inbox never shows a create as an edit of a playbook "null". No production exists yet; once it does,
the same rule holds per deploy.

## Docs

`openapi.json`, `FRONTEND_INTEGRATION.md` (*Change requests*: `kind`, `title`, nullable ids),
`MCP_SETUP.md`, `CLAUDE.md`.

## Rollout and rollback

Expand: two columns, two `NOT NULL` dropped, a check. **Not reversible by image alone**: the previous
release's reads join playbooks inner and answer a non-null `base_version_id`, so an approved create would
break its inbox. A rollback therefore runs the migration's **downgrade first** - it deletes the creating
requests (lossy, stated in the migration) and restores `NOT NULL` - and then rolls the image back. This is
written into `DEPLOY_SPEC.md`'s rollback notes for this release, with `api`, `mcp` and `worker` stopped during the downgrade.

## Out of scope

"Analyse each step" (the brief's point 2) is already `get_analysis` (stage 2) and becomes `explain_version`
in stage 4.
Creating into another workspace; choosing visibility, tags or IP rules in the proposal; an operator with
a playbook list creating playbooks; generation itself over MCP (stage 4).

## Tests that must exist

- **N2** a create with gate-refused steps is `invalid_input`, `gate_failed`, nothing stored; a denied
  package is `policy_violation`; a create counts toward `open_change_requests`.
- **N3** an operator with a playbook list is `out_of_scope`, `bound: playbook_ids`.
- **N4** a create cannot supersede a change, nor a change a create.
- **N5** approval creates a **private** playbook with the approver as author, version 1 with the steps,
  sets `playbook_id` and `version_id`; under four-eyes the version waits for a second admin and so does
  the rollout; a gate failure at approval leaves the request pending and creates nothing; rejecting
  creates nothing; approving twice is `409 change_request_decided`.
- **N6** a create with a rollout is applied to its machines after approval, as the operator.
- **N1** the migration's check refuses a change without a playbook; existing requests read `change`.
- **N7** the inbox lists a create by its title before approval and by the playbook's after; the detail of
  a pending create has no base steps and answers 200.
- **N5** two approvals of one create at once leave exactly one playbook; the playbook lands in the
  request's workspace, not the approver's personal one.
- **N9** `opened` of a create carries `kind: create`, `playbook_id: null`, the title; `decided` of a
  rejected create carries `playbook_id: null`, of an approved one the new id.
- **N2** a blank title is `invalid_input`, `reason: invalid_title`.
