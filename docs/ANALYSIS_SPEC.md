# Version analysis — an advisory safety review of every published version

**Written:** 2026-10-30. **Status: built.** **Answers:** `DESIGN.md` §7 ("AI validator") and the
`version_analyses` table sketched in §3. **Why:** the gate proves a script parses, uses allowed
programs and passes shellcheck. It cannot say whether the script *means* harm — deletes what it
should not, sends data out, hides what it runs. That needs judgement, and judgement is advisory.

**Amended by** `TASK_QUEUE_SPEC.md` TQ13: a publish enqueues the task `analysis.analyze` in its own
transaction, run by the worker, instead of a `BackgroundTasks` call after the response.

## D — decisions

| # | Decision |
|---|---|
| **V1** | **Advisory, never blocking.** Publishing and pulling never wait for, read or depend on an analysis. A version without one, or whose analysis failed, is served exactly as before |
| **V2** | **Every published version is analysed once, after the response.** Create, mint and retry schedule the work as a background task in the API process, after the version is committed, so publishing is not slower. One row per version in `version_analyses` (unique `version_id`) |
| **V3** | **A sweep catches what the process dropped.** `python -m src.app.jobs analyze-pending` analyses versions from the last 7 days that have no finished analysis and fewer than 3 attempts — a restart between commit and analysis, or a provider outage, is repaired by the next sweep, as the purge job is run |
| **V4** | **One worker per version.** The row is claimed with `SELECT … FOR UPDATE SKIP LOCKED` inside the transaction that writes the result, so the background task and a sweep never analyse the same version twice at once |
| **V5** | **Identical content is analysed once.** A `content_key` — sha256 of the canonical target OS, version context and the ordered step hashes with their contexts — is stored with each analysis. A version whose key matches a completed analysis by the same analyzer copies it instead of calling the provider: the CAS idea, applied to judgement |
| **V6** | **Statuses:** `pending` (scheduled or retrying), `completed`, `failed` (3 attempts spent), `skipped` (the owner's daily analysis allowance is spent). With no provider configured nothing is scheduled and the API reports `unavailable` |
| **V7** | **Bounded cost:** 50 analyses per owner per rolling 24 h (`ANALYSIS_DAILY_LIMIT`), a separate allowance from generation so a burst of publishing cannot eat someone's generations. Fails closed — `skipped`, retryable later |
| **V8** | **The result:** `verdict` (`info` < `low` < `medium` < `high` < `critical`), `risk_score` 0-100, a short `summary`, and `findings` — each with a step index (or null), a `severity`, a `category` (`destructive`, `exfiltration`, `obfuscation`, `privilege`, `persistence`, `network`, `other`) and a message. The verdict is never below the most severe finding, whatever the model says |
| **V9** | **The analyzer is a port** with the generation providers' three adapters: disabled, an offline rule-based analyzer (deterministic, for local runs and tests — the honest floor, not a model), and OpenAI through the shared client |
| **V10** | **Owner API:** `GET /api/v1/versions/{id}/analysis` → the row, or `{status: "none"}` / `{status: "unavailable"}`; `POST /api/v1/versions/{id}/analysis` re-runs a `failed` or `skipped` one (409 otherwise). Badges in version lists are out of scope for now: the playbook and version pages ask for their one version |

## The offline analyzer

Reads the payloads, never guesses. Flags, per step: `raw_shell` piping a download into a shell
(`curl … | sh`, `wget -O- … | bash`) — `high`, `network`; decoding and running (`base64 -d … | sh`,
`eval "$(…)"`) — `high`, `obfuscation`; `rm -rf` on `/`, `/etc`, `/home`, `/var` or `/usr` —
`critical`, `destructive`; `chmod 777` / `chmod -R 777` — `medium`, `privilege`; `nc -e` / `/dev/tcp/`
— `critical`, `exfiltration`; disabling the firewall (`ufw disable`, `iptables -F`) — `high`,
`network`; a user added to `sudo`, `wheel` or `docker` — `medium`, `privilege`; `PermitRootLogin
yes` or `PasswordAuthentication yes` written by `line_in_file`/`file` — `high`, `privilege`; a cron
job or a service enabled at boot — `info`, `persistence`; any `absent` state — `low`, `destructive`.
No finding → `info`, score 0.

## Out of scope

Blocking on a verdict, notifying anyone, analysing drafts (the editor's dry run and the explanation
cover that), a history of analyses per version.

## Tests

- unit: verdict never below the worst finding; content-key reuse skips the provider; a provider
  failure leaves `pending` and the third makes `failed`; a spent allowance is `skipped`; retry only
  from `failed`/`skipped`; disabled provider schedules nothing
- unit: the offline analyzer flags each rule above and nothing in a plain package step
- integration: two concurrent runs on one version produce one provider call (`SKIP LOCKED`)
- e2e: publish → the analysis appears without asking; the sweep repairs a dropped one; retry only
  from `failed`/`skipped`; a stranger gets 403
