# Module library — six new step modules

**Written:** 2026-10-30. **Status: built.** **Governs:** `FEATURES.md` "Module library expansion", `DESIGN.md` §4
(step modules). **Why now:** AI generation is next, and it emits typed steps, not Bash. Every
desired state the module set cannot express falls back to `raw_shell`, which is typed only as
"some text shellcheck accepted". The broader the vocabulary, the more of a generated playbook
is checked, deduplicated and idempotent by construction.

## 1. The modules

| Module | Payload | Present | Absent |
|---|---|---|---|
| `file` | `path`, `content`, `mode="0644"`, `owner?`, `state` | write when the bytes differ (temp file + `mv`), then apply mode and owner | remove the file; a directory there fails the step |
| `line_in_file` | `path`, `line`, `state` | append the exact line when no line equals it | drop every line equal to it |
| `service` | `name`, `state: started\|stopped\|null`, `enabled: bool\|null` | systemd on Ubuntu/Debian, OpenRC on Alpine; enable before start | — |
| `user` | `name`, `state`, `system=false`, `shell?`, `home?`, `groups?` | create when missing; add to each group it is not in | remove the account, keep its home |
| `download` | `url` (https), `path`, `sha256`, `mode="0644"`, `owner?` | fetch only when the file is missing or its hash differs, verify **before** moving into place | — |
| `sysctl` | `key`, `value` | persist to `/etc/sysctl.d/60-script-sh-<key>.conf`, apply when the live value differs | — |

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| **M1** | `file.content` is **literal**: `${NAME}` is not expanded | Expanding would make the stored bytes and the written bytes differ, and would put secrets into files through a path nobody reviewed. A `template` module is a separate decision |
| **M2** | `file.content` normalises CRLF to LF, like `raw_shell.script` | One spelling, one hash |
| **M3** | Writes go through a temp file in the same directory and `mv` | A reader never sees half a file; an interrupted run leaves the old one |
| **M4** | Mode and owner are applied on every run, outside the content guard | They drift independently of the content |
| **M5** | `line_in_file` adds a newline first if the file does not end with one | Otherwise the appended line fuses with the last one — the classic bug |
| **M6** | `service` needs `state` or `enabled`; an empty one is refused | A step that does nothing is a mistake, not a no-op |
| **M7** | Service names are `[A-Za-z0-9][A-Za-z0-9@._:-]*`, so never an option | OpenRC tools take no `--`; the leading character is what keeps a name from being read as a flag |
| **M8** | `user.groups` is a set, stored **sorted and deduplicated** | Membership has no order; two orderings must not be two hashes |
| **M9** | `user` adds to groups, never removes from unlisted ones | Removing would strip groups the OS or another step added. Stated, not hidden |
| **M10** | On Alpine, `shell` and `home` apply at creation only; on Ubuntu/Debian `shell` is reconciled with `usermod` | BusyBox has no `usermod`. Installing `shadow` behind the author's back is worse than a stated limit |
| **M11** | `user` absent keeps the home directory | Deleting data from a JSON field is the `rm -rf` the `directory` module already refuses |
| **M12** | `download` requires `sha256`, and `url` must be `https://` | An unpinned fetch makes a pinned script's result depend on a third party's server forever |
| **M13** | `download` uses `curl`, falls back to `wget`, and fails loudly with neither | Minimal images ship one, the other or none; guessing silently is how a run "succeeds" with no file |
| **M14** | `sysctl` keys are `[a-z0-9_]+(\.[a-z0-9_-]+)+`, values one line of printable text | Both are emitted into a file and a command line |
| **M15** | No `--` before operands that cannot start with `-` by validation (absolute paths, validated names) | BusyBox applets are inconsistent about `--`; validation is what makes it unnecessary |

Every new module emits guard-before-act in `if` form (never `guard && act`, which kills a
`set -e` run on the happy path) and quotes every operand with `shlex.quote`.

## 3. Wiring

`ModuleName` gains six members and a migration seeds them into `modules` (the integration test
already asserts the two agree). `COMPILER_VERSION` becomes 3. The gate needs no new rule: every
new module's text is compiler-authored and goes through bashlex and shellcheck like the rest.

## 4. Tests

- **Payload unit tests:** group order collapses (M8); `service` with neither field refused (M6);
  `http://` refused (M12); a service name starting with `-` refused (M7); CRLF in content (M2).
- **Shell layer**, on Ubuntu, Debian and Alpine, each run twice to prove idempotency:
  - `file` restores drifted content and mode;
  - `line_in_file` does not fuse with a last line that lacks a newline (M5) and does not duplicate;
  - `user` is created, joins its groups, and survives a second run;
  - `download` rejects a wrong checksum and leaves no file behind;
  - `service` against a recording stub of `systemctl` / `rc-service`, because containers run
    no init. That proves the guards issue nothing on the second run, not that systemd starts nginx.
- **Golden compiler tests** for each body.

## 5. Out of scope

`template` (expansion, M1), `cron` (BusyBox `crond` reads `/etc/crontabs`, not `/etc/cron.d`;
needs its own per-OS design), group creation, firewall rules, `git` checkouts.

## 6. As built — what the build found

- **Author text is emitted double-quoted, not single-quoted** (`literal()` in the compiler).
  The first draft used `shlex.quote`, and shellcheck reports `$X` inside single quotes as SC2016
  at info severity — so every file or line mentioning a variable would have been refused by
  the gate. Inside double quotes exactly four characters are special; escaping them leaves
  nothing to expand and keeps multi-line content readable in the Script view. A unit test runs
  each tricky string through bash itself.
- **bashlex rejects a quoted heredoc delimiter** (`<<'EOF'`) outright, at any nesting level,
  while accepting an unquoted one. So the heredoc route was closed, and — separately from this
  change — **any `raw_shell` script using `<<'EOF'` is refused by the gate today** with
  `compiled_script_invalid`. **Fixed by `GROUNDWORK_SPEC.md` H**, which also found the wider
  truth: bashlex refuses *any* heredoc inside a subshell, and every step is compiled into one.
- **bashlex cannot parse a `case` pattern or a `[[ == ]]` glob**, so membership checks are
  pipelines - and **a pipeline must not end in an early-exiting matcher.** The first version
  ended `rc-update show | awk | grep -q`. Under `pipefail`, `grep -q` exits on its first match,
  the writer upstream dies of SIGPIPE, and the pipeline reports the service *absent*: an enable
  repeats and, worse, a disable is silently skipped. It passed locally and failed in CI. Both the
  OpenRC guard and the group check now match inside `awk`, which reads to the end. The shell test
  stub lists six thousand services after the match - more than a pipe buffer - so the old form
  fails on every run rather than when timing allows. The existing `dpkg-query | grep -qx` and
  `apk info -e | grep -q .` guards read one short line and cannot hit this.
- **A file body is emitted at column zero.** The compiler indents every line of a step's body;
  for multi-line content inside quotes that indentation would have been written into the file.
- **The download fixture moved to Alpine's CDN** after a general web host rate-limited the suite.
- Mutation-checked: twelve mutations, four of them on real containers, all caught.

---

# Part 2 — `group`, `assert`, `cron`, `template`

**Written:** 2026-10-30, after Part 1 merged. Same rules: guard-before-act in `if` form, author
text through `literal()`, every module executed twice on Ubuntu, Debian and Alpine.

| Module | Payload | Present / effect |
|---|---|---|
| `group` | `name`, `state`, `system=false` | `groupadd`/`groupdel` on apt targets, `addgroup`/`delgroup` on Alpine; existence read from `/etc/group` |
| `assert` | `arch?`, `commands?`, `min_free_mb?` + `path="/"`, `min_memory_mb?` | stops the run with a named reason when the machine is not what the playbook expects |
| `cron` | `name`, `schedule`, `command`, `user="root"`, `state` | `/etc/cron.d/script-sh-<name>` on apt targets; a marked line in `/etc/crontabs/<user>` on Alpine |
| `template` | `path`, `content`, `mode="0644"`, `owner?` | like `file`, but every `${NAME}` is expanded **on the target** from its environment |

| # | Decision | Reason |
|---|---|---|
| **N1** | `assert` needs at least one check, and each failure names what it found and what it wanted | "assertion failed" on somebody's server is not a diagnosis |
| **N2** | `assert` goes first by convention, but the compiler does not reorder it | Steps are an ordered IR; moving one would change what the version means |
| **N3** | `cron` names are `[a-z0-9][a-z0-9-]{0,63}` | cron ignores `/etc/cron.d` files whose names contain a dot, and the name is also the Alpine marker |
| **N4** | `@hourly`… shortcuts are expanded to five fields; `@reboot` is refused | BusyBox `crond` does not reliably support the shortcuts, and has no `@reboot` at all |
| **N5** | `%` in a cron command is escaped | cron turns an unescaped `%` into a newline and feeds the rest to stdin — the classic `date +%F` bug |
| **N6** | The Alpine marker is matched as the exact **end** of a line, inside `awk` | A substring match would let `web` remove `web-2`'s entry; a `grep -q` would race under pipefail (Part 1) |
| **N7** | `cron` does not install a cron daemon | Debian and Ubuntu minimal images have none; `package: cron` is a separate step, and the catalog says so |
| **N8** | `template` expands `${NAME}` and nothing else: `$NAME`, `$(…)` and backticks stay literal | One expansion form, the documented secrets placeholder. An nginx `$host` in a template is written as `$host` |
| **N9** | An unset `${NAME}` in a template stops the run under `set -u` | Writing an empty secret into a config file is worse than not writing it |
| **N10** | Template placeholders count as **required variables**, exactly | They are the same placeholders env values use |

## Part 2 — as built

- Every Part 2 body passes the real gate on all three targets (54 combinations with Part 1) and
  runs twice on real images: groups created and removed; an assertion that passes is silent, a
  failing one names what it found and stops the steps after it; cron files carry `\%`; an Alpine
  entry is replaced rather than duplicated and its `web-2` neighbour survives the removal of `web`;
  a template writes a secret containing quotes and `$` exactly, keeps `$host`, `$(y)` and
  backticks literal, and refuses to run with the placeholder unset.
- The images ship `/etc/cron.d/e2scrub_all`, which is why the leftover-file check looks only at
  `script-sh-*`.
- Seven mutations, three of them on real containers, all caught.
