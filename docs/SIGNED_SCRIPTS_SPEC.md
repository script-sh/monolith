# Signed scripts

**Written:** 2026-10-31. **Status: built** 2026-10-31; **signing v2** 2026-11-22 (migration `d2f6a9c3e7b1`,
S3, S4 and S10 superseded, S11-S16 added). **Governs:** `TRUST_WAVE.md` T1, `FEATURES.md` Phase 5
"Signed scripts". **Builds on:** `PIPELINE_SPEC.md` (stored bytes), `IP_RULES_SPEC.md` (`assert_can_pull`),
`POLICIES_SPEC.md` (link limits).

`curl … | bash` trusts whatever arrives over TLS from whoever answers. A signature lets a server
that pinned our public key once refuse bytes that this platform did not compile and gate, wherever
they came from: a mirror, a cache, a proxy, a copy in a repository.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **S1** | One platform **Ed25519** key, `SIGNING_KEY` = 64 hex characters (the 32-byte seed), also read from the `signing_key` secret file, which `make secrets` generates. Unset → signing is off; malformed → startup fails | One key is what a verifier can pin. `make secrets` already writes 32 random bytes as hex, so production gets signing without a new step |
| **S2** | The format is **minisign** (prehashed `ED`: Ed25519 over BLAKE2b-512 of the bytes), verified by stock `minisign -V`. Key id = the first 8 bytes of BLAKE2b-512 of the public key | An existing, audited verifier in every distribution beats a format of our own. Prehashed is minisign's default and the only one `-V` accepts without a flag |
| **S3** | *Superseded by S11.* ~~Signed on request, never stored.~~ | A signature made on request signs whatever the database holds at that moment, so a database writer gets real signatures for bytes it controls (`AUDIT-agent-trust.md` F1) |
| **S4** | *Superseded by S12.* ~~`script.sh version=<version id> sha256=<content hash>`~~ | It named the version only; an agent following a playbook could not tell another playbook's script or an older one |
| **S5** | `GET /pull/{id}/signature` answers the `.minisig` text. It passes **the same checks as a `HEAD` of the link** - throttle, revocation, access policy and tokens, approval, expiry, holds - and like a `HEAD` never counts, audits or spends a use. Errors are the `/pull` comments with the same statuses | A signature confirms a script exists, so it is exactly as private as the script. Spending nothing keeps a one-time link usable |
| **S6** | Signing off → `404 # this server does not sign scripts.` | A verifier must fail, and loudly |
| **S7** | `GET /api/v1/signing-key` (no auth): `{enabled, key_id, public_key}`; `public_key` is the minisign base64 line, as `minisign -P` takes it | The key is public by definition. The UI shows it so it can be pinned |
| **S8** | The verifying command fetches the **signature first**, then the script, verifies with the pinned key, and only then runs it | A one-time link's single use goes to the script; a signature asked for after the use would be refused as used up |
| **S9** | On the latest link the signature is for whatever version the link resolves to at that moment; a version published between the two requests fails verification | Failing closed is the right failure for a race |
| **S10** | Stated, not hidden: a signature proves the bytes were compiled and passed **this platform's** gate when the version became servable, and were not changed since. It does not prove who wrote the steps, and a stolen server key forges it. A database writer can still act through `api` or `worker` (create a membership, an operator, a change request), which sign legitimately because their authorisation reads the database - signing v2 **mitigates** F1, it does not close it. Rotating the key means signing again (S15); pinned verifiers fail until they pin the new key | Over-claiming a signature is worse than not having one |
| **S11** | **Signed when a version becomes servable, never on request**, and stored in the insert-only `version_signatures (version_id PK, key_id, signature, created_at)`; `compiled_scripts` stays insert-only. The transitions that sign: a publish (create or new version) that opens no approval row; `DecideApproval` approving; turning four-eyes **off**, which approves the workspace's pending rows in the same transaction (decided by the admin who switched it off, reason `four-eyes turned off`) with one conditional `UPDATE … WHERE state = 'pending' RETURNING version_id` and signs only those ids; moving a playbook into a workspace without four-eyes, which approves and signs its pending rows the same way. A rejected version is never signed. Every insert is `ON CONFLICT (version_id) DO NOTHING`. `/signature` keeps every check of S5 and serves the stored row; a servable version without one is `404 # not signed.` | A signature now binds what the platform decided to serve at the moment it decided, so rewriting the blob behind `content_hash` afterwards yields bytes the stored signature refuses |
| **S12** | The trusted comment is `script.sh 2 playbook=<uuid> version=<uuid> number=<n> sha256=<hex> compiler=<n> key=<key id>` (`domain/signing/comments.py`, byte-exact, matched by the agent). `sha256` is computed from the blob's bytes at signing time, never read from a column | The agent checks the playbook it follows, the number it last applied and the version it asked for (`cli` G-decisions); the hash from the bytes means a column a writer changed signs nothing it names |
| **S13** | A signed version can no longer be rejected: `POST /versions/{id}/approval {reject}` answers `409 version_signed`. `DecideApproval` takes the playbook lock first, then checks for a signature, so a reject cannot interleave with a move or a switch that approves and signs | The invariant "a rejected version never carries a signature" (`FOUR_EYES_SPEC.md` F11, F12) |
| **S14** | **Jobs are signed at dispatch** (`COMMAND_CHANNEL_SPEC.md` C-S1): the claim carries `job_signature`, a minisign signature over the line `script.sh-job 1 job=<uuid> machine=<uuid> kind=<apply\|check> version=<uuid> not_after=<unix> key=<key id>`, which is also its trusted comment | A hand-inserted job row runs nothing: the agent requires a valid signature naming its own id, machine, kind and version |
| **S15** | Backfill: `python -m src.app.jobs sign-existing` signs every version servable now (not revoked, not pending, not rejected, compiled) that has no row, in batches of 200, idempotent. Run once at deploy with the key mounted into that run (`DEPLOY_SPEC.md`), and again whenever signing is turned on or the key is rotated; with signing off it refuses | Versions published before v2, or while signing was off, have no row and would otherwise answer `404 # not signed.` |
| **S16** | The key is mounted into `api` and `worker` only (`docker-compose.yml`, two secret anchors); never `mcp`, `jobs` or `assistant`. `mcp` inserts an operator's drift-check rows unsigned and the worker signs them (C-S2) | Fewer processes holding the key; `mcp` is the process an AI talks to |

## As built

- Port `ScriptSigner` (`application/common/ports/script_signer.py`): `public_key()` and
  `sign(script, comment)`; adapters `MinisignSigner` (`infrastructure/security/minisign.py`,
  `cryptography`) and `NoSigner`.
- `VersionSigning` (`application/playbooks/services/version_signing.py`) is the one place a version
  is signed: it reads the version (skipping a revoked one) and its compiled bytes, builds the S12
  comment and inserts the row. `ApprovalRequests.not_needed` (publish without an approval row) and
  `ApprovalRequests.release` (four-eyes off, a move into a workspace without it) call it, as does
  `DecideApproval` on approve and `SignExisting` (`application/jobs/sign_existing.py`, S15).
- `SignScript` runs `PullScript` with `count=False` and returns the stored row; it signs nothing.
  Signing off is still checked first, so S6's message is unchanged.
- Frontend: the delivery panel gains "Verify the signature" beside "Report runs back here" when
  signing is on; the command embeds the public key, and the key is shown with a hint to pin it.

Verified live: the command the delivery panel builds, run in a clean Alpine against the dev stack,
verified and ran the script; the same command with another key refused before running anything.
Mutation-checked: a signature that spends a use, and a SHA-512 prehash in place of BLAKE2b.

## Out of scope

Signing the Dockerfile and cloud-init targets, per-workspace keys, a transparency log, keeping old
keys valid after a rotation, a script that verifies itself.

## Tests that must exist

- A signature from the adapter is accepted by the real `minisign` on Alpine, and a one-byte change
  to the script makes it refuse (shell layer).
- Publishing stores a signature whose trusted comment names the playbook, version, number, the
  hash of the served bytes, the compiler and the key (`test_signed_scripts.py`).
- A blob rewritten after publish is served, but its stored signature no longer verifies.
- `/signature` for a servable version without a row is `NotSignedError`, and the signer is never
  called (`test_signature_endpoint.py`).
- Pending: no signature; approved: signed; rejected: never; four-eyes off approves and signs what
  waits; a signed version cannot be rejected (`409 version_signed`), including one moved into a
  workspace with four-eyes on.
- Each ordering of a reject against a switch-off or a move (`test_signing_races.py`).
- The backfill signs what is servable and skips pending, rejected and revoked versions; a second
  run signs nothing.
- Job signatures: `COMMAND_CHANNEL_SPEC.md` tests.
- `/pull/{id}/signature` on a private playbook without a token is the plain 404.
- Fetching the signature of a one-time link spends nothing: the script is still served once.
- Signing off: the signature URL is the commented 404 and the key endpoint says `enabled: false`.
- A malformed `SIGNING_KEY` stops startup.

## Security gap S3 - the backfill and four-eyes switched off early (2026-11-27)

A workspace that switched four-eyes off before switching off approved what waited still holds `pending`
rows; with four-eyes off `/pull` serves them, but `servable_unsigned` skips pending rows, so they were
never signed. `sign-existing` now first asks `ApprovalRepository.waiting_without_four_eyes()` (workspaces
with pending rows and no `four_eyes` policy), approves each workspace's pending rows through
`ApprovalRequests.release` - the same conditional `UPDATE … RETURNING` as switching four-eyes off, reason
`four-eyes turned off`, **`decided_by` null** (no person decided; `release` and `approve_pending` take
`by: UserId | None` for this one caller) - signs exactly those, commits per workspace, then runs the
ordinary backfill. A workspace with four-eyes on keeps its pending rows. Test:
`test_signed_scripts.py::test_the_backfill_approves_what_waits_where_four_eyes_is_off_and_then_signs_it`.
