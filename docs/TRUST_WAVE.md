# Trust and reuse wave — decision log

**Started:** 2026-10-31. **Status:** decided. T1 built (`SIGNED_SCRIPTS_SPEC.md`), T2 built (`MFA_SPEC.md`), T3 built (`FORK_SPEC.md`), T4 built (`ANSIBLE_TARGET_SPEC.md`), T5 built (`DRIFT_SPEC.md`). The non-AI backlog of `ORGS_WAVE.md` W7; AI work waits
for a provider key. Each PR is backend + frontend (desktop only) with a spec in `docs/` first.

## Order

| # | PR | Spec | Why here |
|---|---|---|---|
| **T1** | Signed scripts: minisign signatures over the served bytes, a verifying run command | `SIGNED_SCRIPTS_SPEC.md` | The strongest trust feature and the smallest: Ed25519 is deterministic, so nothing new is stored |
| **T2** | MFA (TOTP) with recovery codes | `MFA_SPEC.md` | Organisations now hold real power over what servers run; `SessionIssuer` is already the seam (`AUTH_HARDENING.md` D20) |
| **T3** | Fork / clone a playbook into a workspace | `FORK_SPEC.md` | Reuse without copy-paste; versions are immutable, so a fork is a new playbook from one version's steps |
| **T4** | Ansible as a compile target | `ANSIBLE_TARGET_SPEC.md` | `COMPILE_TARGETS_SPEC.md` already derives Dockerfile and cloud-init from the same fragments |
| **T5** | Drift check: a check mode that reports what a run would change | `DRIFT_SPEC.md` | Builds on run reports (`RUN_HISTORY_SPEC.md`) |

## Deferred

Rollback generation (needs the model), OAuth, public catalog, SBOM/CVE, telemetry.
