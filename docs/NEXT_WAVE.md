# Next wave — decisions log

**Started:** 2026-10-30. A grilling session; each decision lands here as it is made, and each
feature gets its own spec before code.

## Order

1. **A2 — run reports back into the UI.** The script reports `ok` / `failed at step N`; the playbook
   page shows recent runs.
2. **A1 — one version, several targets.** Dockerfile and cloud-init beside Bash, each with its gate.
3. **C1 — advisory AI analysis per version** (`DESIGN.md` §7): stored, shown, never blocks.
4. **Deploy** — images, Traefik, `app`/`api` domains, TLS, CI deploy.

Frontend: desktop only for now.

## Candidates kept for later

A3 rollback version · A4 signed scripts · A5 sandbox run from the UI · B2 OAuth · B3 drift check ·
B4 public catalog (built, `CATALOG_SPEC.md`) · B5 audit log · C2 semantic search · C3 SBOM/CVE · C4 telemetry · C5 self-healing.

## A2 — decided

The user delegated the decisions on 2026-10-30. Recorded in `docs/RUN_HISTORY_SPEC.md` (branch
`feature/run-history`): opt-in per run through `SCRIPTSH_REPORT=<api origin>`, reporting code
compiled into every script and dormant without it (bytes stay immutable), `COMPILER_VERSION` 5,
same access policy as the pull, reports are claims (rate-limited, 100 kept per version), owner sees
"Recent runs" on the playbook page.

**Shipped:** monolith#22 + frontend#15, merged 2026-10-30.

## A1 — decided

Recorded in `docs/COMPILE_TARGETS_SPEC.md` (monolith#23, frontend#16). Bash stays the stored script;
the Dockerfile (one BuildKit-heredoc `RUN` per step from the same fragments, re-gated) and cloud-init
(the stored script byte for byte) are derived on demand and never stored. A step a target cannot
express refuses the whole target. Verified by building the Dockerfile with `docker buildx` on three
OSes and by `cloud-init schema`.

## Deploy — prepared

`docs/DEPLOY_SPEC.md`: Traefik overlay, release workflows to GHCR, SSH deploy opt-in per repository.
Verified as a full local production stack; waiting for a server, a domain and an ACME e-mail.
