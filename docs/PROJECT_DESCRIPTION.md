# script.sh — Project Description

> AI-driven infrastructure automation with Content-Addressable Storage (CAS).
> Describe what you want in plain language; get safe, reproducible, idempotent
> Bash delivered over a single immutable URL.

This document is the **what & why** (audience: reviewers and stakeholders).
The **how** lives in [`DESIGN.md`](./DESIGN.md).

---

## 1. One-paragraph pitch

script.sh is a configuration-management platform (conceptually adjacent to
Ansible/Terraform) driven by an LLM. A user describes a desired server state in
natural language. An AI generator turns that description into an array of
**strictly-typed JSON steps**. The backend stores those steps in a
**Content-Addressable Store** (SHA-256 keyed, deduplicated, immutable), then
**compiles** them into safe, idempotent, isolated Bash for a chosen target OS.
The result is published as an **immutable, revocable URL** the user runs with a
one-liner:

```bash
curl https://platform/pull/<version_id> | bash
```

## 2. The problem

- Writing correct, idempotent shell for provisioning is tedious and error-prone.
- Full CM tools (Ansible/Terraform) have real learning curves and agents/state
  backends to operate.
- Ad-hoc `curl … | bash` install scripts are ubiquitous but opaque, unversioned,
  and unauditable — you never know exactly what bytes you ran, or whether the URL
  will serve something different tomorrow.

## 3. The value proposition — two pillars on one substrate

**Substrate — Content-Addressable Storage (CAS).** Every atomic step is
normalized and hashed (SHA-256). Identical steps collapse to a single immutable
row, deduplicated across the whole platform. This keeps steps pure, reusable,
and cheap to store, and it is the precondition for reproducibility.

**Pillar 1 — the delivery model (the new approach to pulling scripts).**
Natural language → typed JSON steps → per-OS **idempotent, subshell-isolated**
Bash, served at an **immutable, revocable** pull URL. A URL is frozen forever
(like a Docker image digest): the bytes you ran on day 1 are the bytes you run
on day 1000. Editing a playbook mints a *new* version with a *new* URL; old
URLs never silently change under you.

**Pillar 2 — the AI agent.** Two capabilities: (a) **generation** — turning a
prompt into validated typed steps via OpenAI Structured Outputs; and (b) an
**advisory risk-analysis agent** that scores and annotates every version for
risky/malicious intent. This is a strong differentiator, *not* a legal safety
guarantee (see §6).

## 4. Who it's for

- **Solo developers / small teams** provisioning VPS hosts who want repeatable
  setup without operating a full CM stack.
- **People who already live in `curl … | bash`** but want typed, versioned,
  auditable, AI-reviewed scripts instead of opaque ones.

## 5. MVP scope (what we are building now)

- **Auth:** register / login with JWT (access + refresh) and bcrypt, **plus
  passwordless email OTP** (one-time code emailed via the Gmail SMTP stopgap).
  OAuth (GitHub, then Google) is a planned fast-follow. Multi-tenancy (teams) is
  post-MVP.
- **Playbooks:** CRUD; choose `os_target`; immutable **versioning**; public,
  revocable pull URL (`/pull/<version_id>`).
- **Access control:** each playbook is **public or private**, with an **IP
  allow/deny policy** (CIDR ranges) that refines it — companies can restrict
  pulls to their office/VPN egress. Works with plain `curl` today; identity-based
  access (personal access tokens) is a fast-follow.
- **AI generator:** prompt → array of typed JSON steps (OpenAI, Structured
  Outputs).
- **CAS store:** normalize JSON (sorted keys) → SHA-256 (`hash_id`) → dedup.
- **Step modules:** `package`, `directory`, `command`, `raw_shell`, plus the
  global/per-step **`context`** block (replacement for the `cd`/`export`
  builtins).
- **Validation gate:** deterministic checks (schema + allowlist + `bashlex`
  parse + `shellcheck`) that **block** publish; an **AI validator** that is
  **advisory** (scores/annotates, never blocks).
- **Compiler:** JSON steps → Bash for **Ubuntu/Debian (apt)** and
  **Alpine (apk)**; each step isolated in a subshell `( … )`; context injected
  as a prologue; steps are idempotent (guard-before-act).

## 6. Safety posture (deliberate)

script.sh follows the same social contract as every install one-liner on the
internet (Homebrew, nvm, rustup): **the platform generates and serves scripts,
but users run them at their own risk.** Concretely:

- Deterministic checks are **blocking** — a script that will not parse/compile
  cannot be published (it would be useless anyway).
- The AI validator is **advisory** — it surfaces a risk score and findings; it
  does not block a pull. If the AI provider is unavailable, analysis is marked
  *pending* and the pull still works.
- A **Terms-of-Service / "run at your own risk"** acceptance and a visible risk
  banner (on the pull page and inside generated output) are hard MVP
  requirements — they are what make the "not in charge of safety" stance
  coherent.
- Every published version has a **`revoked_at` kill switch** so a leaked or
  abused public link can be killed. "Not in charge of safety" ≠ "no abuse
  handling."
- **Secrets never touch the platform.** Payloads carry placeholder references
  (`${SECRET_NAME}`); real values are resolved **on the target machine at
  runtime**, never injected server-side into a publicly-fetchable script.

## 7. What makes it different

- **Reproducible by construction** — immutable, content-addressed steps +
  immutable versions = a pull URL is a permanent, auditable artifact.
- **Typed, not free-text** — the AI emits a constrained step schema, not raw
  Bash; the compiler owns the dangerous translation to shell.
- **One validated source of truth, many targets** — the typed steps are a
  content-addressed IR compiled *deterministically*. The same validated version
  targets Bash today and (post-MVP) Dockerfile / cloud-init / Ansible — provably
  the *identical* desired state. The value isn't AI generation (a commodity
  anyone has); it's determinism, cross-target equivalence, and a safety gate
  applied once and inherited by every target.
- **AI safety review as a product feature** — every version ships with an AI
  risk analysis.
- **Zero-agent delivery** — the target only needs `curl` and `bash`.

## 8. Success criteria (MVP)

- A user can go prompt → generated steps → published version → working
  `curl … | bash` on a fresh Ubuntu and a fresh Alpine host.
- Re-running an old version URL produces byte-identical output.
- Editing a playbook never changes an already-issued URL.
- Deterministic validation blocks a script that fails `shellcheck`; the AI
  analysis is attached and viewable.
- A revoked version URL stops serving.

## 9. Beyond MVP (diploma roadmap)

- **OAuth login** — sign in with GitHub (audience fit; sets up the marketplace),
  then Google. Identities modeled now; flow shipped as a fast-follow.
- **Personal access tokens (PAT)** — identity-based private pulls
  (`curl -H "Authorization: Bearer …"`); the precursor the CLI reuses verbatim,
  composing with the IP policy as an AND condition.
- **Multi-target compilation (flagship)** — compile the same validated IR to
  Dockerfile / cloud-init / Ansible / systemd, not just Bash; deterministic and
  equivalence-guaranteed. See `FEATURES.md` for why this is defensible, not just
  "AI writes a Dockerfile."
- **Multi-tenancy (orgs/teams)** — shared playbooks with roles under an
  organization. Deliberately late; the schema stays tenancy-ready (shared-schema
  + `tenant_id`) without building it now.
- **CLI client + private endpoints** — log in via a CLI and lock endpoints so
  they're reachable only through the authenticated client (the successor to the
  public pull model).
- **Production email** — move OTP mail off the Gmail SMTP stopgap to a
  transactional provider (SES/Resend/Postmark) with SPF/DKIM/DMARC.
- **Streaming telemetry** — Kafka + ClickHouse for real-time execution events
  (duration, success/fail) from users' servers.
- **ETL & fine-tuning** — Airflow/Dagster nightly exports, PII scrubbing,
  `.jsonl` datasets to fine-tune a local LLM (e.g. Llama 3).
- **pgvector + semantic search / RAG** over playbooks.
- **AI-antivirus (LangGraph)** — agent that analyzes vector proximity to attack
  patterns and detonates suspicious scripts in a sandbox (strace log capture).
- **Self-healing agents** — ingest failure logs and auto-generate corrected
  steps.
- **Marketplace** — public catalog of vetted playbooks.
- **Compiled-artifact audit cache** — byte-exact record of what every pull
  served, keyed by `(version, compiler_version)`.
- **Improved secret handling** — a real answer to secret delivery once pull is
  authenticated.
