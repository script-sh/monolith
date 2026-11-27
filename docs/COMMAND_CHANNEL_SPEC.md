# Command channel - jobs for machines

**Written:** 2026-11-03. **Status: built** 2026-11-03 (migration `a3c1d7e9b2f4`, compiler v9), approved by spec-critic on round 3; **signed jobs** 2026-11-22 (signing v2, migration `d2f6a9c3e7b1`, C-S1 - C-S3, C16 and C24 amended). **Governs:**
`AGENT_PLATFORM.md` A3.1 (the monolith half of A3; A3.2 is the CLI, A3.3 the frontend). **Builds
on:** `FLEET_SPEC.md`, `TASK_QUEUE_SPEC.md`, `DRIFT_SPEC.md`, `RUN_REPORT_SPEC.md`,
`BLOB_STORE_SPEC.md`, `DEPLOY_SPEC.md`, `script-sh/cli` `CLI_SPEC.md` (phase 2).

Today a machine only **follows**: `scriptsh agent` polls a playbook's latest link and runs whatever
is newest. Nobody can say "apply version 7 to these three servers now" or "check these servers for
drift", and nobody learns which step changed what. This spec adds that: a person addresses a
version to machines, each machine takes its job over a long poll, runs the signed script and reports
the outcome **per step**.

## Amendments to `AGENT_PLATFORM.md` A3

| Plan | Here | Why |
|---|---|---|
| states `queued -> claimed -> running -> …` and `POST …/start` | no `claimed`, no `/start` (C2) | The lease already says "taken, not yet finished"; a pull or signature failure is the job's `error`. A round trip nobody reads |
| `job_step_results(…, duration_ms, message)` partitioned by month | steps on the job row, `seconds`, no message (C4) | Bounded (256), one writer, always read with the job. `$SECONDS` is what a POSIX-ish script has; a message is the log's job |
| G22 "append-only logs partitioned by month" | `jobs` is not partitioned (C14) | With steps on the row it is a mutable state table, not an append-only log; and on a partitioned table every unique index must carry the partition key, which would forbid the partial unique indexes of C11 |
| "Apply to machines" and "Check drift" both **manage** | check needs **edit** (C6) | G9: a check changes nothing (`DRIFT_SPEC.md` D1). It does spend a counted link's uses, which an editor can already do by running the command by hand |
| G21: A3 job dispatch through the worker | dispatch writes job rows in the request's transaction (C7) | A dispatch is at most 500 inserts and must answer which machines were skipped; there is nothing to run later. The worker gets the reaper (C20) |
| "one outstanding poll per machine" | not enforced; two polls never claim two jobs (C11) | The database rule is what prevents double work; refusing a second poll adds state for no safety |
| "at most one non-final job per machine and playbook" | one **queued** per machine, playbook and kind; a running one may have a queued successor (C10) | A script half-way through is never interrupted, and the newer intent still runs after it |
| `change_request_id` | arrives with A4 | Nothing to reference yet |

## Facts (verified in the code, 2026-11-03)

- A machine authenticates with `ssmc_…`; `live_machine` (`application/fleet/use_cases.py:196`)
  refuses a revoked machine and one whose enrolling token is not live. It pulls **as its token**:
  `all_playbooks` or `playbook_ids` (`domain/workspaces/machine_tokens.py:48-49`), checked at `:66`,
  read live.
- `PullScript.execute` (`use_cases/pull_script.py`) checks, in this order: the per-address throttle
  (`:156`, 120 per 60 s, `settings.py:91-92`); unknown; revoked or deleted workspace (`410`); IP
  rules and `assert_can_pull` (`:178-189`); awaiting approval / rejected (`:191`); not compiled;
  link expired; held by policy; link used up or the counter unavailable (`:204-207`, fails closed).
  Every counted pull writes `pull_events`.
- The compiler (`domain/compiler/script.py`, `COMPILER_VERSION = 8` at `:45`) wraps each step as
  `_step=i; printf progress >&2; set +e; ( step ) </dev/null; _settle "$?"`. `_settle` turns `3` /
  `4` into drift / not-checked in a check run and exits on anything else non-zero. `DRIFT`
  (`_backends.py:51`) is the first statement of every branch that mutates; `UNCHECKED` (`:53`) the
  first of `raw_shell` and `command`. Both are inline so a Dockerfile `RUN` or an Ansible task stays
  whole. The context prologue may `cd` (`_context.py:38`) before them. The gate suppresses SC2154
  globally (`gate.py:54`).
- In an **apply** run nothing records whether a step changed anything: `DRIFT` is a no-op there.
- `EventBus` (`ports/event_bus.py`) carries a closed `Signal` enum (`TASKS`, `NOTIFICATIONS`) with
  **no key**; the Redis adapter subscribes once per process and fans out through `SignalBoard`, one
  eager `asyncio.Event` per signal (`memory_event_bus.py:14`). `CommitSignals.after_commit`
  (`application/common/signals.py:15`) publishes after a commit.
- The request-scoped session (`core/di/providers.py:543-553`) returns its connection to the pool
  after a commit or rollback, so a request can drop its connection mid-way.
- A version has at most 256 steps (`playbook_version.py:21`); a workspace at most 500 live machines
  (`fleet/machine.py:21`). `compiled_scripts.compiler_version` says which compiler produced each
  script; the drift check needs 6 or later.
- `Permission`: `VIEW` viewer, `EDIT` editor, `MANAGE` admin, `OWN` owner. A known non-member gets
  **403** from `assert_can` (`WORKSPACES_SPEC.md` K7; `Fleet._find`, `use_cases.py:253-258`).
- Blob references are `REFERENCES` in `infrastructure/blobs/postgres_blob_sweep.py:18`; the sweep
  retries a batch once on a foreign-key violation and then raises (`:48-53`).
- The worker (`src/app/worker/runner.py`) has a task reaper (`:90`) and a notifications loop; it has
  no reaper for anything else. `src/app/jobs` and `application/jobs/` are the cron sweeps.
- The CLI agent is a single instance per state directory (`CLI_SPEC.md` G9, a non-blocking `flock` on
  `agent.lock`) and follows each playbook's latest link (G1). It has no lock taken per run; that is a
  new A3.2 requirement (see "Agent contract").

## Decisions

### What a job is

| # | Decision | Reason |
|---|---|---|
| **C1** | A **job** is one version addressed to one machine, of kind `apply` (run the script) or `check` (run it with `SCRIPTSH_CHECK=1`). The code lives in `domain/machine_jobs/` and `application/machine_jobs/` | `jobs` is already the name of the cron sweeps |
| **C2** | States `queued -> running -> finished`, or `queued -> cancelled`, or `queued -> expired`. A `finished` job has an **outcome** from the run-history vocabulary: `ok` / `failed` for apply, `clean` / `drift` / `failed` for check | The vocabulary people already read on Recent runs |
| **C3** | The outcome is **computed by the server**: apply exit `0` -> `ok`, else `failed`; check `0` -> `clean`, `3` -> `drift`, else `failed`. `finish` carries **exactly one** of `exit_code` (0-255) and `error` (at most 500 characters, for a run that never started: pull refused, signature wrong); `error` gives `failed` | One definition of success, held where it cannot drift between agent versions |
| **C4** | Per-step results live **on the job row**: `steps = {schema: 1, items: [{index, status, seconds}]}`, statuses `ok` (nothing to change), `changed`, `ran` (a `raw_shell` / `command` that exited 0 - whether it changed anything is unknowable), `drift`, `unchecked`, `failed`. Results belong to **the current attempt**: a claim clears `steps`, `exit_code`, `error`, `log_hash` | A requeued run reports its steps again from step 1 |
| **C5** | `requested_by_user_id` is the person who dispatched (`ON DELETE SET NULL`). A4 adds the operator column beside it with a check that exactly one is set | G13's polymorphic "who" without a column whose meaning changes later |

### Schema

```
jobs(
  id uuid primary key,                         -- uuid v7, made in Python
  workspace_id uuid not null  references workspaces  on delete cascade,
  machine_id   uuid not null  references machines    on delete cascade,
  playbook_id  uuid not null  references playbooks   on delete cascade,
  version_id   uuid not null  references playbook_versions on delete cascade,
  dispatch_id  uuid not null,
  requested_by_user_id bigint references users on delete set null,
  kind text not null    check (kind in ('apply','check')),
  state text not null   check (state in ('queued','running','finished','cancelled','expired')),
  outcome text          check (outcome in ('ok','failed','clean','drift')),
  attempt smallint not null default 0 check (attempt between 0 and 2),
  lease_token uuid, lease_until timestamptz,
  created_at timestamptz not null, expires_at timestamptz not null,
  started_at timestamptz, finished_at timestamptz,
  exit_code smallint check (exit_code between 0 and 255),
  error text, steps jsonb, steps_rejected smallint not null default 0,
  log_hash text,                               -- references blobs(hash) on delete restrict: next release (Rollout)
  check ((state = 'finished') = (outcome is not null))
)
uq_jobs_running     unique (machine_id)                    where state = 'running'
uq_jobs_queued      unique (machine_id, playbook_id, kind) where state = 'queued'
ix_jobs_claim       (machine_id, created_at)               where state = 'queued'
ix_jobs_lease       (lease_until)                          where state = 'running'
ix_jobs_expiry      (expires_at)                           where state = 'queued'
ix_jobs_playbook    (playbook_id, created_at desc)
ix_jobs_machine     (machine_id, created_at desc)
ix_jobs_dispatch    (dispatch_id)
ix_jobs_created     (created_at)
ix_jobs_log_hash    (log_hash)
machines.jobs_polled_at timestamptz             -- C17
```

The cascades follow what already deletes those rows: the account purge hard-deletes private
playbooks, a purged workspace takes its machines (`BLOB_STORE_SPEC.md` BS6). `log_hash` restricts,
like every blob reference (BS4), once its key lands one release later.

### Dispatch

| # | Decision | Reason |
|---|---|---|
| **C6** | `POST /api/v1/versions/{version_id}/jobs {kind, machine_ids? \| selector?}` - exactly one of the two, else `422`. **Apply needs manage; check needs edit** on the playbook's workspace, through `assert_can` (a non-member `403`, an unknown version `404`) | Apply changes servers, an admin's act here; a check changes nothing |
| **C7** | Dispatch writes its jobs **in the request's transaction**, `expires_at = now() + 1 h` on the database clock, one `dispatch_id` for all, and signals each machine after the commit (C16) | At most 500 inserts; the answer must say who was skipped |
| **C8** | A selector is **expanded once**, at dispatch, into the live machines of the playbook's workspace that carry it; the job set is the record. A machine enrolled later gets nothing | An address that silently grows is a change nobody approved |
| **C9** | A machine is **skipped** - listed with its reason, given no job - when it is revoked or its token is not live (`revoked`), its token's scope does not cover the playbook (`out_of_scope`), or it has **never polled for jobs** (`no_job_channel`, C17). With `machine_ids`, an id that is not a machine of this workspace refuses the **whole** request (`422`, naming the ids). When nothing is left to run on - a selector matching nothing or every machine skipped - the answer is `422 no_machines` with the skipped list, and nothing is written. At most 500 ids | The pull would refuse an out-of-scope machine; an agent that cannot take jobs would let its job expire in silence. A typo in an explicit list must not quietly dispatch to the rest |
| **C10** | Dispatch refuses a version that cannot run **now for anyone**: revoked `409 version_revoked`, rejected `409 version_rejected`, waiting for approval `409 awaiting_approval`, not compiled `409 not_compiled`, and for `check` a script compiled before v6 `409 check_unsupported` - an older script ignores `SCRIPTSH_CHECK` and would **apply**. Expiry, holds, IP rules and fetch limits are left to the agent's pull | What is a property of the version is checked once; who may fetch it stays in the pull |
| **C11** | **One queued job per machine, playbook and kind**, enforced by `uq_jobs_queued`: dispatch first cancels the queued job of the same machine, playbook and **kind** (`error = 'superseded'`, a `jobs.cancelled` event) with a conditional update, then inserts; a concurrent dispatch that loses the unique race is retried once. A check never cancels an apply, nor an apply a check. A **running** job is left to finish | The newer intent wins within its own kind; an editor's check cannot remove an admin's apply |
| **C12** | **One running job per machine**, across playbooks, enforced by `uq_jobs_running` | Two scripts running `apt-get` at once fight over the dpkg lock |
| **C13** | Every dispatch writes one `workspace_events` row `jobs.dispatched {version_id, kind, dispatch_id, jobs, skipped}` in its transaction; a cancel, a person's or a supersede, writes `jobs.cancelled {job_id, reason}` | Who changed which servers is the audit question the product exists to answer |
| **C14** | Jobs are kept **90 days** (`prune-jobs`, daily cron, one indexed delete), like pull events; their logs go with them through `prune-blobs` | Bounded without partitions (see Amendments) |
| **C15** | Revoking a machine or a machine token cancels the queued jobs of the machines it closes and finishes their running ones `failed` (`error = 'machine revoked'`) in the same transaction | A job nobody can claim or report should say so now, not expire in an hour |

### Every transition

All are **conditional updates on the database clock** - `UPDATE jobs SET … WHERE id = … AND state =
… [AND lease_token = …] RETURNING id` - so of any two racing transitions exactly one happens and the
other sees zero rows:

| From | To | Who | Condition |
|---|---|---|---|
| `queued` | `running` | claim (C16) | not expired; `uq_jobs_running` violation = nothing claimed |
| `queued` | `cancelled` | a person (manage for apply, edit for check), a supersede, a revoke | `state = 'queued'` |
| `queued` | `expired` | reaper | `expires_at < now()` |
| `running` | `running` | `progress` | `lease_token`, lease extended |
| `running` | `finished` | `finish` | `lease_token` |
| `running` | `queued` | reaper, first lapse | `lease_until < now()`, `attempt = 1`, `expires_at > now()`, **no queued job of the same machine, playbook and kind** |
| `running` | `finished` (`failed`, `superseded`) | reaper, a lapse with such a queued successor | `lease_until < now()` |
| `running` | `finished` (`failed`, `machine revoked`) | a revoke (C15) | `state = 'running'` |
| `running` | `finished` (`failed`) | reaper, any other lapse | `lease_until < now()` |

The reaper decides a lapsed job's row **once**, in the order of the table (requeue, superseded,
failed), and settles **each row on its own** - a conflict on one row never stops the others. A claim
runs its update inside a savepoint, so a unique violation (C12) ends only that attempt and the
poll's `jobs_polled_at` stamp survives; the C11 dispatch retry repeats its whole transaction.

### The agent protocol

| # | Decision | Reason |
|---|---|---|
| **C16** | `GET /api/v1/agent/jobs/next?wait=0..30` with the machine credential. One **claim attempt**: in one transaction, take this machine's oldest `queued`, unexpired, **signed** job (`ix_jobs_claim`; an unsigned row is never handed out, C-S1) and move it to `running` with `attempt + 1`, a fresh `lease_token`, `lease_until = now() + 2 min`, `started_at = now()`, results cleared (C4); a unique violation (another job running) or nothing due ends the attempt empty. Found -> `200 {job: {id, kind, version_id, playbook_id}, lease, job_signature}`. Empty -> **commit**, wait on the machine's signal for the rest of `wait`, then `live_machine` again and one more attempt; still empty -> `204` | The plan's "one indexed query", and a machine revoked during the wait gets nothing (E4) |
| **C17** | The wait **holds no database connection**: the first attempt ends its transaction whether or not it found anything, and the request session returns its connection before `EventBus.wait`. A poll stamps `machines.jobs_polled_at` when it is unset or older than 10 min. Polls are throttled to one per machine per 5 s (`429`, failing open, as E8) | G24.3 with PgBouncer in transaction mode; the stamp is how dispatch knows the agent can take jobs (C9), written at most every 10 minutes; `wait=0` must not become a loop |
| **C18** | `EventBus` gains **keyed signals**: `publish(signal, key=None)`, `wait(signals, timeout, key=None)`; `Signal.JOBS` keyed by machine id; Redis channel `scriptsh:signal:jobs:<key>` through **one pattern subscription** per process. The board keeps an entry per key **only while someone waits on it** and drops a signal for a key nobody waits on. `CommitSignals.after_commit` takes the key | A broadcast would wake every waiting machine of every workspace for each dispatch; memory is bounded by the waiters present |
| **C19** | `POST /api/v1/agent/jobs/{id}/progress {lease, steps}` (steps may be empty) extends the lease by 2 min; `POST /api/v1/agent/jobs/{id}/finish {lease, exit_code \| error, steps, log?}` finishes it. Both need the job to be **this machine's**, `running`, with this `lease`; otherwise `409 lease_lost` and the agent stops reporting that job. A job of another machine is `404`. A revoked credential is `401` on every agent endpoint (E4); the job is then left to the reaper | A stalled agent whose job was requeued and claimed again must not write into the new attempt (TQ6) |
| **C20** | **The reaper** is a loop of `app.worker` beside the notifications loop, every 30 s, safe with several worker replicas because every step is a conditional update: queued past `expires_at` -> `expired`; a lapsed lease on attempt 1 -> `queued` (and the machine is signalled), with a queued successor -> `finished`, `failed`, `superseded`, on attempt 2 or past `expires_at` -> `finished`, `failed`, `error = 'the machine stopped reporting'` (the order of "Every transition") | An agent restarted mid-run gets the job again; one that dies every time does not loop. Re-running is safe: every step is idempotent |
| **C21** | Steps arrive in `progress` and `finish` as **additions** to the attempt's list. An item is kept when its index is within the version's steps, not yet reported in this attempt, and its status is allowed for the kind (`changed` / `ran` only in apply, `drift` / `unchecked` only in check); any other item is **dropped and counted** in `steps_rejected`. A malformed body (not the shape) is `422`; a well-formed one never fails over its items | Results are claims (`RUN_HISTORY_SPEC.md`), and a step can append its own lines (C26): a bad line must not keep a finished run `running` until its lease lapses and the server re-applies it |
| **C22** | `log` is the run's combined output, the agent sending the **last 256 KiB**; anything longer is refused (`422`), and an agent that gets a `422` on `finish` retries once without `log`, so a log never keeps a run `running`. A log blob that is missing (see Rollout) reads as no log: `has_log` false, `GET …/log` `404`. Stored as a blob named by its hash and referenced by `jobs.log_hash` (a new entry in `REFERENCES`) | What a person reads when a step failed; content-addressed (G23) |
| **C23** | Stated, not hidden: the log is whatever the steps printed and may contain anything a step echoes. Readable with **manage** only; statuses, steps and exit codes with **view** | A step that prints a secret must not show it to every viewer |
| **C24** | The agent fetches the script through the ordinary **pinned** pull, `/pull/<version_id>` with its credential, verifies the signature, runs it with `SCRIPTSH_STATUS_FILE` (C25) and, since signing v2, `SCRIPTSH_REPORT_FILE` instead of `SCRIPTSH_REPORT` / `SCRIPTSH_TOKEN`: the script writes its report there and the agent posts it with its own credential, so the credential never enters a step's environment (`RUN_REPORT_SPEC.md` RR8). A pull answer is **final** - `finish` with `error`, e.g. `pull answered 410 (link expired)` - for `401`, `403`, `404`, `410`; **transient** - retried within the lease, sending `progress` - for `429` (after `Retry-After`), `503`, other `5xx` and network errors | A fleet behind one address meets the per-address throttle; a transient refusal must not fail a job for good |

### Signed jobs (signing v2)

| # | Decision | Reason |
|---|---|---|
| **C-S1** | Every job a machine claims carries **`job_signature`**: a minisign signature (the platform key, `SIGNED_SCRIPTS_SPEC.md` S1) over the line `script.sh-job 1 job=<uuid> machine=<uuid> kind=<apply\|check> version=<uuid> not_after=<unix> key=<key id>` (UTF-8, no newline), which is also its trusted comment. `not_after` is the row's `expires_at` (database clock) plus one lease (2 min), whole seconds. A person's dispatch (`api`) and a change-request rollout (`worker`) sign each row **before** inserting it, from the transaction's `now()` + the TTL, so `signature` and `expires_at` are written together and no row is ever updated to gain a signature on these paths. `jobs.signature text NULL`. The claim (C16) skips an unsigned row; with signing off nothing is signed and nothing is claimed | A database writer who inserts a job row, or points one at another workspace's version, gets nothing an agent will run: the agent requires a valid signature naming its own job id, machine, kind and the version it then pulls, and `not_after` later than its clock minus 5 minutes |
| **C-S2** | An operator's `request_drift_check` keeps inserting its rows in `mcp` - so its synchronous `job_ids` and the `checks_per_day` count are unchanged - but **unsigned**, and enqueues the task `machine_jobs.sign_checks` (deduplicated by `dispatch_id`). The worker (`SignOperatorChecks`, `application/change_requests/check_signing.py`) trusts only the ids: it re-reads each row (queued, unsigned, `kind = check`, operator set), re-runs `DriftChecks.authorize` - the very checks the request met: version, playbook list, operator and workspace standing, assistant session, selector - and the dispatch's token-scope rule, then signs the row with a conditional `UPDATE … WHERE state = 'queued' AND signature IS NULL`. A row that fails any of it is **cancelled** with `refused: <code>` and a `jobs.cancelled` event | `mcp` holds no key (`SIGNED_SCRIPTS_SPEC.md` S16). An operator paused, a workspace frozen or a machine moved out of the selector between the request and the worker leaves nothing runnable |
| **C-S3** | The signal `Signal.JOBS` for a machine is published only for a signed row (at dispatch, or by the worker after it signs), so a long poll is never woken for a job it may not claim | |

### Per-step status (compiler v9)

| # | Decision | Reason |
|---|---|---|
| **C25** | With **`SCRIPTSH_STATUS_FILE=<absolute path>`** set, the script truncates the file before step 1 and appends one line per finished step: `step <index> <status> <seconds>`. Without it the script writes nothing more than today, and its stdout and stderr are byte-identical to v8 for the same steps | A file the agent owns, read without parsing what steps print; absolute because a step's prologue may `cd` |
| **C26** | The guards record what happened, **inline** so a fragment stays whole: in an apply run `DRIFT` appends `mark <index> changed` and `UNCHECKED` appends `mark <index> ran`, both `[ -z "${SCRIPTSH_STATUS_FILE:-}" ] \|\| printf 'mark %s …\n' "${_step:-0}" >> "$SCRIPTSH_STATUS_FILE"` before the step goes on. `_announce` records `_started=$SECONDS`; `_settle` derives the step's status (`failed` for a non-zero exit outside 3 / 4 in a check, `drift` / `unchecked` for 3 / 4 in a check, `changed` / `ran` from its marks, else `ok`) and writes its line before it continues or exits. The agent reads only `step` lines, the first per index | Every module already decides "is this already so?" before acting (DRIFT D2); the mark is that decision recorded. Verified in a prototype on Debian 12 and Alpine 3.20: a mark written inside `( … )` reaches the file, statuses `changed`, `ok`, `failed`, and the run stops after the failure |
| **C27** | Stated: a step runs as root with the variable in its environment and **can** append lines of its own. That is why C21 keeps the first line per index and drops the rest; a result stays a claim | The bytes are the author's; the protocol only refuses to be broken by them |
| **C28** | In a Dockerfile `RUN` and an Ansible task the variable is unset and the marks do nothing; every target is re-gated as today. `COMPILER_VERSION` becomes **9**; stored scripts are never rewritten, so a job of an older version finishes with its outcome and `steps_reported: false`, derived from `compiler_version < 9`, not from an empty list | The rule every compiler bump has followed |

### What people read

| Method | Path | Needs | Answers |
|---|---|---|---|
| `POST` | `/api/v1/versions/{id}/jobs` `{kind, machine_ids?, selector?}` | manage (apply), edit (check) | `201 {dispatch_id, jobs: [{id, machine_id, machine_name}], skipped: [{machine_id, machine_name, reason}]}`; `409` C10; `422` C6, C9 |
| `GET` | `/api/v1/playbooks/{id}/jobs?dispatch_id=&machine_id=&limit=&offset=` | view | `{items: [Job], total}`, newest first |
| `GET` | `/api/v1/machines/{id}/jobs?limit=&offset=` | view | `{items: [Job], total}` |
| `GET` | `/api/v1/jobs/{id}` | view | `Job` |
| `GET` | `/api/v1/jobs/{id}/log` | manage | `text/plain`; `404` when there is none |
| `POST` | `/api/v1/jobs/{id}/cancel` | manage (apply), edit (check) | `204`; `409 job_not_queued` |
| `GET` | `/api/v1/agent/jobs/next?wait=` | machine credential | `200 {job, lease, job_signature}` / `204`; `401`; `429` |
| `POST` | `/api/v1/agent/jobs/{id}/progress` | machine credential | `204`; `401`; `404`; `409 lease_lost`; `422` |
| `POST` | `/api/v1/agent/jobs/{id}/finish` | machine credential | `204`; `401`; `404`; `409 lease_lost`; `422` |

`Job = {id, dispatch_id, machine: {id, name}, playbook_id, version_id, version_number, kind, state,
outcome, error, attempt, exit_code, created_at, expires_at, started_at, finished_at,
requested_by: {id, username} | null, steps: [{index, status, seconds}] | null, steps_rejected,
steps_reported, has_log}`.

Every person-facing read and change authorises on **`jobs.workspace_id`** through `assert_can`: an
unknown id is `404`, a known actor outside the workspace `403` (K7). The two lists authorise on the
playbook's or the machine's **current** workspace and return only jobs whose `workspace_id` is that
workspace: a playbook moved to another workspace keeps its old jobs in the old one, where
`/machines/{id}/jobs` still shows them. `docs/openapi.json` and `FRONTEND_INTEGRATION.md` are
updated with the endpoints.

## Agent contract and rollout

- **Order.** The monolith ships first; nothing changes for an agent that does not poll. A3.2 (the
  CLI) then polls; A3.3 (the frontend) offers dispatch. Until an agent has polled, dispatch skips its
  machine as `no_job_channel` (C9) - a dispatch to an old fleet answers `422 no_machines` and says
  why, instead of jobs that expire unseen.
- **Old API, new agent.** An agent that gets `404` on `/agent/jobs/next` (an API replica of the
  previous release during a rolling deploy) treats it as "no channel yet" and keeps following its
  playbooks, polling again after a minute.
- **One script at a time** (a new requirement on A3.2). The agent runs a job and its follow loop's
  runs one after another, never two scripts at once, and does not poll for another job while one
  runs. Serial order (C12) is safe only with both.
- **Downgraded agents.** `jobs_polled_at` is never cleared: a machine whose agent is downgraded to one
  without the job poll keeps being offered jobs, which then expire after an hour. Accepted - a
  downgrade is rare and the expiry says what happened.
- **Progress.** While a job runs the agent sends `progress` at least every 60 s (the lease is 2 min),
  with the step lines read since the last one.
- **Following and applying.** An agent that follows a playbook's latest link re-applies the newest
  version within one interval after an `apply` of an older one. Applying an old version to a
  following machine is therefore a momentary act; the durable way back is restore (`ROLLBACK_SPEC.md`).
  The API says so in the dispatch answer's description; the frontend says it beside the button.

## Rollout and rollback

- **Migration** (one revision): `jobs`, its indexes and checks, `machines.jobs_polled_at`. Additive:
  the previous release never reads `jobs` and ignores the new column, so it runs on the new schema.
- **The blob hazard.** The previous release's `prune-blobs` does not know `jobs.log_hash`; after an
  image rollback it would select log blobs older than a day, hit the restricting foreign key, retry
  once and raise every night. So the `log_hash` foreign key **ships one release later** (a second
  migration), and this release's sweep already lists it in `REFERENCES` - a log blob is protected by
  the sweep's own `NOT EXISTS` and the put-first rule (BS5) from the first day, and by the key from the
  next release. The test that compares `REFERENCES` with the catalog's keys allows exactly this one
  pending entry until then.
- **While rolled back** the previous sweep does delete log blobs older than a day: **a rollback loses
  those job logs**. The key's migration therefore first sets `log_hash = NULL` where its blob no longer
  exists, then adds the key; and a missing blob always reads as no log (C22).
- **Rolling back** goes image first, as `DEPLOY_SPEC.md` requires: `up -d --no-deps api worker` with
  the previous tag; the schema stays. Queued jobs then expire unclaimed (the previous worker has no
  reaper, so they show `queued` past `expires_at` until the roll forward - the claim already refuses
  them).
- **Downgrade** of the migration drops `jobs` and the column: **lossy**, job history is gone.
- **Compiler.** Rolling the image back to v8 compiles new versions with v8 again; stored v9 scripts
  keep serving byte for byte, and a dispatch of a v8 version reports `steps_reported: false`.

## As built

- `domain/machine_jobs/` (the job, its states, `outcome_of`, `accept_steps`, the repository port),
  `application/machine_jobs/use_cases.py` (`DispatchJobs`, `NextJob`, `ReportProgress`, `FinishJob`,
  `ReadJobs`, `CancelJob`, `ReapJobs`, `PruneJobs`), `routers/jobs.py`, `core/di/job_providers.py`,
  `SqlAlchemyJobRepository` (plain SQL, every transition conditional), the worker's reaper loop.
- Error codes reuse what exists: `version_revoked` and `version_not_compiled` (C10's `not_compiled`).
  A dispatch that loses `uq_jobs_queued` to a concurrent one is retried once, then answers `409
  concurrent_dispatch`.
- The step count comes from `playbook_version_steps` in the job's own query: the pull's version read
  deliberately loads no steps.
- `DRIFT` / `UNCHECKED` gained the mark after their check exit; `_record` (called by `_settle`) derives
  the step's status and appends its line. `$SECONDS` arithmetic is `expr`, because the gate's parser
  does not read `$(( ))`. The prototype and the shell tests ran on Debian 12 and Alpine.
- The `log_hash` foreign key and its migration are the next release's; this release lists the
  column in `REFERENCES` and the catalog test allows that one pending key (`KEY_PENDING`). The
  Rollout test for the key's migration ships with it.
- Mutation-checked: supersede ignoring kind, requeue ignoring a successor, claim ignoring expiry, the
  `DRIFT` mark - each caught by exactly one test. `finish` without its lease condition is caught by
  neither alone: the use case checks the lease before the conditional update, and either holds.

## Out of scope

The CLI (A3.2) and the frontend (A3.3); operators and change requests (A4) - only the column they
will sit beside; notifications about jobs (the run report already raises `run.failed` and
`run.drift`); stopping a running job; redacting secrets from logs (the agent may, later); schedules;
jobs addressed by anything but a version; refusing `SCRIPTSH_*` names in a step's context; history
beyond 90 days.

## Tests that must exist

Few, each aimed at a way the code can be silently wrong.

- **C8** a machine enrolled after the dispatch, matching its selector, is never offered the job.
- **C9** a machine whose token is scoped to another playbook is skipped as `out_of_scope`, one that
  never polled as `no_job_channel`; an unknown id in `machine_ids` refuses the whole request and
  writes no job.
- **C10** a `check` of a script compiled before v6 is `409 check_unsupported`.
- **C11** a second dispatch cancels the machine's queued job of that playbook and kind and leaves a
  running one alone; a `check` dispatch leaves a queued `apply` queued; two dispatches at once leave
  exactly one queued job.
- **C12 / C16** a machine with a running job gets `204` for its other queued job; two polls of one
  machine at once claim at most one job.
- **Transitions** a cancel racing a claim: exactly one wins, and the job is either `cancelled` or
  `running`, never both.
- **C16** a job past `expires_at` is never claimed.
- **C17** while a poll waits on the bus, its session holds no connection (`in_transaction()` false,
  the pool's checked-out count unchanged).
- **C18** with an `EventBus` that drops every signal, a long poll still returns its job at the
  timeout.
- **C19 / C20** a lapsed lease requeues once and the second lapse is `failed`; a `finish` with the
  old lease after the requeue is `409` and changes nothing; the requeued attempt reports step 1
  again and it is kept.
- **C20** a lapsed job with a queued successor of the same machine, playbook and kind finishes
  `failed` as `superseded`, and the same reaper pass still expires and requeues the other jobs.
- **C15** revoking a machine fails its running job and cancels its queued ones.
- **Rollout** the key's migration on a database with a `log_hash` whose blob is gone nulls it and
  succeeds; that job reads `has_log: false`.
- **C3** `finish` with exit `3` is `drift` for a check and `failed` for an apply.
- **C21** `drift` in an apply job, an index past the version's steps and an index twice are dropped
  and counted; the job still finishes.
- **C22 / C23** a viewer gets `403` on the log and sees the job; the log blob survives `prune-blobs`
  while its job lives.
- **C-S1** the claim skips an older hand-inserted unsigned row and hands out the signed one; its
  signature verifies and its line names that job, machine, kind, version and `expires_at` + 2 min
  (`test_signed_jobs.py`).
- **C-S2** an operator's check rows are unsigned and unclaimable until the worker's task runs; it
  signs the row of a live operator and cancels the row of one paused meanwhile
  (`refused: operator_paused`). The `checks_per_day` count still sees unsigned rows
  (`test_change_requests.py`).
- **C24 is the agent's** (A3.2): a `429` pull is retried within the lease, a `410` finishes the job.
- **K7** a person of another workspace gets `403` on a job and on a dispatch; a machine credential
  asking about another machine's job gets `404`.
- **Shell, real images (C25-C28)** with `SCRIPTSH_STATUS_FILE`: an apply on a fresh machine reports
  `changed` for a package step and the second run `ok`; a `command` step reports `ran`; a check after
  a hand edit reports `drift` at that step and `ok` elsewhere; a failing step reports `failed` and
  nothing after it. Without the variable stdout and stderr are byte-identical to v8's. A Dockerfile
  and an Ansible task of the same steps still pass the gate.

## Security gaps S1, S4 (2026-11-27)

- **S1 signing off.** With `SIGNING_KEY` unset no job can be signed, and the claim never hands out an
  unsigned row, so a dispatch used to write rows nothing would ever run. Every dispatch path now refuses
  up front: a person's dispatch is `503 signing_off` before anything is read or written
  (`DispatchJobs.execute`, and `dispatch(sign=True)` itself as a guard); a change request's rollout is
  `cancelled` with reason `signing off` at the moment it would dispatch (after every other rollout
  check); an operator's drift check in `mcp` - which holds no key and cannot ask the worker - is refused
  (`conflict`, reason `signing_off`) when the version has no stored signature, which is what signing off
  leaves behind and what an agent would refuse anyway; and the worker's `sign_checks` task, if it has no
  key, cancels the rows it was given (`refused: signing_off`) instead of leaving them queued. The claim
  path is unchanged. Test: `test_signing_off.py` (mutation-checked, both the person and the operator path).
- **S4 a poll whose agent hung up.** `NextJob.execute(bearer, wait, gone)`: after the wake and before the
  second claim it asks `gone()` (the router passes `request.is_disconnected`); an agent that left gets
  nothing claimed, so the job stays `queued` for its next poll instead of being leased to a dead
  connection until the 2-minute lease lapses. The first, immediate claim is unchanged (the connection is
  fresh). Test: `test_machine_jobs.py::test_a_long_poll_whose_agent_hung_up_claims_nothing`
  (mutation-checked).
