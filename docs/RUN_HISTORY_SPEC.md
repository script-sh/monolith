# Run history — a run reports back, and its owner sees it

**Written:** 2026-10-30. **Status: built.** **Why:** the loop closes at the pull today — the owner
learns a script was fetched, never whether it worked. The run report (`RUN_REPORT_SPEC.md`) already
knows the step it stopped at; this sends that one line home, when asked to, and shows it.

## D — decisions

| # | Decision |
|---|---|
| **H1** | **Opt-in per run, by environment, never by default.** The script reports only when `SCRIPTSH_REPORT` is set, to the API origin it names: `curl -fsSL <link> \| SCRIPTSH_REPORT=https://api… bash`. A link copied without it sends nothing. The person running it sees the switch in the command itself |
| **H2** | **The compiled bytes stay identical for every caller.** The reporting code is compiled into every script and dormant without the variable, so `/pull` keeps serving stored, immutable bytes with one ETag. The origin is not compiled in: the compiler stays pure and a domain change does not need a recompile |
| **H3** | **Only versions compiled from now on can report** (`COMPILER_VERSION` 5). Older versions serve their stored bytes unchanged; republishing makes them report. Said, not hidden |
| **H4** | **The script reports the version it is**, not the link it came from: its own id is compiled in, so a run fetched through the moving link reports the version that actually ran |
| **H5** | **What is sent:** `status` (`ok`/`failed`), the step it stopped at and the total, the exit code, the duration in seconds, and the OS as `/etc/os-release` names it (`ID-VERSION_ID`, reduced to `[a-z0-9.-]`). Nothing else: no hostname, no environment, no output |
| **H6** | **Best effort, never in the way.** curl or else wget, five-second timeout, every failure swallowed; the script's own exit status is preserved. A machine with neither tool reports nothing. Since compiler v12 a report with `SCRIPTSH_TOKEN` needs curl (the token goes in a header file) and is skipped with a stderr line on a BusyBox-only machine; the agent sets `SCRIPTSH_REPORT_FILE` and posts the report itself (`RUN_REPORT_SPEC.md` RR8-RR10) |
| **H7** | **`POST /pull/{version_id}/runs`**, answering in the pull router's commented-text style. The same access policy as the pull (`assert_can_pull`): a private playbook's run reports with the owner's `SCRIPTSH_TOKEN` (forwarded as a bearer token when set) or from an allowed network; anything refused is the same `404` a pull gets. A revoked version still accepts reports — the run happened |
| **H8** | **A report is a claim, not proof.** Anyone who can pull a version can post a report for it. It is shown as reported, with the address it came from, and bounded: 30 reports per address per hour, at most 100 kept per version (oldest dropped). Fails open on the limiter, like the pull |
| **H9** | **Owner API:** `GET /api/v1/playbooks/{id}/runs?limit=` — the latest runs across all its versions, newest first, each with its version number. Owner-only (`assert_can_access`) |
| **H10** | **Stored** in `version_runs` (version id, status, step, total, exit code, seconds, os, client address, reported at); deleted with the version's playbook by the existing cascade |

## The script side

Added to the existing `_report` EXIT trap (compiled with the version id; `N` is the step count):

```bash
_started=$(date +%s)
_report() {
  _status=$?
  …the stderr line, as before…
  if [ -n "${SCRIPTSH_REPORT:-}" ]; then _send_report "$_status" || true; fi
}
```

`_send_report` builds `${SCRIPTSH_REPORT%/}/pull/<version_id>/runs?status=…&step=…&total=N&exit=…&seconds=…&os=…`
and POSTs it with `curl -fsS -m 5 -o /dev/null` (or `wget -q -T 5 -O /dev/null --post-data=`), adding
`Authorization: Bearer $SCRIPTSH_TOKEN` when that is set. Compiler v12 (`RUN_REPORT_SPEC.md` RR8-RR10):
the header goes through a `mktemp` file read by `curl -H @file`, wget is used only without a token,
and with `SCRIPTSH_REPORT_FILE` set the query string is written to that file instead of sent.

## UI

- The run command gets a **"Report runs back"** switch. On, the command gains
  `SCRIPTSH_REPORT=<api origin>`. Remembered per browser; off by default.
- The playbook page gets **Recent runs**: status, step reached, version, OS, address, when.

## Out of scope

Run output or logs, durations as a chart, notifications on failure, proof that a report came from a
real run (a signed run token per pull would need per-caller bytes, which H2 rules out).

## Tests

- shell: on real images, a run with `SCRIPTSH_REPORT` pointed at a local listener reports `ok` and
  the right numbers; a failing run reports `failed` at its step and still exits with its own code;
  without the variable nothing is sent; a dead endpoint does not change the exit code or hang
- e2e: a report lands and is listed for the owner; a private playbook's report without the token is
  404 and with it is accepted; malformed fields are refused; the per-version cap holds
- unit: the compiled script carries the version id and stays shellcheck-clean (the gate tests)
