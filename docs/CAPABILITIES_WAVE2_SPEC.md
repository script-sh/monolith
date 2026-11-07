# Capabilities, wave 2 - what an agent can read

**Written:** 2026-11-08. **Status:** approved by spec-critic on round 2 (r1 rejected: two answers for an out-of-list version, machines of another workspace reachable through a moved playbook, filters applied after a cap or a page). **Amends** `OPERATORS_SPEC.md` O17 (W5). Stage 2 of `ASSISTANT_SPEC.md`. **Builds on**
`OPERATORS_SPEC.md` (capabilities, `assert_operator_can`), `MCP_SPEC.md`, `FLEET_SPEC.md`,
`MACHINES_SPEC.md`, `PLAYBOOK_STATS_SPEC.md`, `VULNERABILITIES_SPEC.md`, `ANALYSIS_SPEC.md`,
`COMMAND_CHANNEL_SPEC.md`.

## Why

An agent today sees machines, playbooks and its own change requests. It cannot answer the owner's
own example - *"which machines are running and which playbooks they use"* - because that relation is
stored nowhere it can read, nor *"how many fetches did nginx have"*, nor what a version contains, how a
job went, or what is vulnerable. This wave adds those reads, every one through the same pipeline and
the same bounds, and gives people the machine → playbooks relation on Fleet too.

## Facts (verified in the code, 2026-11-08)

- `pull_events(playbook_id, version_id, pulled_at, kind, identity_key, …)`; an enrolled machine's pull
  has `identity_key = 'host:<machine id>'` (`domain/playbooks/value_objects/origin.py:76`). Indexes are
  per playbook (`models/machine_model.py:70-74`); none serves "every playbook of these machines".
- `jobs` has `ix_jobs_machine (machine_id, created_at DESC)` (`models/job_model.py:57`); a finished
  `apply` job means the machine ran that version.
- The person reads exist and each calls `assert_can`, which refuses an `OperatorPrincipal`:
  `GetPlaybookStats` (`playbooks/use_cases/playbook_stats.py:38`), `ListMachines` and
  `ListVulnerabilities` (`playbooks/use_cases/machines.py:47,70`), the jobs reads, the version and
  analysis reads. The machine-activity rows and reported packages carry their `key`
  (`machine_activity_repository.py:52`, `packages/advisories.py:145`).
- `JobQuery` filters by workspace, playbook, machine and dispatch, not kind (`machine_jobs/job.py:205`).
- `reads.py` already filters machines by the operator's selector (`_merged`) and playbooks by its list.

## The scoping rule (every capability below)

| # | Rule |
|---|---|
| **W1** | Every `get_*` input and a `list_*`'s `playbook_id` go through `assert_operator_can` (O20) - a `list_jobs` `machine_id` is only a filter: a playbook, version or job of another workspace, or of a deleted playbook, is `not_found`; one whose playbook is outside the operator's list is `out_of_scope` (`bound: playbook_ids`); a job on a machine outside the selector is `out_of_scope` (`bound: selector …`), as `get_machine` already answers |
| **W2** | Any **machine listing** (`list_machines`, `list_playbook_machines`, `list_vulnerabilities`) keeps only machines that **exist in the caller's workspace, are not revoked and carry the operator's selector**, resolved in one query scoped to the caller's workspace (`JobRepository.candidates`). A `host:<id>` row whose machine is in another workspace - a playbook moved since keeps its old pulls - is absent, and so is a revoked machine |
| **W3** | Pull identities that are not machines - addresses, member tokens, access tokens, machine tokens without an enrolled host - **never** leave over MCP: only `host:<id>` rows, and no username, token name or address field exists in any output |
| **W4** | Any output that names playbooks keeps only those inside the operator's list |
| **W5** | A capability that wraps a person use case calls the use case's **scope-free core** (a function below its `assert_can`) with the scope already checked; the person path keeps its `assert_can` in front of the same core, so the two answers cannot drift. This **amends O17** ("capabilities call repositories, never person use cases"): a shared core is not a person use case and is the only way the two stay equal |
| **W5a** | A filter that bounds an output is applied **before** any cap or page: `JobQuery` gains `kind`, `within_labels` and `playbook_ids` (SQL, before `LIMIT`); the playbook machines read gains `hosts_only` (before its 200 cap); the machine → playbooks read takes the operator's playbook list (before its 20 cap) |

## Machine → playbooks

| # | Decision | Reason |
|---|---|---|
| **W6** | A read port `MachinePlaybooks.of(workspace_id, machine_ids, since, playbook_ids=None) -> {machine_id: [MachinePlaybook]}`, `MachinePlaybook = {playbook_id, title, version_id, version_number, current, last_at, via: pull \| apply}`: per machine and playbook the **latest** of its pulls (`identity_key = 'host:<id>'`) and its `apply` jobs in state `finished` (created and finished in the window, so `ix_jobs_machine` bounds them; a check, a cancelled or expired apply is not "using" it) in the last **30 days**, on playbooks of that workspace that are not deleted; `current` is whether that version is the playbook's current one. At most 20 per machine, newest first | "Which playbooks does it use" is what it fetched or was made to run, and whether that is still the latest |
| **W7** | A migration adds `ix_pull_events_identity_key_pulled_at (identity_key, pulled_at)` (plain `CREATE INDEX`: the table keeps 90 days) | One indexed range per machine instead of a scan |
| **W8** | `list_machines` and `get_machine` gain `playbooks` (W4 applied in the query); the Fleet REST list and machine response gain the same field for people, unfiltered beyond the workspace (they already see every playbook). Fleet lists at most 200 machines a page, so the read is two indexed range scans per page; Fleet is not on a hot path (`/pull` and the job poll are) | The brief's example answered over MCP and on Fleet with one query |

## New capabilities (all `read`)

| Capability | Input | Output | Wraps |
|---|---|---|---|
| `get_version` | `version_id` | number, playbook id and title, whether it is current, targets, context, steps `[{index, payload, context}]`, `required_variables`, `restored_from_version_id`, `revoked`, approval (`none` when no approval row exists - the person read says `approved` there because four-eyes was off; an agent is told the truth), `held` (`policy` for the denylist, `analysis` for the review gate, or null) | the version, approval and hold reads. The compiler version is left out: nothing an agent can do depends on it |
| `list_versions` | `playbook_id`, `limit` (1-50, 20) | newest first: id, number, created_at, restored_from, revoked | `VersionRepository.list_for_playbook` |
| `get_playbook_stats` | `playbook_id`, `days` (1-90, 30), `tz` (IANA, `UTC`, validated in the input model so an unknown zone is `invalid_input`) | per day fetches, runs and `identities` (distinct fetchers of any kind); the period's totals and the previous period's. An **aggregate**: counts carry no identity, so W2/W3 do not apply | `GetPlaybookStats`' core |
| `list_playbook_machines` | `playbook_id` | per enrolled machine (W2, W3): id, name, pulls, last pull (version number, at), last **run report** (status, version number, at) | the machine-activity read with `hosts_only` |
| `list_jobs` | `playbook_id?`, `machine_id?`, `kind?` (`apply \| check`), `limit` (1-50, 20) | the jobs as `get_job` without steps | `JobRepository.page`; `JobQuery` gains `kind` |
| `get_job` | `job_id` | state, outcome, error, kind, version number, machine, requester (`person` or the operator's name), per-step results; **never the log** | `JobRepository.get` |
| `list_vulnerabilities` | `playbook_id` | per enrolled machine (W2, W3): machine id and name, os, reported_at, packages with their scan (`unknown`, `clean`, or advisories with ids, severity and the fixed version) | `ListVulnerabilities`' core, filtered |
| `get_analysis` | `version_id` | status, verdict, risk score, summary, findings per step | the stored review |
| `list_modules` | none | each step module: name, summary, JSON schema | the catalog behind `GET /modules` |

A `get_*` answers as W1 says; a `list_*` simply leaves out what is outside the bounds. Jobs are history: a revoked machine's jobs stay listed while the machine is inside the selector. The log is admin-only for people
(`COMMAND_CHANNEL_SPEC.md`) and stays out of MCP entirely: it may hold anything a step printed.

## The frontend (in the same stage, its own PR)

Fleet's list gains a **Playbooks** column (titles linked, `+N`, a mark when not current) and the machine
page a **Playbooks** section; `features/fleet` adds the field to its types. Nothing else changes.

## Docs

`docs/openapi.json` regenerated (the Fleet field); `FRONTEND_INTEGRATION.md` (Fleet's `playbooks`),
`MCP_SETUP.md` (the new tools), `CLAUDE.md`. The backend ships before the frontend's column.

## Rollout and rollback

Additive: an index, a response field, new capabilities, a `JobQuery` field. The previous release
ignores the field. Rollback is image first; the index can stay.

## Out of scope

Writes; generation and explanation over MCP (stage 4); `propose_playbook` (stage 3); job logs over MCP;
pulls by addresses or tokens.

## Tests that must exist

- **W6** a machine that pulled playbook A and was made to apply B lists both with their versions, B
  newest; a newer version published since marks `current: false`; a deleted playbook, another
  workspace's playbook and a pull older than 30 days are absent; a pull by an access token or an
  address appears on no machine.
- **W6** a check job, a cancelled apply and an expired apply put nothing on a machine.
- **W1/W4** every capability with a playbook, version or job input answers `out_of_scope` outside the
  list and `not_found` in another workspace; `get_version` of a deleted playbook is `not_found`;
  `list_machines`' `playbooks` drops a playbook outside the list, and does so before the 20 cap.
- **W2** a playbook moved from workspace A to B: an operator of B with no selector sees none of A's
  machines in `list_playbook_machines` or `list_vulnerabilities`; a revoked machine is absent.
- **W5a** 201 address identities and one enrolled host on a public playbook: `list_playbook_machines`
  still lists the host; an `env=prod` operator's `list_jobs` finds its older jobs past a page of
  `env=dev` jobs.
- **W2/W3** `list_playbook_machines` and `list_vulnerabilities` contain no machine outside the selector
  and no address, username or token name; a non-host identity is absent.
- `get_job` of a job on a machine outside the selector is `out_of_scope`, of a playbook outside the
  list `out_of_scope`; its output never carries a log.
- `get_playbook_stats` with an unknown time zone is `invalid_input`; it equals the REST answer for the
  same playbook, days and zone (W5).
- `list_jobs(kind=check)` returns only checks.
- The Fleet REST list carries `playbooks`, and the new index exists after the migration.
