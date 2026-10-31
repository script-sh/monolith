# Signed scripts

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `TRUST_WAVE.md` T1, `FEATURES.md` Phase 5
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
| **S3** | **Signed on request, never stored.** Ed25519 is deterministic: the same bytes and key give the same signature every time | No migration, every version already compiled is signable, and a pinned link's signature is as immutable as its bytes |
| **S4** | The signed (trusted) comment is `script.sh version=<version id> sha256=<content hash>`, no timestamp | It names the version the signature was made for, which matters for the latest link; no timestamp keeps S3 deterministic |
| **S5** | `GET /pull/{id}/signature` answers the `.minisig` text. It passes **the same checks as a `HEAD` of the link** - throttle, revocation, access policy and tokens, approval, expiry, holds - and like a `HEAD` never counts, audits or spends a use. Errors are the `/pull` comments with the same statuses | A signature confirms a script exists, so it is exactly as private as the script. Spending nothing keeps a one-time link usable |
| **S6** | Signing off → `404 # this server does not sign scripts.` | A verifier must fail, and loudly |
| **S7** | `GET /api/v1/signing-key` (no auth): `{enabled, key_id, public_key}`; `public_key` is the minisign base64 line, as `minisign -P` takes it | The key is public by definition. The UI shows it so it can be pinned |
| **S8** | The verifying command fetches the **signature first**, then the script, verifies with the pinned key, and only then runs it | A one-time link's single use goes to the script; a signature asked for after the use would be refused as used up |
| **S9** | On the latest link the signature is for whatever version the link resolves to at that moment; a version published between the two requests fails verification | Failing closed is the right failure for a race |
| **S10** | Stated, not hidden: a signature proves the bytes were compiled and passed **this platform's** gate and were not changed since. It does not prove who wrote the steps, and a stolen server key forges it. Rotating the key re-signs everything on the next request, so pinned verifiers fail until they pin the new key | Over-claiming a signature is worse than not having one |

## As built

- Port `ScriptSigner` (`application/common/ports/script_signer.py`): `public_key()` and
  `sign(script, comment)`; adapters `MinisignSigner` (`infrastructure/security/minisign.py`,
  `cryptography`) and `NoSigner`.
- `SignScript` runs `PullScript` with `count=False` and signs what it would serve; `PulledScript`
  carries the version id for S4.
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
- The signature is deterministic and carries the version in its trusted comment.
- `/pull/{id}/signature` on a private playbook without a token is the plain 404.
- Fetching the signature of a one-time link spends nothing: the script is still served once.
- Signing off: the signature URL is the commented 404 and the key endpoint says `enabled: false`.
- A malformed `SIGNING_KEY` stops startup.
