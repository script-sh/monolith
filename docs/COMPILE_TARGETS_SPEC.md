# Compile targets — one version as Bash, a Dockerfile or cloud-init

**Written:** 2026-10-30. **Status: built.** **Why:** the claim the product rests on is that typed
steps are an IR — the same version compiles to more than one target, each provably describing the
same desired state and each held to the same gate. Until now there was one target. This adds two.

## D — decisions

| # | Decision |
|---|---|
| **T1** | **Three targets: `bash`, `dockerfile`, `cloud-init`.** Bash is the stored script `/pull` serves. The other two are derived on demand from the immutable version — a pure function of its steps, its context, its stored script and the target compiler — and are not stored: nothing about a version can change, so there is nothing to keep in sync |
| **T2** | **Every target goes through the gate.** The Dockerfile is built from the same per-step fragments the Bash script is, re-checked by the whole publish gate (`PublishGate.preview`) at request time, so a fragment that a newer compiler emits differently is checked again rather than trusted. cloud-init embeds the stored, already-gated Bash bytes unchanged |
| **T3** | **cloud-init is the stored script, byte for byte.** `write_files` puts the exact bytes `/pull` serves at `/var/lib/script.sh/<version id>.sh` (mode `0700`) and `runcmd` runs it with bash; a header comment carries their sha256, the same `content_hash` the Script tab shows. Alpine also gets `packages: [bash]`. The document is produced by a YAML library and parsed back before it is returned |
| **T4** | **cloud-init refuses a version that needs variables.** `${NAME}` is resolved on the target at run time, and user-data has no channel for a secret that is not itself a secret in user-data. Refusing is honest; writing them into user-data would put secrets where every reader of the instance metadata sees them |
| **T5** | **The Dockerfile is one `RUN` per step**, each a BuildKit heredoc running that step's own fragment under bash: the image's layers line up with the playbook's steps. `FROM` is pinned per OS (`ubuntu:24.04`, `debian:12`, `alpine:3.22`); Alpine first installs bash; apt targets refresh the index once, before the first step, as the script does. Required variables become `ARG` lines, with a comment that build arguments are visible in the image history |
| **T6** | **Some steps cannot be part of an image build, and the Dockerfile says so instead of pretending.** `service` (nothing is running during a build), `sysctl` (the kernel is the builder's), `command` with `systemctl`, `service`, `sysctl` or `hostname`. Any such step makes the target unavailable for that version: `ok: false` with one finding per step naming why. No partial Dockerfile is offered |
| **T7** | **Owner-only, like the Script tab.** `GET /api/v1/versions/{id}/targets/{target}` → `{target, ok, content, filename, media_type, findings}`. `409 version_not_compiled` for a version minted before the gate, as for the script. Throttled with the dry run (60 per 10 minutes), because the Dockerfile runs shellcheck |
| **T8** | **Deterministic.** The same version and target compiler give the same bytes. The target compiler's version is in each document's header, as `COMPILER_VERSION` is in the script's |

## Out of scope

Kubernetes manifests (Ansible arrived later: `ANSIBLE_TARGET_SPEC.md`), serving a target over `/pull`, BuildKit secrets for variables,
choosing a base image tag, a Dockerfile `CMD`/`ENTRYPOINT` (the image describes a state, not a
process).

## Tests

- shell: the Dockerfile of a real playbook **builds** with `docker buildx` on each OS, and the
  steps' effect is in the image; cloud-init is valid per `cloud-init schema` in an Ubuntu container
- unit: refused modules each produce a finding and no content; Alpine gets bash first; apt gets one
  index refresh; `ARG` per variable; the heredoc delimiter cannot collide with a fragment line;
  cloud-init's embedded script is byte-identical to the stored one and its hash is in the header;
  cloud-init refuses a version with variables
- e2e: each target for a published version; someone else's is 403; an unknown target is 422
