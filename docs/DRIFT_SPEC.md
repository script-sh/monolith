# Drift check

**Written:** 2026-11-01. **Status: built** 2026-11-01. **Governs:** `TRUST_WAVE.md` T5, `FEATURES.md` Phase 6
"Scheduled pulls / drift detection". **Builds on:** `RUN_REPORT_SPEC.md`, `RUN_HISTORY_SPEC.md`,
`NOTIFICATIONS_SPEC.md`.

A server set up from a playbook drifts: somebody edits a file by hand, removes a package, changes a
mode. Re-running the script fixes it but says nothing about whether anything was wrong. A check run
answers the question without touching the machine.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **D1** | **The same served script checks when run with `SCRIPTSH_CHECK=1`**, as reporting is switched on with `SCRIPTSH_REPORT`: the check is compiled into every script (compiler v6), dormant without the variable | The bytes stay identical for every caller, the signature and the pull link do not change, and a check examines exactly what a run would apply |
| **D2** | Every branch that changes something starts with `[ -z "${SCRIPTSH_CHECK:-}" ] \|\| exit 3`. The few steps that changed things unconditionally - a directory's `install -d`, a file's `chmod`/`chown`, an Alpine crontab's `touch`/`chmod` - first compare with `stat`, so they too change only what differs | Every module already decides "is this already so?" before acting; the check is that decision with the action withheld. Leaving any mutation unguarded would make a check change the machine |
| **D3** | `raw_shell` and `command` are **not run** in a check: they leave with 4, "not checked" | Whether a command would change anything is unknowable without running it, and running it is the one thing a check must not do |
| **D4** | The runner reads each step's status with errexit off around the step and **never through `\|\|`** | `( step ) \|\| handle` would switch errexit off *inside* the step, so in an ordinary run a failing command mid-step would no longer stop it |
| **D5** | A check ends `0` when nothing would change and `3` when something would, and with `SCRIPTSH_REPORT` posts `status=clean` or `status=drift` with `drifted=2,5` and `unchecked=4` (with `SCRIPTSH_REPORT_FILE`, compiler v12, it writes the same query string to that file for the agent to post, `RUN_REPORT_SPEC.md` RR8). Runs keep `drifted` and `unchecked`, shown in Recent runs | A cron line can alert on the exit code; the page shows which steps |
| **D6** | A check that finds drift notifies **`run.drift`**, like `run.failed` | Drift nobody hears about is drift nobody fixes |
| **D7** | Stated, not hidden: a check needs the same variables as a run, does not refresh the apt index, and stops on a failed `assert` like a run does | It reads the same steps |

## As built

- `_backends.DRIFT` and `UNCHECKED` are inline guards, not functions, so a fragment stays whole in a
  Dockerfile or an Ansible task, where `SCRIPTSH_CHECK` is unset and they do nothing. `_mode_is` and
  `_owner_is` compare with `stat -c`, which GNU coreutils and BusyBox print alike.
- `compile_version` wraps each step in `set +e` / `_settle "$?"`; `subshell` restates `set -e` as the
  step's first line. Compiler v6; stored scripts are never rewritten, so a check needs a version
  published since.
- Found on the way: in Alpine `tree` is a BusyBox applet, not a package - a shell test that looks for a
  binary must use one no base image carries (`jq`).
- Mutation-checked on real images: reading a step's status through `||` lets a run continue past a
  failing command (exit 0 instead of 1), and a package guard without `DRIFT` makes a check install it.
- Verified live: the panel's check command in a clean Alpine named steps 1, 2 and 4, left the machine
  untouched, exited 3, and Recent runs showed "Would change steps 1, 2, 4".

## Out of scope

Scheduling checks from the server, diffs of what would change inside a file, reconciling on drift.

## Tests that must exist

- shell, real images: a check on a fresh machine names the steps that would change and changes
  nothing; after a run a check is clean and lists the commands it did not run; a mode changed by
  hand is drift at that step; in an ordinary run a command failing mid-step still stops the run.
- unit: a check report needs exit 3 for drift and 0 for clean, its steps within the run, and
  `drifted` only on a check.
- e2e: a drift report is stored with its steps and listed.
