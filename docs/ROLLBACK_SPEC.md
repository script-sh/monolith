# Rollback - restore an earlier version

**Written:** 2026-11-01. **Status:** built 2026-11-01 (migration `d2a7c5e9f1b4`). **Governs:** `AGENT_WAVE.md` A1. **Builds on:**
`PIPELINE_SPEC.md` (mint, gate), `FOUR_EYES_SPEC.md`, `POLICIES_SPEC.md`, `FORK_SPEC.md` (re-reading a
version's steps from the store).

A change that broke a fleet has to be undone in one action, by a person or - later - by an agent, and
the undo must be as safe and as recorded as the change was.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **B1** | `POST /api/v1/playbooks/{playbook_id}/restore {version_id}` restores **forward**: it mints a new version whose steps, step contexts, version context and targets are those of `version_id`. Nothing earlier is touched | Versions are immutable and the latest link follows the newest servable version (`FOUR_EYES_SPEC.md` F6), not a pointer. A new version is what every follower - the latest link, `scriptsh agent`, the Machines tab - already understands |
| **B2** | It goes through the **mint path** unchanged: `Permission.EDIT`, the workspace denylist, the whole gate, four-eyes, the background analysis | An undo is still a change to production. A rollback that skipped approval would be the way around approval |
| **B3** | `version_id` must belong to the playbook, else `404 version_not_found`. A **revoked** version is refused, `409 version_revoked` | Revoking is a deliberate kill switch - a leaked secret, a dangerous step. Bringing it back must be a new, visible edit, not one click |
| **B4** | Restoring what the current version already is answers the existing `409 version_unchanged` | One rule for "nothing to save" |
| **B5** | The new version records `restored_from_version_id` (history only, grants nothing; `SET NULL` if that row ever goes), and every version response carries it | "v7 restores v4" is what a person reading the history, or an agent reading a result, needs to see |
| **B6** | Stated, not hidden: the restored version is compiled by **today's** compiler, so its script can differ byte for byte from the stored script of the version it restores. The steps are the same; the bytes are not promised | `PIPELINE_SPEC.md`: the steps are the truth and the script is derived. Serving the old bytes under a new id would bypass today's gate |

## Clients

- **Frontend:** **Restore** on a version's page and in the version list, for anybody who may edit,
  with a confirmation naming both numbers; afterwards the page of the new version.
- **CLI:** `scriptsh rollback <playbook id> --to <version number | version id>`.

## As built

- `RestoreVersion` reads the version's steps from the store, as a fork does, and hands them to
  `MintVersion` with `restored_from`; nothing else in the mint path changed.
- Mutation-checked: the revoked refusal, `restored_from`, the playbook ownership check, and the
  version context (an inherited context passed until the test gave the two versions different ones).

## Out of scope

Restoring into another playbook (that is a fork), restoring several versions back in one call,
automatic rollback when runs fail (it needs A3's jobs and a policy).

## Tests that must exist

- e2e: a restore mints the next number with the old steps, contexts and targets and names the version
  it restores; the latest link serves it; the restored version is untouched.
- e2e: another playbook's version is `404`; a revoked one is `409 version_revoked`; restoring the
  current content is `409 version_unchanged`; a viewer is `403`; with four-eyes on, the new version
  waits for approval.
