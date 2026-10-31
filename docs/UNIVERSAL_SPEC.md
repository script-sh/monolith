# Universal playbooks — one version, every supported Linux

**Written:** 2026-11-01. **Status: built** 2026-11-01 (migration `c4f1e8a2d7b3`, compiler v8; the frontend and CLI follow). **Governs:** the "universal playbook" item the owner put
after the agent (`script-sh/cli` `docs/CLI_SPEC.md` phase 2). **Builds on:** `DESIGN.md` (the IR, the
compiler), `PIPELINE_SPEC.md`, `MODULES_SPEC.md`, `COMPILE_TARGETS_SPEC.md`, `ANSIBLE_TARGET_SPEC.md`,
`DRIFT_SPEC.md`, `VULNERABILITIES_SPEC.md`, `CATALOG_SPEC.md`.

Today a version is compiled for **one** OS (`os_target`: ubuntu, debian or alpine). A fleet that mixes
Debian and Alpine needs two playbooks with the same steps, kept in step by hand, and `scriptsh run`
over that fleet needs two inventories. Yet the steps are already OS-agnostic - that is the point of the
IR - and the compiler already knows how to express every module on every target. What is missing is a
version that says "these targets", and a script that picks its branch on the machine it lands on.

## Decisions

### The model

| # | Decision | Reason |
|---|---|---|
| **U1** | A version carries a **set of targets** (`targets`, non-empty, from `ubuntu`, `debian`, `alpine`), frozen at mint like `os_target` was. A one-element set is exactly today's version. A playbook's `default_targets` replaces `default_os_target` as the default for the next mint, and is **all targets** for a new playbook unless the request says otherwise | Universal is the common case and a single OS is its special case, not the other way round. One model means one compiler path, one gate, one fingerprint |
| **U2** | A set has **one canonical order** (`ubuntu, debian, alpine`, the enum's order) wherever it is stored, hashed or shown; duplicates are refused (`422`) | `[alpine, debian]` and `[debian, alpine]` are one version; the fingerprint (`version_fingerprint.py`) must not tell them apart |
| **U3** | The compiler works per **family**: `apt` (ubuntu, debian) and `apk` (alpine) - what `uses_apt` already decides. A target names a distribution; the family decides the commands | Detection, reports and analysis speak distributions; commands differ by family. Adding a family (RHEL's `dnf`) later is one backend, not a new model |
| **U4** | `package` gains an optional **`names: {apt?: str, apk?: str}`**: the package's name in that family when it differs from `name` (`build-essential` / `build-base`). Absent, `name` is used everywhere. Absent means `null`, which canonicalisation already drops from a mapping (`canonical_json.py`), so the hash of every existing package step is unchanged - pinned by a golden hash | Package names are the one real difference between distributions that a portable step cannot hide. Any non-null default would be materialised into the hash (`step_factory.py`) and re-hash every package step ever stored |

### The compiled script

| # | Decision | Reason |
|---|---|---|
| **U5** | Every script compiled from now on starts by **detecting the machine**: `ID`, then each word of `ID_LIKE`, from `/etc/os-release`, matched against the version's targets. No match stops at once, **before any step**: `script.sh: this machine is fedora; the playbook runs on ubuntu, debian, alpine` and exit 1 (reported like any failure, step 0). A match sets the family | An Alpine script run on Debian used to fail at its first `apk` with a confusing message, possibly after changing something. `ID_LIKE` lets Mint or Raspbian run as the Ubuntu or Debian they are built on |
| **U6** | A step whose body is the **same** in every family of the version is emitted once. A step whose body differs becomes `case "$_family" in apt) … ;; apk) … ;; esac` inside its subshell. A one-family version has no `case` at all | Most steps (`file`, `directory`, `template`, `line_in_file`, `sysctl`, `assert`, `download`, `command`, `raw_shell`) are already identical; only packages, services, users, groups and cron differ. The common case pays nothing |
| **U7** | A dispatching fragment is **self-contained**: it reads the family from a one-line function defined in the fragment's own prologue, not from a variable set elsewhere in the script | The Dockerfile target runs each step in its own `RUN` and Ansible in its own task (`COMPILE_TARGETS_SPEC.md`, `ANSIBLE_TARGET_SPEC.md`): a variable from the script's prologue would not exist there |
| **U8** | The package index refresh, the drift guards (`DRIFT_SPEC.md`), the run report and the `packages=` list (`VULNERABILITIES_SPEC.md`) dispatch the same way: each family's query in its branch | Every script-level function that mentions `apt`/`dpkg` or `apk` today |
| **U9** | `COMPILER_VERSION` goes up. Stored scripts are never rewritten: an old version serves its old bytes | `PIPELINE_SPEC.md`: stored bytes are what the signature, the ETag and every pinned link refer to |

### The gate

| # | Decision | Reason |
|---|---|---|
| **U10** | The gate checks a version **for each of its targets**: the per-target package-name rule, every family's fragment through bashlex and shellcheck, and the assembled script once. A finding names the step **and the target** (`steps.3 (alpine): …`) | A universal version is only as safe as its worst branch; a finding without the target is unreadable |
| **U11** | The workspace denylist (`POLICIES_SPEC.md`) is evaluated against **every** name a package step can install - `name` and each `names` value | A banned package must not slip in as the Alpine spelling |

### The API and the clients

| # | Decision | Reason |
|---|---|---|
| **U12** | Requests (create, mint, validate, generate, fork's target override) take **`targets`**. `os_target` is still accepted as the shorthand for `[os_target]`; both together is `422` | Every existing client keeps working; a new one says what it means |
| **U13** | Responses carry **`targets`** everywhere `os_target` appears (version, summary, playbook defaults, catalog item). `os_target` stays in responses, **deprecated**: the target when there is exactly one, `null` otherwise, removed once the frontend and CLI no longer read it | The frontend generates its types from `openapi.json`; a field that silently changed meaning would type-check and be wrong |
| **U14** | `GET /catalog?os_target=x` and the playbook listing filter keep their parameter and mean "**runs on** x" (x is in `targets`) | A person looking for "Alpine" wants every playbook that runs there, universal ones included |
| **U15** | Generation asks the model for steps that run on **all** requested targets, with `names` where a package differs; the fake generator and the prompt say so. Explain and analysis receive the target set | A generated universal playbook that only works on Ubuntu is the failure this feature exists to remove |
| **U16** | Frontend: the target picker becomes a multi-select defaulting to all ("Any Linux" when all are chosen); badges and the catalog show the set. CLI: the playbook file takes `targets` (or `os_target`), `ls` shows them | |

### Storage

| # | Decision | Reason |
|---|---|---|
| **U17** | Migration: `playbook_versions.targets text[] NOT NULL` and `playbooks.default_targets text[] NOT NULL`, backfilled from the `os_target` columns, each with a check that it is a non-empty subset in canonical order; the `os_target` columns become nullable and are kept in step (the one target, or null) until the deprecated response field goes | Reversible, and the old columns keep any reader that was missed working for a release |

## As built

- `Targets` (`domain/playbooks/value_objects/os_target.py`) is the canonical set; `OsTarget.family`
  decides `Family.APT` / `Family.APK`. The backends take a family; `subshell` emits one body when
  the families agree and an `if`/`elif` on `$(_scriptsh_family)` when they do not. The probe and
  the machine check read `/etc/os-release` with `awk` into a variable **before** wrapping it in
  quotes: `bashlex_view`'s quote tracking reads `"…$(awk '…"ID"…')…"` as a closed string and then
  misses a later heredoc (found by `test_a_quoted_heredoc_publishes_through_the_real_gate`).
  bashlex also refuses `||` inside `$( )`, hence `; true`.
- The Dockerfile's image is the version's first target; cloud-init installs `bash` when Alpine is a
  target; Ansible guards the apt refresh when both families are.
- The gate's package-name rule runs per target and names it; a `names` entry for a family no
  target uses is refused (`package_name_unused`). The denylist matches `names` values.
- Analysis keeps its `content_key` for one-target versions (the target alone, as before), so no
  existing judgement is orphaned.
- Verified on real images: one script with `build-essential`/`build-base` ran and checked clean on
  Ubuntu, Debian and Alpine; a Debian box against an Ubuntu+Alpine version stopped at step 0 with
  nothing written; Mint (`ID_LIKE=ubuntu debian`) ran a Debian-only version.
- Mutation-checked: the canonical order, the dispatch only for differing bodies, the denylist on
  `names`. The hash needs nothing: canonicalisation drops the null, and the golden hash pins it. Responses
  do need the serializer that leaves an absent `names` out, or every echoed package grows
  `names: null` (CI's `test_a_refinement_sends_the_draft_back_and_keeps_it` caught it).

## Out of scope

The RHEL family (`dnf`; Rocky, Alma, Fedora) - the next step, which U3 makes one backend and one image
in the shell tests. Steps that run only on some targets (`when: alpine`). Per-target `names` beyond
`package` (service and user names are the same across the three). macOS, Windows, BSD.

## Tests that must exist

- unit: the hash of a package payload without `names` is byte-for-byte what it was (a fixed hash
  from before the change); `[alpine, debian]` and `[debian, alpine]` fingerprint alike; a duplicate
  target is refused.
- unit: a one-family version compiles with no `case`; a two-family version dispatches only the steps
  whose bodies differ; a fragment of a dispatching step runs on its own.
- shell, real images: one universal version installs a package with a different Alpine name on
  Ubuntu, Debian and Alpine; a drift check of it on each is clean after a run; on an image that is
  none of its targets it stops before step 1 with the message and exit 1, changing nothing; a Debian
  derivative runs through `ID_LIKE`.
- gate: a finding in the Alpine branch only is refused and names `(alpine)`; a denylisted package
  under `names.apk` is refused.
- e2e: create with `targets`, with `os_target` alone, and with both (`422`); the response's
  `os_target` is the target or `null`; the catalog's `os_target=alpine` finds a universal playbook.
- Dockerfile and Ansible targets of a universal version pass their gates and dispatch per fragment.
