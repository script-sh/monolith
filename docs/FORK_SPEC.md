# Forking a playbook

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `TRUST_WAVE.md` T3, `FEATURES.md` Phase 5
"Fork / clone / remix". **Builds on:** `WORKSPACES_SPEC.md` (K10), `POLICIES_SPEC.md` (P3, denylist at
publish), `FOUR_EYES_SPEC.md` (F3).

Today a playbook can be duplicated only inside the editor, by copying a draft the browser already
holds. A fork does it on the server: from any version the caller may read - their own, a teammate's,
or a public one somebody shared a link to - into any workspace where they may create.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **K1** | `POST /playbooks/fork {version_id, workspace_id?, title?}` creates a playbook whose version 1 is the source version: its steps, their contexts, its default context and OS. Into the named workspace or the caller's personal one, with edit there | A version is immutable, so it is the only thing a fork can name precisely |
| **K2** | What may be forked: any version of a playbook in a workspace where the caller is a member, or a version anyone could pull anonymously - public, not revoked, its workspace alive, not awaiting approval and not rejected. **Anything else is `404 version_not_found`**, the answer for an unknown id | A fork shows the steps, so it is exactly as private as reading them; a 403 would confirm a private version exists |
| **K3** | **Every fork starts private**, whatever the source's visibility, as every new playbook does; making it public is an explicit `PATCH /playbooks/{id}/access` | A fork of a private playbook into a personal workspace would publish what the organisation kept private, and a fork of a public one is a new thing its owner has not yet chosen to share |
| **K4** | The fork goes through the **create path**: today's gate, the target workspace's denylist (`422 policy_violation`) and four-eyes. Nothing compiled is copied | The target's rules are the ones that apply to what it serves |
| **K5** | Provenance: `playbooks.forked_from_version_id` (nullable, set to NULL if the source is purged), returned on the playbook detail as `forked_from_version_id`. It is history only: nothing flows between the two afterwards and it never grants access | Saying where something came from is useful; tying them together would make one owner's edit another's surprise |
| **K6** | The title defaults to `<source title> (fork)`, cut to the title limit | One less decision on the way |

## As built

- `ForkPlaybook` (`application/playbooks/use_cases/fork_playbook.py`) reads the source and hands its
  steps to `CreatePlaybook.publish`, the create path with one extra argument, the source version; it
  starts private because every new playbook does (K3). `fork_title` is K6.
- Mutation-checked: a fork of a private playbook created public, and a version awaiting approval
  treated as forkable.
- Verified live: a stranger pasted a copied run command of a public version on New playbook and got
  their own playbook, which says it was forked from a version they cannot open; forking that fork
  from its page shows "Forked from version 1" as a link.

## Out of scope

Pulling later changes from the source, a list of a playbook's forks, a public catalogue to find
playbooks to fork.

## Tests that must exist

- A member forks an organisation's private version into their personal workspace: steps and
  contexts arrive, the fork is private, and it names its source.
- A stranger can fork a public version and gets `404` for a private one, a revoked one and one
  awaiting approval - the same body as an unknown id.
- A fork into a workspace whose denylist refuses a step is `422 policy_violation` and creates nothing.
- Creating needs edit in the target workspace: a viewer there gets `403`.

## Security gap S9 (2026-11-27)

K2 for a caller outside the workspace is now **the pull's own predicate**: `PullScript.servable(version_id,
client_ip)` runs every check of a `HEAD` on the pinned version (revocation, deleted workspace, IP rules of
the playbook and the workspace, approval, compiled, expiry, holds, a used-up counted link) and spends and
records nothing. Whatever `/pull` would refuse the caller's address is the plain `404 version_not_found`
here too; a member still forks anything in the workspace. The pull's per-address throttle applies to the
check (its `429` passes through). Test: `test_fork.py::test_a_stranger_cannot_fork_what_the_pull_refuses_after_its_access_check`
(mutation-checked).
