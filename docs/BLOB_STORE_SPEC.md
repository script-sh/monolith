# Blob store - facts and compiled scripts by hash

**Written:** 2026-11-01, revised after spec-critic rounds 1 and 2. **Status: built** - R1 `1e6670ac5b57`, R2 `41ba4460fb4a`, R3 `dec6a62bff22`. **Governs:**
`AGENT_PLATFORM.md` A0.2. **Builds on:** `FLEET_SPEC.md` (E7, E10), `PIPELINE_SPEC.md` (stored
scripts), `DEPLOY_SPEC.md` (P7, rollback), `TASK_QUEUE_SPEC.md` (the caller's unit of work).
**Amends:** `AGENT_PLATFORM.md` A0.2 in three places - "nothing deletes" (BS6), `exists(hash)` on the
port (BS1) and `compiled_scripts.blob_hash` (BS12) - and its one-step expand/contract (BS15).

Two things in the database are large, immutable once written, and addressed by a hash we already
compute: a machine's facts (up to 2 MiB, `FLEET_SPEC.md` E10) and a version's compiled script. Today
both live inline in their rows. A3 adds per-step job output and A4 adds change-request manifests,
which have the same shape. This spec adds one place for such bytes and moves the two existing ones
into it, without changing a byte that `/pull` serves or a field the API returns.

## Facts (verified in the code, 2026-11-01)

- `compiled_scripts(version_id pk, script text, byte_size, content_hash varchar(64), compiler_version,
  gate_version, created_at)`; `version_id` cascades from `playbook_versions`. `CompiledScript.build`
  is the only place the hash is derived: `sha256(script.encode()).hexdigest()`; it is also the `/pull`
  ETag. Rows are written only by `CompiledScriptRepository.add`, which has no update path; no
  migration writes the table. Every script embeds its own version id, so two versions never share
  a hash and scripts never deduplicate.
- Script readers through `CompiledScriptRepository.get`: `PullScript` (and `SignScript` through it),
  `GetVersionScript`, `CompileTarget`; and three that only ask whether a row exists (`pullable` in
  `edit_playbook.py`, `read_playbooks.py` twice).
- `machines.facts jsonb`, `facts_hash varchar(64)`, `facts_at`; machines cascade from their
  workspace. `facts_document` validates against `Facts` and hashes `json.dumps(document,
  sort_keys=True, separators=(",", ":"))` of the **whole** `model_dump(mode="json", by_alias=True)`.
  Every field but `schema`, `hostname`, `os` and `collected_at` has a default, so the dump always
  carries every key (`packages: null` when absent).
- The document carries three fields that change on every collection: `collected_at`,
  `uptime_seconds` and `disks[].free_mb`.
- The agent (`cli/internal/facts/facts.go`, `Facts.Hash`) hashes without `collected_at`,
  `uptime_seconds` and `disks`, and sends facts when that hash changes or every 6 hours
  (`cli/internal/agent/fleet.go`, `factsEvery`). An unchanged machine still sends a full document
  four times a day, and the server rewrites it each time.
- `browse` (the Fleet list) and `by_credential` (every heartbeat) load `machines.facts` whole; the
  list uses it for `os` and `arch` and searches `facts->'hostname'`. `GET` and `PATCH
  /machines/{id}` both answer the document, through `Fleet.get` and `Fleet.update`.
- `facts_hash` is in no API response.
- Deploys roll the API while the migrator runs, and an image rollback serves the new schema with
  the previous code (`DEPLOY_SPEC.md` P7). Every migration so far is SQL only and reversible; the
  suite downgrades to base.

## Decisions

### The store

| # | Decision | Reason |
|---|---|---|
| **BS1** | `BlobStore` is an application port with `put(data: bytes) -> str` (lowercase hex SHA-256) and `get(hash) -> bytes \| None`. No `exists`, no delete | The hash is the identity, as in the step CAS. `exists` invites "check, then reference without putting", which is the one race BS7 cannot survive; deletion is the sweep's alone |
| **BS2** | The adapter is Postgres: `blobs(hash varchar(64) pk, size int, data bytea, created_at, touched_at)`, an ORM model like every table. `put` runs in the **caller's unit of work** as a statement executed at once - `INSERT ... ON CONFLICT (hash) DO UPDATE SET touched_at = now()`, never a pending `session.add` - so it precedes the reference whatever the ORM's flush order | The bytes and the row that names them commit together or not at all. An object-store adapter would have to put first and leave rollbacks to the sweep; it is out of scope |
| **BS3** | `data` uses `COMPRESSION lz4`; nothing compresses in the application | Scripts and package lists compress well; the hash and `size` stay over the real bytes |
| **BS4** | Every column that names a blob gets a **foreign key** to `blobs(hash)`, `ON DELETE RESTRICT`, and an index | The database, not a convention, guarantees nothing points at a missing blob; the index is what the restrict check and the sweep read |
| **BS5** | **The rule:** a reference to a blob is written only in a transaction that `put` that blob first | A `put` takes the blob's row lock through `ON CONFLICT DO UPDATE`, which is what makes BS7 hold |

### Lifetime

| # | Decision | Reason |
|---|---|---|
| **BS6** | **Blobs are deleted.** `python -m src.app.jobs prune-blobs` (daily) deletes, in batches of 500, blobs with `touched_at < now() - 1 day` that nothing references | Every facts change leaves the previous document unreferenced; a purged private playbook cascades its compiled scripts away; a deleted workspace cascades its machines |
| **BS7** | The sweep is race-safe under BS5: a writer that `put` first holds the row lock the sweep's `SKIP LOCKED` skips; a writer that commits after the sweep's snapshot has moved `touched_at`, which the sweep's `DELETE` re-checks; a sweep that locks first makes the writer's `ON CONFLICT` wait and then insert afresh. A `23503` can only come from a reference written against BS5; it aborts that batch, which the job logs and retries once in a new transaction | Correctness comes from the foreign key and the rule; the grace period only keeps the contended path cold |

### Facts

| # | Decision | Reason |
|---|---|---|
| **BS8** | Facts split in two. The **stable** part is the `model_dump` minus `collected_at`, `uptime_seconds` and `disks`; its blob is exactly `json.dumps(stable, sort_keys=True, separators=(",", ":")).encode()` and `machines.facts_hash` is that blob's hash. The **volatile** part is `machines.facts_volatile jsonb` (`{collected_at, uptime_seconds, disks}`, at most 20 disks) | The agent already draws this line. An unchanged machine then writes no blob; without the split `collected_at` alone makes every send a new 2 MiB blob. Two machines with identical stable facts share one blob |
| **BS9** | The API answers facts as today: one object. The repository's `facts_of` merges the stable part and the volatile part and re-dumps them through `Facts`; `Fleet` passes the result on and the router only serialises it. Values, defaults and `null`s are unchanged; key order becomes the model's (today it is jsonb's), which no client relies on. `docs/openapi.json` does not change | The frontend and the CLI see nothing |
| **BS10** | Summary columns `facts_hostname`, `facts_os_id`, `facts_os_version_id`, `facts_arch`, written with the facts. The list and the hostname search (`ILIKE` on the column instead of the jsonb field) read them; `machines.facts` is mapped `deferred`, so no list query and no heartbeat loads the document; the fallback read of it is an explicit `select`, never a lazy load, which an `AsyncSession` refuses | The Fleet list stops reading up to 2 MiB per row to print two words, and the heartbeat stops reading the document it is about to replace |
| **BS11** | `Machine` loses `facts` and gains the summary fields and `facts_volatile`. `Fleet.get` and `Fleet.update` return a `MachineDetail(listing, facts)`; the document comes from `MachineRepository.facts_of(machine)` | `GET` and `PATCH` both answer the document; the heartbeat needs none of it |

### Compiled scripts

| # | Decision | Reason |
|---|---|---|
| **BS12** | `compiled_scripts.content_hash` **is** the blob key; no `blob_hash` column | It is already `sha256(script.encode())`; a second column with the same value is a place for the two to disagree |
| **BS13** | `CompiledScript` keeps `script: str`; the repository reads the blob and decodes UTF-8. `compiled_scripts.script` is mapped `deferred` and read by an explicit `select` only when the blob is missing. A `pullable` check uses `exists_for` and reads no script | Nothing above the repository changes, and existence checks stay one narrow query |
| **BS14** | The served bytes and the ETag of every version are identical whichever column they come from, proved for non-ASCII text and on the `304` path | A pinned link that changes content is not pinned (`compiled_script.py`) |

### Rollout

| # | Decision | Reason |
|---|---|---|
| **BS15** | **Three releases**, each deployed before the next is merged, each one's schema safe under the previous one's code (table below) | The previous code serves during the migration and after an image rollback; a foreign key or a dropped column in the same release as the code that needs it breaks that code |
| **BS16** | The R2 script backfill is SQL: `INSERT INTO blobs SELECT content_hash, octet_length(convert_to(script,'UTF8')), convert_to(script,'UTF8') ... ON CONFLICT DO NOTHING`; the migration **aborts** if any `encode(sha256(convert_to(script,'UTF8')),'hex') <> content_hash` or any `byte_size` differs | If they differ, BS12 is wrong for that row and the move must stop before it serves different bytes |
| **BS17** | The R2 facts backfill is Python inside the migration, standard library only (no application import, as every migration so far): for each machine with `facts`, drop the three volatile keys, canonicalise as BS8, put the blob, set `facts_hash` and `facts_volatile`, and rewrite the summary columns of **every** machine (an R1 → R0 image rollback may have left them stale). Alembic runs it in one transaction; batches of 500 bound memory only. A stored document is already the validated dump, so nothing is re-validated and no row can fail | The new `facts_hash` has a new definition that SQL cannot reproduce from `jsonb` text. A test proves the migration's canonical form equals `facts_document`'s |

| Release | Schema | Code | Safe with the previous code because |
|---|---|---|---|
| **R1 expand** (this PR) | `blobs`; `machines.facts_volatile` and the four summary columns, backfilled in SQL from `facts`; no foreign key | Writes the old columns **and** the new ones, `put`ting the blob first (BS5). Reads the blob, falling back to the old column when it is missing - for facts, also when `facts_volatile` is unset, which R1 does not backfill. `facts` and `script` mapped `deferred`. Summary columns read with no fallback | R0 code writes only the old columns, which R1 leaves intact; R1 reads fall back for anything R0 wrote. A machine R0 wrote during the roll shows stale or empty `os`/`arch` in the list until its next facts send (≤ 6 h) |
| **R2 contract-1** | Backfill blobs for every row (BS16, BS17), indexes, foreign keys (BS4); `compiled_scripts.script` nullable | Stops writing and mapping `facts` and `script`; reads the blob only; `prune-blobs` | R1 code always puts before it references, so it satisfies the keys; it still writes `script`, which is merely nullable |
| **R3 contract-2** | Drop `compiled_scripts.script` and `machines.facts` | Unchanged from R2 | R2 code maps neither column |

## Rollback

`deploy.sh API_IMAGE=<previous>` cannot roll these releases back: it starts the previous image's
`migrator`, which runs `alembic upgrade head` against a revision it does not know, fails, and holds
`api` and `worker` behind it. And a downgrade before the image rollback runs the newer code on the
older schema, which the release table never checks. So a rollback is two steps, one release at a
time, image first:

1. **The image, without the migrator:** `docker compose -f docker-compose.yml -f
   deploy/compose.prod.yml --env-file deploy/.env.prod up -d --no-deps api worker` with
   `API_IMAGE` set to the previous release. The previous code now runs on the newer schema, which
   BS15 makes safe.
2. **The schema, only if wanted, with the newer image** (the only one that knows the revision):
   `docker compose ... run --rm -e API_IMAGE=<newer> migrator alembic downgrade <previous revision>`.

What each downgrade does, under the previous release's code:

- **R1 → R0** drops `blobs` and the new columns. Lossless: R1 dual-writes, so the old columns are
  complete, and R0 never reads the new ones.
- **R2 → R1** drops the keys and indexes, refills what R2 code stopped writing - `script =
  convert_from(blobs.data, 'UTF8')` and `facts = convert_from(blobs.data, 'UTF8')::jsonb ||
  facts_volatile` - and makes `script` not null again; R1 code, running by then, writes `script` on
  every insert. Remove the `prune-blobs` cron line first: the R1 image has no such job.
- **R3 → R2** re-adds both columns and refills them the same way.

Without step 2, an image rolled back from R1 to R0 leaves the summary columns of machines it then
writes stale until R1 returns; R2's backfill rewrites them for every machine (BS17).
`DEPLOY_SPEC.md`'s rollback rule says the same for every release that changes the schema.

## Model

```
blobs
  hash         varchar(64)  pk             lowercase hex sha256 of data
  size         int          not null       check (size = octet_length(data))
  data         bytea        not null       compression lz4
  created_at   timestamptz  not null default now()
  touched_at   timestamptz  not null default now()
  ix_blobs_touched_at (touched_at)

machines
  + facts_volatile        jsonb         null          R1
  + facts_hostname        varchar(200)  null          R1
  + facts_os_id           varchar(64)   null          R1
  + facts_os_version_id   varchar(64)   null          R1
  + facts_arch            varchar(32)   null          R1
    facts_hash            new meaning (BS8) from R1; fk blobs(hash) + index from R2
  - facts                                              R3

compiled_scripts
    content_hash          fk blobs(hash) + index       R2
    script                nullable R2, dropped R3
```

**Sweep** (one batch, R2):

```sql
DELETE FROM blobs WHERE hash IN (
  SELECT b.hash FROM blobs b
  WHERE b.touched_at < now() - interval '1 day'
    AND NOT EXISTS (SELECT 1 FROM machines m WHERE m.facts_hash = b.hash)
    AND NOT EXISTS (SELECT 1 FROM compiled_scripts c WHERE c.content_hash = b.hash)
  LIMIT 500 FOR UPDATE SKIP LOCKED)
AND touched_at < now() - interval '1 day'
```

Each new referencing table adds its `NOT EXISTS` here, its key and its index; a test lists the
foreign keys to `blobs` and fails if the sweep does not name each of them.

## Code

R1:

| Layer | Path | What |
|---|---|---|
| application | `common/ports/blob_store.py` | `BlobStore` |
| application | `fleet/use_cases.py` | `facts_document` returns the document, the stable bytes, their hash and the volatile part; enrol always and heartbeat on a changed hash `put` the stable blob; `Fleet.get` and `Fleet.update` return `MachineDetail` |
| application | `playbooks/use_cases/read_playbooks.py`, `edit_playbook.py` | the three `pullable` checks use `exists_for` |
| domain | `fleet/machine.py`, `fleet/facts.py` | `Machine` without `facts`; `MachineDetail`; `facts_of`; the split, the canonical form and the merge |
| infrastructure | `blobs/postgres_blob_store.py`, `persistence/sqlalchemy/models/blob_model.py` | the adapter on the request session, the model |
| infrastructure | `persistence/sqlalchemy/models/fleet_model.py`, `compiled_script_model.py` | the new columns; `facts` and `script` deferred |
| infrastructure | `persistence/sqlalchemy/repositories/machine_repository.py` | summary columns in `browse`, `facts_of` with its fallback |
| infrastructure | `persistence/sqlalchemy/repositories/compiled_script_repository.py` | `add` puts the blob first; `get` reads it with its fallback |
| infrastructure | `persistence/migrations/versions/…_blob_store.py` | the R1 schema and the SQL backfill of the summary columns |
| presentation | `routers/fleet.py` | summary from the columns; `GET` and `PATCH` serialise `MachineDetail` |

R2: the migration (BS16, BS17, keys, indexes), the repositories without the old columns, `prune-blobs`
in `src/app/jobs/__main__.py` and its daily line in `deploy/crontab.example`.

`DESIGN.md` §3 and `FLEET_SPEC.md` gain a line each when R1 lands.

## Tests that must exist

R1:
- **Same bytes**: a version's `/pull` body and ETag are identical when read from the blob and when
  the blob is missing and the column serves - for a script with non-ASCII text, and the `304` path
  answers on the same ETag (BS14).
- **Unchanged facts write no blob**: two heartbeats whose facts differ only in `collected_at`,
  `uptime_seconds` and `free_mb` leave one blob and change `facts_volatile` (BS8).
- **Identical machines share a blob**: two machines enrolled with identical stable facts store one
  blob (`AGENT_PLATFORM.md`, tests that must exist).
- **Same document out**: `GET` and `PATCH /machines/{id}` answer the facts that were sent, field for
  field, both for a machine written by R1 and for one with only the old column (BS9, the fallback).
- **No document on the hot paths**: the statements `GET /machines` and a heartbeat issue, captured
  with a `before_cursor_execute` listener, never select `machines.facts` as a column or read `blobs`
  (BS10).
- **Canonical form**: a stable blob's bytes hash to `facts_hash`, and its bytes equal what
  `facts_document` produces for the same input (the contract BS17 relies on).
- **Summary backfill**: a machine inserted before the R1 migration has its summary columns after it.

R2 (with its PR): the backfill guard aborts on a mismatched script (BS16); the migration's facts
canonical form equals `facts_document`'s on a stored document (BS17); the sweep keeps what is
referenced and fresh, and deletes what is neither (BS6); the sweep names every foreign key to `blobs`;
both lock orderings of the race leave every reference valid (BS7); R2 downgrades and reapplies with
the refill.

## As built

- **R1**: `PostgresBlobStore` (`infrastructure/blobs/`), `CompiledScriptRepository` puts through it
  in `add`, the fleet use cases through the `BlobStore` port; `facts_of` and the script read fall
  back with explicit selects.
- **R2**: the migration backfills scripts in SQL behind the hash and size guard and facts in Python
  (stdlib only, keyset batches of 500), rewrites every summary row, then adds the indexes and keys
  and makes `script` nullable. The ORM no longer maps `compiled_scripts.script` or `machines.facts`;
  `test_the_migration_matches_the_models` names those two as retiring until R3 drops them.
  `PostgresBlobSweep` (`prune-blobs`, `deploy/crontab.example` at 04:37) calls the SECURITY DEFINER
  function `prune_blobs(grace, batch)` (the runtime role cannot `DELETE` from `blobs`); its `NOT EXISTS`
  clauses name the same columns as `REFERENCES`, which a test compares with the catalog's foreign keys,
  so a new reference needs both the constant and a new revision of the function.
- Mutation-checked: hashing the whole document instead of the stable part, facts not deferred, the
  missing column fallback (R1); the sweep without one reference, the backfill without its guard
  (R2). Not caught by a test: the outer `touched_at` re-check of the sweep. The `FOR UPDATE` in its
  subquery already re-evaluates `touched_at` on a row a writer changed after the snapshot, so the
  outer check is a second guard; the interleaving that would separate them is not deterministic
  enough to test.
- **R3**: drops `compiled_scripts.script` and `machines.facts`; its downgrade re-adds both, nullable,
  and refills them from the blobs. The three releases went out one after another on a deployment
  that was only the developer's own stack; a fresh server applies all three at once.



An object-store adapter (S3, GCS). The `/pull` byte cache, PgBouncer and OpenTelemetry (A0.3); the
extra primary-key read `/pull` gains here is what that cache removes. Job output and change-request
manifests (A3, A4, the next references). Changing what the agent sends or how it hashes. Any API for
blobs.

## Open questions

1. Should the agent stop resending unchanged facts every 6 hours? After R2 the server writes nothing
   for them, so it costs only bandwidth. A CLI change; `CLI_SPEC.md` decides it. **Default: no
   change.**
2. Is one day the right grace for the sweep? It only has to outlast the longest transaction that
   `put`s a blob and references it later; today that is one request. **Default: one day.**
