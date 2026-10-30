# Playbook insights — script view, pull stats, tags, search

**Written:** 2026-10-29. **Status: built** 2026-10-30 (migration `e41d7a9c2f58`). First of three PRs agreed with the
customer on 2026-10-29 (then: frontend surfaces incl. IP-rules screen, templates and diff; then AI
generation and explain behind a port with a fake adapter — real provider when a key exists).

## Decisions

| # | Decision |
|---|---|
| **S1** | `GET /api/v1/versions/{id}/script` — owner-only (403 otherwise), JSON `{script, content_hash, byte_size, compiler_version, gate_version, created_at}`; `409 version_not_compiled` for a pre-gate version; readable for revoked versions (owner history) |
| **P1** | A pull is counted for a **GET that passes every check**, answering 200 **or 304** (a 304 is a run from a cached copy). HEAD, refusals and throttled requests are not counted. `PullScript.execute(..., count=request.method == "GET")`, recorded before the ETag comparison |
| **P2** | Table `version_pull_stats(version_id PK FK→versions CASCADE, pull_count bigint, last_pulled_at timestamptz)`; one atomic `INSERT … ON CONFLICT DO UPDATE SET pull_count = pull_count + 1` |
| **P3** | Recording **fails open**: a stats error is logged and never changes the response |
| **P4** | No IP or user agent stored — counts only. An audit log is a separate Phase 4 feature |
| **P5** | Exposed as `pulls: {count, last_pulled_at}` on every version shape, and aggregated (sum / max over all versions) on the playbook summary |
| **T1** | Tags: trimmed, lowercased, deduped, `[a-z0-9][a-z0-9-]{0,31}`, at most 10 per playbook. `PUT /api/v1/playbooks/{id}/tags {tags}` replaces the set; `[]` clears |
| **T2** | Tags are live playbook metadata — not frozen into versions, not hashed, and **do not touch `updated_at`** (tagging old playbooks must not reorder the list) |
| **T3** | `GET /api/v1/tags` → the owner's tags with counts, alphabetical (filter chips). Not under `/playbooks/…`, which would collide with `/{playbook_id}` |
| **Q1** | `GET /api/v1/playbooks?q=&tag=` — `q` case-insensitive title substring (1–100 chars, LIKE wildcards escaped), `tag` exact; AND-combined; `total` reflects the filter |
| **R1** | `tags` and `pulls` must be correct on **every** response that carries a summary, writes included. They are **required** DTO fields, never defaulted, so a call site that forgets them is a type error rather than a silent "no tags, never pulled". Reads and the rename/access/tags writes go through one `PlaybookInsights` service (one query per kind of fact, never per row). Create and mint pass empty values **by construction** — the ids were generated in that transaction and nobody holds them yet — the same way they pass `pullable=True` |

## Tests to write (each mutation-checked)

Concurrent pulls → exact count (upsert atomicity); HEAD and a 404/410/429 do not count; 304
does; a stats-table failure still answers 200; `q` with `%`/`_` matches literally; tag set
replace is idempotent and does not move `updated_at`; script endpoint 403 for a stranger and
409 pre-gate; purge/delete cascade removes stats and tags.

## As built

- `version_pull_stats` and `playbook_tags`, both `ON DELETE CASCADE` (the purge deletes with a
  plain DELETE) and both with a CHECK mirroring the domain. `last_pulled_at` is
  `greatest(old, new)`, so a slow request finishing late cannot move it backwards.
- Recording goes through the `PullCounter` port, whose adapter opens a session of its own and
  commits it: the pull's request transaction is read-only and never committed, and a failed
  insert must not leave it aborted.
- `SetPlaybookTags` takes the playbook **row lock**: the replace is a delete and an insert, and
  two interleaved replacements would collide on the primary key. The lock does not touch
  `updated_at` (T2).
- An empty `q` is a 422 (`min_length=1`) rather than "no filter", so a client bug that sends
  `q=` is visible.
- Every test above was seen red under its own mutation (19 mutations, all killed).

## Also fix in passing

`application/playbooks/dto/playbook_dto.py` docstring still says no DTO carries `visibility`.
