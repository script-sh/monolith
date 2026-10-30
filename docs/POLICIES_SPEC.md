# Workspace policies, link limits and the activity log

**Written:** 2026-10-31. **Status: built** 2026-10-31 (migration `f3c8d1a6b4e2`). **Governs:** `ORGS_WAVE.md` W6 (all but four-eyes),
W9 (the module half), W14, W15, W17 (PR 3 of the wave). **Builds on:** `WORKSPACES_SPEC.md`,
`MACHINES_SPEC.md`, `IP_RULES_SPEC.md`, `ANALYSIS_SPEC.md`.

PR 1 and 2 decided who may pull. This one lets an organisation decide **what** may be pulled and
for how long, and keeps a record of who changed the rules.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **P1** | `workspace_ip_rules(id, workspace_id, mode, cidr, created_at)`: allow/deny rules for **every** playbook of the workspace, at most 50. On `/pull` they are evaluated together with the playbook's own rules: any deny - workspace or playbook - wins over every allow and every token; any allow opens a private playbook | W6: "workspace deny beats any playbook allow". One evaluation over the union keeps `ip_rules_allow` the single place the rule lives |
| **P2** | A workspace **denylist** of up to 100 entries, each `{kind, value}`: `module` (a step module, e.g. `raw_shell`), `package` (a package name **installed** - removing it is never banned) or `command` (the program a `command` step runs, matched on its basename) | W14. `raw_shell` and `cron` text cannot be parsed for programs reliably, so banning those means banning the module |
| **P3** | The denylist is checked at **mint**: a violation refuses the version with `422 policy_violation`, one field per step in the gate's own shape (`steps.<i>`, `steps.<i>.name`, `steps.<i>.argv.0`) | The editor already lands gate findings on step fields |
| **P4** | And at **pull**: a version that violates the **current** denylist answers `403` with a `#` comment naming the rule. Its steps are read with one indexed query, and only when the denylist is non-empty | W14: a new ban covers old versions. One query per pull replaces W14's cache: there is nothing to invalidate, and an empty policy costs nothing |
| **P5** | **Analysis gate**: `analysis_gate` is `off` (default), `high` or `critical`. With it on, a version whose **completed** review has a verdict at or above it answers `403` on `/pull` until an admin **releases** that version. Pending, failed or skipped reviews do not hold anything | W6. The review stays advisory unless the organisation opts in; a broken analyzer must not take every link down |
| **P6** | `POST /versions/{id}/release` (manage) records who released it and when, once; `DELETE` withdraws it | The override is per version and leaves a trace |
| **P7** | Policy holds (P4, P5) are evaluated **after** the access check, so only somebody who could pull the script learns why it is held | A stranger to a private playbook still gets the plain 404 |
| **P8** | **Link limits** per version: `expires_at` and `max_pulls`, set by `PUT /versions/{id}/limits` with **edit**, and only ever tightened: an earlier expiry, a lower count, never removal. A one-time link is `max_pulls: 1` | W15 |
| **P9** | An expired link answers `410` (`# this link has expired`), a used-up one `410` (`# this link has been used up`). A counted pull (GET, 200 and 304) spends one use with a conditional `UPDATE … WHERE pulls_used < max_pulls`, in its own transaction, **failing closed**: if the counter cannot be written, a limited link is not served. HEAD spends nothing | W15. A limit that fails open is not a limit; a link without one never touches the counter |
| **P10** | Moving a playbook into a workspace whose denylist its current version violates is refused with `422 policy_violation` | W9 |
| **P11** | **Activity log** `workspace_events(id, workspace_id, actor_id, action, details jsonb, created_at)`: insert-only, written in the **same transaction** as the action, kept **one year** (`prune-activity` job), readable by **manage** at `GET /workspaces/{id}/activity` newest first, paged | W17. An audit entry that can be lost while the change it records is kept is not an audit |
| **P12** | Logged actions: invitation sent and revoked, member joined, role changed, member removed or left, organisation renamed, deleted and restored, machine token created and revoked, workspace IP rule added and removed, policy changed, version released and withdrawn, link limits set, playbook moved in or out | W17's list, plus the changes this PR adds |
| **P13** | A personal workspace has the same policy, IP rules and log as an organisation | One code path; a solo user's CI benefits as much |

## Endpoints `A`

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/policy` | view | `{denylist: [{kind, value}], analysis_gate}` |
| `PUT` | `/api/v1/workspaces/{id}/policy` `{denylist, analysis_gate}` | manage | the policy; `422 invalid_policy` |
| `GET` | `/api/v1/workspaces/{id}/ip-rules` | view | `{items: [{id, mode, cidr, created_at}]}` |
| `POST` | `/api/v1/workspaces/{id}/ip-rules` `{mode, cidr}` | manage | `201` the rule; `422 invalid_cidr`, `409 ip_rule_limit` |
| `DELETE` | `/api/v1/workspaces/{id}/ip-rules/{rule_id}` | manage | `204` |
| `GET` | `/api/v1/workspaces/{id}/activity?limit=&offset=` | manage | `{items: [{id, action, actor, details, created_at}], total}` |
| `GET` | `/api/v1/versions/{id}/limits` | view | `{expires_at, max_pulls, pulls_used}` |
| `PUT` | `/api/v1/versions/{id}/limits` `{expires_at?, max_pulls?}` | edit | the limits; `422 limits_loosened` |
| `GET` | `/api/v1/versions/{id}/hold` | view | `{held, reason, rules, released_by, released_at}` - what `/pull` would say about the policy |
| `POST` | `/api/v1/versions/{id}/release` | manage | the hold; `409` if not held by the analysis gate |
| `DELETE` | `/api/v1/versions/{id}/release` | manage | `204` |

## As built

- `ip_rules_allow` and `ip_denied` take any `NetworkRule` (mode + `matches`); `/pull` and run
  reports pass the playbook's rules and the workspace's in one list.
- `VersionHolds.state` is the one answer to "is it held": `/pull`, `GET /versions/{id}/hold` and
  the release endpoint all read it. It reads payloads only when the denylist is non-empty, and the
  review only when the gate is on.
- Policy holds and link limits run after `assert_can_pull` and after the compiled-script check.
  Order on `/pull`: revoked or deleted organisation (410) → access (404) → not compiled (409) →
  expired (410) → held (403) → spend a use (410 used up, 503 counter down).
- `CreatePlaybook`, `MintVersion` and `MovePlaybook` call `refuse_violations`; the denylist is
  judged on canonical documents, before the gate runs.
- The activity log is written through `ActivityLog`, a repository on the request session: an entry
  commits or rolls back with its change. Removing a member logs `member.left` when it is yourself.
- The CORS allowlist now includes `PUT` - the first `PUT` routes of the API. It was found in the
  browser: every test client skips the preflight. `test_cors` now reads every method from the
  OpenAPI schema and checks it against `CORS_METHODS`.
- Mutation-checked: the counter failing closed, package removal never being banned, and the CORS
  allowlist covering every method.

## Out of scope

Four-eyes approval (PR 4), notifications on these events (PR 5), an "expire every link by
default" workspace setting, an allowlist of modules.

## Tests that must exist

- A workspace deny beats a playbook allow and a member's or machine's token; a workspace allow
  opens a private playbook; a playbook deny still beats a workspace allow.
- Mint is refused for each denylist kind with the field of the offending step; removing a package
  is never refused; a new ban makes an old version answer 403 with the rule, and lifting it serves
  it again; a stranger to a private playbook still sees 404.
- Analysis gate: a completed verdict at the threshold holds, below it serves, pending serves;
  release serves; withdrawal holds again.
- Limits: a one-time link serves once (200, then 410), a 304 spends a use, HEAD spends none,
  expiry answers 410, loosening is refused; the counter outage refuses a limited link and serves
  an unlimited one.
- A move into a workspace whose denylist the playbook violates is refused.
- The activity log records an action in the same transaction (a failed action logs nothing),
  and a viewer cannot read it.
