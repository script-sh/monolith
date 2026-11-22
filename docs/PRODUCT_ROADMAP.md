# Product roadmap - a translator between people and their infrastructure

**Written:** 2026-11-15, from the owner's direction. **Status:** plan. Every item gets its own spec before
code, in the format of the other `*_SPEC.md` files. **Builds on** `AGENT_WAVE.md` (the control plane),
`ASSISTANT_SPEC.md` and `ASSISTANT1_SPEC.md` (the assistant), `AI_PROVIDERS_SPEC.md` (models, budgets).

## The idea

Nobody wants to write infrastructure code any more; people want to say what they need, by text or by
voice, and have it done. Generating a playbook is a commodity: any model writes Ansible or bash. What no
model and no tool gives is **certainty about what will happen**.

script.sh is the **translator between a person and the tools that change servers** - Ansible, Terraform,
Docker, bash, cloud APIs. It does not replace them; it wraps them. A person asks; the platform turns the
request into typed, checked steps, **shows and explains** exactly what will change - in words, as a plan
per server, as a graph of steps, as charts - gets a person's approval, applies it, and reports every step.

### The promise

> **What happens is exactly what the plan shows. If anything goes wrong, it stops, rolls back, and says
> precisely which step failed and why.**

"Always succeeds" cannot be promised honestly (disks fill, networks fail, mirrors go down). Transactional
behaviour can: pre-flight checks, a plan, application step by step with a check after each, an automatic
rollback on failure, and a canary before the fleet.

### Why a model plus Ansible cannot replace it

| What we hold | Why a model plus a raw tool lacks it |
|---|---|
| A **closed, typed set of steps** whose effects are known | `shell`, Jinja and thousands of modules make a playbook's effect undecidable before it runs |
| The **gate**: every step checked (schema, allowlist, bashlex, shellcheck, policies) | Linting checks style, not safety |
| **Agents propose, never act**: bounds, approval, signing, audit | An agent with SSH or a control node can do anything, and nobody records who allowed it |
| **Per-server plan, per-step report, drift, rollback** in one loop | Apply and forget |
| **Data across the whole fleet**: real outcomes of each step on each OS | A model has never seen it; it grows with every user (a network effect) |

## Principles

| # | Principle |
|---|---|
| **P1** | **The gate is the only authority.** No agent, specialist, integration, voice command or tool output widens what a person could do themselves. |
| **P2** | **Explain before acting.** Every change is shown before approval: a plain-language summary, the plan per server (diffs of files, package versions, service states), the graph of steps, the risk, the cost. People approve consequences, not code. |
| **P3** | **Voice may ask, never approve.** Approval is a click after the plan was shown, never a spoken word. |
| **P4** | **Wrap, do not replace.** Ansible, Terraform, Docker Compose and cloud-init are engines; we are the cockpit. Existing playbooks and roles are imported, not rewritten. |
| **P5** | **An integration is a set of capabilities.** Every integration's actions run through the gate, the caps, the audit and the budget, so the assistant can use it the moment it exists. Connection tokens are sealed like provider keys (`AI_PROVIDERS_SPEC.md` AP3), each connection with its own rights and audit. |
| **P6** | **Fleet data from day one.** Anonymised outcomes of steps (module, OS, version, result, duration) are recorded now, even before they are shown. |
| **P7** | **The machine's agent stays open source**, so anyone can read what runs on their servers. |

## Next, as the owner ordered it (2026-11-21)

The phases below stay the map; this is the order of work from here. Phase 1 is done (the chat, cards,
navigation with spotlight, voice). Each line gets its own spec.

| # | Item | Phase items it covers | Why for developers and vibe coders |
|---|---|---|---|
| N1 | **Plan per server** - `SERVER_PLAN_SPEC.md` | 2.2 | See on each machine what will change before approving |
| N2 | **"Why is my site down?"** - a read-only diagnostic job (service status, recent logs, disk, memory, listening ports, certificate expiry) on the plan's read-only machinery; the assistant explains it and proposes a fix as a change request | 7.3 | The first answer is on screen in seconds, not after an SSH session |
| N3 | **"Deploy my repository"** - from a GitHub URL the assistant detects the stack (Dockerfile, Node / Next.js, Python, Go) and proposes a playbook: runtime, build, a systemd or Docker service, Caddy with HTTPS; later "update my-shop" redeploys | 7.1, 7.2, 4.3 | From vibe-coded app to production in one sentence |
| N3a | **Domain and HTTPS** inside N3: the DNS record to add, a check that it already points at the server, the certificate, and a drift check that warns before it expires | 6.4 | The most common "it does not open / not secure" pain |
| N3b | **`.env` import** inside N3: drop the file in; the playbook gets `${NAME}` placeholders, the values are sealed and delivered only to the machine at run time, never to a model | P1, 3.4 | No hand-made secret files on servers; the assistant never sees keys |
| N4 | **Service logs in the UI** - a live tail per service, with "ask the assistant about this error" | 7.3 | Logs without SSH |
| N5 | **Weekly digest** - what changed, where drift appeared, vulnerabilities, expiring certificates | 7.6 | One email instead of watching dashboards |
| N6 | **Recipes with a form** - "Postgres with daily S3 backups and a restore check", "Node / Next + HTTPS", "Redis", "SSH keys only + fail2ban": three fields, a checked playbook | 7.1 | Known-good setups without writing steps |
| N7 | **`scriptsh up`** - run a playbook locally in a container before production | 5.1 | Catch a broken step on the laptop |
| N8 | **GitHub Action** - a pull request that changes a playbook gets the plan per server as a comment; merging applies it | 6.3 | Servers change only through review, like code |
| N9 | **Approval from the phone** (Telegram, then Slack) - deferred by the owner | 6.1 | |

### Direction: a connector to the host

N2 is the first step of a wider direction the owner named: script.sh as **the one client and connector to a
person's hosts**, which helps solve any problem on them, not only configuration. After N2:

| # | Item |
|---|---|
| H1 | **Metrics** collected by the agent (CPU, memory, disk, network, per-service), charts in the UI and in the chat, alerts that open a triage chat (7.3) |
| H2 | **Cloud metrics** through integrations (P5): AWS CloudWatch, Azure Monitor, GCP Cloud Monitoring |
| H3 | **Grafana and Prometheus** as sources: the assistant reads existing dashboards and series instead of asking for a second agent |
| H4 | **Listening ports in facts** - also the deferred "ports" of the server plan (`SERVER_PLAN_SPEC.md` Q5) |

## Order

Each phase ends usable on its own. Within a phase, order is the recommendation.

### Phase 1 - the assistant (in progress)

| # | Item |
|---|---|
| 1.1 | Assistant.1: the gate, chats over REST, the model gateway and the free allowance, `app.assistant` with the supervisor and specialists (navigator, playbooks, fleet, insights) - `ASSISTANT1_SPEC.md` 5a-5d |
| 1.2 | Assistant.2: a **chat-first UI for the whole platform**, like Claude's: a list of chats, continue or start a new one, cards, navigation, live answers |

### Phase 2 - "what you see is what happens"

| # | Item |
|---|---|
| 2.1 | **Voice input**: a microphone in the chat, transcription through the workspace's provider or the platform (same allowance and budgets); P3 holds |
| 2.2 | **Plan per server**, like `terraform plan` for configuration: from the drift check, a diff per step and per machine (file contents, package versions, service states, users, ports) |
| 2.3 | **Transactional apply**: pre-flight checks (disk, reachability, package availability, OS), step-by-step application with a check after each, **automatic rollback** on failure, **canary** (one machine, then the rest; stop on the first failure) |
| 2.4 | **Visual explanation**: the graph of steps (order, handlers, what depends on what), the plan as a readable diff, rollout progress across the fleet, run timelines and outcome charts, the cost of each assistant turn |

### Phase 3 - trust and the first minute

| # | Item |
|---|---|
| 3.1 | **One-minute onboarding**: one command connects a server; the platform scans it and shows what is there (services, open ports, vulnerabilities, expiring certificates) before anything is asked |
| 3.2 | **Effect policies**: every module declares what it touches (paths, packages, ports, users, services); a version's effect set is computed statically and checked against workspace invariants ("nothing writes `/etc/sudoers`", "no port opened to the world", "production only from these playbooks"). Impossible for Ansible with `shell` and Jinja |
| 3.3 | **`raw_shell` and `command` under policy**: forbid, or require two approvers, and mark them plainly in the UI - they are the hole in the guarantee |
| 3.4 | **Secrets**: Vault, 1Password, Doppler, Bitwarden, AWS Secrets Manager; values resolved on the machine, never seen by a model |
| 3.5 | **Prompt-injection red team** as a standing test suite against our own assistant |

### Phase 4 - wrap the engines

| # | Item |
|---|---|
| 4.1 | **Ansible import**: upload a playbook or role, or point at a repository; the platform explains it in plain words, translates what it can into typed steps, wraps the rest, and runs it through the gate |
| 4.2 | **Terraform wrapper**: read state and plan, explain them, show the plan as a diff and a graph, take the machines it creates into the fleet (inventory from state), apply through approval |
| 4.3 | **Docker Compose**: bring a stack up on a machine as a checked, explained change |
| 4.4 | Export stays: Bash, Dockerfile, cloud-init and Ansible from one version (built) |

### Phase 5 - test before production

| # | Item |
|---|---|
| 5.1 | **Container twin** (free, seconds): a container with the machine's OS and systemd, the version applied, the per-step report shown. Catches wrong packages, broken configs, services that do not start; not the kernel, sysctl or networking |
| 5.2 | **Ephemeral VM in the user's own cloud** (honest, cheap, paid by the user): through the Hetzner or DigitalOcean integration, a server with the same OS is created, the version applied, the report shown, the server deleted, with a hard deletion timer so a forgotten VM costs nothing |
| 5.3 | **The assistant tests itself**: it runs its proposal on a twin, reads the report, fixes it, and proposes with evidence ("passed on a twin of web-1") |
| 5.4 | Later: a managed sandbox on microVMs (Firecracker-class) run by the platform |

### Phase 6 - integrations

Every integration follows P5. First five, chosen for small teams with VPSs:

| # | Integration | What it gives |
|---|---|---|
| 6.1 | **Telegram** (then Slack, Discord, Teams) | Notifications and **approval from the phone** with the plan shown; requests by text or voice in the messenger |
| 6.2 | **Hetzner, DigitalOcean** (then AWS, GCP, Vultr) | Test runs (5.2), "create a server for this", new machines joining the fleet |
| 6.3 | **GitHub, GitLab** | Versions exported to a repository, a pull request per change, a GitHub Action that checks steps with the gate, Ansible roles imported from a repository |
| 6.4 | **Cloudflare** | DNS records and certificates, which close the "website with SSL" recipe |
| 6.5 | **Uptime Kuma, Prometheus Alertmanager** (then Grafana, Sentry) | Alerts in; the assistant investigates and brings a ready fix (triage) |

Later: PagerDuty and Opsgenie (escalation), Linear and Jira (a change request linked to a ticket), S3,
R2 and B2 (backup recipes), Okta and SAML (identity), external MCP servers as least-privilege tools of
the assistant.

### Phase 7 - closing the loop

| # | Item |
|---|---|
| 7.1 | **Recipes by goal**, not by tool: "website with SSL", "Postgres backups to S3", "lock the server down with a firewall", each with real outcome statistics from the fleet |
| 7.2 | **"Give me a server for X"**: create the VPS, connect it, configure it, verify it, in one request |
| 7.3 | **Triage** (`ASSISTANT_SPEC.md` S17, moved up): on a failed run, drift or an alert, the assistant opens a chat with the findings and a proposed fix |
| 7.4 | **Adopting existing servers**: the machine's real state turned into typed steps; a manual change over SSH becomes a proposal to revert it or adopt it |
| 7.5 | **Provenance**: a machine attests which version (by hash) is applied, who approved it and when; an append-only public log of changes |
| 7.6 | **Fleet knowledge in use**: outcome statistics feed the gate, generation and the catalogue ("applied on 3 400 servers, 99.7 % succeeded") |

## Out of scope for now

Windows, Kubernetes, network devices, mobile apps (the web chat and messengers come first), pricing beyond
the free allowance and bring-your-own-key.
