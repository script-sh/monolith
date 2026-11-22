# Run report — what a run says while it runs

**Written:** 2026-10-30. **Status: built** (`COMPILER_VERSION` 4; RR8-RR10 compiler v12, signing v2,
2026-11-22). **Governs:** `FEATURES.md`
"Structured run result", the first half of it.

A compiled script used to be silent until it failed, and then said only what the failing command
said - which on a twenty-step playbook does not tell the person at the terminal *which* step died.

| # | Decision | Reason |
|---|---|---|
| **RR1** | Before each step: `script.sh: [i/n] <module> <subject>` | The label is the module and the one field that names the step's subject - a package name, a path - one line, at most 80 characters |
| **RR2** | On a failed exit: `script.sh: stopped at step i of n (exit c)`, from an `EXIT` trap | The one line that answers "where did it die"; `set -e` and an `exit` inside an `assert` both reach it |
| **RR3** | On success: `script.sh: done, n steps` | So a run that ended is distinguishable from one that was cut off |
| **RR4** | All of it on **stderr** | stdout stays exactly what the steps print, so a playbook whose output is piped somewhere keeps working |
| **RR5** | The trap is a function, not a quoted string | shellcheck reads a quoted trap body as text and reports its variable as never assigned (SC2154) |
| **RR6** | Labels go through `literal()` | A label quotes author text - a script's first line - and must expand to nothing |
| **RR7** | No network call. A run beacon (the second half of the feature) is a separate decision: it needs a token, an endpoint and a privacy statement | |
| **RR8** | **Compiler v12: `SCRIPTSH_REPORT_FILE=<path>`.** When set, the `EXIT` trap writes the report's query string - `status`, `step`, `total`, `exit`, `seconds`, `os`, `drifted`, `unchecked`, `packages=` (everything `RUN_HISTORY_SPEC.md` H5, `DRIFT_SPEC.md` D5 and `VULNERABILITIES_SPEC.md` compute) - to that file and **sends nothing**, even when `SCRIPTSH_REPORT` is also set. The agent creates the file (`0600`), runs the script without `SCRIPTSH_TOKEN` and `SCRIPTSH_REPORT`, then parses the file, keeps the known keys and `POST`s `/pull/{verified version}/runs` with its own credential as a header. The variable is frozen with `readonly` before step 1, beside `SCRIPTSH_CHECK` and `SCRIPTSH_STATUS_FILE` | The credential never enters a step's environment (`AUDIT-agent-trust.md` F5); a step that rewrites the file can only lie about its own run, which a report already may (H8) |
| **RR9** | **A `curl \| bash` user's `SCRIPTSH_TOKEN`** goes to curl through a header file: `_header=$(umask 077; mktemp)`, `Authorization: Bearer …` written into it, `curl -H @"$_header"`, then removed. It is never on curl's command line, where any local user reads it from `/proc` | |
| **RR10** | **BusyBox wget has no header file**, so with `SCRIPTSH_TOKEN` set and no curl the report is **skipped**, with `script.sh: run not reported: sending SCRIPTSH_TOKEN needs curl` on stderr. An anonymous report (no token) still goes out through wget | A token on wget's command line is the exposure RR9 removes; failing visibly beats failing silently |

**Found while building:** a label quoting a script's first line put `cat > /x <<'EOF'` inside a
double-quoted `printf`, and the gate's `bashlex_view` - which assumed a `<<` inside quotes was
rare - read it as a heredoc and swallowed the rest of the script. The view is now quote-aware
across lines (a `file` step's multi-line content had the same exposure). `GROUNDWORK_SPEC.md` H3
is superseded on that point.

**Tests:** `tests/shell/test_agent_report_scripts.py` (RR8-RR10, real Debian and Alpine): with the
file set the report lands in it with every field and the listener receives nothing; a token reaches
curl in a `0600` header file, never in its arguments, and no file holding it is left behind; Alpine
with only BusyBox wget skips a token's report and says so. Each was mutation-checked against the
compiler. A finished run's stderr is exactly the progress lines and `done`; a failed one ends with
the step and exit code and never announces the step after. Both on real Debian. Four mutations,
all caught.
