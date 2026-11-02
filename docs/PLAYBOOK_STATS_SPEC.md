# Playbook statistics - fetches and runs per day

**Written:** 2026-11-02. **Status: built.** **Answers:** the frontend's ask B1
(`frontend/docs/planning/NAVIGATION_SPEC.md`, *Backend asks*). **Builds on:** `MACHINES_SPEC.md`
(`pull_events`, 90 days), `RUN_HISTORY_SPEC.md` (`version_runs`).

The playbook's Overview draws its charts from the last 100 run reports and the all-time fetch
count, because nothing else exists. It cannot draw fetches over time, compare a period with the one
before it, or show how long runs take. One read-only endpoint gives it all three.

## Facts (verified in the code, 2026-11-02)

- Every counted pull writes `pull_events(playbook_id, version_id, pulled_at, kind, identity_key,
  ...)`, kept 90 days (`AUDIT_RETENTION`, `prune-pulls`), indexed on `(playbook_id, pulled_at)`.
- A run report is a `version_runs` row (`status` in ok/failed/clean/drift, `seconds`,
  `reported_at`), indexed on `(version_id, reported_at)`; at most 100 are kept per version
  (`RUN_HISTORY_SPEC.md`), so run counts here are counts of kept reports.
- Who may read a playbook's pulls and runs: **view** on its workspace (`ListMachines`,
  `ListRuns`).

## Decisions

| # | Decision | Reason |
|---|---|---|
| **S1** | `GET /api/v1/playbooks/{id}/stats?days=30&tz=Europe/Minsk`. `days` 1-90 (pull events live 90 days), default 30; `tz` an IANA zone, default `UTC`, refused with 422 when unknown | Days are the reader's days: a run at 23:50 in Minsk belongs to that evening, not to tomorrow in UTC |
| **S2** | `days`: one entry per calendar day of the window, oldest first, **every day present** (zeros included): `fetches`, `identities` (distinct `identity_key`), `runs` by status, `seconds_median` and `seconds_p95` of that day's runs (null without runs) | A chart must not have to invent the missing days; a missing day and a zero day are different claims |
| **S3** | `current` and `previous`: totals of the window and of the window of the same length before it - `fetches`, `identities`, `runs`, `finished` (ok + clean) | The KPI tiles compare with the period before; computing it on the server keeps one definition of "finished" |
| **S4** | **View**, through the same check as the machines list; a playbook that does not exist is 404 | The numbers are aggregates of what the machines list and run history already show to the same people |
| **S5** | Read-only, no new table, no cache; two grouped queries on the existing indexes | The window is at most 90 days of one playbook; the indexes already lead with the playbook and the time |

## Response

```json
{
  "days": [
    {"day": "2026-11-01", "fetches": 4, "identities": 2,
     "runs": {"ok": 1, "clean": 0, "drift": 1, "failed": 0},
     "seconds_median": 3, "seconds_p95": 7}
  ],
  "current": {"fetches": 19, "identities": 4, "runs": 11, "finished": 7},
  "previous": {"fetches": 0, "identities": 0, "runs": 0, "finished": 0}
}
```

## Tests that must exist

- A pull and a run at 23:30 UTC land on the next day for `tz=Europe/Minsk` and on the same day for
  `UTC`.
- Every day of the window is present, zeros included; a pull just before the window counts in
  `previous`, not in `current`.
- `identities` counts each identity once per day however often it pulled.
- A run of another playbook never counts.
- An unknown `tz` and `days=0` / `days=91` answer 422; an outsider gets the same answer as for the
  machines list.

## Out of scope

B2-B5 (run history beyond 100, workspace statistics, per-step outcomes over all runs, heartbeat
history). Caching.
