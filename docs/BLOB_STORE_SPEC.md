# Blob store - facts and compiled scripts by hash

**Written:** 2026-11-01. **Status: spec**, not reviewed. **Governs:** `AGENT_PLATFORM.md` A0.2.
**Builds on:** `FLEET_SPEC.md` (E7, E10), `PIPELINE_SPEC.md` (stored scripts), `TASK_QUEUE_SPEC.md`
(the caller's unit of work). **Amends:** `AGENT_PLATFORM.md` A0.2 in two places - "reference-counted
deletion is not needed yet (nothing deletes)" (BS6) and `compiled_scripts.blob_hash` (BS8).

Two things in the database are large, immutable once written, and addressed by a hash we already
compute: a machine's facts (up to 2 MiB, `FLEET_SPEC.md` E10) and a version's compiled script. Today
both live inline in their rows. A3 adds per-step job output and A4 adds change-request manifests,
which have the same shape. This spec adds one place for such bytes and moves the two existing ones
into it, without changing a byte that `/pull` serves or a field the API returns.

## Facts (verified in the code, 2026-11-01)

- `compiled_scripts(version_id pk, script text, byte_size, content_hash, compiler_version,
  gate_version, created_at)`. `CompiledScript.build` derives `content_hash =
  sha256(script.encode()).hexdigest()`; it is also the `/pull` ETag. The table has no update path.
  Readers: `PullScript`, `SignScript`, `GetVersionScript`, `CompileTarget` - all through
  `CompiledScriptRepository.get`.
- `machines.facts jsonb`, `facts_hash varchar(64)`, `facts_at`. `facts_document` validates against
  `Facts` and hashes the canonical JSON of the **whole** document (`json.dumps(sort_keys=True,
  separators=(",", ":"))`).
- The document carries three fields that change on every collection: `collected_at`,
  `uptime_seconds` and `disks[].free_mb`.
- The agent (`cli/internal/facts/facts.go`, `Facts.Hash`) hashes the document **without**
  `collected_at`, `uptime_seconds` and `disks`, and sends facts when that hash changes or every
  6 hours (`cli/internal/agent/fleet.go`, `factsEvery`). So an unchanged machine still sends a full
  document four times a day, and the server stores it each time.
- `browse` (the Fleet list) loads `machines.facts` for every row of the page - up to 2 MiB each - to
  show `os` and `arch` (`routers/fleet.py`, `_summary_fields`), and searches `facts->'hostname'`.
  `by_credential`, which every heartbeat calls, loads it too.
- `facts_hash` is not in any API response.

## Decisions

### The store

| # | Decision | Reason |
|---|---|---|
| **BS1** | `BlobStore` is an application port: `put(data: bytes) -> str` (the lowercase hex SHA-256), `get(hash) -> bytes \| None`, `get_many(hashes) -> dict[str, bytes]`. No delete on the port | The hash is the identity, as in the step CAS; callers never choose a key. Deletion is the sweep's (BS6), never a use case's |
| **BS2** | The adapter is Postgres, `blobs(hash char(64) pk, size int, data bytea, created_at, touched_at)`, and `put` runs in the **caller's unit of work**: `INSERT ... ON CONFLICT (hash) DO UPDATE SET touched_at = now()` | The reference and its bytes commit together or not at all. A store outside the transaction (S3) would need the order "bytes first, then the reference" and the sweep to clean up after rollbacks; that adapter is out of scope, and BS6 already tolerates it |
| **BS3** | `data` uses `COMPRESSION lz4`; nothing compresses in the application | Scripts and package lists compress well; doing it in Postgres keeps `size` the real byte count and the hash over the real bytes |
| **BS4** | A referencing column is a **foreign key** to `blobs(hash)`, `ON DELETE RESTRICT` | The database, not a convention, guarantees that nothing points at a missing blob - including during a sweep that races a write |
| **BS5** | `get` of a missing hash returns `None`; a caller that holds a reference treats that as a defect and raises | With BS4 it cannot happen; if it does, a 500 is right and silence is not |

### Lifetime

| # | Decision | Reason |
|---|---|---|
| **BS6** | **Blobs are deleted.** `python -m src.app.jobs prune-blobs` (daily) deletes blobs with `touched_at < now() - 1 day` that no foreign key references, in batches, `SKIP LOCKED` | The plan's "nothing deletes" is false for facts: every change of a machine's facts leaves the previous document unreferenced, and with BS7 alone that is still a new document whenever packages or services change |
| **BS7** | A sweep that loses a race to a writer fails on BS4 for that row and skips it; a writer that loses the race gets a `put` that re-inserts. `touched_at` makes both rare | Correctness comes from the foreign key; the grace period only keeps the retry path cold |

### Facts

| # | Decision | Reason |
|---|---|---|
| **BS8** | Facts split in two. The **stable** part - everything except `collected_at`, `uptime_seconds` and `disks` - is the blob, and `machines.facts_hash` is the SHA-256 of its canonical JSON and a foreign key to it. The **volatile** part is a small column, `machines.facts_volatile jsonb` (`{collected_at, uptime_seconds, disks}`, at most 20 disks) | It is the split the agent already makes in `Facts.Hash`. An unchanged machine then writes no blob and touches a few hundred bytes; without the split, `collected_at` alone makes every send a new 2 MiB blob |
| **BS9** | The API answers facts exactly as today: one `facts` object, the stable part and the volatile part merged. `docs/openapi.json` does not change | The frontend and the CLI see nothing; the split is storage, not contract |
| **BS10** | Summary columns `facts_hostname`, `facts_os_id`, `facts_os_version_id`, `facts_arch`, written with the facts. `browse` and `by_credential` read no blob; only `GET /machines/{id}` does | The Fleet list stops reading up to 2 MiB per row to print two words, and the heartbeat stops reading the document it is about to replace |
| **BS11** | `Machine` loses `facts` and gains the summary fields and `facts_hash`; the detail endpoint reads the document through `MachineRepository.facts_of(machine_id)` | The entity is loaded on every heartbeat; the document is needed on one page |

### Compiled scripts

| # | Decision | Reason |
|---|---|---|
| **BS12** | `compiled_scripts.content_hash` **is** the blob key and becomes the foreign key; no `blob_hash` column. `script` is dropped in the contract release | `content_hash` is already `sha256(script.encode())`. A second column holding the same value is a place for the two to disagree |
| **BS13** | `CompiledScript` keeps `script: str`; the repository joins the blob and decodes UTF-8. Nothing above the repository changes | Four use cases read the script; none of them needs to know where it lives |
| **BS14** | The served bytes and the ETag of every existing version are identical before and after, proved by a test over a migrated database | A pinned link that changes content is not pinned (`compiled_script.py`); this is the one property the move must not touch |

### Rollout

| # | Decision | Reason |
|---|---|---|
| **BS15** | Two releases. **Expand** (this PR): create `blobs`, add the new columns, backfill, add the foreign keys, read from the blob, and **keep writing** `compiled_scripts.script` and `machines.facts`. **Contract** (a later PR, after one deploy): stop writing them and drop them | `deploy.sh` rolls the API while the old one still serves; the old code reads the old columns until it is gone |
| **BS16** | Scripts are backfilled in SQL (`encode(sha256(convert_to(script, 'UTF8')), 'hex')`); the migration **aborts** if any computed hash differs from `content_hash` | If they differ, BS12 is wrong for that row and the move must stop before it serves different bytes |
| **BS17** | Facts are backfilled in Python inside the migration, in batches of 500 machines, with the same `Facts` model and canonical form as the application | The new `facts_hash` has a new definition (BS8), which SQL cannot reproduce from `jsonb` text |

## Model

```
blobs
  hash         char(64)     pk             lowercase hex sha256 of data
  size         int          not null       check (size = octet_length(data))
  data         bytea        not null       compression lz4
  created_at   timestamptz  not null default now()
  touched_at   timestamptz  not null default now()

  ix_blobs_touched   (touched_at)

machines
  + facts_volatile        jsonb         null
  + facts_hostname        varchar(255)  null
  + facts_os_id           varchar(64)   null
  + facts_os_version_id   varchar(64)   null
  + facts_arch            varchar(32)   null
    facts_hash            -> fk blobs(hash) on delete restrict   (new meaning, BS8)
  - facts                                                         (contract release)

compiled_scripts
    content_hash          -> fk blobs(hash) on delete restrict
  - script                                                        (contract release)
```

**Sweep** (one batch):

```sql
DELETE FROM blobs WHERE hash IN (
  SELECT b.hash FROM blobs b
  WHERE b.touched_at < now() - interval '1 day'
    AND NOT EXISTS (SELECT 1 FROM machines m WHERE m.facts_hash = b.hash)
    AND NOT EXISTS (SELECT 1 FROM compiled_scripts c WHERE c.content_hash = b.hash)
  LIMIT 500 FOR UPDATE SKIP LOCKED)
```

Each new referencing table adds its `NOT EXISTS` here and its foreign key; a test lists the foreign
keys to `blobs` and fails if the sweep does not name each of them.

## Code

| Layer | Path | What |
|---|---|---|
| application | `common/ports/blob_store.py` | `BlobStore` |
| application | `fleet/use_cases.py` | `facts_document` returns `(stable, volatile, summary, hash)`; enrol and heartbeat `put` the stable part only when `hash != machine.facts_hash` |
| domain | `fleet/machine.py` | `Machine` without `facts` (BS11) |
| infrastructure | `blobs/postgres_blob_store.py` | the adapter, on the request session |
| infrastructure | `persistence/sqlalchemy/repositories/machine_repository.py` | summary columns in `browse`, `facts_of` |
| infrastructure | `persistence/sqlalchemy/repositories/compiled_script_repository.py` | `add` puts the blob; `get` joins it |
| infrastructure | `persistence/sqlalchemy/migrations/versions/…_blobs.py` | BS15-BS17 |
| presentation | `routers/fleet.py` | summary from the columns; detail merges stable and volatile |
| entrypoint | `src/app/jobs/__main__.py` | `prune-blobs`; `deploy/crontab.example` gains it daily |

## Tests that must exist

- **Same bytes**: for versions compiled before the migration, `/pull` returns the same body and the
  same ETag after it (BS14), and so do the signature and `GET /versions/{id}/script`.
- **Backfill guard**: a `compiled_scripts` row whose `content_hash` does not match its script makes
  the migration fail instead of continuing (BS16).
- **Unchanged facts write no blob**: two heartbeats whose facts differ only in `collected_at`,
  `uptime_seconds` and `free_mb` leave one blob and update `facts_volatile` (BS8).
- **Same document out**: `GET /machines/{id}` after the migration returns the facts it returned
  before, field for field (BS9).
- **The list reads no blob**: the statements `GET /machines` and a heartbeat issue, captured with a
  SQLAlchemy `before_cursor_execute` listener, never name `blobs` or `facts` (BS10).
- **The sweep keeps what is referenced**: an old unreferenced blob is deleted; an old referenced one
  and a fresh unreferenced one are not (BS6).
- **The sweep names every reference**: every foreign key to `blobs` in the catalog appears in the
  sweep (the guard under Model).
- **The race**: a sweep that tries to delete a blob a concurrent transaction has just referenced
  leaves the reference valid (BS4, BS7).

## Out of scope

An object-store adapter (S3, GCS) - BS2 says what it would need. The `/pull` byte cache, PgBouncer and
OpenTelemetry (A0.3). Job output and change-request manifests (A3, A4, which will be the next
references). Changing what the agent sends or how it hashes - BS8 follows the agent rather than
changing it. Compression levels, deduplication across workspaces as a product feature, and any API
for blobs.

## Open questions

1. Should the agent stop resending unchanged facts every 6 hours now that the server writes nothing
   for them? It costs bandwidth only; the 6-hour resend also repairs a server that lost the
   document, which BS4 now makes impossible. A CLI change, so `CLI_SPEC.md` decides it.
2. Is one day the right grace for the sweep? It only has to outlast the longest transaction that
   `put`s a blob and references it later; today that is one request.
