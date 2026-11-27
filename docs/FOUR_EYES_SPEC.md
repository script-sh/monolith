# Four-eyes approval of versions

**Written:** 2026-10-31. **Status: built** 2026-10-31 (migration `a7d2e9c4b1f8`). **Governs:** `ORGS_WAVE.md` W13 (PR 4 of the wave).
**Builds on:** `POLICIES_SPEC.md`, `WORKSPACES_SPEC.md`.

An organisation that turns this on lets no new version reach a server until a second admin has
looked at it. The author keeps publishing as before; the version simply waits.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **F1** | `four_eyes` is a field of the workspace policy (`PUT /workspaces/{id}/policy`). Turning it on needs **two or more** members with admin or owner; otherwise `409 four_eyes_quorum` | W13. With one admin nobody could ever approve |
| **F2** | While it is on, demoting or removing an admin or owner (or one leaving) that would leave fewer than two is refused with the same `409 four_eyes_quorum` | The same rule as the last owner: the organisation must not lock itself out |
| **F3** | Every version minted while it is on - by create or by a new version - gets an approval row `pending`, with who asked. `version_approvals(version_id, state, requested_by, decided_by, decided_at, reason)` | Versions are immutable; their approval is not, so it sits beside them like the link limits |
| **F4** | `POST /versions/{id}/approval {decision: approve \| reject, reason?}` needs **manage**, and the decider must **not** be the one who asked (`403 own_version`). Only a pending version can be decided (`409 not_pending`) | W13: approval by *another* admin. A reject is final |
| **F5** | On `/pull`, after the access check: a **pending** version answers `404 # awaiting approval` while four-eyes is on; a **rejected** one answers `410 # this version was rejected` always | W13. 404 for pending, because it may still never exist for servers; 410 for rejected, which never will |
| **F6** | The opt-in **latest** link serves the newest version that is neither pending (while on) nor rejected; with none, `404 # awaiting approval` | W13: "latest" stays on the last approved version |
| **F7** | Turning four-eyes **off** serves pending versions at once (nobody asked them to wait any more); rejected ones stay unserved. Since signing v2 it **approves** them in the same transaction - decided by the admin who switched it off, reason `four-eyes turned off`, one conditional `UPDATE … WHERE state = 'pending' RETURNING version_id` - and signs exactly the returned ids (`SIGNED_SCRIPTS_SPEC.md` S11). Turning it on again does not re-open them | Off means "we trust each other again"; a rejection is a decision about that version, not a mode. Leaving them pending would make a version servable but unsigned, and rejectable after it had been served |
| **F8** | `GET /versions/{id}/approval` (view) → `{state, requested_by, decided_by, decided_at, reason, can_decide}`; a version without a row is `approved` with nobody named. `GET /workspaces/{id}/approvals` (manage) lists pending versions, oldest first | The playbook page shows the state; admins need an inbox |
| **F9** | Activity log: `version.approved` and `version.rejected` (with the reason); the policy change records `four_eyes` | P11 of `POLICIES_SPEC.md` |
| **F10** | A **move** into a workspace with four-eyes on gives the playbook's current version a `pending` approval there, requested by the mover (notified like any other); an approval given in the source is reset, a **rejection is kept**. A release of the analysis gate (`POLICIES_SPEC.md` P6) is dropped for every version of a playbook that changes workspace, with or without four-eyes. Older versions are not re-opened. A move into a workspace with four-eyes **off** approves the playbook's pending rows (reason `four-eyes turned off`) and signs them, as F7 does | Audit W4: the version was never seen by a second admin of the workspace it was moved into, and a release is one workspace's decision |
| **F11** | A version that carries a signature cannot be rejected: `409 version_signed`. `DecideApproval` locks the playbook first and checks for a signature before reading the approval, so a reject and a move or switch that signs cannot interleave; approving such a version still works | The invariant **a rejected version never carries a signature**: a signature is what an agent trusts, and it cannot be taken back once a machine holds it |
| **F12** | Moving a playbook whose current version is **already signed** (it was servable in the source) into a workspace with four-eyes on opens a pending approval for it, as F10 says: it is **held** (`/pull` `404 # awaiting approval` while pending) but cannot be **rejected** (F11). The target's admins approve it, move the playbook back, or delete it (which revokes every version) | F10 holds the version for the target's admins; F11 keeps the invariant. Rejecting is the one decision that would contradict the signature already handed out |

## As built

- `Approval.blocks(four_eyes=)` is the one rule: rejected always, pending only while on. `/pull`
  reads the workspace policy first, and for the latest link swaps in
  `ApprovalRepository.latest_servable` before the access check, so the access check always runs
  against the playbook that would be served.
- The approval check runs after `assert_can_pull` and before the compiled-script check; holds
  and link limits follow it.
- `CreatePlaybook` and `MintVersion` request approval in the same transaction as the version.
  `ChangeRole` and `RemoveMember` keep two approvers through `_keep_approvers`.
- Mutation-checked: self-approval, and turning four-eyes off serving what waits.
- Signing v2: `ApprovalRequests.release` (`approve_pending` + `VersionSigning.sign_all`) is called by
  `UpdatePolicy` when four-eyes goes off and by `MovePlaybook` when the target has it off;
  `ApprovalRequests.not_needed` signs a version published without an approval row.

## Out of scope

Notifying admins that a version waits (PR 5), requiring more than two people, approval of
policy changes themselves.

## Tests that must exist

- Turning it on with one admin is refused; with two it works. Demoting the second admin then is
  refused.
- A version minted with it on is 404 awaiting approval; its author cannot approve it (403); another
  admin approves and it serves; an editor cannot decide.
- A rejected version answers 410 and stays 410 after four-eyes is turned off; a pending one serves
  once it is turned off.
- The latest link stays on the last approved version while a newer one waits.
- A stranger to a private playbook still gets the plain 404.
- Four-eyes off approves and signs what waits (`approved`, `four-eyes turned off`); on again, the
  formerly pending version cannot be rejected (`409 version_signed`).
- A signed version moved into a workspace with four-eyes on is pending and held (404), a reject is
  `409 version_signed`, an approval serves it (`test_signed_scripts.py`).

## Security gap S2 (2026-11-27)

`GET /versions/{id}/approval` carries **`signed: bool`** - whether the version has a row in
`version_signatures`. A signed version may be approved and never rejected (`409 version_signed`), so a
client shows only Approve for it instead of learning it from the 409. Tests: the pending, signed version
moved into four-eyes (`test_signed_scripts.py`) and an unsigned waiting one (`test_four_eyes.py`).
