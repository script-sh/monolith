# Run report — what a run says while it runs

**Written:** 2026-10-30. **Status: built** (`COMPILER_VERSION` 4). **Governs:** `FEATURES.md`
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

**Found while building:** a label quoting a script's first line put `cat > /x <<'EOF'` inside a
double-quoted `printf`, and the gate's `bashlex_view` - which assumed a `<<` inside quotes was
rare - read it as a heredoc and swallowed the rest of the script. The view is now quote-aware
across lines (a `file` step's multi-line content had the same exposure). `GROUNDWORK_SPEC.md` H3
is superseded on that point.

**Tests:** a finished run's stderr is exactly the progress lines and `done`; a failed one ends with
the step and exit code and never announces the step after. Both on real Debian. Four mutations,
all caught.
