# Phase 2 — compile → gate → pull

**Status:** **BUILT, with §9's execution layer deferred.** Approved at round 5 before a line was
written. Five adversarial rounds, each confirming the previous round's
fixes and finding new ground: 14 blocking → 4 → 3 → 1 → 0. Round 5's nine advisories are applied below.

> **What code review round 1 changed.** Four blocking findings, all real, all verified here
> before acting. `shellcheck` never reached the runtime image, so the container would not have
> booted — it is now a runtime dependency rather than a dev one, which also makes CI, the tests
> and production run the one version `uv.lock` pins. A `# shellcheck disable=all` line inside a
> `raw_shell` body switched the gate off entirely while the stamp went on claiming it ran; the
> gate now refuses the directive. The compiler indented and re-split user text, which broke
> every heredoc and silently rewrote multi-line strings — and `str.splitlines()` splits on
> U+2028 and friends, which bash does not, so a quoted path could become two lines and act on
> something else. And `/pull` could still answer JSON: the guard was a decorator in the handler
> body rather than the route-class override §5.3 specifies, and unmatched paths like `/pull`
> itself fell through to the global handler. One advisory turned out to matter more than its
> label: a step that reads stdin eats the rest of a piped script and the run exits 0, so every
> subshell now gets `</dev/null`.
>
> **What the build changed in this document.** Three claims here were wrong and are corrected
> in place rather than left standing: `redirect_slashes=False` on the pull router does nothing
> (the parent router matches once the routes are included), `SUPPRESSED_CHECKS` is
> `("SC2154",)` from a measurement rather than empty pending one, and the ports here are ABCs
> because that is this repository's house style, not `Protocol`s. Everything else was
> implementable as written.
>
> **What *running* it changed, 2026-10-24.** The first multi-step publish attempted against the
> deployed stack was refused. Every version carrying a `context.env` key and more than one step
> was unpublishable: the per-step subshell that provides isolation makes shellcheck report
> SC2030/SC2031 on the assembly. Five spec rounds and three code reviews missed it because the
> integration helper built exactly one step. §4.5 now carries the second, assembly-scoped
> suppression list and the account of how the fixture hid the shape.
**Written:** 2026-10-12, from a decision interview recorded in §1.
**Governs:** `DESIGN.md` §4, §5.1, §5.2, §6, §8 and `FEATURES.md` Phase 2. §13 lists the documents
this spec amends — several of them say the opposite of what is decided here, and saying so is part
of the work.

This is the implementation contract for the half of Phase 2 that makes a stored version executable:
the compiler backends, the blocking deterministic gate, and `GET /pull`.

**AI generation is deliberately not specified here.** It is the last piece of Phase 2 and gets §12's
two paragraphs, no more. Everything below is reachable with hand-authored IR, which is what the HTTP
API already accepts — so this work ships, and is testable, with no model provider in the loop.

---

## 0. Why this order, and what is forbidden until it lands

`DESIGN.md` §5.2 states the precondition in bold, and it is the organising constraint of this
document:

> `/pull` may not ship before the blocking deterministic gate.

Today the chain *step → script → someone's machine* is severed: there is no compiler and no pull
endpoint, so a version minted under Phase 1 cannot be executed. The moment `/pull` exists, every
version ever minted becomes executable. §2 is how that is prevented structurally rather than by
remembering to be careful.

`raw_shell` carries the same shape in miniature. Its schema and storage shipped in Phase 1; what was
missing is the only thing that makes it safe, which is `shellcheck` blocking a publish.

---

## 1. Decisions register

Nineteen decisions taken in interview before drafting, four more taken in review. Each is binding;
changing one is a change to this document, not an implementation detail.

| # | Decision | Why |
|---|---|---|
| **D1** | A version is servable **only if a `compiled_scripts` row exists for it**. Versions minted before this work have no row and are never served | Structural, not disciplinary: there is no code path that serves bytes the gate did not produce |
| **D2** | No backfill. The owner republishes | There are no users yet, and a republish is one request. A second mechanism for a handful of rows is not worth its own failure modes |
| **D3** | The **presence of the row is the stamp**. No separate `gate_passed_at` column | Two facts about one thing can disagree. The row carries `compiler_version`, `gate_version` and `created_at`, which is everything a stamp would have said |
| **D4** | The compiled script is **stored at publish time**, not compiled per request | The gate then validates exactly the bytes that will be served, a pinned URL returns identical bytes forever, and an unauthenticated endpoint does no work beyond a primary-key read |
| **D5** | A stored script is **written once and never rewritten**. A compiler fix reaches new versions only | "Pinned" has to mean something. A CI job that references a version id must not find different content next quarter |
| **D6** | A dangerous compiled output is handled with the **existing kill switch**: `revoked_at` → `410` | The mechanism exists, is already understood, and is visible to the owner. Silent rewriting is not |
| **D7** | The **transition to `private` ships with `/pull`**, as `Visibility`'s own docstring anticipates. IP rules stay in Phase 3 | An owner must be able to close a playbook *before* its link starts working, not after |
| **D8** | `assert_can_pull(request_ctx, playbook)` exists now as the single policy function: `public` → serve, `private` → **404** | 404 rather than 403: a private playbook must not be confirmed to exist. It takes the request context from the start so the Phase 3 IP branch lands *inside* it without touching a call site |
| **D9** | Context merge: **`env` merges key by key**, the step's key winning; `cwd`, `run_as`, `umask` are replaced whole | `env` is a bag of independent facts; `cwd` is one fact. Anything else forces a user who wants one extra variable to restate all of them |
| **D10** | `shellcheck` blocks on **error, warning and info**, minus a named suppression list | *Amended in review.* As taken it said "error and warning", justified by SC2086 — but SC2086 is **info** severity, so the threshold excluded the exact class the decision existed to catch. See D20 |
| **D11** | `shellcheck` runs over **every step fragment and over the assembled script** | Per-fragment gives attribution — the failure names `steps.<index>` and the SC code, which is what P-3 asks for elsewhere. The assembly run catches what only exists at the seams |
| **D12** | A rejected publish **mints nothing**: 422, transaction rolled back, `current_version_id` unmoved | `playbook_versions` is a table of immutable, servable facts. Unservable rows in it would make `version_number` count failures |
| **D13** | The binary allowlist is a **frozen constant in the domain**, like `RESERVED_USERNAMES` | A gate verdict must be reproducible from the code that produced it. A database-backed list could narrow after a stamp was written, making the stamp a lie |
| **D14** | The allowlist starts **narrow**: service and diagnostic binaries only. Anything that can execute arbitrary code is permanently excluded. *Amended while drafting §4.3: `find` was removed from the list as taken, because `-exec` and `-delete` make it exactly the thing this decision excludes* | `command` must not become `raw_shell` with `shellcheck` bypassed |
| **D15** | Package names are checked **against the target's own rules** at the gate | The payload regex is a deliberate superset of Debian's and Alpine's. Without the per-target check the error surfaces on the user's machine as `Unable to locate package` |
| **D16** | `shellcheck` missing, crashing or timing out → **publish fails with 503** | A gate that can be bypassed by killing a subprocess is not a gate. Presence is also asserted at application startup |
| **D17** | Latest URL: `no-store`. Pinned URL: see **D25**, which amends this decision's `public, max-age=31536000, immutable` | A cached moving link is a user watching a fix fail to arrive with nothing to debug |
| **D18** | `/pull` is throttled per IP and **fails open** when Redis is down | Someone's deployment is downstream of this endpoint; our cache being unavailable is not their outage |
| **D19** | The script carries a risk banner. **ToS acceptance is Phase 3** | Acceptance needs a document, a screen and a column, none of which are the compiler |

### Taken in review round 1

| # | Decision | Why |
|---|---|---|
| **D20** | `shellcheck --severity=info`, with an explicit, versioned list of suppressed SC codes that is part of `gate_version` | D10's purpose was SC2086 and its neighbours, which live at `info`. Lowering the threshold and naming the exceptions keeps the purpose and bounds the noise; lowering it silently would have made `raw_shell` stricter with no record of by how much |
| **D21** | `directory` with `state: absent` emits `rmdir`. A non-empty directory fails the step and stops the run | Someone who wrote "this directory should not exist" did not write "delete whatever is inside it". Recursive deletion as root, down a path that arrived as JSON, is the category of mistake that gets a postmortem |
| **D22** | One `apt-get update` is emitted **above every step subshell**, exactly once, only when the version has an apt `package` step, and **its failure is not fatal** | Without it the script fails on a fresh host for a package that exists. Swallowing its failure is deliberate: a transient mirror error should not abort a run that would have succeeded from cache, and if the package genuinely is not there the very next `install` fails loudly. The consequence of "above everything" rather than "before the first package step": a `command` or `raw_shell` step that *adds an apt source* and precedes the first package step will not have its new source in the refreshed index. That is accepted — the alternative is an index refresh whose position depends on step contents, which is harder to reason about than a user re-running the script |
| **D23** | The gate **rejects** a version whose effective context sets `run_as` | `runuser` is absent on Alpine and `su -c` requires re-quoting the whole step body; getting that wrong yields a script that runs as the wrong user *without failing*. An explicit refusal is honest, a silent drop is not |

### Taken in review round 2

Both were raised as blocking because v2 left them as "open questions" while they changed normative
tables. Taken on my recommendation rather than deferred again; **both overturn part of an earlier
decision and are the two items to confirm or reverse.**

| # | Decision | Why |
|---|---|---|
| **D24** | The latest form is **opt-in per playbook**: a new `latest_link_enabled boolean NOT NULL DEFAULT false` on `playbooks`, set through the same PATCH as `visibility`. `/pull/{playbook_id}` answers 404 while it is false | `FEATURES.md:150-152` says "opt-in" and v2 made it unconditional, which would have turned **every playbook id ever issued** into a live pull URL on deploy day — including the uuid7 creation-time disclosure of §5.1, for owners who never asked for a moving link |
| **D25** | The pinned form is `Cache-Control: private, no-cache` with its `ETag`, **not** `public, max-age=31536000, immutable` (D17) | `public` licenses a shared cache to hand the script to *other* clients, so a playbook turned private keeps being served to strangers by an intermediary — against `CLAUDE.md:91-93`, "revoking access applies to every existing pull URL **immediately**". `no-cache` keeps the body revalidated rather than unstored, so a repeat fetch still costs one 304 and the kill switch still works on the next request. The content-reproducibility argument for `immutable` is untouched: the bytes never change, and the `ETag` is what proves it |

---

## 2. Data model

One new table and one new column.

```
compiled_scripts
  version_id        uuid        PRIMARY KEY  REFERENCES playbook_versions(id) ON DELETE CASCADE
  script            text        NOT NULL
  byte_size         integer     NOT NULL
  content_hash      char(64)    NOT NULL      -- sha256 of script, serves as the ETag
  compiler_version  integer     NOT NULL
  gate_version      text        NOT NULL
  created_at        timestamptz NOT NULL DEFAULT now()
```

**Write-once by construction.** The repository exposes `add()` and `get()` and no update. There is
no use case that rewrites a row, and D5 is the reason; a reviewer should treat the appearance of an
`UPDATE` against this table as a defect.

`gate_version` is a single string built from three named parts, each derivable from the code that
ran: the `shellcheck --version` output, the severity plus the suppression list of D20, and
`ALLOWLIST_VERSION` — a hand-bumped `Final` constant beside the frozen allowlist, bumped in the same
commit that changes the set. Without that last part D13's reproducibility claim has nothing to stand
on.

`ON DELETE CASCADE` follows the version. `byte_size` is stored rather than computed so a listing does
not read the blob.

**`playbooks.latest_link_enabled boolean NOT NULL DEFAULT false`** (D24). The default is what makes
the latest form opt-in; existing rows take it, so no playbook gains a live moving link by deploying
this.

**This table contradicts `DESIGN.md` §10 and `FEATURES.md` Phase 6, which place it in post-MVP, and
`DESIGN.md` §5.2, which says MVP compiles on the fly.** §13 schedules the amendment.

---

## 3. The compiler

### 3.1 Signature and purity

```python
COMPILER_VERSION: Final = 1

def compile_version(
    *,
    version_id: VersionId,
    version_number: int,
    os_target: OsTarget,
    version_context: StepContext,
    steps: Sequence[tuple[VersionStep, StepPayload]],
) -> str
```

**`VersionStep` does not carry a payload** — `version_step.py:22-24` holds `index`, `step_hash` and
`context`, deliberately, because the step is referenced by hash across an aggregate boundary. The
compiler is therefore handed the payloads explicitly, paired with their assembly rows. On the mint
path they already exist in memory: `assemble_steps` (`step_assembly.py`) returns the canonical
documents beside the `VersionStep`s, and §4.2's first check re-validates them into models, so the
gate hands the compiler exactly what it validated and the compiler never reads a repository.

The parameter is `version_context`, not `playbook_context`: `playbook.context` is the default for the
*next* mint and moves forward on `point_at` (`playbook.py:92-99`), so compiling an old version
against it would compile it against today's defaults.

**The output is a pure function of its arguments.** No wall clock, no environment, no database, no
randomness, no iteration over an unordered collection. Compiling the same version twice must produce
byte-identical output; §9 pins that with a golden case over sorted env keys rather than with a
same-process repeat, which cannot fail.

### 3.2 Quoting, which is a safety rule and not a style

**Every operand interpolated into the script is emitted through one function — `shlex.quote` —
producing a single-quoted literal.** That covers `path`, `cwd`, `owner`, `mode`, every `argv`
element and every package name.

**Three operands are not quoted, and each rests on a named validator rather than on quoting:**

| Operand | Why it is not quoted | What constrains it |
|---|---|---|
| the env **value** | must expand `${NAME}` on the target | §4.4's whole-value regex, and nothing else |
| the env **key** | `export KEY=` is not a quotable position | `context.py:16` — `^[A-Za-z_][A-Za-z0-9_]*$` |
| `umask` | `umask '022'` is legal but pointless | `context.py:29` — `^[0-7]{3,4}$` |

Any other unquoted interpolation is a defect. CP-7 is phrased against exactly this list.

This matters because the validators permit far more than a reader expects. `absolute_path`
(`_strings.py:35-53`) requires a leading `/`, no trailing slash and no empty, `.` or `..` segment —
and rejects nothing else, so `/tmp/x;id`, `/etc/$(id)`, `/etc/a b` and `/etc/*` are all storable
paths today. `reject_unencodable` (`_strings.py:13-21`) permits every C0 control byte other than NUL
in an `argv` element, so an emitted script can contain raw terminal escapes; the gate rejects those
too (§4.4).

`--` precedes the positional operand in the `package` and `directory` forms, so a quoted `-rf`
cannot be read as a file name. **`command` gets no `--`**: most allowlisted binaries (`ip`, `ss`,
`systemctl`) do not accept one, and `ip -- addr` simply fails. What protects `command` instead is
the allowlist on `argv[0]` plus `shlex.quote` on every element; flags to an allowlisted binary are
accepted by D14 and always were.

### 3.3 Per-module emission

`ubuntu` and `debian` select the apt backend; `alpine` selects apk. Three targets, two backends.
`<n>` and `<path>` below stand for the `shlex.quote`d operand.

| Module | apt | apk |
|---|---|---|
| `package` present | `if ! dpkg-query -W -f='${db:Status-Status}' -- <n> 2>/dev/null \| grep -qx installed; then DEBIAN_FRONTEND=noninteractive apt-get install -y -- <n>; fi` | `if ! apk info -e -- <n> \| grep -q .; then apk add -- <n>; fi` |
| `package` absent | `if dpkg-query -W -f='${db:Status-Status}' -- <n> 2>/dev/null \| grep -qx installed; then DEBIAN_FRONTEND=noninteractive apt-get remove -y -- <n>; fi` | `if apk info -e -- <n> \| grep -q .; then apk del -- <n>; fi` |
| `directory` present | `install -d -m <mode> [-o <owner>] -- <path>` | same |
| `directory` absent | `if [ -d <path> ]; then rmdir -- <path>; fi` | same |
| `command` | the quoted argv | same |
| `raw_shell` | the stored script, verbatim | same |

**`dpkg -s` is not used, and `DESIGN.md` §8 is wrong to suggest it.** For a package removed but not
purged, `dpkg -s` exits **0** and reports `Status: deinstall ok config-files`. A guard built on it
skips the install for a package that is not installed, the step silently fails to achieve its desired
state, and the script exits 0 — the exact failure an idempotency guard exists to prevent.
`dpkg-query -W -f='${db:Status-Status}'` compared against `installed` is the state query that is
actually true. §13 schedules the `DESIGN.md` amendment.

**`apk info -e` is matched on output, not on exit code.** Its exit status has differed across
apk-tools versions; the output is empty when the package is absent and the name when it is present,
which is stable. §9's BATS layer is what keeps this honest, because no amount of reading settles it.

**The `if` form, never `&&` or `||`.** A trailing `guard && action` returns non-zero whenever the
guard is false, and under `set -e` that aborts the run on the *happy* path — the most likely way to
write an idempotency guard that kills the script.

Two prose claims the earlier draft made and this table falsifies, now stated correctly: `directory
present` has no guard, because `install -d` is idempotent by itself; and `--` appears before
positional operands, not before every occurrence of a name.

**The package index.** When the version contains at least one apt `package` step, **exactly one**
line is emitted — above every step subshell, not inside one, so a later `cd` or `umask` cannot
affect it and it runs once however many package steps follow (D22):

```bash
DEBIAN_FRONTEND=noninteractive apt-get update || echo 'script.sh: package index not refreshed' >&2
```

The `|| echo` is what keeps a transient mirror failure from aborting the run under `set -e`. apk
needs no equivalent: `apk add` fetches its index when it is missing.

### 3.4 The context prologue

The effective context for a step is D9's merge: `{**version.env, **step.env}` for `env`, and the
step's value when set, otherwise the version's, for each scalar. The prologue emits only what is set,
in this fixed order, with **env keys sorted** — a dict's insertion order is not a property anyone
declared, and determinism must not rest on it:

```bash
umask <umask>
cd -- <cwd>
export <KEY>="<value>"
```

Note what D9 cannot express: `context.py:48-49` normalises an empty mapping to `None`, so there is no
spelling of "run this step with *none* of the version's env". Key-by-key merge makes inherited
variables unremovable. That is accepted for Phase 2 and recorded here rather than discovered later.

**`${NAME}` under `set -u`.** An unresolved placeholder aborts the script with `NAME: unbound
variable`. That is the safe behaviour — better than running a deployment with an empty password — and
the banner says so, because otherwise it reads as a bug.

**`run_as` is not emitted** (D23). The gate rejects it.

### 3.5 Assembly

```bash
#!/usr/bin/env bash
set -euo pipefail

# script.sh — playbook version <version_number>
# version id: <version_id>
# target:     <os_target>
# compiler:   v<COMPILER_VERSION>
#
# Run at your own risk. This script was generated from a playbook and checked
# mechanically; nothing here has been reviewed for intent. Read it before running it.
# Secrets appear as ${NAME} and are resolved on this machine; an unset one stops
# the run rather than continuing with an empty value.

<apt-get update line, if any>

(
  <prologue for step 0>
  <body of step 0>
)

(
  <prologue for step 1>
  <body of step 1>
)
```

**One subshell per step, each with its own prologue** — `CLAUDE.md` requires the context to be
emitted as a per-step prologue, and a single wrapping subshell would collapse the layering D9
describes. Steps are emitted in `step_index` order, each in one subshell — the isolation boundary, not a
sandbox: a `cd` or an `export` inside one cannot leak into the next, which is all it claims. Under
`set -e` a failing subshell aborts the run, which is the intended fail-fast semantic.

**The header contains no timestamp**, so the output stays a pure function of its inputs; `created_at`
on the row records when it was built. The header interpolates only server-controlled values — the
version number, the version id, the enum-bound `os_target` and the compiler version. The playbook
title is deliberately absent; it is user text and has no business in a file that runs as root.

---

## 4. The gate

### 4.1 Where it runs — both call sites

The gate runs on **every path that mints a version**, and there are two. §9 has a row for each,
because this is the one place where shipping an ungated row is a single missed call away.

**`MintVersion.execute`** (`mint_version.py`): the checks and the compile run after
`assemble_steps` (`:45`, pre-lock, pure) and after the unchanged-fingerprint check (`:60-67`), under
the playbook lock taken at `:49`, before the writes at `:77-80` — and specifically **after
`PlaybookVersion.mint` at `:69-76`**, because the compiler's header needs the `version_id` and
`version_number` that call allocates (§3.1, §3.5). That call is in-memory, not a write, so the
window is unchanged. **The `compiled_scripts` INSERT is
issued after `versions.add` at `:78`**, inside the same transaction committed at `:81`.

**`CreatePlaybook.execute`** (`create_playbook.py:39-71`): mints version 1 of every playbook that
exists, and is **not** the same shape — it takes no playbook lock, has no fingerprint check, and
writes through `playbooks.add(playbook, version)` (`playbook_repository.py:37-52`). No lock is
needed because the row being created cannot be contended: nothing else can reference a playbook id
that has not been returned to anyone yet. The checks and the compile sit immediately before
`playbooks.add`; **the `compiled_scripts` INSERT is issued after it**, at `:70`, before the commit
at `:71`.

> **The write order is not interchangeable, and getting it wrong fails on the happy path.**
> `compiled_scripts.version_id` references `playbook_versions(id)` and is **not** deferrable — §2
> declares a plain FK, and the only deferred constraint in this schema is
> `playbooks.current_version_id` (`playbook_model.py:61-70`), deferred because that one reference
> is circular. `playbook_repository.add` exists precisely to make the order explicit; its docstring
> opens "The insert order is the whole point of this method existing" (`:38-45`). A compiled row
> added to the session before the version row is flushed raises `IntegrityError` on the next
> `flush()` — at `playbook_repository.py:47` on the create path, or earlier still at
> `create_playbook.py:69`, where `store_all` issues a `session.execute` that autoflushes
> (`step_repository.py:51-53`); on the mint path at `mint_version.py:77`. Either way it is every
> publish, not a rare race.

**The gate runs under the playbook lock, and that is a knowing departure from a convention this
file states out loud.** `mint_version.py:43-44` explains that canonicalisation happens before the
lock "because doing it under the lock would hold up every other writer for nothing" — and
`assemble_steps` is microseconds where the gate is up to two 5-second subprocess timeouts plus a
compile. The gate cannot simply be hoisted: when the command supplies no context, the effective
context comes from the locked read at `:57`, so the bytes being checked are not known until the
lock is held. The trade accepted here is that a publish may hold one playbook's row lock and one
pooled connection for the length of the gate; contention is per playbook and therefore per owner,
and the bound is the timeout, not an unbounded wait. If the pool ever becomes the constraint, the
fix is to hoist checks 1–4 for the case where the command carries its own context and re-confirm
under the lock — recorded here so that option is not rediscovered as a surprise.

On failure the transaction rolls back (D12). The two paths are asymmetric here and the difference is worth stating: in `MintVersion` nothing has
been inserted into `steps` when the gate runs — `store_all` is at `:77`, after the check — whereas
in `CreatePlaybook` `store_all` has already run at `:69`, so its CAS rows are removed by the
rollback rather than never written. Harmless either way, because a CAS row is content-addressed and
referenced by nobody; recorded so the difference is not read as an oversight.

### 4.2 Order of checks

Cheapest and most attributable first, so the user gets the most specific error available:

1. **Payload re-validation** — each stored payload against its module model. This is also what
   *produces* the `StepPayload` objects handed to the compiler (§3.1); the gate validates and the
   compiler consumes, with no second parse.
2. **Package names against the target** (§4.3).
3. **`command` allowlist** (§4.3).
4. **Context and text rules** (§4.4).
5. **Compile** (§3) — pure, cannot fail on well-formed input; an exception here is a bug, logged as
   one, answering 500.
6. **`bashlex` parse** of the assembled script.
7. **`shellcheck`** over every step fragment and over the assembly (§4.5).

Checks 1–4 and 6–7 all **collect** rather than stop at the first failure (§4.7).

### 4.3 The two per-target lists

**Package names.** The payload regex `^[a-z0-9][a-z0-9+._-]*$` (`modules.py:23`) is a superset. At
the gate:

- apt targets: `^[a-z0-9][a-z0-9+.-]+$` — at least two characters, no underscore.
- apk targets: the payload regex is already Alpine's rule.

**The `command` allowlist** (D13, D14) is a frozen set in `src/app/domain/steps/`, beside
`ALLOWLIST_VERSION`:

```
systemctl  service  sysctl  ldconfig  update-ca-certificates  ss  ip  hostname
```

> **`find` was on this list when the decision was taken and has been removed.** D14's stated purpose
> is that nothing able to execute arbitrary code reaches the list, and `find` executes arbitrary
> code: `find / -name x -exec sh -c '…' \;` is a shell, and `-delete` is an unbounded `rm`. If a real
> need appears it comes back with an argument denylist (`-exec`, `-execdir`, `-ok`, `-okdir`,
> `-delete`, `-fprintf`), which is a larger feature than a name check.

`sysctl` stays with its eyes open: `-w` writes kernel parameters and can degrade a host. It is config
rather than execution, it is the only way to express a routine hardening step, and the banner covers
it.

`argv[0]` must be a bare name on this list. **A slash in `argv[0]` is rejected before any matching
happens** — not normalised to a basename, because `/bin/systemctl` and `./systemctl` would then pass
a basename check while naming a binary we did not vet.

### 4.4 Context and text rules

**Env values.** The value is emitted inside double quotes, where four characters are dangerous: `$`,
`` ` ``, `\` and `"` itself. `clean_text` (`_strings.py:31-32`, delegating to `:24-28`) rejects none of them — it refuses NUL,
lone surrogates and control characters and nothing else — so `` `id` ``, `"; id; "` and a trailing
`\` are all storable today, and all three reach root. A rule phrased only about `$`, as the earlier
draft's was, does not even cover the backtick case, which contains no `$`.

The rule is therefore a **whole-value match**, not a search for bad substrings:

```
^(?:[^$`"\\]|\$\{[A-Za-z_][A-Za-z0-9_]*\})*$
```

— any character that is not one of the four, or a complete `${NAME}` placeholder whose name matches
what `context.py:52-57` already requires of env *keys*. Anything else is `context_value_invalid`.

**Other text.** An `argv` element may carry C0 control characters: `modules.py:83` calls only
`reject_unencodable`, so ESC and its neighbours survive and an emitted script can repaint the
terminal of whoever reads it before running it. The gate therefore rejects any control character
other than `\n` and `\t` in a compiled fragment. `raw_shell` needs no new rule — `modules.py:119`
already applies `reject_control_characters(..., allowed="\n\t")` to the script — but the fragment
rule covers it anyway, which costs nothing.

**`run_as`** set anywhere in the effective context → `context_not_supported` (D23).

### 4.5 Running `shellcheck`

One invocation over N temporary files — the per-step fragments — and one over the assembled script,
with `--shell=bash --severity=info --format=json1` and `SUPPRESSED_CHECKS` passed as `--exclude`. Two subprocesses, not 257: a per-step spawn over a 256-step version would make
publishing slow for no added signal.

A fragment is checked as `set -euo pipefail` plus the subshell, so the directives the real script runs
under are the ones the fragment is judged under.

**`SUPPRESSED_CHECKS = ("SC2154",)`, and the number comes from a measurement, not a guess.**
It is a `Final` tuple beside `ALLOWLIST_VERSION`, with its own `SUPPRESSIONS_VERSION`; both feed
`gate_version` (§2), so a change to either is visible in every row published afterwards. Every entry
needs one line of justification, and the bar for adding one is that the check fires on output *this
compiler is required to emit*.

**What was measured** (shellcheck 0.10.0, `--shell=bash`, the emitted forms of §3.3–§3.5):

| Input | Result |
|---|---|
| `export API_TOKEN="${API_TOKEN}"` in a prologue, plus the apt guard | **clean at `info`** — ShellCheck treats an all-caps name as an environment variable and does not raise SC2154 |
| a `raw_shell` body referencing `${DB_PASSWORD}` | **clean at `info`**, same reason |
| the same with **lowercase** names — `${db_password}` | **SC2154**, and at **`warning`**, not `info` |
| an unquoted expansion of an unknown value (`cp $1 …`) | **SC2086 at `info`**, confirming D20's premise: a `warning` floor would have missed it |
| **two steps and one `context.env` key**, assembled | **SC2030 + SC2031** — added 2026-10-24, after the build; see below |

So the collision this section was written to catch is real but narrower than feared: it bites only
**lowercase** placeholder names, which `context.py:16`'s `^[A-Za-z_][A-Za-z0-9_]*$` permits. A
playbook whose secret is `${db_password}` would be unpublishable while `${DB_PASSWORD}` publishes —
a difference in case deciding whether a feature works, which is not a rule anyone could guess.

**SC2154 is therefore excluded, and the justification is that the runtime already provides what the
check provides, more loudly.** The platform's secrets model guarantees references to variables
assigned outside the script (`CLAUDE.md:76-78`), so SC2154 cannot tell a secret from a typo. The
typo case is not left unguarded: `set -euo pipefail` (§3.5) turns an unset variable into
`NAME: unbound variable` and stops the run, which is a better signal than a publish-time refusal
that would also block the legitimate case.

#### The assembly-scoped list, added after release

The measurement above was taken on **one** step, and so was every test that exercised it. That blind
spot shipped a defect: from the **second** step onward, a version carrying any `context.env` key was
unpublishable. `GET /api/v1/playbooks` would take it, the gate would answer `422 gate_failed`, and
the example `FRONTEND_INTEGRATION.md` §3 hands the client was one of the payloads it refused.

The cause is structural, not a corner case. §3.4 emits every step inside its own `( … )` so that one
step's `cd` or `export` cannot reach the next, which means the version's context is re-applied in
each of those subshells. Reading the assembled script, shellcheck sees `NODE_ENV` assigned in one
subshell and assigned again in another and reports that the change will be lost — **the isolation
this compiler exists to produce, reported as a defect in it.** Measured on a four-step version with
two env keys: 15 findings, all SC2030/SC2031, identical on `ubuntu` and `alpine`, and every one of
them from the assembly rather than from a fragment.

**`_ASSEMBLY_SUPPRESSED = ("SC2030", "SC2031")`, dropped from the assembly check only.** It is a
second list beside `SUPPRESSED_CHECKS`, sharing `SUPPRESSIONS_VERSION` (now `2`) and named separately
in `gate_version`, so a stored row still says exactly what it was judged against.

The scoping is the whole point and is not cosmetic. `SUPPRESSED_CHECKS` is passed to the binary as
`--exclude`, which would switch these codes off everywhere, including inside a `raw_shell` body where
a subshell really can swallow an assignment the author meant to keep. `_ASSEMBLY_SUPPRESSED` is
therefore applied to **findings**, after the check, and only where `label == _ASSEMBLY`. Row 33 of §9
is the pin that keeps the two apart.

What this says about the earlier process: five spec rounds and three code reviews passed over it
because the integration helper hard-coded a single step, and the one test aimed at `context.env`
passed an empty context on purpose. No reviewer was wrong about the code in front of them; the
fixture could not express the failing shape. The helper now takes a list.

Two corrections this measurement forces on earlier text: SC2086 is `info` as D20 assumed, and
SC2154 is `warning`, not `info` as round 3's review supposed — so even D10's original "error and
warning" floor would have blocked lowercase secrets.

**CI must have the same binary, or none of this is checked.** The only merge gate runs
`uv run pytest` on a bare runner (`.github/workflows/ci.yml:32-33`) and `tests/conftest.py:67-82`
starts Postgres and Redis containers only — never the API image, which is the sole place §4.6 puts
`shellcheck`. Rows 14 and 27 and the measurement above would therefore run against whatever the
host happens to have, or nothing, and version skew between that and the pinned binary is exactly
the "every version with a secret becomes unpublishable in production" failure this section warns
about. CI gets it as a pinned dev dependency — `shellcheck-py==0.10.0.1`, which bundles the 0.10.0
binary — so `uv run shellcheck` works on a bare runner and the version is locked in `uv.lock`
alongside everything else. The Dockerfile fetches the same upstream **0.10.0** for the runtime
image (§4.6), which is what keeps CI and production on one version; a bump changes both in the same
commit. Its absence **fails the run** rather than skipping the rows. The same applies to §9's BATS layer, which needs Docker images
CI does not provide today.

**The fragments are written under `/tmp` and deleted on exit.** The API container runs with a
read-only root filesystem and `/tmp` as its only writable mount, a 16 MiB tmpfs
(`docker-compose.yml:98-101`, `DESIGN.md:741-743`). An adapter that writes beside the working
directory gets `EROFS` in production and, by D16, turns every publish into a permanent 503 while
passing every local test. The 1 MiB request cap bounds one publish's fragments far below the tmpfs
size.

Findings map to `steps.<index>` by which fragment file reported them. Findings from the assembly run
that fall inside a step's line range are attributed to that step; the rest are reported without a
field.

**Failure is failure** (D16): a missing binary, a non-zero exit that is not a finding, a crash, or a
timeout (5 seconds) answers `503 gate_unavailable` and mints nothing. Startup asserts
`shellcheck --version` succeeds, from `presentation/api/lifespan.py` — it is an awaitable port call,
and `bootstrap.py` is synchronous.

### 4.6 How the binary gets into the image, and why it is pinned

The runtime stage is `python:3.14-slim` and installs exactly one package, `libpq5`
(`Dockerfile:23-24`). **`shellcheck` is not there and is not a Python dependency** — `pyproject.toml`
lists `bashlex`, a library, and nothing else relevant.

It is added to the runtime stage as its own instruction, before the `RUN`, and unpacked into
`/usr/local/bin` while still root (the image drops to `USER 10001:10001` at `Dockerfile:35`):

- the release tarball is fetched and verified against a **pinned sha256**;
- `xz-utils` is needed to unpack `.tar.xz` and is not present in `python:*-slim`, so either install it
  in the builder stage and copy the single binary across, or fetch the `.tar.gz`;
- if `ADD --checksum` is used rather than a `RUN` with `sha256sum -c`, the Dockerfile needs a
  `# syntax=docker/dockerfile:1` line, which it does not currently have;
- the published asset is `linux.x86_64`; an arm64 developer machine needs the matching asset, so the
  architecture is selected rather than hardcoded.

**The pin is not ceremony.** The Dockerfile already pins both base images by digest, so an unpinned
gate binary would be the one floating input in an otherwise reproducible build; `gate_version` records
the version in every row and is worth nothing if it can change without a commit; and two builds of one
commit must not disagree about whether a script publishes. The Debian package is rejected for that
last reason. Upgrading `shellcheck` is a deliberate act: a new checksum, a new `gate_version` for
everything published afterwards, and no effect on what is already stored (D5).

### 4.7 Error contract

The gate **collects** findings and answers with one error: fixing six steps one round trip at a time
is the shape of complaint `BACKEND_ISSUES.md` P-3 (`:445`) makes about not naming the offending
step. B-07 is closed (`:296`) and was about a field pointer, so it is not cited as live.

The top-level code is `gate_failed`, status **422**. It borrows the `fields` shape of
`ConflictingFieldsError` (`core/errors/base.py:39-50`) but **subclasses `ValidationError`**, which
is what makes it a 422: `ConflictingFieldsError` is a `ConflictError`, and `_status_for` returns the
first `isinstance` match — the same trap this section spells out for `GoneError` below. Each finding is one entry in `fields[]`:

| `fields[].code` | `fields[].field` | Meaning |
|---|---|---|
| `command_not_allowed` | `steps.<i>.argv.0` | binary absent from the allowlist, or contains a slash |
| `package_name_invalid` | `steps.<i>.name` | name is not valid for this `os_target` |
| `package_name_differs` | `steps.<i>.name` | a package to install is known under another name (or not at all) in a target's family and `names` does not give it; a curated table, not an index lookup |
| `assert_command_unavailable` | `steps.<i>.commands` | an `assert` requires a package manager (`apt-get`, `dpkg`, `apk`, …) that a target's family does not have, so the run could never pass there |
| `script_check_failed` | `steps.<i>.script` | shellcheck finding in a user script; message carries the SC code |
| `step_check_failed` | `steps.<i>` | a finding in a fragment *we* generated — a compiler defect, surfaced rather than hidden |
| `context_value_invalid` | `context.env.<KEY>` or `steps.<i>.context.env.<KEY>` | §4.4 |
| `context_not_supported` | `context.run_as` or `steps.<i>.context.run_as` | D23 |
| `compiled_script_invalid` | — | bashlex or shellcheck failed on the assembly |

`gate_unavailable` is separate: status **503**, no fields (§4.5).

**`/pull` does not use this envelope at all** — §5.3 explains why and what it returns instead. The
registered handlers are app-global (`handlers.py:118-122`) and `_handle_app_error` always answers
`JSONResponse` (`:63-71`), so a `GoneError` raised from the pull router would serve JSON into a
shell pipeline. The pull router therefore raises nothing that reaches them.

If a `GoneError` is nevertheless added for an owner-API caller, two things are required together:
an entry in `_STATUS_BY_ERROR` (`handlers.py:28-36` maps 404, 409, 422, 401, 403, 429 and 503, and
`_status_for` falls through to **500** at `:43`), and a base class that is **not** `NotFoundError` —
`_status_for` returns the first `isinstance` match in an ordered list, so a `GoneError` subclassing
`NotFoundError` would answer 404 even after being registered.

---

## 5. `GET /pull`

### 5.1 Placement and the two forms

Top-level and unversioned: `/pull/{id}`, not under `/api/v1`. The URL is embedded in other people's
deploy scripts forever, and `/api/v1/` in it would be a promise we do not intend to keep. The router
mounts in `presentation/api/v1/router.py`, where `health` already sits at the root.

**The path parameter is declared `id: str`, not `id: UUID`, and parsed inside the handler.** This is
load-bearing for §5.3, not a style choice: a `UUID`-typed parameter makes FastAPI raise
`RequestValidationError` *during parameter solving, before the handler body runs*, and
`_handle_request_validation` is registered app-globally (`handlers.py:120`) and answers
`JSONResponse` (`:77-92`). A copy-pasted link that lost one character would then pipe
`{"error":{…}}` into `bash`. With `id: str`, a malformed value never reaches the framework's
validator and answers the `#`-commented 404 like any other unresolvable id.

**The route is registered for the full method set and answers 405 itself.** Declaring
`methods=["GET", "HEAD"]` would do the opposite of what it looks like: `Route.handle` raises
`HTTPException(405)` whenever a declared method list does not match **and the route is mounted in
an app** — `starlette/routing.py:267-274`, where the `PlainTextResponse` branch is the
standalone-route `else` and is unreachable for a router included via `include_router`. That
exception lands in `_handle_http_exception` (`handlers.py:121`, `:95-106`) and comes back as JSON.
So the route is declared with `api_route(..., methods=[...])` covering GET, HEAD, POST, PUT, PATCH,
DELETE and OPTIONS, and the handler answers a `#`-commented 405 for anything but GET and HEAD.
Mounting `presentation/api/pull/` as a sub-`Starlette` app with its own `exception_handlers` is the
alternative; it closes the same hole at the cost of a second application object.

Together with the `str` path parameter, that closes the routing layer **for the methods it
enumerates**. Four things remain outside it, named here rather than papered over, none of them
reachable by a pipeline client:

| What | What it answers | Why it is accepted |
|---|---|---|
| a method token outside the seven — `TRACE`, `CONNECT`, a WebDAV verb | partial-matches (`starlette/routing.py:250-251`, `:686-692`) and raises, so **JSON** | requires deliberately sending a non-standard verb and piping the result to a shell |
| `BodySizeLimitMiddleware` | **JSON** 413 (`middleware/body_limit.py:9-15`) | needs a body over 1 MiB on a GET |
| `TrustedHostMiddleware` | plain-text 400 (`starlette/middleware/trustedhost.py:59`) | needs a forged `Host`; plain text, so the no-JSON rule survives |
| `CORSMiddleware` preflight | plain text 200/400 (`starlette/middleware/cors.py:148-150`) | an `OPTIONS` preflight from a browser, not from `curl`; plain text |

The middlewares are registered above the router (`bootstrap.py:30-31`, `:39-44`). The
sub-`Starlette`-app alternative closes the first row completely and is the upgrade path if a
categorical guarantee is ever wanted. **`redirect_slashes=False` on this router does nothing** - the parent
router does the matching once the routes are included - so the trailing slash is handled the
same way as every other near miss: a catch-all route for `/pull` and `/pull/{rest:path}`,
registered after the real one, answers the `#`-commented 404 itself. Without it Starlette
answers its own 404 through the global handler, which is JSON, and `curl …/pull | bash` is the
link a person truncates by accident.

**The seven method registrations carry `include_in_schema=False`.** `docs/openapi.json` is diffed
in CI (`.github/workflows/ci.yml:29-30`) and the frontend generates its types from it, so six
operations existing only to answer 405 would be contract noise; `/pull` is documented in
`FRONTEND_INTEGRATION.md` prose, which §13 already schedules.

`id` resolves **as a version first, then as a playbook**. They come from different tables and
different generators, so a collision is not a practical concern.

**The latest form is opt-in** (D24): `/pull/{playbook_id}` answers 404 unless that playbook's
`latest_link_enabled` is true, and the default is false. Without the flag, shipping `/pull` would
make every playbook id ever issued a live URL, which is not what `FEATURES.md:150-152` specifies and
not what an owner who only ever shared a pinned link agreed to.

The flag also bounds a disclosure the pinned form was designed to avoid. `VersionId` is uuid4
*because* "this is the public pull URL, so it must not leak its creation time and must not sit
predictably beside the ids issued around it" (`identifiers.py:33-34`), while `PlaybookId` is
**uuid7** (`:25`) and therefore time-ordered by construction. Turning the latest link on publishes
that playbook's creation time to anyone holding the link — which is now a choice its owner makes,
rather than a consequence of deploying.

### 5.2 Behaviour

```
client_ip = resolve_client_ip(request, trusted_proxy_hops)
throttle(client_ip)                                      # D18; see the None branch below
resolve the id:
  as a version_id                  → that version
  as a playbook_id                 → 404 unless latest_link_enabled, else its current version
load the version — WITHOUT the soft-delete filter
  not found                        → 404
  version.revoked_at is not null   → 410
  assert_can_pull(request_ctx, playbook):
      public  → allow
      private → 404
  compiled_scripts row missing     → 409
  If-None-Match matches content_hash → 304     # only here, never earlier
  → 200, the stored script, verbatim
```

**The 304 branch sits last on purpose.** D25's whole value is that a revalidation re-checks
authorisation; comparing the `ETag` first — the natural "cheapest first" instinct — would hand a
cached client a 304 forever for a version that has since been revoked or turned private, silently
undoing both D25 and `CLAUDE.md:91-93`.

**Revocation is evaluated before anything that could answer 404, and the version is loaded without
the soft-delete filter.** This is not a preference: `CLAUDE.md:109-111` and `DESIGN.md:695-700` both
state that deleting a playbook revokes every version *so that `/pull` answers 410*, and
`DeletePlaybook` (`edit_playbook.py:80-83`) performs `soft_delete` and `revoke_all_versions`
together. Filtering soft-deleted playbooks first — as the earlier draft did, and as
`playbook_repository.get/lock` do for the owner API — makes the documented 410 unreachable for the
commonest cause of revocation. A dedicated loader is required for this path.

**A revoked private version answers 410, which confirms it exists.** That is a deliberate consequence
of putting revocation first, and it narrows D8's "a private playbook must not be confirmed to exist"
to *a live* private playbook. Recorded here because the alternative ordering breaks a documented
invariant, and an unrecorded leak is worse than an argued one.

**When `resolve_client_ip` returns `None`**, its docstring (`client_ip.py:21-24`) instructs callers to
fail closed. `/pull` does not: it skips throttling and logs a warning. A misconfigured
`TRUSTED_PROXY_HOPS` makes that function return `None` for *every* request, and failing closed would
take the whole endpoint down for everyone's deployments to protect a rate limit.

This is not a new departure: `AuthThrottle` already does exactly this on the paths where an address
is not required (`auth_throttle.py:107-117`, `:158-181`), and the pull throttle is modelled on it —
same Redis, same shape, its own limits, living at
`application/playbooks/services/pull_throttle.py`.

### 5.3 Responses

| Header | Pinned (`version_id`) | Latest (`playbook_id`) |
|---|---|---|
| `Content-Type` | `text/x-shellscript; charset=utf-8` | same |
| `Cache-Control` | `private, no-cache` (D25) | `no-store` |
| `ETag` | `"<content_hash>"` | `"<content_hash>"` |
| `X-Content-Type-Options` | `nosniff` | same |

**Why not `public, max-age=31536000, immutable`,** which is what D17 said. The bytes are immutable,
but *authorisation* is not: `public` lets a shared cache keep the script and serve it to other
clients, so a playbook switched to private goes on being served by an intermediary — against
`CLAUDE.md:91-93`, "revoking access applies to every existing pull URL **immediately**", and against
D8. `private, no-cache` keeps the body storable by the one client that fetched it but forces
revalidation, so the next request sees the 410 or the 404 and a repeat fetch still costs only a 304.
A client that already ran the script was never recallable, and that is the only residue left.

`If-None-Match` is honoured on both and now does real work on the pinned form. The hash is also an
integrity value a careful caller may compare.

**Non-200 responses do not carry the JSON envelope, and the router must make that true itself.**
This endpoint's client is `curl … | bash`, and a JSON body piped into a shell is executed as a
script. The registered error handlers are app-global (`handlers.py:118-122`) and `_handle_app_error`
always returns `JSONResponse` (`:63-71`), so *raising* an `AppError` from the pull router would
produce exactly the thing this rule forbids — for 410, for the 429 from §5.2's throttle, and for any
unexpected exception via `_handle_unexpected` (`:109-115`).

The pull router therefore **returns `PlainTextResponse` directly** for every status it answers —
200, 304, 404, 405, 409, 410, 429 — with the 304 carrying no body, as h11 requires. An unexpected
exception is logged and answered as a `#`-commented 500.

**The guard is a `get_route_handler()` override on the pull route class, not a decorator on the
handler function.** Every router here uses `route_class=DishkaRoute`, and `DishkaRoute.__init__`
wraps the endpoint with `inject` (`dishka/integrations/fastapi.py:158-166`), so a handler decorator
sits *inside* that wrapper and never sees a container-resolution failure — which would then reach
`_handle_unexpected` as JSON. Overriding the route handler puts the guard outside both `inject` and
FastAPI's parameter solving. Request-scope providers are lazy (`core/di/providers.py:189-198`), so
a database or Redis outage already raises inside the handler body; what the override adds is
provider and wiring failure. Every error body is
`text/plain; charset=utf-8` with every line beginning with `#`, so a pipeline that ignores the
status code does nothing at all:

```
# script.sh: this version was revoked and is no longer served (410).
```

Emitting an executable error body — a shebang plus `exit 1` — was considered and rejected: an error
path is the last place to start executing content.

### 5.4 Visibility (D7)

`PATCH /api/v1/playbooks/{id}` accepts optional `visibility` and `latest_link_enabled` beside the
title, and both responses gain the two fields.

**The transition is its own conditional UPDATE, and `update()` keeps refusing to write
visibility.** The docstring at `playbook_repository.py:134-136` gives two reasons — nothing in that
slice changes it, *and* "a blanket UPDATE would let a stale in-memory value overwrite the column" —
and the second is live: `RenamePlaybook` reads with `get()` at `edit_playbook.py:41`, **without a
row lock**, and calls `update()` at `:47`. Teaching `update()` to write visibility would let a
rename issued concurrently with "make private" write back the visibility it read a moment earlier
and silently restore `public`, returning 200 both times. That is precisely the failure D7 exists to
prevent.

So the transition follows the shape of `revoke_all_versions` (`playbook_repository.py:150-162`): a
targeted `UPDATE … WHERE id = :id`, issued by its own repository method, never through `update()`.
Its signature takes each access column as an optional argument —
`set_access(playbook_id, *, visibility: Visibility | None, latest_link_enabled: bool | None)` — and
builds `.values()` from the arguments that are not `None`, so **a PATCH that omits a column never
writes it.** Writing both columns unconditionally from an entity loaded by an unlocked `get()` would
recreate the same lost-update hazard one level down, between two concurrent PATCHes. The docstring stays true and gains a pointer to the
new method.

Two further docstrings say the opposite of what ships and are rewritten in the same change:
`edit_playbook.py:24-26` ("The only mutable thing about a playbook") and `playbook_schemas.py:3-5`
("`visibility` appears nowhere in this file, on purpose … Exposing it now would hand the client a
switch that saves and does nothing").

### 5.5 Letting an owner see that a version is not servable

D2 makes republishing the remedy for a version with no compiled row, but nothing tells the owner there
is anything to remedy — a stranger's `curl` getting a 409 would be the discovery mechanism. Version
rows therefore gain `pullable: bool`, read from the presence of the compiled row.

**Which responses, precisely**, because the wire types are shared and the frontend generates from
`openapi.json`: `VersionSummaryResponse` and `VersionResponse` both gain the field, which means it
also appears as `PlaybookSummaryResponse.current_version` and `PlaybookResponse.current_version` —
on create, list, read and rename. That is the intended reading: "is the current version servable"
is exactly what an owner looking at a playbook wants to know.

It must not become a per-row query. The listing already joins for `step_count`
(`playbook_repository.py:78-132`, `projections.py` `VersionListing`,
`version_repository.list_for_playbook`); `pullable` is one more outer join to `compiled_scripts` in
the same statement.

The single-version paths have their own source, because they build a DTO from an in-memory entity
that knows nothing about compiled rows: `GetPlaybook` (`read_playbooks.py:88`) and `GetVersion`
(`:129`) read `compiled_scripts` by primary key — one row, one lookup — and the mint and create
paths pass `True` literally, since the gate has just written the row in the same transaction.

---

## 6. What changes in existing code

| File | Change |
|---|---|
| `application/playbooks/use_cases/mint_version.py` | gate + compile + store, inside the existing transaction |
| `application/playbooks/use_cases/create_playbook.py` | gate + compile before `playbooks.add`; the `compiled_scripts` INSERT **after** it, before the commit (§4.1) |
| `application/playbooks/use_cases/edit_playbook.py` | the visibility transition; its `:24-26` docstring |
| `application/playbooks/use_cases/read_playbooks.py` | `pullable` on the single-version read paths (`:88`, `:129`) |
| `infrastructure/.../models/playbook_model.py`, `mappers/playbook_mapper.py` | `latest_link_enabled`, both directions — the migration alone would fail the metadata-drift check |
| `application/common/policies/access_policy.py` | `assert_can_pull(request_ctx, playbook)` |
| `domain/playbooks/entities/playbook.py` | the transition method its own docstring promises |
| `infrastructure/.../playbook_repository.py` | a targeted access-columns UPDATE in the shape of `revoke_all_versions` — **`update()` keeps refusing visibility** (§5.4); plus a pull-path loader that does **not** filter soft-deleted playbooks |
| `application/playbooks/dto/playbook_dto.py`, `mappers/playbook_dto_mapper.py` | `visibility`, `latest_link_enabled`, `pullable` |
| `domain/playbooks/projections.py`, `infrastructure/.../version_repository.py` | `pullable` in the listing projection and its query, by outer join |
| new, application | `application/playbooks/services/pull_throttle.py`, modelled on `AuthThrottle` |
| `presentation/api/v1/routers/playbooks.py`, `versions.py` | `visibility` on PATCH; `pullable` on version responses |
| `presentation/api/v1/schemas/playbook_schemas.py` | the same, both directions |
| `presentation/api/errors/handlers.py`, `core/errors/base.py` | `GoneError` → 410; the aggregate `gate_failed` |
| `presentation/api/v1/router.py` | mount the pull router |
| `presentation/api/lifespan.py` | assert `shellcheck` at startup |
| `core/config/settings.py` | pull throttle limits |
| migration | `playbooks.latest_link_enabled`, default false (D24) |
| `Dockerfile` | the pinned `shellcheck` (§4.6) |
| migration + `models/` | `compiled_scripts` |
| new, domain | `domain/compiler/` (backends, assembly, `COMPILER_VERSION`), `domain/steps/allowlist.py` + `ALLOWLIST_VERSION` |
| new, application | `application/common/ports/script_checker.py`; `application/playbooks/services/gate.py` |
| new, infrastructure | `infrastructure/validation/shellcheck_adapter.py`; `infrastructure/.../compiled_script_repository.py` |
| new, presentation | `presentation/api/pull/` |
| `core/di/` | wire the port to the adapter |

**The subprocess goes through a port**, per `CLAUDE.md`'s rule that a new external dependency gets a
port in `application/common/ports/`, an adapter in `infrastructure/` and wiring in `core/di`:

```python
class ScriptCheckerPort(Protocol):
    async def check(self, fragments: Mapping[str, str]) -> Sequence[ScriptFinding]: ...
    async def version(self) -> str: ...
```

`fragments` is keyed by an opaque label — `steps.<index>` or `assembly` — and `ScriptFinding` carries
that label back with the SC code, severity, line and message. The adapter owns temporary files, argv
and parsing; the gate owns the verdict; the port is also what lets §9 test the gate without a binary.
`bashlex` stays inside the gate: a pure in-process parse has no process boundary to isolate.

---

## 7. Critical paths

| # | Invariant | Blast radius |
|---|---|---|
| CP-1 | No response from `/pull` is ever produced by compiling on the fly | A served script the gate never saw |
| CP-2 | A version with no `compiled_scripts` row is never served, **from either mint path** | Phase-1 versions, never checked, become executable |
| CP-3 | A `compiled_scripts` row is never updated | A pinned URL changes under a CI job |
| CP-4 | A failed gate mints nothing, in `MintVersion` and in `CreatePlaybook` alike | Unservable rows in an immutable table |
| CP-5 | `argv[0]` is a bare name on the allowlist, and a slash is refused before matching | `command` becomes arbitrary execution with `shellcheck` bypassed |
| CP-6 | No env value reaches the prologue containing `$`, `` ` ``, `"` or `\` outside a complete `${NAME}` | Command injection into every machine that runs the script |
| CP-7 | Every interpolated operand is single-quoted except the env key and the umask, which are regex-bound at the payload layer | The same, through a path or an argv element |
| CP-8 | Idempotency guards do not abort the run on the happy path, and are true state queries | A script that reports success having changed nothing |
| CP-9 | Revocation is evaluated before any 404 branch | A deleted playbook's versions answer 404, and the documented 410 is unreachable |
| CP-10 | Compilation is byte-deterministic, including env key order | D4 and D5 stop meaning anything |

---

## 8. Out of scope

AI generation (§12). The advisory LLM validator — `DESIGN.md` §6 describes it beside the deterministic
gate, but `FEATURES.md` places it in Phase 3, and Phase 3 is right: it is a feature with a provider
dependency, not a safety mechanism. IP allow/deny rules and `playbook_ip_rules`. ToS acceptance (D19).
Module library growth. Output targets other than Bash. Runtime OS auto-detection. A compiled-output
cache beyond the single stored artefact. `run_as` emission (D23).

---

## 9. Test plan

Few tests, each aimed at a way the code can be silently wrong, each pinned by a mutation that reds it
alone.

| # | Under test | Mutation that must red it |
|---|---|---|
| 1 | The header carries no generation time | emit a timestamp into the header |
| 2 | `absent` on a package that is **not** installed does not abort under `set -e` | emit the `&&` form instead of `if` |
| 3 | `present` on a removed-but-not-purged package still installs | use `dpkg -s` as the guard |
| 4 | `MintVersion`: a gate failure leaves no version row and does not move `current_version_id` | commit before the gate runs |
| 5 | `CreatePlaybook`: a gate failure leaves no playbook and no version | gate only `MintVersion` |
| 6 | `/pull` on a version with no compiled row answers 409 | fall back to compiling on the fly |
| 7 | The pull module does not import `domain.compiler`; with `compile_version` patched to raise, a 200 and a 409 both still answer | call the compiler in the handler |
| 8 | A version of a **deleted** playbook answers 410 | filter soft-deleted playbooks before checking revocation |
| 9 | A live private version answers 404, not 403 | return 403 |
| 10 | `argv[0] = "/bin/systemctl"` is refused although `systemctl` is allowed | match on the basename |
| 11 | Env values `` `id` ``, `"; id; "` and a trailing `\` are each refused; `${API_BASE}` is accepted | replace the whole-value regex with a `$`-only search |
| 12 | A path of `/tmp/x;id` emits as a single quoted operand | interpolate the path unquoted |
| 13 | A shellcheck finding in step 3 names `steps.3` | report findings without a field |
| 14 | shellcheck absent → 503 and no version minted | treat a missing binary as a pass |
| 15 | Per-step `env` merges with the version's; `cwd` replaces | replace `env` wholesale instead of merging |
| 16 | A publish reports every finding, not the first | return after the first |
| 17 | Package `my_pkg` is refused for `ubuntu`, accepted for `alpine` | use one rule for all targets |
| 18 | `run_as` in either context layer is refused | ignore the field |
| 19 | The stored row carries the running `compiler_version` and `gate_version` | patch `COMPILER_VERSION` and the `gate_version` builder to sentinels and assert both reach the row; the mutation is to write literals instead |
| 20 | A revoked version's 410 body is `text/plain` and every line starts with `#` | raise `GoneError` and let the global handler answer |
| 21 | A rename concurrent with "make private" does not restore `public` | write visibility through `update()` |
| 22 | `/pull/{playbook_id}` answers 404 while `latest_link_enabled` is false | serve the current version regardless of the flag |
| 23 | A version with no apt `package` step emits no `apt-get update`; one with three emits exactly one, above every subshell | emit it per package step |
| 24 | The latest form answers `no-store` and the pinned form `private, no-cache` | use the pinned headers for both |
| 25 | `GET /pull/not-a-uuid` answers `text/plain` with every line `#`-commented | declare the path parameter as `UUID` |
| 26 | A revoked version answers 410 to a request whose `If-None-Match` matches | compare the ETag before the revocation check |
| 27 | A version whose `context.env` holds `${API_TOKEN}` publishes, **and so does one using the lowercase `${db_password}`** — the case the §4.5 measurement found. **Runs against the real `shellcheck_adapter`, never the fake port** | empty `SUPPRESSED_CHECKS` → the lowercase half reds |
| 28 | The compiled row is written after the version row: a gate failure leaves neither, and a success leaves both | issue the `compiled_scripts` INSERT before `versions.add` / `playbooks.add` |
| 29 | A PATCH enabling `latest_link_enabled`, interleaved with one setting `visibility=private`, leaves **both** set | build `.values()` from the loaded entity rather than from the supplied arguments |
| 30 | A **POST** to a pull URL answers `text/plain` with every line `#`-commented. The method must be one of the seven the route declares; a `TRACE` would red a correct implementation, per §5.1's table | declare the route `methods=["GET", "HEAD"]` |
| 31 | A second pinned fetch carrying the matching `If-None-Match` answers 304 with an empty body | ignore `If-None-Match` and answer 200 with the script |
| 32 | **Two steps sharing one `context.env` key publish**, and the prologue really is emitted twice | drop the `_ASSEMBLY_SUPPRESSED` filter — the shape that shipped broken |
| 33 | A `raw_shell` body that loses an assignment to a `( … )` subshell is **still refused** | widen the filter to every label, i.e. what adding the codes to `--exclude` would do |

Rows 6 and 7 are deliberately distinct, and 7 needs a seam the spec must provide: `compile_version`
is a free function (§3.1) with nothing to spy on, so row 7 is written as an import assertion plus a
monkeypatched `compile_version` that raises — if the pull path answers correctly with the compiler
rigged to explode, it did not call it.

**Golden files.** One per module per target, asserted verbatim, because that text runs as root on
someone's machine. Plus one golden case for the prologue with at least two env keys supplied in
reverse-sorted order, whose mutation is "emit `env.items()` unsorted" — determinism cannot be pinned
by compiling twice in one process, where iteration order is stable.

> **Built 2026-10-24, after release — and the gap it closed was smaller than the one it found.**
> `tests/shell/test_compiled_scripts.py` runs compiled scripts on `ubuntu:24.04`, `debian:12-slim`
> and `alpine:3.22`. Every claim in §3.3–§3.5 held on execution, including the first `apk` forms
> anyone has run. What did not hold is a premise none of them states: **a fresh Alpine has no
> `bash`**, so the headline `curl … | bash` cannot run there at all. See *The Alpine precondition*
> below.

**Shell, on real images.** `DESIGN.md` §9 asked for BATS. The layer is **pytest driving `docker
exec`** instead, and that is a decision, not a shortcut: this repository has one test runner and
one CI invocation, a BATS file would still need Python to produce the script it tests, and what §9
actually requires — execute on the target, twice, and compare the end state — does not depend on
the assertion syntax. `DESIGN.md` §9 is amended to match.

Three properties of the harness carry the weight, and each is there because the obvious version
would have been wrong:

- **The script arrives on stdin**, as `curl … | bash` delivers it, never as a file. Only that
  arrangement lets a step that reads stdin swallow the rest of the script, so only that one tests
  the `</dev/null` on every subshell.
- **The oracle is not the guard.** "Is `nano` installed" is answered by `command -v nano`, not by
  `dpkg-query` or `apk info`. An oracle built on the guard's own query shares every mistake the
  guard can make.
- **The box is fresh where freshness is the claim.** Preinstalling a package runs `apt-get update`,
  so the harness wipes `/var/lib/apt/lists` afterwards. Without that, removing the script's own
  `apt-get update` line would not red anything — the first draft of this harness had exactly that
  hole, found before its first run by asking which mutation each row was meant to catch.

| # | Under test | Mutation that reds it |
|---|---|---|
| S1 | A second run on each target reaches the same state with exit 0, through both branches of both package guards | `guard && action` instead of `if`; dropping the `apt-get update` line |
| S2 | A package removed but not purged is installed again | guard on `dpkg -s` |
| S3 | A directory whose mode drifted is put back | guard `install -d` behind `[ -d … ] \|\|` |
| S4 | A step that reads stdin does not swallow the rest of the script | drop `</dev/null` |
| S5 | Neither `cd`, a variable, nor a step's own env override reaches the next step | `{ … }` instead of `( … )` |
| S6 | An unset `${NAME}` stops the run before the step body | `set -eo` without `-u` |
| S7 | A non-empty directory marked absent stops the run and keeps its contents (D21) | `rm -rf` instead of `rmdir` |

Nine compiler mutations were run against the layer. Seven red exactly the row named for them.
**Dropping the `apt-get update` line** also reds S2 — not over-coupling: S2 reinstalls a package on
a fresh box, and any install there needs the index. **Matching `apk info -e` on its exit code
instead of its output reds nothing**, and cannot here: on apk-tools 2.14.12 (Alpine 3.22) an absent
package exits 1 with empty output and a present one exits 0 printing its name, so the two forms are
indistinguishable on this image. §3.3's reason for preferring output — that the exit status "has
differed across apk-tools versions" — is itself still reading rather than measurement. The output
form costs nothing and is kept; the claim is named as unverified rather than counted as pinned, and
the first image with apk-tools 3 is where to check it.

It runs as its own CI job (`pytest -m shell`, `make test-shell`), parallel to the main check, so
it executes on every PR without adding its minutes to the one that gates the merge.

#### The Alpine precondition

| Fresh image | `bash` | `curl` |
|---|---|---|
| `alpine:3.22` | **no** | **no** |
| `ubuntu:24.04` | yes | no |
| `debian:12-slim` | yes | no |

The missing `curl` on the Debian family is a property of minimal *container* images; their cloud
and server images ship it. The missing `bash` on Alpine is a property of the **distribution** —
busybox `ash` is its shell by design, on servers as much as in containers. The compiler emits
`#!/usr/bin/env bash` for every target, and `raw_shell` is checked with `--shell=bash`, so an
author can rely on bashisms there.

The harness installs `bash` before an Alpine run and says so in the code, because the precondition
is the product's to state, not this layer's to hide. Three ways to close it, in rising cost:

1. **State it.** `FRONTEND_INTEGRATION.md` now says that an Alpine target needs `apk add bash
   curl` first, so the client can print that line above the command for an Alpine playbook.
   Nothing in the compiler changes.
2. **A different one-liner for Alpine**, along the lines of `apk add bash curl && curl … | bash`.
   The client can render it; the server does not care. It turns a precondition into part of the
   command, at the price of the command no longer being uniform across targets.
3. **Emit POSIX `sh` for Alpine.** The real fix and a large one: `raw_shell` would have to be
   checked under `--shell=sh` for that target, bash-only constructs the gate now accepts would have
   to be refused there, and the golden files double.

Option 1 is what this branch does. The choice between it and 2 is the customer's; 3 is a separate
piece of work.

---

## 10. Rollback

The migration adds one table and one column; `DROP TABLE compiled_scripts` and dropping
`playbooks.latest_link_enabled` reverse them. Dropping the column loses which playbooks had opted
in, and re-applying the migration defaults every one of them back to `false` — the fail-safe
direction, and the reason the default is what it is. Reverting the code reverts
`/pull` with it. The only one-way door is a published version: scripts written while the feature was
live stay in the table, and that is the intent.

A compiler change that turns out wrong is **not** rolled back by editing rows (D5) — it is rolled back
by bumping `COMPILER_VERSION` for new work and revoking the affected versions (D6).

---

## 11. Open questions

None of these changes a normative table; each is a confirmation. The two that *did* change one were
decided instead, as D24 and D25.

1. **D24 and D25 overturn part of earlier decisions** — the latest form becomes opt-in behind a new
   column, and the pinned form loses `public, max-age=31536000, immutable` in favour of
   `private, no-cache`. Both were taken on my recommendation to stop them blocking the spec. Confirm
   or reverse.
2. **Does an owner need to re-read the gate's findings** after the fact? The 422 carries them and
   nothing stores them; `pullable` (§5.5) tells them only that something is wrong.
3. **`SUPPRESSED_CHECKS` ships empty and is filled by the §4.5 measurement.** If that measurement
   shows the mandated `${NAME}` pattern tripping a check, the exclusion is a safety-relevant
   decision and should be confirmed rather than taken by whoever runs the measurement.
   **Now two lists, and the second was forced rather than chosen** — without it no multi-step
   playbook with an environment variable can be published at all. Confirm both, and in particular
   that `_ASSEMBLY_SUPPRESSED` stays scoped to the assembly instead of being folded into
   `--exclude`, which would read simpler and would silently weaken `raw_shell`.
4. **`find`'s removal from the allowlist** (§4.3) amended an approved decision. Confirm the removal,
   or confirm the argument denylist it would need to return.

---

## 12. AI generation — mentioned, not specified

**Answered by [`GENERATION_SPEC.md`](./GENERATION_SPEC.md).**

The generation endpoint turns `prompt + os_target` into an array of typed steps via Structured Outputs
and hands them to the pipeline this document specifies. It is deliberately last: the gate, the
compiler and `/pull` are what make a step array worth producing, and all three are testable with
hand-authored IR.

Its own spec will have to answer what this one does not: whether generation mints a version or returns
a draft for editing, the model, timeout, retry and token budget, what happens on a refusal, a partial
array or an unknown module, how all of that maps to the error codes the client already renders, and
whether a repeated prompt is idempotent. None of those questions touch the contract above — which is
the point of specifying the pipeline first.

---

## 13. Documents this spec amends

`DESIGN.md`, `FEATURES.md`, `FRONTEND_INTEGRATION.md` and `CLAUDE.md` all currently say the opposite
of something decided here, and `openapi.json` is regenerated. Each amendment lands in the same change
as the code, not afterwards. The last row is the one document this spec deliberately does **not**
amend.

| Document | Section | Amendment |
|---|---|---|
| `DESIGN.md` | §3 (data model) | Add `compiled_scripts`. `CLAUDE.md` names §3 the schema's source of truth, and CI tests the migration against model metadata |
| `DESIGN.md` | §5.2 | "For MVP, compile on the fly" → stored at publish (D4), with the reasoning |
| `DESIGN.md` | §8 | Replace the `dpkg -s` idiom with the `dpkg-query` state query (§3.3) |
| `DESIGN.md` | §10 | Move `compiled_scripts` out of post-MVP |
| `DESIGN.md` §7 / `FEATURES.md` Phase 3 | — | The `visibility` API surface, the private transition and `assert_can_pull` move into Phase 2 (D7, D8) |
| `FEATURES.md` | Phase 2 | "ToS acceptance + banner" → banner now, acceptance in Phase 3 (D19) |
| `FEATURES.md` | Phase 6 | `compiled_scripts` is no longer a post-MVP audit table |
| `FRONTEND_INTEGRATION.md` | endpoint list, §8 | `/pull` exists; the two URL forms and their cache semantics; `visibility` on PATCH; `pullable` on version rows; the 409 |
| `docs/openapi.json` | — | Regenerated; CI fails on drift |
| `CLAUDE.md` | `:99-101`, `:161-170` | "`assert_can_pull` … Phase 3, not built" and "the `visibility` column … has no API surface" both become false (D7, D8); so does "Not built: the compiler backends, the blocking deterministic validation gate, and `/pull`" |
| `FEATURES.md` | `:150-152` | Keep "opt-in" and say what opts in: `latest_link_enabled` (D24) |
| `BACKEND_ISSUES.md` | P-3 | **Not** marked answered. P-3 is about `StepPayloadTooLargeError` naming `steps` with no index, raised from `step_assembly.py:57` *before* the gate runs; §4.7 answers the same complaint only for gate findings. Closing it would hide a live client issue — the two-line index fix is a separate change |

## 14. Security gap S5 - bounded shellcheck (2026-11-27)

`ShellcheckAdapter.check` runs under a per-process `asyncio.Semaphore` of **2** slots; a check that waits
more than **10 s** for one raises `ScriptCheckerBusyError` (a `ScriptCheckerUnavailableError`), which the
gate turns into **`503 gate_busy`** - a refusal like `gate_unavailable`, never a pass, and nothing is
stored. The bound also bounds the scratch files in the 16 MiB `/tmp` (AV-6); an `OSError` writing them is
now `gate_unavailable` rather than a 500. The numbers are constants (`CHECK_SLOTS`, `CHECK_QUEUE_SECONDS`),
per API or worker process; the semaphore is capacity, not correctness state, so it may live in process
memory. Test: `test_shellcheck_slots.py`.
