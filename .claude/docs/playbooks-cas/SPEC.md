# Spec: playbooks-cas — CAS steps store + playbooks and immutable versioning

Spec version: **3.1 (r3.1)** — **APPROVED**, review closed — **DELIVERED** on
`feature/playbooks-cas`, C1–C13
Date: 2026-09-12
Branch (suggested): `feature/playbooks-cas`
Scope: `FEATURES.md` **Phase 1 (continued)** — *CAS steps store* and *Playbooks +
immutable versioning*, delivered as a full vertical slice with an HTTP API.

## Status

**Delivered.** Thirteen commits on `feature/playbooks-cas`. Three deviations from the plan
below, each made because the plan was wrong about an ordering rather than about a design:

1. **The three truncate fixtures were fixed in C5, not C10.** The ghost row starts existing
   in C5, so any fixture that wipes it is a landmine for every commit in between - and two
   of C5's own tests proved it immediately, passing alone and failing in a full run.
2. **`openapi.json` was regenerated in C11, not C13.** `openapi-check` runs inside
   `make check`, so deferring it would have left C11 and C12 failing §16's own rule that
   every commit leaves `make check` green.
3. **§13.20 and §13.23 were rewritten.** Both were written as specified, then run with the
   protection removed - the hash ordering, and the row lock - and both stayed green. The
   windows they target are microseconds wide and cannot be forced from outside the process.
   Each was replaced by a structural assertion that does fail when the protection is
   removed, and each kept its concurrency test as a smoke check whose docstring says what it
   does not prove.

4. **§13.32 lives in `tests/integration/test_migrations.py`, not beside §13.21.** The spec
   placed it with the purge tests; it shipped with the other constraint assertions, next to
   the one that reads the three `ck_` names back from the catalogue. It is an assertion about
   the schema rather than about the job, so it sits with its own kind - but the spec said
   otherwise and the difference is recorded here rather than left for a reader to notice.

Two claims in §15 were also wrong and are corrected in the shipped docs: `empty_version` and
`too_many_steps` are **unreachable over HTTP**, because the request schema answers
`validation_error` first. They remain domain errors for the non-HTTP caller Phase 2 brings.

Reviewed adversarially three times against the source. **r1:** 6 blocking, 12 advisory —
rejected. **r2:** all 18 closed, 1 new blocker (a property of decision 27), 5 advisory —
rejected. **r3:** all closed — **APPROVED**, 0 blocking, 0 advisory. The review is closed,
not abandoned; no further round is expected. Zero hallucinated file, symbol or line
references were found in any round. The canonicaliser (§4, §5.4) was re-audited end to end
in all three rounds, and no input could be constructed yielding two hashes for one logical
step or one hash for two.

§17 carries the eight things the reviewer flagged as unprovable on paper. Read it before C1.

## Changed in v3.1

Three prose corrections that change no code, plus §17. Applied after approval, so nothing
here was reviewed: the magnitude claim in §5.4 (the early rejection is up to the script's
**line count** in characters, not one line-ending); `module_not_registered` named as a
class in §15 because `ModuleNotRegisteredError` has no code of its own — it extends
`AppError`, whose `code` is `internal_error`, already documented at
`FRONTEND_INTEGRATION.md:213`; and the `ck` naming warning in §3.1 generalised from
`visibility` to all three `CheckConstraint`s. S14's word "harmless" narrowed to "harmless
*to the sweep*", since a stray-valued row that was semantically private would survive on
the ghost rather than be erased — the side of that trade decision 7 chooses.

## Changed in v3

r2 closed all six r1 blockers and all twelve r1 advisories. It was rejected on one new
blocker and five advisories.

| Change | Why |
|---|---|
| **The `visibility` partition is now made total twice, in opposite directions** (new **S14**): a `CHECK` constraint in §3.1, *plus* `reassign_non_private_to` matching **everything that is not `'private'`** while `delete_private_for_owner` matches **exactly `'private'`** | r2 *asserted* the partition was total and never established it. `NOT NULL` excludes only `NULL`, S11 declined a `CHECK`, and the spec itself broke the application-is-sole-writer premise in two places (§13.21 requires a direct-SQL write to this column; `Playbook.create` took an overridable parameter). One stray value wedges the purge permanently for every user, because the exception propagates before `commit()` and the sweep re-raises on the same row every run (**F-r2-1**) |
| The complement sits on the **reassignment** side, not the deletion side | An unrecognised value is not evidence that a row is private, and decision 7 exists to preserve content. If the `CHECK` is ever dropped, the failure mode is a playbook preserved on the ghost, not destroyed |
| `visibility` **removed as a parameter** from `Playbook.create` | Decision 27 gives it no API surface, so nothing legitimately passes it. Removing it makes §3.1's "written once, always `'public'`" true rather than aspirational (**F-r2-1**, part 3) |
| `PlaybookRepository.reassign_visible_to` **renamed** `reassign_non_private_to` | The old name implied a `= 'public'` match, which is exactly the non-total predicate F-r2-1 is about. The pair now reads as a total partition at the call site |
| §13.29 `test_ghost_account.py` **moved to `tests/e2e/`**; its `list_purgeable` assertion restated as an observable | Four of its five assertions need `client` and one needs `mailbox`, defined only in `tests/e2e/conftest.py:42-52` and `:89-97`. The root `tests/conftest.py:64-79` provides only `postgres_url`, `migrated_url`, `redis_endpoint`, so as an integration test it fails at **collection** (A-r2-1) |
| §5.4 restructured: the character bound is a **core-schema constraint evaluated first**, and the two `mode="after"` validators are **merged into one** | r2's numbered list was wrong about a third of itself — `max_length` is not a validator and runs before both. And for the one unit where being wrong is unrecoverable, resting on a library ordering convention no test in this repo pins is the wrong default when the explicit form costs nothing (A-r2-2, A-r2-2b) |
| §5.4's emptiness rule restored to r1's meaning: **whitespace-only is rejected, never stripped** | r2 reworded it to "non-empty after stripping" inside a numbered list whose other entries are rewrites — on the one field where a rewrite changes the hash (A-r2-3) |
| §13.9 gains the **non-ASCII key-sort** assertion | §4.3 states as a rule that sorting is code-point order and that a test must pin a non-ASCII case; no test discharged it (A-r2-4) |
| `InvalidStepHashError` **demoted** out of the frontend-facing error table | As structurally unreachable from user input as `AmbiguousPayloadKeysError`, which r2 carefully demoted with a written reason: no endpoint accepts a hash (decision 25) and `StepHash` is only ever built from a sha256 hexdigest or a stored column (A-r2-5) |
| One sentence added on `canonicalize`'s `None`-in-sequence behaviour (§4.2, §4.4) | Unreachable for every shipped schema; recorded where the first module with a nullable array would trip over it |
| A7 restated as **explanation, not fallback** | The merged validator is now the specified form, so A7 only records why the ordering question exists |

**Upheld in r2 review and unchanged:** the §9.1 unique-violation 500 ("the stronger reading
— better than what r1 asked for"); §15's D8 self-contradiction framing; and the whole
canonicaliser, re-audited end to end after two rounds of edits — the reviewer tried and
failed to construct an input yielding two hashes for one logical step or one hash for two,
and confirmed no non-ASCII character is *canonically* equivalent to ASCII `/`, `.` or a
newline (the full-width forms being NFKC-only), so only the length bound is affected,
exactly as §4.4 says.

**Raised and dismissed, left alone:** §13's out-of-sequence numbering; §13.21 requiring raw
SQL (correct, and evidence *for* F-r2-1); decision 14's restatement in §2.

## Changed in v2

r1 was rejected by adversarial review with six blocking findings; the product owner also
answered OQ-1 with **decision 27**.

| Change | Why |
|---|---|
| **Decision 27 lands `playbooks.visibility` as a column** (not in the API) | Resolves OQ-1. The purge job's correctness depends on splitting on exactly this column, which the owner-only-API argument for deferring it never covered. §2, §3.1, §3.4, §10 |
| §10.2 rewritten: **public → ghost, private → hard-delete** | Decision 12 as originally written is now expressible. OQ-1 deleted; §0's "blocking: 0" corrected (**F-r1-5**) |
| §10.4 now names **three** truncate sites, not one, plus the `count(*) FROM users == 0` assertion at `test_jobs.py:103` | Six purge tests in `tests/integration/test_jobs.py` would have failed on C10, falsifying §16's "every commit leaves `make check` green" (**F-r1-1**) |
| §11.1 adds `tests/unit/application/test_register_user.py:178` to the list of tests the reserved-check move breaks | The list claimed to be complete and was short by one, in a layer I had not checked (**F-r1-2**) |
| §4.5 and §5.4 reconciled on `\r`, with validator order pinned | They gave opposite rules; whichever ran first decided between a 422 and a silent rewrite, and the outcome is the stored step's **hash** (**F-r1-3**) |
| §11.1 and §12 revert instructions name **all four** reserved additions, and flag the revert as unsafe while the ghost row exists | `ghost` is the one entry with a guaranteed live holder — reverting as written killed every purge run (**F-r1-4**) |
| `Playbook.create` and `PlaybookVersion.mint` take an explicit `id` | Without it `mint` generates its own uuid4, so `current_version_id` ≠ `playbook_versions.id` and the deferred FK fails at COMMIT (**F-r1-6**) |
| §4.4 gains the **NFC-is-not-length-preserving** hazard; §7.4 fixes the "tighter bound" claim | Field bounds are checked pre-NFC while the stored string is post-NFC; and Pydantic `max_length` counts characters, so it is *looser* than a byte bound for non-ASCII (A-1, A-2) |
| §3.2 pre-flight widened to `confusable_skeleton` | A live holder of `gh0st` folds to skeleton `ghost` and would abort the migration with an opaque unique violation instead of the explicit message §3.2 promises (A-5) |
| §13 gains the fingerprint round trip (A-4) and a ghost-unreachability test (A-11); §1 counts corrected to **77** and **42** (A-9) | Untested claims, and miscounted evidence in the section whose authority rests on having counted |
| Smaller: A-3, A-7, A-8, A-10, A-12, and the §9.1 loose end | |

**Unchanged on purpose** since r1, having been raised and dismissed in review: §13 not being
titled "Critical Paths"; the file and commit count; `get_current()` returning `None`;
Pydantic in `domain/` (OQ-2); exposing `hash_id` (§8.9); `POST /{id}/delete` with
`confirm_title` (OQ-4).

## Summary

| | |
|---|---|
| Status | **COMPLETE** — implementable as written |
| Open questions | 5 (**blocking: 0**) — OQ-1 was the only blocking one and decision 27 resolved it |
| Contract changes | **YES** — see §11. One is frontend-visible (`username_reserved`, 422→409) |
| Cross-module impact | **YES** — `users` (reserved handles, ghost row), `PurgeAccounts`, `openapi.json`, **three** test fixtures |
| Recommended next step | re-review, then implement C1→C13 in order |

---

## 0. Baseline assessment

| Dimension | Assessment |
|---|---|
| Modules / services touched | `domain/steps`, `domain/playbooks` (new); `application/playbooks` (new); `infrastructure/persistence` (models, mappers, repositories, one migration); `presentation/api/v1` (2 routers, 1 schema module); `domain/users` (reserved handles); `application/jobs/purge_accounts`; `core/di`; `core/errors` (no change, only subclasses) |
| Contracts affected | **New tables** `modules`, `steps`, `playbooks`, `playbook_versions`, `playbook_version_steps`; **new HTTP surface** under `/api/v1/playbooks` and `/api/v1/versions`; **changed behaviour** of reserved-username rejection (422→409, new code `username_reserved`); `openapi.json` regenerated; `PurgeAccounts` gains three steps |
| Persistent data changes | 5 new tables (one of them carrying `visibility`, which has **no API surface** — decision 27), 3 indexes, 3 check constraints, 1 deferrable FK, 2 seed sets (4 `modules` rows, 1 `users` ghost row). Additive: no existing column is altered or dropped |
| External dependencies | **None.** No new package. `uuid.uuid7()` is stdlib on Python 3.14 |

| Factor | Level | Rationale |
|---|---|---|
| Component count | **HIGH (6+)** | domain ×2 contexts, application, infrastructure, presentation, jobs, DI |
| Interface changes | **EXTERNAL** | new public HTTP endpoints; one behavioural change to an existing endpoint (`/auth/register`) |
| Data migration | **ADDITIVE** | new tables + seeds only. The one destructive path (`PurgeAccounts`) is behaviour, not migration |
| Performance-critical impact | **INDIRECT** | nothing here is on the pull path (which does not exist). The mint path takes a row lock; see §9 |

**Top three failure scenarios**

1. **The canonicaliser is subtly non-deterministic** (unicode form, a float field, a
   changed default, a jsonb round trip, a bound checked pre-NFC). Symptom: dedup silently
   fragments, or the same logical step yields two hashes across releases. Nothing crashes.
   Detected only by the golden-hash tests in §13.
2. **`PurgeAccounts` breaks, over-deletes, or wedges.** `playbooks.user_id REFERENCES
   users(id)` makes the existing `hard_delete()` fail with an FK violation the moment one
   playbook exists; the fix (§10) is a data-destroying path. Getting the `visibility`
   partition wrong either loses content forever, leaves a departed user's private content
   behind, or — the case F-r2-1 found — **stops the sweep permanently on one unmatched row**,
   which nobody notices for thirty days.
3. **A version escapes revocation.** A mint racing a soft-delete can leave a live,
   non-revoked version on a deleted playbook — a working pull URL for content the owner
   believes they destroyed (§9.5).

**Rollback plan.** See §12. Summary: `alembic downgrade -1` drops all five tables and the
ghost row; the only non-reversible-by-migration piece is the reserved-username behaviour
change, which is a pure code revert — **and which must not be reverted while the ghost row
exists** (§11.1).

**Prior art in this repository.** The identity slice (`.claude/docs/basic-auth/PLAN.md`) is
the shape precedent: value objects validating in `__post_init__`, ABC repository ports,
mappers, explicit dishka wiring, one `unit_of_work.commit()` per use case, conditional
`UPDATE`s instead of read-then-write. This slice follows all of it. What is genuinely new
here and has no precedent: a content-addressed store, a deferrable circular FK, and a
multi-table transactional mint.

---

## 1. Starting state (verified, not assumed)

Read from the files, not inferred. Counts in this table are counted, not estimated.

| Thing | Reality today |
|---|---|
| `domain/shared/entity.py` | `Entity[IdT]` — `@dataclass(eq=False, kw_only=True)`, `id: IdT \| None = None`, identity `__eq__`/`__hash__` |
| `domain/shared/value_object.py` | `ValueObject` — `@dataclass(frozen=True, slots=True)`, empty body |
| `domain/shared/aggregate_root.py` | **0 bytes.** An empty stub. Nothing imports it |
| `domain/shared/domain_event.py` | **0 bytes.** No domain events exist anywhere |
| `application/common/policies/access_policy.py` | Real. `Actor` (`actor_id: int`), `OwnedResource` (`owner_id: int`), `can_access`, `assert_can_access` → `ForbiddenError`. **Exercised only by its own unit test** — nothing owned exists yet |
| `core/errors/base.py` | `AppError` + `NotFoundError`/`ConflictError`/`ConflictingFieldsError`/`ValidationError`/`UnauthorizedError`/`ForbiddenError`/`TooManyRequestsError`/`ServiceUnavailableError`, `FieldError`, `AppError.fields` |
| Error → status map | `presentation/api/errors/handlers.py::_STATUS_BY_ERROR` — 404/409/422/401/403/429/503, everything else 500. Envelope `{"error": {code, message, fields?}}` |
| `domain/users/value_objects/username.py` | `RESERVED_USERNAMES` is a **77**-entry frozenset (`:25-101`) checked **inside `Username.__post_init__`** (`:127`) → `InvalidUsernameError` (422). `playbook`, `playbooks`, `step`, `steps`, `pull` are present. **`ghost` and `shell` are absent and claimable today.** `version`/`versions` are absent. The confusable fold (`:19`) maps `0→o, 1→l, i→l, 5→s, 2→z`, so **`gh0st` folds to skeleton `ghost`** and is equally claimable |
| `mappers/user_mapper.py::to_domain` | Constructs `Username(model.username)` unconditionally (`:13`) — so **any row holding a reserved handle becomes unreadable** the moment that handle is added to the list |
| `models/user_model.py` | `confusable_skeleton` is `String(50)`, **unique** (`:29`) → `uq_users_confusable_skeleton`, asserted at `tests/integration/test_migrations.py:75` |
| Migrations | Five, all identity: `a5e84ff65f7f` → `0a30344d798c` → `14c7f864ec69` → `bfd7a5b79b7c` → `14343359141d`. **No `modules`, `steps`, `playbooks`, `playbook_versions`, `playbook_version_steps`. No system/ghost user row** |
| `database.py` | `Base` + `NAMING_CONVENTION` (`pk_`/`fk_`/`uq_`/`ix_`/`ck_`). `fk` pattern is `fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s`; `ck` is `ck_%(table_name)s_%(constraint_name)s` |
| `application/jobs/purge_accounts.py` | Per purgeable user: `retire_username()` then `users.hard_delete()`; commit **per batch**; advisory lock; `PurgeReport(purged, skipped_locked)`. **Will raise an FK violation** once `playbooks.user_id` exists and any row references the user |
| `repositories/user_repository.py` | `translate_integrity_error` (`:38-42`) maps three named constraints and **returns the original exception** for anything unmapped, which surfaces as a 500. `list_purgeable` (`:121`) filters `deleted_at IS NOT NULL AND deleted_at < cutoff` |
| `AUTH_HARDENING.md` | Contradicts itself on the system owner: **D8 (`:146-150`)** says "this is **not** the ghost-user model", while **§4 (`:264-268`)** already mandates "a migration seeds one system user … `password_hash IS NULL` … Its handle goes in the reserved list". The "Deviations" section (`:614-618`, `:627-628`) records both as not built, deferred to "the Playbooks slice". This slice is that slice |
| `settings.py` | `PlatformSettings.max_request_bytes` default **1_048_576 (1 MiB)** (`:295`), enforced by middleware → 413. No playbook/step settings |
| `presentation/api/v1/router.py` | `/health` at root; `auth` and `users` routers under `/api/v1` |
| `presentation/api/v1/responses.py` | `COMMON_ERRORS`, `REQUIRES_TOKEN`, `REJECTS_CREDENTIALS`, `THROTTLED`, `CONFLICTS`, `MAY_BE_MISSING` |
| `tests/unit/test_test_layout.py` | Enforces exactly one rule: **every `test_*.py` basename under `tests/` is unique** (the dirs are not packages, so a collision fails collection for the whole run). There are **42** such files today |
| Tests that assert reserved handles are a **shape** rule | `tests/unit/domain/test_username.py:43-47` (`InvalidUsernameError` from the VO); `tests/e2e/test_public_profile.py:94-100` (**422**); `tests/unit/application/test_register_user.py:178-187` (parametrize includes `"admin"`, `"pull"`, expects `InvalidUsernameError`) |
| `tests/unit/domain/test_username.py:6-10` | Imports `RESERVED_USERNAMES` **from `value_objects/username.py`**; the two route-coverage tests (`:62`, `:77`) depend on that import path |
| **Three** truncate sites | `tests/integration/conftest.py:26-30` (`refresh_tokens, users`); `tests/integration/test_jobs.py:35-44` (`refresh_tokens, retired_usernames, users`); `tests/e2e/conftest.py:21-30` (`refresh_tokens, users`). All `RESTART IDENTITY CASCADE` |
| `tests/integration/test_jobs.py` | Six purge tests (`:79`, `:92`, `:106`, `:120`, `:129`, `:140`). `:103` asserts `SELECT count(*) FROM users == 0` after a purge |
| **Fixture availability** | `tests/conftest.py:64-79` provides only `postgres_url`, `migrated_url`, `redis_endpoint`. `tests/integration/conftest.py` adds only `engine` and `session`. **`client` (`tests/e2e/conftest.py:42-52`), `bare_client` (`:55-58`) and `mailbox` (`:89-97`) exist only under `tests/e2e/`** — an integration test requesting one fails at collection |
| `Makefile` | `make check` = lint + typecheck + **openapi-check** + test. `openapi-check` fails on drift from `docs/openapi.json` |
| CI | Runs `make check` on PRs |

So: everything in this slice is from scratch, plus one migration, plus surgical changes to
shipped identity code (§10, §11.1) and to three test fixtures (§10.4).

---

## 2. Decision log

Decisions 1–27 were settled with the product owner and are **closed**. They are restated
here only where the spec needs to name the consequence. Rows marked **S** are specification
decisions I made to fill a gap the owner's decisions did not cover; each names the
alternative it rejected.

| # | Decision | Rationale |
|---|---|---|
| 1 | Phase 1b's audit events + HIBP are **deferred**, not in this slice | closed |
| 2 | Full vertical slice: domain + application + infrastructure + HTTP | closed |
| 3 | **Hand-authored IR is permanent**, not a stopgap. The API takes a client-supplied step array; Phase 2 generation becomes a second producer of the same array | closed |
| 4 | **No drafts.** Every save mints an immutable version. Unsaved editor state lives in the client. Closes the `DESIGN §11` draft/published item | closed |
| 5 | **Semantic hashing** — validate with Pydantic, then re-serialise the *model*: defaults materialised, `None` dropped, keys recursively sorted, `(',',':')`, `ensure_ascii=False`, UTF-8, NFC. `extra="forbid"`. **Hash identity is bound to the schema's defaults** | closed. Consequence spelled out in §4.4 |
| 6 | `modules` lookup table + `steps.module_id int REFERENCES modules(id)`, seeded by migration | closed. Dropping a column later beats adding one |
| 7 | **Ghost account** — `ghost`, `password_hash NULL`, non-routable email, `deleted_at` permanently NULL, seeded by migration, looked up **by username**. `ghost` + `shell` added to `RESERVED_USERNAMES` | closed. §3.2, §10 |
| 8 | `playbook_versions.id` = **uuid4** (public capability URL); `playbooks.id` = **uuid7** (internal, index locality) | closed |
| 9 | `POST /playbooks` **atomically** creates playbook + version 1. A playbook with zero versions never exists | closed |
| 10 | Editing sends the **complete** step array, never a delta | closed |
| 11 | **Soft-deleting a playbook revokes every version.** Must not read as a casual `DELETE` in the API | closed. Shape in §8.6 |
| 12 | **Public playbooks of a purged account reassign to the ghost; private ones are hard-deleted with the account.** `steps` rows survive | closed, and implementable thanks to decision 27. §10.2 |
| 13 | **256 steps/version**, **64 KiB/step payload**, no version cap | closed. Enforcement points in §7.4 |
| 14 | `visibility` and `playbook_ip_rules` are out of the **API** — no request field, no response field, no filter | closed, **amended by decision 27**: the reason was that a flag cannot affect an owner-only API and would hand the frontend a dead toggle. That still holds for the API. It never held for the purge job |
| 15 | Versions identified by **sequential integers only** | closed |
| 16 | All four module schemas ship now. The blocking deterministic gate is Phase 2. **Hard precondition: `/pull` may not ship before the gate** | closed. §12, §14 |
| 17 | `context` is a typed Pydantic model now; `extra="forbid"`; layered playbook→step; **never hashed** | closed. §5.6 |
| 18 | A new version identical in step-hash list, context and `os_target` to the current one → **409**, nothing minted | closed. §7.3 |
| 19 | `GET /playbooks` paginates `limit`/`offset` and returns `total` | closed |
| 20 | `GET /api/v1/versions/{version_id}` is flat; list/mint are nested under the playbook | closed |
| 21 | `GET /playbooks/{id}` returns the playbook **with its current version's steps and context**; `GET /playbooks` does not | closed |
| 22 | No cap on playbooks per user | closed |
| 23 | `playbooks.current_version_id` is **NOT NULL** with a **DEFERRABLE INITIALLY DEFERRED** FK | closed. §3.1, §9.3 |
| 24 | `os_target` enum `ubuntu \| debian \| alpine`, validated on input | closed |
| 25 | **No API reads a step by hash.** The CAS is storage, not a resource | closed |
| 26 | `PATCH /playbooks/{id}` changes **title only**. `os_target`/`context` on the playbook row are *defaults for the next mint* and must be **named that way in the API** | closed. §8.4 |
| 27 | **`playbooks.visibility` is created in this slice as a column** — `varchar(10) NOT NULL DEFAULT 'public'`, `public \| private`, exactly as `DESIGN §3` writes it — and is **not exposed in the API**: no request field, no response field, no `PATCH`, no list filter, nothing in `openapi.json`. `playbook_ip_rules`, `assert_can_pull` and all visibility-driven access control stay Phase 3 | Supersedes decision 14 in part, and resolved OQ-1. The owner's reason for deferring the column was that it could not affect anything in an owner-only API. True of the API; **false of the purge job**, whose correctness (decision 12) is precisely a split on this column. So the column lands and the API surface does not |
| **S1** | The four payload models and the canonicaliser live in **`domain/steps/`**, implemented with Pydantic | The IR is the identity of the product; presentation ingest, Phase 2 generation and Phase 2 compilation must validate against **one** definition. *Rejected:* a dataclass domain model mirrored by a Pydantic API schema — two definitions of the thing the hash is computed from is exactly the drift the hash cannot survive. Pydantic is a schema library, not a web framework, and already sits in `core/config`. **OQ-2** |
| **S2** | Reserved handles move from `Username.__post_init__` to `UsernamePolicy.assert_available`, raising a new `UsernameReservedError` (409). **The `RESERVED_USERNAMES` frozenset itself stays in `value_objects/username.py`** — only the check moves | **Forced by decision 7.** Adding `shell` to a *shape* rule makes any existing holder's row unreadable — `user_mapper.to_domain:13` constructs `Username(...)` on every read, so that user could not log in and `/users/me` would 500 — and makes the ghost row unmappable. Generalises: the reserved list grows with every new top-level route, and each growth would retroactively break existing holders. Reserved is an **availability** rule, like taken/retired/confusable — all three already live in `UsernamePolicy`. *Rejected:* a `Username.trusted()` bypass for the mapper — a "skip validation" door in the one type whose job is validation. The constant stays put because `tests/unit/domain/test_username.py:6-10` imports it from there and the two route-coverage tests (`:62`, `:77`) depend on that path. **CONTRACT_CHANGE, §11.1** |
| **S3** | `playbooks.user_id` has **no** `ON DELETE` action (plain NO ACTION) | The opposite of `refresh_tokens`, deliberately. A `CASCADE` would silently delete the content the ghost rule exists to preserve; NO ACTION turns a forgotten case in the purge job into a loud FK violation on a data-destroying path. **S14 is what keeps that from becoming a permanent wedge** |
| **S4** | `playbook_versions.playbook_id` and `playbook_version_steps.version_id` **do** cascade | So the private hard-delete (§10.2) is one statement. Deviation from `DESIGN §3`; §3.4 |
| **S5** | Both uuids are **application-generated**; no `DEFAULT gen_random_uuid()` | PG17 has no server-side v7 generator without an extension, and the deferred-FK insert order (§9.3) needs the version id *before* the version row exists. Mixing "sometimes the DB assigns it" with "sometimes the app does" is how a `uuid \| None` leaks into mappers and DTOs — the exact thing decision 23 exists to prevent |
| **S6** | A non-owner gets **403**, not 404, on the authenticated playbook API | It is what `assert_can_access` already raises, and forcing 404 means either a second policy function or a `try/except ForbiddenError` in every use case — the scattered checks the seam exists to prevent. A uuid7 playbook id carries 74 unguessable bits, so the existence leak is negligible. Contrast `RevokeSession`'s deliberate 404 and `/pull`'s mandated 404 (`DESIGN §7`), which is `assert_can_pull`'s rule, not this one |
| **S7** | A version must contain **≥ 1 step** | An empty version compiles to a script that does nothing, served from a permanent URL — almost always a client bug, and "nothing here" is better expressed by deleting the playbook. **OQ-3** |
| **S8** | `step_index` is **0-based** | So a validation error on `steps[3]` and `step_index = 3` name the same thing |
| **S9** | Ordering: playbooks `created_at DESC, id DESC`; versions `version_number DESC` | Creation order is stable under edits, which offset pagination needs; `updated_at` would reshuffle the page under the user on every mint |
| **S10** | The CAS batch insert is issued in **sorted hash order** | Two transactions inserting overlapping step sets in different orders take `ON CONFLICT` speculative locks in different orders and deadlock. A total order on the key removes the cycle. §9.2 |
| **S11** | No `CHECK` constraint on `os_target`. **`visibility` is excluded from this rule and does get one (S14)** | For `os_target` the compiler backends are code, so adding a target is a code change already and a CHECK would add a migration to every future target for no new guarantee. That reasoning does **not** transfer to `visibility`: decision 27 fixes it at exactly two values with no API at all, so there is no future value to accommodate. The constraint costs one line and is never revisited |
| **S12** | Deleting a playbook is `POST /playbooks/{id}/delete` with a `confirm_title` body, not `DELETE` | Decision 11 requires the API to read as consequential. The house precedent is `POST /users/me/deactivate` with a re-confirmation body. Retyping the title is the industry-standard confirmation for "this breaks live links"; a password would be heavier than an action that does not lose the account. **OQ-4** |
| **S13** | `raw_shell.script` is validated by **one** `mode="after"` validator whose body runs line-ending rewriting, then the control-character check, then the whitespace-only check — and the `max_length` character bound is a **core-schema constraint that runs before all three** | r1 contained a direct contradiction between §4.5 and §5.4 on `\r`. Pinning the order is not cosmetic: the two readings produce *different stored bytes* for the same script, so flipping between them after rows exist fragments dedup permanently. A single validator makes the order explicit in the function body instead of resting on Pydantic's declaration-order convention, which no test in this repo pins (A7). §4.5, §5.4 |
| **S14** | **The `visibility` partition is made total twice, in opposite directions.** (a) `CONSTRAINT ck_playbooks_visibility CHECK (visibility IN ('public','private'))`; (b) `reassign_non_private_to` matches **everything that is not `'private'`** while `delete_private_for_owner` matches **exactly `'private'`** | `NOT NULL` excludes `NULL` and nothing else, so `{= 'public'} ∪ {= 'private'}` is total only if the application is the sole writer — and this spec breaks that premise itself: §13.21 *requires* a direct-SQL write to this column. One unmatched row leaves a `playbooks` row referencing the user, `hard_delete` raises on the NO-ACTION FK, the exception propagates **before** `unit_of_work.commit()`, and the sweep re-raises on the same row every subsequent run: **the purge is wedged permanently, for every user**, and §12 already says what that costs — "the job just stopped running" is a failure nobody notices for thirty days. The two mechanisms **fail in opposite directions on purpose**: the constraint makes a stray value impossible, the complement makes it harmless *to the sweep* — the residual is a row preserved that should have been erased, which is the side of that trade decision 7 chooses. *Rejected:* putting the complement on the deletion side (`delete_private_for_owner WHERE visibility <> 'public'`), which is equally total but makes *deletion* absorb an unknown value — an unrecognised value is not evidence that a row is private, and decision 7 exists to preserve content rather than destroy it |

### Non-obvious correctness points baked into this spec

1. **jsonb is a value store, not a byte store.** PostgreSQL reorders object keys (by key
   length, then bytewise), drops duplicates and normalises numbers. So the canonical *bytes*
   are not what is stored. The invariant is therefore stated over the **value**:
   re-canonicalising `steps.payload` read back from the database must reproduce `hash_id`
   exactly. Any design that assumes the column holds the hashed bytes is wrong. The same is
   true of the two `context` columns, which feed `VersionFingerprint` (§13.24).
2. **`jsonb` rejects ` ` in strings.** A NUL that reaches the insert is a 500, so NUL
   must be a 422 at validation (§4.5).
3. **A lone surrogate cannot be UTF-8 encoded.** `json.loads('"\\ud800"')` produces one
   happily; `.encode("utf-8")` then raises. The hasher must be unable to raise on validated
   input — so surrogates are rejected at validation, not at hash time (§4.5).
4. **NFC is not length-preserving.** Field bounds are checked by Pydantic *before* the
   canonicaliser runs, so a `≤ 4096` path or a `≤ 65536` script can be violated by the value
   actually stored. The post-canonicalisation byte check is the binding bound (§4.4, §7.4).
5. **A `NOT NULL` enum column is not a partition.** Two equality predicates over it cover
   every row only while the application is the sole writer, and this spec's own test plan
   breaks that (S14, §10.2).
6. **`ON CONFLICT DO NOTHING` returns no rows.** `RETURNING` yields nothing for a conflicting
   row, so an empty result must never be read as "not stored" (§9.2).
7. **The same step twice in one version is legal** (`PK (version_id, step_index)`), so the
   CAS batch must be deduplicated by hash before insert (§9.2).
8. **A mint racing a soft-delete can escape revocation** unless both take the same playbook
   row lock (§9.5).
9. **`SELECT … FOR UPDATE` re-reads the row after the lock is granted** under READ COMMITTED,
   which is what makes the "identical to current version → 409" check free of a TOCTOU
   window. Under REPEATABLE READ it would raise a serialization failure instead; the default
   isolation level is load-bearing (§9.1).
10. **Three test fixtures truncate `users`.** Each erases the migration-seeded ghost row, and
    truncating `modules` would erase the module seed — after which every mint fails and every
    purge aborts. All three must re-seed (§10.4). This is also the concrete reason decision 7
    forbids a hardcoded ghost id: the ghost's `bigserial` id is not stable across
    environments.
11. **The 1 MiB body cap bites before the 64 KiB × 256 limits do**, and it bites *first* — a
    40-step save fails with a 413 carrying no field path (§7.4).
12. **A default that the compiler would otherwise supply must be materialised in the
    payload**, because the payload is frozen and the compiler is not. Otherwise a compiler
    change silently alters the meaning of an already-pinned version — a worse break than a
    hash change (§4.4).

---

## 3. Schema

Migration: **one** revision, `down_revision = "14343359141d"`, message
`playbooks and content-addressed steps`. Hand-reviewed autogenerate output plus the
hand-written pieces autogenerate cannot produce (the deferrable FK, both seeds, the
pre-flight collision check).

### 3.1 DDL

```sql
-- Step modules: a lookup table, seeded by this migration --------------------
CREATE TABLE modules (
    id   serial      PRIMARY KEY,
    name varchar(20) NOT NULL UNIQUE
);
INSERT INTO modules (name) VALUES ('package'), ('directory'), ('command'), ('raw_shell');

-- CAS: content-addressed, GLOBAL, IMMUTABLE ---------------------------------
CREATE TABLE steps (
    hash_id    varchar(64) PRIMARY KEY,          -- sha256(canonical(payload)), lowercase hex
    payload    jsonb       NOT NULL,             -- PURE action only; no cwd/env/secrets
    module_id  int         NOT NULL REFERENCES modules(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_steps_module_id ON steps (module_id);

-- Playbooks: the logical, editable container --------------------------------
CREATE TABLE playbooks (
    id                 uuid        PRIMARY KEY,          -- uuid7, application-generated (S5)
    user_id            bigint      NOT NULL REFERENCES users(id),   -- NO ACTION on delete (S3)
    title              text        NOT NULL,
    os_target          varchar(30) NOT NULL,             -- default for the NEXT mint (dec. 26)
    visibility         varchar(10) NOT NULL DEFAULT 'public',  -- public | private (dec. 27)
    context            jsonb       NOT NULL DEFAULT '{}',-- default for the NEXT mint (dec. 26)
    current_version_id uuid        NOT NULL,             -- FK added below, deferrable (dec. 23)
    created_at         timestamptz NOT NULL DEFAULT now(),
    updated_at         timestamptz NOT NULL DEFAULT now(),
    deleted_at         timestamptz,
    -- S14(a). NOT NULL excludes NULL and nothing else; the purge partitions on this column
    -- and one stray value wedges the sweep permanently. Decision 27 fixes the domain at two
    -- values with no API, so unlike os_target there is no future value to accommodate.
    CONSTRAINT ck_playbooks_visibility CHECK (visibility IN ('public', 'private'))
);
CREATE INDEX ix_playbooks_user_id_created_at ON playbooks (user_id, created_at DESC);

-- Immutable snapshot; THIS id is the future pull target ---------------------
CREATE TABLE playbook_versions (
    id             uuid        PRIMARY KEY,      -- uuid4, application-generated (dec. 8, S5)
    playbook_id    uuid        NOT NULL REFERENCES playbooks(id) ON DELETE CASCADE,
    version_number int         NOT NULL,
    os_target      varchar(30) NOT NULL,         -- frozen at mint time
    context        jsonb       NOT NULL DEFAULT '{}',   -- frozen playbook-level context
    revoked_at     timestamptz,                  -- kill switch; also set by playbook delete
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_playbook_versions_playbook_id_version_number
        UNIQUE (playbook_id, version_number),
    CONSTRAINT ck_playbook_versions_version_number_positive CHECK (version_number >= 1)
);

ALTER TABLE playbooks
    ADD CONSTRAINT fk_playbooks_current_version_id_playbook_versions
    FOREIGN KEY (current_version_id) REFERENCES playbook_versions(id)
    DEFERRABLE INITIALLY DEFERRED;

-- Ordered assembly, per version ---------------------------------------------
CREATE TABLE playbook_version_steps (
    version_id uuid        NOT NULL REFERENCES playbook_versions(id) ON DELETE CASCADE,
    step_id    varchar(64) NOT NULL REFERENCES steps(hash_id),   -- NO ACTION: guards the CAS
    step_index int         NOT NULL,
    context    jsonb       NOT NULL DEFAULT '{}',
    CONSTRAINT pk_playbook_version_steps PRIMARY KEY (version_id, step_index),
    CONSTRAINT ck_playbook_version_steps_step_index_non_negative CHECK (step_index >= 0)
);
```

Constraint names above are what the `NAMING_CONVENTION` in `database.py` produces; they are
written out because `op.f(...)` must match them in the migration. The `ck` pattern is
`ck_%(table_name)s_%(constraint_name)s`, so each of the three `CheckConstraint`s must be
given the **bare** name — `name="visibility"`, `name="version_number_positive"`,
`name="step_index_non_negative"` — not the full string, or the generated name doubles the
table prefix.

**`visibility` has no API surface** (decision 27). It is written **once, by
`Playbook.create`, always as `'public'`** — the entity has no parameter for it and no method
that changes it (§6.2, F-r2-1 part 3), and the column default agrees. It is read by exactly
one consumer: the purge job (§10.2). No request schema, no response schema, no `PATCH`, no
query filter, nothing in `openapi.json`. A reviewer finding it in a router should reject the
change.

### 3.2 The `users` change

No column is added or altered. The migration inserts exactly one row:

```sql
INSERT INTO users (email, username, password_hash, email_verified_at,
                   username_claimed_at, confusable_skeleton, created_at, updated_at, deleted_at)
VALUES ('ghost@ghost.invalid', 'ghost', NULL, NULL, now(), 'ghost', now(), now(), NULL);
```

- `ghost.invalid` — RFC 2606 guarantees `.invalid` never resolves, so the address cannot
  receive mail even if a flow tried to send to it.
- `confusable_skeleton = 'ghost'` is set so nobody can register `gh0st` and impersonate the
  ghost. (`Username("ghost").skeleton == "ghost"`; the fold at `username.py:19` maps
  `0→o, 1→l, i→l, 5→s, 2→z`.)
- `deleted_at` stays NULL permanently, so `list_purgeable` (`user_repository.py:121`, which
  filters `deleted_at IS NOT NULL`) structurally cannot see it. **No extra guard is added**:
  if an operator soft-deleted the ghost by hand, the purge would attempt to delete it and hit
  the NO-ACTION FK from ghost-owned playbooks — a loud abort, not silent loss.

**Collision handling — two columns, not one.** `confusable_skeleton` is **unique**
(`user_model.py:29` → `uq_users_confusable_skeleton`, asserted at
`tests/integration/test_migrations.py:75`), and `gh0st` is as claimable today as `ghost`
because the fold collapses it to the same skeleton. So the pre-flight must be:

```sql
SELECT username FROM users WHERE username = 'ghost' OR confusable_skeleton = 'ghost';
```

If it returns a row, the migration **aborts** with an explicit message naming the conflicting
handle and the column it collided on. Checking only `username` would let the `gh0st` case
fail on the `INSERT` instead, with an opaque unique-constraint violation rather than the
explicit message this section promises.

Rationale for aborting rather than adapting: seeding under a different handle would leave the
runtime lookup (by username, decision 7) finding nothing, and the first symptom would be a
purge failure in production on a data-destroying path. A loud deploy-time failure on a
pre-launch database is the cheaper end of that trade. `shell` needs no handling — nothing is
seeded under it, and after **S2** an existing holder keeps it.

**No `is_system` column is needed.** Every credential path already refuses the ghost for a
structural reason, verified against the code — and tested (§13.29):

| Path | Why the ghost is unreachable |
|---|---|
| `AuthenticateUser` | `password_hash IS NULL` → dummy verify → blind 401 |
| `RequestPasswordReset` | short-circuits on `not user.has_password` (`reset_password.py:47`) |
| `RequestEmailVerification`, `ChangePassword`, `DeactivateAccount` | require a session, which the ghost can never obtain |
| Reactivation mail | only fires for `deleted_at IS NOT NULL`; the ghost is active |
| `CheckEmail` | would report `ghost@ghost.invalid` as existing — harmless and not guessable |
| `GET /users/ghost` | returns `{username: "ghost", joined_at}`, which is correct and desirable |

### 3.3 The `modules` seed and the enum

`ModuleName` (a `StrEnum` in `domain/steps/`) and the `modules` rows must agree. Enforced by
an integration test (§13.16) that asserts `{row.name} == {m.value for m in ModuleName}`, so
"added a module to the enum, forgot the migration" fails in CI rather than as an FK violation
at runtime.

### 3.4 Deviations from `DESIGN §3`, each with its reason

| Deviation | Reason |
|---|---|
| `playbook_ip_rules` **not created** | Decision 14/27. Phase 3, with `assert_can_pull` |
| `version_analyses` **not created** | The advisory AI validator is Phase 3; an empty table would be dead schema |
| `current_version_id` is `NOT NULL` + **DEFERRABLE INITIALLY DEFERRED** | Decision 23. `DESIGN §3` leaves it nullable with a plain FK. A nullable column defended only by application code leaks `uuid \| None` — a state that cannot occur — into mappers, DTOs and response schemas |
| No `DEFAULT gen_random_uuid()` on either id | **S5**. v7 has no server-side generator; and the deferred insert order needs the id before the row |
| `ON DELETE CASCADE` added on `playbook_versions.playbook_id` and `playbook_version_steps.version_id` | **S4**. Makes the private hard-delete on the purge path one statement |
| No `ON DELETE` action on `playbooks.user_id` | **S3**. The loud-failure choice, opposite `refresh_tokens` |
| **`ck_playbooks_visibility` added** | **S14(a)**. `DESIGN §3` has no CHECK on this column; the purge partitions on it, and `NOT NULL` alone does not make two equality predicates total |
| `ix_playbooks_user` is **not** partial and includes `created_at DESC` | Two consumers: the owner listing (which filters `deleted_at IS NULL`) and the purge (which must see soft-deleted rows). `DESIGN`'s partial index silently degrades the purge to a sequential scan on the largest table in the system |
| `ix_versions_playbook` **dropped** | Redundant: `UNIQUE (playbook_id, version_number)` already indexes `playbook_id` as its leading column |
| `ix_version_steps_version` **dropped** | Redundant: `PK (version_id, step_index)` already indexes `version_id` as its leading column |
| `ix_steps_module` **kept**, though no query uses it yet | It is in the source-of-truth document, it is cheap, and "which steps use `raw_shell`" is the first question the Phase 2 validation work asks |
| `CHECK` constraints added on `version_number >= 1` and `step_index >= 0` | Free, and they turn an application bug into a constraint violation instead of a nonsensical row |

**`visibility` itself is no longer a deviation** — decision 27 lands the column exactly as
`DESIGN §3` writes it. What deviates is the added `CHECK` (above) and the fact that it has no
API surface, which is a property of the API and not of the schema.

Not a deviation, but worth stating: **there is no DB constraint for the 256-step cap, the
64 KiB payload cap, or `step_index` contiguity.** None is expressible without a trigger or an
aggregate constraint, and a `CHECK` over `octet_length(payload::text)` is not immutable and
would be fragile across dump/restore. All three are enforced in the application; §7.4.

---

## 4. The canonical normaliser and hasher

The load-bearing unit. `CLAUDE.md` calls it non-negotiable and `DESIGN §9` calls its
canonicality critical. Build and test it **first**, in isolation, before anything persists.

### 4.1 Two stages, deliberately separated

| Stage | Where | May rewrite? | Applies to |
|---|---|---|---|
| **Field validation** | Pydantic core-schema constraints, then `mode="after"` validators, per model | Yes, per field (e.g. CRLF→LF on `raw_shell.script`) | only the field it is declared on |
| **Structural canonicalisation** | one generic function | Yes, uniformly (NFC, key order, separators) | every string and every mapping, in every module, forever |

The split matters: anything field-specific must **not** live in the canonicaliser, because
the canonicaliser is what a new module inherits for free. Conversely NFC lives in the
canonicaliser and not in field validators, because forgetting it on one field of one future
module would silently fragment dedup with no error anywhere.

**The consequence of that split is a real hazard, not a tidy boundary:** field bounds are
checked in stage one, on the pre-NFC string, while what is stored and hashed is the post-NFC
string. See the NFC row in §4.4 and the binding byte check in §7.4.

### 4.2 Signatures

```python
# src/app/domain/steps/value_objects/step_hash.py
@dataclass(frozen=True, slots=True)
class StepHash(ValueObject):
    """The identity of a step. 64 lowercase hex characters."""
    value: str
    def __post_init__(self) -> None: ...   # ^[0-9a-f]{64}$ else InvalidStepHashError
    def __str__(self) -> str: ...

# src/app/domain/steps/services/canonical_json.py
type JsonScalar = str | int | bool | None
type JsonValue = JsonScalar | Sequence["JsonValue"] | Mapping[str, "JsonValue"]

def canonicalize(value: JsonValue) -> JsonValue:
    """Recursively: NFC-normalise every string (keys and values), sort every mapping's
    keys by code point, drop every None-valued MAPPING ENTRY. Returns a new structure; the
    argument is not mutated.

    Note the asymmetry: None is dropped from mappings and KEPT inside sequences, because a
    null at index 3 of an array is positional and removing it would renumber its neighbours.
    No schema shipped today has a nullable array element, so this is unreachable; the first
    module that adds one must decide deliberately whether a null element is meaningful and
    say so here, because the two readings hash differently.

    Precondition: no mapping may contain two keys that are equal after NFC. Violating it
    raises AmbiguousPayloadKeysError rather than silently dropping one entry. The
    precondition holds structurally for every schema shipped today (section 4.4)."""

def canonical_json_bytes(value: JsonValue) -> bytes:
    """canonicalize(), then json.dumps(sort_keys=True, separators=(',', ':'),
    ensure_ascii=False, allow_nan=False).encode('utf-8'). The exact bytes that are hashed.

    For any value that passed payload validation this cannot raise UnicodeEncodeError and
    cannot raise ValueError out of json.dumps - those are the two failure modes that would
    turn a bad request into a 500. It can still raise AmbiguousPayloadKeysError, which is
    a precondition violation, not an encoding failure."""

def digest(value: JsonValue) -> StepHash:
    """StepHash(sha256(canonical_json_bytes(value)).hexdigest())."""

# src/app/domain/steps/services/step_factory.py
@dataclass(frozen=True, slots=True)
class CanonicalStep:
    module: ModuleName
    document: Mapping[str, JsonValue]   # what is written to steps.payload
    hash_id: StepHash

def canonical_step(payload: StepPayload) -> CanonicalStep:
    """The only way to obtain a step hash. Note the signature: there is no parameter
    through which context could ever enter the hash (CLAUDE.md CAS purity)."""
```

`canonical_step` is the only public producer of a `StepHash`. `canonical_json_bytes` is
exported separately because the 409 comparison (§7.3) and the tests need it.

### 4.3 The algorithm, exactly

1. `document = payload.model_dump(mode="json", by_alias=False)`.
   *Not* `exclude_unset` and *not* `exclude_defaults` — defaults are materialised on purpose
   (decision 5).
2. Recursively, over the resulting structure:
   - drop every **mapping entry** whose value is `None` (sequences keep theirs — §4.2);
   - `unicodedata.normalize("NFC", s)` every string, **keys included**;
   - sort each mapping's keys by Python `str` order, i.e. Unicode code point of the NFC form.
     Not locale collation, and not length-then-value (which is what jsonb does internally and
     is *not* what we reproduce). Code-point order and UTF-8 byte order coincide, so either
     statement of the rule yields the same result — but the implementation must be code-point
     order, and **§13.9 pins a non-ASCII case** so the distinction is not merely asserted;
   - **Precondition:** no mapping contains two keys equal after NFC. If one does, raise
     `AmbiguousPayloadKeysError` rather than let one silently overwrite the other.
3. `json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")`.
   `sort_keys=True` is redundant after step 2 and is kept as a belt-and-braces second
   guarantee that costs nothing.
4. `hash_id = sha256(<those bytes>).hexdigest()`.
5. `steps.payload` is written from `document` — the post-step-2 structure. The stored value
   and the hashed value are therefore the same value.

**The invariant, stated over values because of jsonb:**

> For every row in `steps`: `digest(row.payload) == row.hash_id`.

That must hold after a database round trip, i.e. through jsonb's own key reordering and
numeric normalisation. It is a test (§13.24), not an assumption — and the same test covers
the two `context` columns, whose round trip decision 18 depends on.

### 4.4 Ways this can be silently wrong

Each of these produces no error and no crash — only a different hash, i.e. a different step,
i.e. fragmented dedup or a broken re-derivation later.

| Hazard | Rule |
|---|---|
| **Unicode form** | A `raw_shell` script pasted from macOS (NFD) and the same script from Linux (NFC) are different byte strings for the same text. NFC in the canonicaliser fixes this. **Consequence: the stored script is the NFC form, which may differ byte-wise from what the user typed.** NFC never touches ASCII, so this is invisible for the overwhelming majority of scripts; it must be documented in the API docs |
| **NFC is not length-preserving** | Composition exclusions go *up* in length — `U+0958` normalises to the two code points `U+0915 U+093C` — and ordinary composition goes down. Field bounds (`path ≤ 4096`, `script ≤ 65536`, `env` value ≤ 4096) are checked **before** the canonicaliser runs, so the value actually stored can exceed the bound that was checked. ASCII is unaffected, so this only bites on non-ASCII input. **The binding bound is §7.4's post-canonicalisation byte check**, which is measured on exactly what gets stored; the field bounds are an early, friendlier approximation and must be described that way rather than as the limit. Note also what is *not* a hazard here: no non-ASCII character is canonically equivalent to ASCII `/`, `.` or a newline — the full-width forms decompose only under NFKC, which is not used — so NFC cannot smuggle a path separator or a line break past the structural checks in §5.2 and §5.4 |
| **NFC applied at hash time only** | Rejected design. `ON CONFLICT DO NOTHING` means whichever spelling arrived *first* is the one stored, so a later user's script would be silently replaced by an earlier user's bytes. Normalising at ingest and storing the normalised form removes the divergence entirely |
| **float vs int** | JSON has one number type. A field typed `float` receiving `2` serialises as `2.0`; the same value in an `int` field serialises as `2`. Also `-0.0`, `1e400`→`inf`, `NaN`. **Rule: no payload field may be typed `float`.** Enforced by a schema-level test over all four models (§13.5). `allow_nan=False` makes any leak a raise rather than invalid JSON |
| **Empty containers vs `None`** | `None` is dropped from mappings; `[]` and `{}` are kept. So a field defaulting to `[]` and the same field absent are two hashes for one meaning. **Rule: an optional field's default is `None`, never an empty container**, unless the empty container is genuinely distinct from absence. Enforced by a schema-level test (§13.4) |
| **`None` inside a sequence** | Kept, not dropped — a null at index 3 is positional, and removing it would renumber its neighbours. Unreachable for every schema shipped today (no nullable array elements). The first module to add one must decide deliberately and record it in §4.2, because the two readings hash differently |
| **Nested key ordering** | Sorting must recurse. A top-level-only sort passes every flat test and fails the first nested payload — and no future module is flat |
| **Duplicate keys in the request JSON** | `{"a":1,"a":2}` — `json.loads` keeps the last, before `extra="forbid"` can see anything. RFC 8259 only says keys *SHOULD* be unique, so both readings are legal. **Accepted limitation**, recorded here: the server hashes the last-wins reading. `extra="forbid"` does not help |
| **Non-ASCII** | `ensure_ascii=False` means the bytes are UTF-8, not `\uXXXX` escapes. Flipping it would produce a stable but *different* hash for every non-ASCII payload — i.e. a silent, total dedup break. Pinned by a golden test |
| **Lone surrogates** | Rejected at validation (§4.5), because `.encode("utf-8")` on one raises and the hasher must be incapable of raising on validated input |
| **Post-NFC key collision** | Raises rather than dropping an entry (§4.3 step 2). **Structurally unreachable for every schema shipped today**: all four payload models have fixed ASCII field names, and `StepContext.env` keys are constrained to `^[A-Za-z_][A-Za-z0-9_]*$`, which is ASCII and therefore NFC-invariant. The guard exists for the free-form maps future modules will have, and is excluded from the frontend-facing error list on that basis (§6) |
| **`env` key ordering** | `context` is never hashed, so this cannot affect `hash_id`. It **does** affect the 409 comparison (§7.3), which compares canonicalised context — so context goes through the same canonicaliser, and `env` key order cannot make an unchanged save look changed |
| **A changed default** | Decision 5, accepted and stated: `state: Literal[...] = "present"` is part of the identity of every `package` step. Changing that default is effectively defining a new action and produces different hashes for payloads that were previously identical. Old rows keep their old hashes and stay valid; new writes of the same input produce a new row. **Pinned by golden hashes**, so the change cannot happen by accident |
| **A default the compiler supplies instead** | Rejected. The payload is frozen and the compiler is not, so a compiler-side default means a compiler change silently alters the behaviour of an already-pinned version — a worse break than a hash change. Every default the compiler would need is materialised in the payload |

### 4.5 Rejected at validation, so the hasher cannot raise

Every `str` field in every payload model rejects, with 422:

- `\x00` (NUL) — also rejected by `jsonb` and by PostgreSQL `text`, so it would otherwise be
  a 500 at insert;
- lone surrogates (`\ud800`–`\udfff` unpaired) — otherwise `UnicodeEncodeError` at hash time;
- other C0/C1 control characters, **except on `raw_shell.script`, which permits `\n` and
  `\t`** — and which accepts `\r` as *input* because the rewriting step below has already
  removed it by the time this check runs.

`\r` is accepted input, never stored output. §5.4 specifies the single validator that makes
that unambiguous.

---

## 5. Module payload schemas

`src/app/domain/steps/payloads/`. Every model:

```python
model_config = ConfigDict(extra="forbid", frozen=True)
```

`extra="forbid"` is decision 5: an unknown key is a **422**, never silently dropped and never
silently hashed. `str_strip_whitespace` is **not** enabled globally — it would rewrite
`raw_shell.script`, and on that field a rewrite changes the hash.

### 5.1 `package`

| Field | Type | Rules | Default |
|---|---|---|---|
| `module` | `Literal["package"]` | discriminator | — |
| `name` | `str` | 1–128, `^[a-z0-9][a-z0-9+._-]*$` | required |
| `state` | `Literal["present", "absent"]` | | `"present"` (materialised) |

`name` deliberately uses a permissive superset of Debian's and Alpine's rules, not either
one: a `steps` row is **global and OS-agnostic** and the same step may be reused under a
different `os_target`. Per-OS package-name rules belong in the Phase 2 gate, which knows the
target.

### 5.2 `directory`

| Field | Type | Rules | Default |
|---|---|---|---|
| `module` | `Literal["directory"]` | | — |
| `path` | `str` | absolute POSIX path, see below | required |
| `state` | `Literal["present", "absent"]` | | `"present"` |
| `mode` | `str` | `^[0-7]{3,4}$` | `"0755"` |
| `owner` | `str \| None` | `^[a-z_][a-z0-9_-]{0,31}\$?$`, ≤32 | `None` (dropped) |

**Path rules — reject, never rewrite.** Must start with `/`; ≤ 4096 characters **as
submitted** (see the NFC row in §4.4 — the binding bound is §7.4's byte check); no NUL; no
empty segment (`//`); no `.` or `..` segment; no trailing `/` unless the path is exactly `/`.
Rejecting rather than normalising means there is exactly one spelling per path (so one hash)
*and* the client gets a 422 instead of silently receiving back a step it did not write.

`mode` defaults to `"0755"` and is materialised — see the last row of §4.4 for why the
compiler must not be the one holding that default.

### 5.3 `command`

| Field | Type | Rules | Default |
|---|---|---|---|
| `module` | `Literal["command"]` | | — |
| `argv` | `list[str]` | 1–64 items; each ≤ 4096 characters, no NUL/surrogates; `argv[0]` non-empty and containing no newline | required |

Elements after the first **may** be empty strings — `foo ""` is a legitimate invocation, and
the compiler is responsible for quoting. The **binary allowlist is Phase 2**; this schema is
shape only. No shell interpolation is ever performed on `argv`.

### 5.4 `raw_shell`

| Field | Type | Default |
|---|---|---|
| `module` | `Literal["raw_shell"]` | — |
| `script` | `str` | required |

Validation happens in two places, and the distinction is the whole of **S13**:

**First — a core-schema constraint, not a validator.** `Field(max_length=65536)` is applied
by Pydantic during core-schema validation, which runs **before every `mode="after"`
validator**. It therefore measures the string **as submitted**, in **characters**. Two
consequences, both accepted and named rather than discovered later:

- it is not the 64 KiB byte limit of decision 13 and is not a tighter version of it — for
  non-ASCII input it is *looser* by up to 4× (§7.4);
- a CRLF script is rejected early by up to **its line count in characters**, because every
  `\r\n` still counts as two and the rewrite that would have shrunk it has not run yet. A
  65,000-character post-rewrite script with 2,000 CRLF lines arrives as 67,000 and is
  refused, although what would be stored is inside both bounds; for a pathological file of
  blank CRLF lines the early rejection approaches half the bound. Accepted: the direction is
  conservative and never admits an over-limit value, and moving the bound after the rewrite
  would lose the fail-fast core-schema property and reintroduce the ordering question S13
  eliminates.

**Then — one `mode="after"` validator**, whose body runs these steps in this order:

1. **rewrite** `\r\n` → `\n`, then any remaining lone `\r` → `\n`;
2. **check** control characters: reject NUL, lone surrogates, and every other C0/C1 character
   except `\n` and `\t`. No `\r` survives step 1, which is why §4.5 can permit it as input;
3. **check** emptiness: reject if the script is empty or **whitespace-only**. This is a
   *check*, never a rewrite — **the stored script keeps its leading and trailing
   whitespace**, because stripping it would change the bytes and therefore the hash, and
   indentation at the start of a heredoc or a continuation is meaningful.

**One validator, not two, on purpose (A-r2-2b).** Pydantic v2 does document `mode="after"`
validators running in declaration order, so two validators would also be correct — but no
test in this repository pins that convention, and this is the one unit where being wrong is
unrecoverable: the two orderings produce *different stored bytes* for the same script, so
flipping between them after rows exist fragments dedup permanently. Putting the order in a
function body costs nothing and removes the dependency entirely. A7 records the library
behaviour only as the reason the question arose.

Line-ending normalisation is a field validator rather than part of the canonicaliser (§4.1):
a CRLF script and the same LF script must be one step, and rejecting CRLF outright would be
user-hostile for a pasted script. Being a rewrite, it is in the same class as NFC and is
documented alongside it.

`shellcheck` and `bashlex` are **not** run here — that is the Phase 2 blocking gate. Shipping
this schema now is safe *only* because the chain step→script→machine is severed: no compiler,
no `/pull`. See §14.

### 5.5 The discriminated union

```python
type StepPayload = Annotated[
    PackagePayload | DirectoryPayload | CommandPayload | RawShellPayload,
    Field(discriminator="module"),
]
```

An unknown `module` value produces Pydantic's `union_tag_invalid`, surfaced as a 422 in the
standard envelope with `fields[].field = "steps.<i>.payload.module"`. A missing `module`
produces `union_tag_not_found`, likewise 422.

### 5.6 `StepContext` (decision 17)

`src/app/domain/steps/payloads/context.py`. `extra="forbid"`.

| Field | Type | Rules | Default |
|---|---|---|---|
| `cwd` | `str \| None` | same absolute-path rules as `directory.path` | `None` |
| `env` | `Mapping[str, str] \| None` | ≤ 64 entries. Keys `^[A-Za-z_][A-Za-z0-9_]*$`, ≤ 128 — POSIX environment-variable names, because they land in an `export` in the compiled prologue. Values ≤ 4096, no NUL/surrogates. An empty mapping normalises to `None` | `None` |
| `run_as` | `str \| None` | `^[a-z_][a-z0-9_-]{0,31}\$?$` | `None` |
| `umask` | `str \| None` | `^[0-7]{3,4}$` | `None` |

`env={}` normalising to `None` gives exactly one spelling of "no env", which the 409
comparison (§7.3) depends on. The ASCII-only key pattern is also what makes §4.3's post-NFC
collision precondition unreachable today (§4.4).

**Context is never hashed.** This is enforced *structurally*, not by discipline:
`canonical_step` takes a `StepPayload`, and no `StepPayload` variant has a context field, so
there is no parameter through which context could enter. A test asserts it (§13.10).

**Layering is not resolved in this slice.** `DESIGN §5.2` fixes the merge as shallow
(`{**version.context, **step.context}` — a step-level `env` therefore *replaces* the playbook
`env` wholesale rather than merging key-by-key). That merge happens at compile time, which is
Phase 2. This slice stores both layers verbatim and returns them separately, so the semantics
remain changeable. Do not implement a merge here.

---

## 6. Domain layer

Two new bounded contexts, both under `src/app/domain/`. Keep the ceremony proportional
(`CLAUDE.md`): these have real invariants, but they are not an excuse for machinery.

### 6.1 `domain/steps/` — the CAS

Value objects: `StepHash`, `ModuleName` (`StrEnum`).
Payload models and `StepContext`: §5. Services: `canonical_json.py`, `step_factory.py`
(§4.2).

Entity: `Step` — `hash_id: StepHash`, `payload: Mapping[str, JsonValue]`,
`module: ModuleName`, `created_at`. It has **no behaviour**: a CAS row is immutable by
construction and there is nothing to enforce after creation. It exists only so the repository
has something to return; if it turns out nothing ever reads a `Step` back, delete it rather
than keep a decorative type.

Repository port `StepRepository` (ABC, docstrings explaining *why* each method exists,
matching `UserRepository`):

```python
class StepRepository(ABC):
    @abstractmethod
    async def store_all(self, steps: Sequence[CanonicalStep]) -> None:
        """Idempotent bulk upsert. Deduplicates by hash and inserts in sorted hash order,
        because two transactions inserting overlapping sets in different orders would
        otherwise take ON CONFLICT locks in different orders and deadlock. Reports
        nothing: ON CONFLICT DO NOTHING returns no rows for an existing hash, so an empty
        result must never be read as 'not stored'."""

    @abstractmethod
    async def get_many(self, hashes: Sequence[StepHash]) -> dict[StepHash, Step]:
        """Bulk, because assembling a version's response otherwise costs one query per step."""
```

### 6.2 `domain/playbooks/`

Value objects: `PlaybookId` (uuid7), `VersionId` (uuid4), `OsTarget` (`StrEnum`:
`ubuntu | debian | alpine`), `Visibility` (`StrEnum`: `public | private`), `PlaybookTitle`
(1–200 characters after strip, no control characters, no NUL), `VersionFingerprint`.

`Visibility` exists because the column does (decision 27) and the purge job branches on it.
It is never read from a request and never written to a response.

```python
@dataclass(frozen=True, slots=True)
class VersionFingerprint(ValueObject):
    """What decision 18 compares. Equality here IS the no-op rule, so the rule is one
    value comparison rather than a hand-rolled chain of ifs in the use case."""
    os_target: OsTarget
    context: bytes                              # canonical_json_bytes of the version context
    steps: tuple[tuple[str, bytes], ...]        # (step hash, canonical_json_bytes of step context)
```

Entities:

```python
@dataclass(eq=False, kw_only=True)
class Playbook(Entity[PlaybookId]):
    user_id: UserId
    title: PlaybookTitle
    os_target: OsTarget          # the default for the next mint (decision 26)
    visibility: Visibility       # decision 27; see create() - always PUBLIC in this slice
    context: StepContext         # the default for the next mint (decision 26)
    current_version_id: VersionId
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @classmethod
    def create(cls, *, id: PlaybookId, user_id: UserId, title: PlaybookTitle,
               os_target: OsTarget, context: StepContext,
               current_version_id: VersionId,
               created_at: datetime | None = None) -> Self:
        """Sets visibility=Visibility.PUBLIC unconditionally. There is deliberately NO
        visibility parameter: decision 27 gives the column no API surface, so nothing can
        legitimately pass one, and an overridable default would make section 3.1's claim
        that it is 'written once, always public' aspirational rather than true. Phase 3
        adds the transition as an explicit method, not as a constructor argument.

        `id` and `current_version_id` are both supplied, never generated here. The two
        ids are what resolve the circular foreign key (section 9.3): the playbook row is
        inserted first, pointing at a version row that does not exist yet, so both values
        have to be known before either INSERT is issued."""

    @property
    def owner_id(self) -> int: ...          # satisfies OwnedResource; returns user_id.value
    @property
    def is_active(self) -> bool: ...        # deleted_at is None

    def rename(self, title: PlaybookTitle, at: datetime | None = None) -> None: ...
    def point_at(self, version: PlaybookVersion, at: datetime | None = None) -> None: ...
        # also copies os_target and context forward as the new defaults (decision 26);
        # never touches visibility
    def soft_delete(self, at: datetime | None = None) -> None: ...   # idempotent


@dataclass(eq=False, kw_only=True)
class PlaybookVersion(Entity[VersionId]):
    playbook_id: PlaybookId
    version_number: int
    os_target: OsTarget
    context: StepContext
    steps: tuple[VersionStep, ...]
    created_at: datetime
    revoked_at: datetime | None = None

    @classmethod
    def mint(cls, *, id: VersionId, playbook_id: PlaybookId, version_number: int,
             os_target: OsTarget, context: StepContext,
             steps: Sequence[VersionStep], at: datetime | None = None) -> Self:
        """`id` is supplied, never generated here. On the create path it must be the same
        value already written into playbooks.current_version_id; a self-generated uuid4
        would differ from it and the deferred foreign key would fail at COMMIT.

        Enforces: 1 <= len(steps) <= 256; indices are exactly 0..n-1 in order;
        version_number >= 1. Raises EmptyVersionError / TooManyStepsError."""

    @property
    def fingerprint(self) -> VersionFingerprint: ...
    @property
    def is_revoked(self) -> bool: ...
    def revoke(self, at: datetime | None = None) -> None: ...   # idempotent


@dataclass(frozen=True, slots=True)
class VersionStep(ValueObject):
    index: int
    step_hash: StepHash
    context: StepContext
```

**Aggregate root: `Playbook`.** `PlaybookVersion` and `VersionStep` are inside its boundary;
`Step` (the CAS row) is a **separate aggregate**, referenced across the boundary by identity
(the hash) — which is exactly what content addressing is for.

**What the aggregate deliberately is not.** `Playbook` does **not** hold a collection of its
versions. Version count is unbounded (decision 13), so an aggregate that must be fully loaded
before it can be mutated is a memory bomb. Instead:

- the invariants that are pure functions live on the entities (`mint`'s three checks,
  `fingerprint` equality);
- the *sequencing* — read the current version, compare, allocate `version_number`, write four
  tables — lives in the use case (§7);
- the **transactional boundary** of a mint is one database transaction covering the CAS
  upserts, the `playbook_versions` row, its `playbook_version_steps` rows and the `playbooks`
  update, committed once by the use case. It crosses the Step/Playbook aggregate boundary on
  purpose: a version referencing a step that is not stored is a broken pull URL, and eventual
  consistency between them buys nothing;
- the **concurrency boundary** of the aggregate is the `playbooks` row lock (§9.1);
- **identity is supplied, not self-generated.** Both factories take their `id`. The
  `PlaybookRepository.add` docstring says the insert order "is not the caller's to get
  wrong"; the same is true of the identity, and the only way to say so in the type system is
  to make the id a parameter.

**No domain events.** Nothing in a second context reacts yet. `DESIGN §2` and the identity
slice's decision 11 both say to add one only when something does; the named future candidate
is `VersionPublished` → AI analysis, in Phase 3. `aggregate_root.py` and `domain_event.py`
stay empty stubs.

Errors — `domain/playbooks/errors/playbook_errors.py` and
`domain/steps/errors/step_errors.py`, all extending `core/errors/base`:

| Error | Base | `code` | `field` | Status |
|---|---|---|---|---|
| `PlaybookNotFoundError` | `NotFoundError` | `playbook_not_found` | — | 404 |
| `VersionNotFoundError` | `NotFoundError` | `version_not_found` | — | 404 |
| `VersionUnchangedError` | `ConflictError` | `version_unchanged` | — | 409 |
| `EmptyVersionError` | `ValidationError` | `empty_version` | `steps` | 422 |
| `TooManyStepsError` | `ValidationError` | `too_many_steps` | `steps` | 422 |
| `StepPayloadTooLargeError` | `ValidationError` | `step_payload_too_large` | `steps` | 422 |
| `InvalidOsTargetError` | `ValidationError` | `invalid_os_target` | `os_target` | 422 |
| `InvalidPlaybookTitleError` | `ValidationError` | `invalid_playbook_title` | `title` | 422 |
| `ConfirmationMismatchError` | `ValidationError` | `confirmation_mismatch` | `confirm_title` | 422 |
| `UsernameReservedError` (in `user_errors.py`) | `ConflictError` | `username_reserved` | `username` | 409 |

Three errors are deliberately **not** in the frontend-facing list above, because a client
that branched on them would be handling a case it cannot cause:

- `ModuleNotRegisteredError` (`AppError`, **500**) — a `ModuleName` with no `modules` row is
  a deployment defect, not user input, and must be loud.
- `AmbiguousPayloadKeysError` (`ValidationError`, `ambiguous_payload_keys`, 422) —
  **structurally unreachable for every schema shipped today** (§4.4). A precondition guard
  for the free-form maps future modules will have.
- `InvalidStepHashError` (`ValidationError`, `invalid_step_hash`, 422) — **equally
  unreachable from user input.** No endpoint accepts a hash (decision 25), and `StepHash` is
  only ever constructed from a `sha256(...).hexdigest()` inside `canonical_step` or from the
  `steps.hash_id` column, neither of which can be malformed. It is a type invariant, not an
  input rule.

All three move into the public list if and when something a caller controls can reach them.

Repository port `PlaybookRepository`:

```python
class PlaybookRepository(ABC):
    """Reads exclude soft-deleted playbooks, except where a docstring says otherwise."""

    @abstractmethod
    async def add(self, playbook: Playbook, version: PlaybookVersion) -> None:
        """Both rows in one call, because a playbook with zero versions never exists
        (decision 9) and the FK between them is deferred - the insert ORDER is a
        correctness requirement, so it is not the caller's to get wrong."""

    @abstractmethod
    async def get(self, playbook_id: PlaybookId) -> Playbook | None: ...

    @abstractmethod
    async def lock(self, playbook_id: PlaybookId) -> Playbook | None:
        """SELECT ... FOR UPDATE. The aggregate's concurrency boundary: it serialises
        mints, makes max(version_number)+1 correct, closes the TOCTOU window in the
        no-op check, and stops a mint from racing past a soft-delete."""

    @abstractmethod
    async def list_for_owner(self, user_id: UserId, limit: int, offset: int
                             ) -> tuple[list[PlaybookListing], int]:
        """Page and total in one call. Scoped by owner - a filter, not an access
        decision (see the authorization rule in section 7.6)."""

    @abstractmethod
    async def update(self, playbook: Playbook) -> None:
        """Writes the mutable columns. to_domain returns a detached entity, so an
        in-place change is otherwise silently discarded - as UserRepository.update
        already documents. Does not write visibility, which nothing in this slice changes."""

    @abstractmethod
    async def revoke_all_versions(self, playbook_id: PlaybookId, at: datetime) -> int:
        """Conditional UPDATE ... WHERE revoked_at IS NULL. Returns the count."""

    # --- the purge partition (S14(b)). These two must cover EVERY row of the user, or
    # --- users.hard_delete raises on the NO ACTION foreign key and wedges the sweep.
    @abstractmethod
    async def reassign_non_private_to(self, from_user: UserId, to_user: UserId) -> int:
        """WHERE user_id = :from_user AND visibility <> 'private' - deliberately the
        COMPLEMENT, not `= 'public'`, so the pair below is total for any value the column
        can ever hold. Soft-deleted playbooks included: the account is going, so its rows
        must all be settled one way or the other.

        The complement sits on this side rather than on the delete side because an
        unrecognised value is not evidence that a row is private, and decision 7 exists to
        preserve content. If ck_playbooks_visibility were ever dropped, a stray value would
        then be preserved on the ghost rather than destroyed."""

    @abstractmethod
    async def delete_private_for_owner(self, user_id: UserId) -> int:
        """WHERE user_id = :user_id AND visibility = 'private' - an exact match, because
        this one destroys data. Their title and context are the owner's own words and no
        third party can pull a private link (decision 12). Versions and version steps
        cascade; CAS steps do not, because they are global and hold no personal data."""


class VersionRepository(ABC):
    @abstractmethod
    async def add(self, version: PlaybookVersion) -> None: ...
    @abstractmethod
    async def get_current(self, playbook_id: PlaybookId) -> PlaybookVersion | None: ...
    @abstractmethod
    async def get_with_playbook(self, version_id: VersionId
                                ) -> tuple[PlaybookVersion, Playbook] | None:
        """One query. The playbook is needed for the ownership check, and a second
        round trip to fetch it is a race as well as a cost."""
    @abstractmethod
    async def next_version_number(self, playbook_id: PlaybookId) -> int:
        """max+1. Only correct while the caller holds the playbook row lock; the unique
        constraint is the backstop if a future path forgets."""
    @abstractmethod
    async def list_for_playbook(self, playbook_id: PlaybookId, limit: int, offset: int
                                ) -> tuple[list[VersionListing], int]: ...
```

---

## 7. Application layer

`src/app/application/playbooks/`. Constructor injection, `TYPE_CHECKING` imports, explicit
`unit_of_work.commit()` — the `register_user.py` shape.

### 7.1 DTOs

`application/playbooks/dto/playbook_dto.py`:

```python
@dataclass(frozen=True, slots=True)
class StepDTO:
    index: int
    hash_id: str
    payload: Mapping[str, Any]
    context: Mapping[str, Any]

@dataclass(frozen=True, slots=True)
class VersionDTO:
    id: UUID
    playbook_id: UUID
    version_number: int
    os_target: str
    context: Mapping[str, Any]
    revoked_at: datetime | None
    created_at: datetime
    steps: tuple[StepDTO, ...]

@dataclass(frozen=True, slots=True)
class VersionSummaryDTO:
    id: UUID
    version_number: int
    os_target: str
    step_count: int
    revoked_at: datetime | None
    created_at: datetime

@dataclass(frozen=True, slots=True)
class PlaybookSummaryDTO:
    id: UUID
    title: str
    default_os_target: str
    current_version: VersionSummaryDTO
    created_at: datetime
    updated_at: datetime

@dataclass(frozen=True, slots=True)
class PlaybookDetailDTO:
    summary: PlaybookSummaryDTO
    default_context: Mapping[str, Any]
    current_version: VersionDTO      # with steps (decision 21)

@dataclass(frozen=True, slots=True)
class PageDTO[T]:
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int
```

**No DTO carries `visibility`** (decision 27). The column exists; the read model does not
expose it.

### 7.2 `CreatePlaybook`

```python
class CreatePlaybook:
    def __init__(self, playbooks: PlaybookRepository, steps: StepRepository,
                 unit_of_work: UnitOfWork) -> None: ...

    async def execute(self, actor: UserId, command: NewPlaybookCommand) -> PlaybookDetailDTO: ...
```

`NewPlaybookCommand` is a frozen dataclass: `title: str`, `os_target: str`,
`context: StepContext | None`, `steps: Sequence[NewStepCommand]`, where `NewStepCommand` is
`payload: StepPayload`, `context: StepContext | None`. There is no `visibility` field.

Sequence:

1. Parse `PlaybookTitle`, `OsTarget`; default `context` to an empty `StepContext`.
2. `canonical_step(...)` for each step → `CanonicalStep` list. Check each
   `len(canonical_json_bytes(document)) <= 65536` → `StepPayloadTooLargeError`. This is the
   binding size check (§4.4, §7.4): it runs on the post-NFC, post-canonicalisation bytes,
   which is exactly what will be stored.
3. **The use case generates both ids**: `playbook_id = PlaybookId(uuid.uuid7())` and
   `version_id = VersionId(uuid.uuid4())`. Nothing below this line generates a uuid — not the
   entity factories (§6.2), not the repository, not the database (S5). One component owns
   identity, and it is the one that can see both ids at once.
4. `PlaybookVersion.mint(id=version_id, …)` — enforces 1..256 and index contiguity.
5. `Playbook.create(id=playbook_id, current_version_id=version_id, …)` — `visibility` is set
   to `PUBLIC` inside the factory and is not passed in (§6.2).
6. `steps.store_all(canonical_steps)`.
7. `playbooks.add(playbook, version)` — one call, fixed insert order (§9.3).
8. **`await self._unit_of_work.commit()`** — exactly one, here.
9. Return `PlaybookDetailDTO` assembled from what is already in memory (no re-read).

Raises: `InvalidPlaybookTitleError`, `InvalidOsTargetError`, `EmptyVersionError`,
`TooManyStepsError`, `StepPayloadTooLargeError`, `ModuleNotRegisteredError`.
No authorization call: the actor is creating their own resource, and there is no existing
resource to check against.

### 7.3 `MintVersion` — the interesting one

```python
class MintVersion:
    def __init__(self, playbooks: PlaybookRepository, versions: VersionRepository,
                 steps: StepRepository, unit_of_work: UnitOfWork) -> None: ...

    async def execute(self, actor: UserId, playbook_id: PlaybookId,
                      command: NewVersionCommand) -> VersionDTO: ...
```

`NewVersionCommand`: `os_target: str | None`, `context: StepContext | None`,
`steps: Sequence[NewStepCommand]`. **`None` on `os_target`/`context` means "inherit the
playbook's current default"**; an explicitly supplied value is used for this version *and*
written back as the new default (decision 26). `"context": null` in JSON therefore means
inherit; `"context": {}` means "explicitly empty" and clears the default. These are
distinguishable in Python because `StepContext()` is not `None`; getting this wrong is a
likely bug, so it is stated here and tested (§13.14).

Sequence:

1. Canonicalise and hash all steps (pure; no database). Check the per-step byte cap.
2. **`playbook = await playbooks.lock(playbook_id)`** — `SELECT … FOR UPDATE`, filtered
   `deleted_at IS NULL`. `None` → `PlaybookNotFoundError`.
3. **`assert_can_access(actor, playbook)`** → `ForbiddenError` (403).
4. Resolve `os_target` / `context`, inheriting where `None`.
5. `current = await versions.get_current(playbook_id)`.
6. Build the candidate `VersionFingerprint` and compare with `current.fingerprint`. Equal →
   **`VersionUnchangedError`** (409). Return **before any write**, and **do not commit**; the
   read-only transaction is rolled back by the request scope.
7. `number = await versions.next_version_number(playbook_id)` — correct because of the lock
   held since step 2.
8. `version_id = VersionId(uuid.uuid4())`, then `PlaybookVersion.mint(id=version_id, …)`. As
   on the create path, the use case owns identity generation.
9. `steps.store_all(...)`; `versions.add(version)`.
10. `playbook.point_at(version)` → `playbooks.update(playbook)` — sets `current_version_id`,
    `os_target`, `context`, `updated_at`. It does **not** touch `visibility`.
11. **`await self._unit_of_work.commit()`**.

Why 409 and not "return the existing version with 200": a `201` on a resource that was not
created is a lie, and silently returning the existing one leaves the client unable to tell
"saved" from "nothing to save" — which is exactly the double-clicked-Save case the rule
exists for (decision 18).

### 7.4 Where each limit is enforced, and what it produces

| Limit | Where | Error | Status |
|---|---|---|---|
| **256 steps / version** | `max_length=256` on the request list **and** re-checked in `PlaybookVersion.mint` | Pydantic `too_long` / `TooManyStepsError` | 422 |
| **≥ 1 step / version** (S7) | `min_length=1` on the request list **and** `PlaybookVersion.mint` | Pydantic `too_short` / `EmptyVersionError` | 422 |
| **64 KiB / step payload** — **the binding bound** | The use case, on `len(canonical_json_bytes(document))` — i.e. on what will be **stored**, after validation *and* canonicalisation, so NFC length changes are already accounted for | `StepPayloadTooLargeError`, `fields[].field = "steps.<i>.payload"` | 422 |
| **65536 characters on `raw_shell.script`** | Pydantic `max_length` — a **core-schema constraint**, evaluated before any `mode="after"` validator, on the string as submitted (§5.4) | `string_too_long` | 422 |
| **4096 characters on paths and env values** | Pydantic `max_length`, same core-schema timing | `string_too_long` | 422 |
| **No cap on versions** | nowhere, by decision 13 | — | — |
| **No cap on playbooks** | nowhere, by decision 22 | — | — |
| **1 MiB request body** | pre-existing middleware (`settings.py:295`) | `payload_too_large` | **413** |

Both step-count limits are checked **twice on purpose** — once in the request schema for a
good error message with a field path, once in the domain so Phase 2 generation (which is not
an HTTP caller) cannot bypass them.

**The character bounds are not the byte bounds, and are not tighter than them.** Pydantic
`max_length` on a `str` counts characters, so for non-ASCII input a 65536-character script
can be up to ~256 KiB of UTF-8 — four times the limit decision 13 sets. The character bounds
exist to fail fast with a clean field path on ASCII input, which is the common case; the
**post-canonicalisation byte check in §7.2 step 2 is what actually enforces decision 13**,
and it is the only one measured on the stored value.

**The 1 MiB body cap is the real ceiling, it is inconsistent with the other two, and it fires
first.** 256 × 64 KiB is 16 MiB; the middleware rejects at 1 MiB, so the per-step cap is only
jointly reachable for roughly the first sixteen steps. This is **accepted, not fixed**
(OQ-5): 1 MiB of shell steps is already enormous, and raising a platform-wide DoS control for
a case nobody has is the wrong trade. What must be documented is not the cap —
`FRONTEND_INTEGRATION.md:201` already states it — but the **ordering**: the 413 is produced by
middleware *before* any per-step validation runs, so a 40-step save fails with no `fields`
array and nothing naming a step. §15 requires that sentence and the size-check-client-side
advice.

### 7.5 The remaining use cases

| Use case | Constructor deps | `execute` signature | Returns | Raises | Commit |
|---|---|---|---|---|---|
| `CreatePlaybook` | `PlaybookRepository`, `StepRepository`, `UnitOfWork` | `(actor: UserId, command: NewPlaybookCommand)` | `PlaybookDetailDTO` | §7.2 | after `add` |
| `MintVersion` | `PlaybookRepository`, `VersionRepository`, `StepRepository`, `UnitOfWork` | `(actor, playbook_id, command: NewVersionCommand)` | `VersionDTO` | §7.3 | after `update` |
| `ListPlaybooks` | `PlaybookRepository` | `(actor, limit: int, offset: int)` | `PageDTO[PlaybookSummaryDTO]` | — | **none** (read-only) |
| `GetPlaybook` | `PlaybookRepository`, `VersionRepository`, `StepRepository` | `(actor, playbook_id)` | `PlaybookDetailDTO` | `PlaybookNotFoundError`, `ForbiddenError` | none |
| `RenamePlaybook` | `PlaybookRepository`, `UnitOfWork` | `(actor, playbook_id, title: str)` | `PlaybookSummaryDTO` | + `InvalidPlaybookTitleError` | after `update` |
| `ListVersions` | `PlaybookRepository`, `VersionRepository` | `(actor, playbook_id, limit, offset)` | `PageDTO[VersionSummaryDTO]` | `PlaybookNotFoundError`, `ForbiddenError` | none |
| `GetVersion` | `VersionRepository`, `StepRepository` | `(actor, version_id: VersionId)` | `VersionDTO` | `VersionNotFoundError`, `ForbiddenError` | none |
| `DeletePlaybook` | `PlaybookRepository`, `UnitOfWork` | `(actor, playbook_id, confirm_title: str)` | `None` | + `ConfirmationMismatchError` | after both updates |

`DeletePlaybook` sequence: `playbooks.lock(id)` → `assert_can_access` → compare
`confirm_title.strip()` to the title (exact, case-sensitive) → `playbook.soft_delete()` →
`playbooks.update(playbook)` → `playbooks.revoke_all_versions(id, now)` → **one** `commit()`.
It takes the same lock as `MintVersion` — that is what stops a concurrently minted version
from escaping revocation (§9.5).

`GetPlaybook` and `GetVersion` both need the step payloads, so both call
`steps.get_many(...)` once with every hash in the version — never one query per step.

### 7.6 Authorization

`Playbook` satisfies `OwnedResource` by growing one property:

```python
@property
def owner_id(self) -> int:
    return self.user_id.value
```

`UserId` satisfies `Actor` by growing one property:

```python
@property
def actor_id(self) -> int:
    return self.value
```

`access_policy.py` itself is **not modified**. This is the first real consumer of the seam
built in Phase 0, and the whole point is that it plugged in without changing. When PATs
(Phase 4) and tenancy (Phase 6) arrive, a `TokenActor`/`TenantActor` satisfies the same
protocol and `assert_can_access` is the one function that changes.

**The rule, stated so it can be reviewed against:**

- **No router and no repository contains an ownership comparison.** Not
  `pb.user_id == current_user.id`, not a `WHERE user_id = :actor` predicate on a
  single-resource read.
- **Single-resource access** (`GetPlaybook`, `RenamePlaybook`, `MintVersion`,
  `DeletePlaybook`, `ListVersions`, `GetVersion`): the repository loads by id **without** an
  owner predicate; the use case calls `assert_can_access(actor, playbook)`; a non-owner gets
  **403** (S6).
- **Collection listing** (`ListPlaybooks`): the repository filters by `user_id`. This is a
  *query scope*, not an access decision — there is no deny branch to route through a policy —
  and the distinction is drawn here so a reviewer does not "fix" it into a policy call that
  returns everyone's playbooks and then filters in Python.
- `GetVersion` runs the check against the version's **owning playbook**, loaded in the same
  query (`get_with_playbook`). A version whose playbook is soft-deleted reads as missing →
  404, so the policy never runs for that case and a prober learns nothing.
- **`visibility` participates in no access decision in this slice.** It is not consulted by
  `assert_can_access` and must not be: every read here is owner-only, and the moment a
  visibility branch appears in an access path it belongs in `assert_can_pull`, which is
  Phase 3.

---

## 8. HTTP contract

All under `/api/v1`. `A` = requires `Authorization: Bearer`. Every failure uses the existing
envelope `{"error": {code, message, fields?}}` from `presentation/api/errors/handlers.py`.
Routers: `presentation/api/v1/routers/playbooks.py` and `.../versions.py`, both
`route_class=DishkaRoute`, `responses=COMMON_ERRORS`. Schemas:
`presentation/api/v1/schemas/playbook_schemas.py`.

One shared `responses` addition in `responses.py`:

```python
FORBIDDEN: Final[Responses] = {403: _described("This resource belongs to someone else.")}
```

**No endpoint below reads or writes `visibility`** (decision 27).

### 8.1 `POST /api/v1/playbooks` — create a playbook and its first version

`A`. Request:

```jsonc
{ "title": "Nginx on a fresh box",
  "os_target": "ubuntu",
  "context": { "cwd": "/opt/app", "env": {"NODE_ENV": "production"} },   // optional
  "steps": [
    { "payload": { "module": "package", "name": "nginx" },
      "context": { "run_as": "root" } },                                  // optional
    { "payload": { "module": "command", "argv": ["systemctl", "enable", "nginx"] } }
  ] }
```

The `payload` object is exactly the `DESIGN §4` shape, so Phase 2's Structured Outputs schema
produces `payload` objects and the caller adds the envelope. The envelope exists because
per-step context has nowhere else to live.

| Status | When | `code` |
|---|---|---|
| `201` | created | — (body: playbook detail, §8.9) |
| `401` | missing/invalid access token | `invalid_credentials` |
| `413` | body over 1 MiB — **produced before any per-step check, so no `fields`** | `payload_too_large` |
| `422` | any schema failure; unknown `module`; extra key in a payload or context; 0 or >256 steps; a step payload over 64 KiB after canonicalisation; a bad title / `os_target` / path / env key | `validation_error`, or one of the domain codes in §6 |

### 8.2 `GET /api/v1/playbooks?limit=&offset=` — the owner's playbooks

`A`. `limit` 1–100 (default 20), `offset` ≥ 0 (default 0). Ordered `created_at DESC, id DESC`
(S9). **No steps** (decision 21).

`200`:

```json
{ "items": [ { "id": "0199…", "title": "Nginx on a fresh box",
               "default_os_target": "ubuntu",
               "current_version": { "id": "b1e2…", "version_number": 3,
                                    "os_target": "ubuntu", "step_count": 7,
                                    "revoked_at": null,
                                    "created_at": "2026-09-12T10:00:00Z" },
               "created_at": "…", "updated_at": "…" } ],
  "total": 1, "limit": 20, "offset": 0 }
```

`total` is the count of the caller's non-deleted playbooks, from a second `SELECT count(*)`
in the same transaction. The page itself is one query joining
`playbooks → playbook_versions ON playbooks.current_version_id = playbook_versions.id` plus a
grouped subquery for `step_count` — never N+1. There is **no visibility filter and no
visibility field**.

`401` only. Never 403 or 404: an empty page is a valid answer.

### 8.3 `GET /api/v1/playbooks/{playbook_id}` — the editor's one round trip

`A`, owner-only. Returns the playbook **with its current version's steps and context**
(decision 21).

| Status | When |
|---|---|
| `200` | playbook detail, §8.9 |
| `401` | no/invalid token |
| `403` | `forbidden` — belongs to someone else (S6) |
| `404` | `playbook_not_found` — unknown id, or soft-deleted |
| `422` | `{playbook_id}` is not a uuid |

### 8.4 `PATCH /api/v1/playbooks/{playbook_id}` — rename

`A`, owner-only. Body `{"title": "…"}` — **title only** (decision 26). `200` returns the
playbook summary (the §8.2 item shape, no steps). Errors as §8.3, plus
`422 invalid_playbook_title`.

**The naming rule from decision 26 is discharged in the response schema**, not in prose: the
playbook object exposes `default_os_target` and `default_context`, while the version object
exposes `os_target` and `context`. A reader of the API cannot come away believing that
editing the playbook's defaults changes an already-issued link, because the fields are not
called the same thing. Changing the target OS between versions is legitimate ("I moved to
Alpine") and is done by supplying `os_target` on the next mint (§8.5).

`visibility` is **not** patchable, and is not in the response. It becomes editable in Phase 3
together with `playbook_ip_rules` and `assert_can_pull`, which is the point at which it can
affect anything a caller can observe.

### 8.5 `POST /api/v1/playbooks/{playbook_id}/versions` — mint

`A`, owner-only. Body `{os_target?, context?, steps: [...]}` with the same `steps` shape as
§8.1. Omitted or `null` `os_target`/`context` inherit the playbook's current defaults; a
supplied value is frozen into this version and becomes the new default.

| Status | When | `code` |
|---|---|---|
| `201` | minted; body is the version object (§8.9) | — |
| `401` / `403` / `404` | as §8.3 | |
| **`409`** | the step-hash list, context and `os_target` are all identical to the current version. **Nothing is minted** | `version_unchanged` |
| `413` / `422` | as §8.1 | |

### 8.6 `POST /api/v1/playbooks/{playbook_id}/delete` — soft-delete and revoke every version

`A`, owner-only. **Not** `DELETE`, and not casual (decision 11, S12). Body:

```json
{ "confirm_title": "Nginx on a fresh box" }
```

`204`. The playbook is soft-deleted and **every one of its versions is stamped `revoked_at`**,
so once `/pull` exists each of them answers `410 Gone`. There is no undo in this slice.

| Status | When | `code` |
|---|---|---|
| `204` | done | — |
| `401` / `403` | as §8.3 | |
| `404` | unknown or already deleted (idempotent from the caller's view) | `playbook_not_found` |
| `422` | `confirm_title` does not match the current title exactly | `confirmation_mismatch` |

The contrast with the ghost rule (decision 7) is deliberate and should be stated in the UI:
**here the owner explicitly acts on their own playbook**, so the links die; in the purge the
account vanishes without its owner making any choice about their links, so public content is
preserved under the ghost and private content is destroyed with the account.

### 8.7 `GET /api/v1/playbooks/{playbook_id}/versions?limit=&offset=` — history

`A`, owner-only. Ordered `version_number DESC`. `limit` 1–100 (default 20).
`200 {items: [VersionSummary], total, limit, offset}`. Errors as §8.3.

### 8.8 `GET /api/v1/versions/{version_id}` — one version, flat

`A`, owner-only (decision 20). Symmetric with the future `/pull/<version_id>`, and with no
"what if the playbook id does not match" branch to get wrong.

| Status | When | `code` |
|---|---|---|
| `200` | the version object with steps | — |
| `401` / `403` | as §8.3 | |
| `404` | unknown version, **or** its playbook is soft-deleted | `version_not_found` |

Note for future readers: this endpoint and `/pull/<version_id>` share an id but not an auth
model — this one is owner-only, that one will be an unauthenticated capability URL. They must
not be "unified" later.

### 8.9 Response bodies

```jsonc
// version object
{ "id": "b1e2…",                       // uuid4 - the future pull target
  "playbook_id": "0199…",
  "version_number": 3,
  "os_target": "ubuntu",               // frozen at mint
  "context": { "cwd": "/opt/app" },    // frozen at mint; {} when empty
  "revoked_at": null,
  "created_at": "2026-09-12T10:00:00Z",
  "steps": [ { "index": 0,
               "hash_id": "9f86d081…",
               "payload": { "module": "package", "name": "nginx", "state": "present" },
               "context": { "run_as": "root" } } ] }

// playbook detail (GET /playbooks/{id}, POST /playbooks)
{ "id": "0199…", "title": "…",
  "default_os_target": "ubuntu",       // decision 26 naming
  "default_context": { … },            // decision 26 naming
  "created_at": "…", "updated_at": "…",
  "current_version": { …the version object above, with steps… } }
```

`payload` is returned **as stored** — i.e. post-canonicalisation, with defaults materialised
and strings NFC-normalised. A client that sent `{"module":"package","name":"nginx"}` gets back
`{"module":"package","name":"nginx","state":"present"}`. That is correct and must be
documented: the response is what was hashed, not what was typed.

`hash_id` **is** exposed on each step. Decision 25 forbids an endpoint that *reads a step by
hash*; showing a step's own identity alongside the step is not that, it gives the frontend a
stable list key, and it lets a client verify determinism. It adds no lookup capability, so it
does not widen the probing oracle `DESIGN §7` already accepts.

---

## 9. Concurrency and correctness

### 9.1 `version_number = max + 1`

**Constraint:** `UNIQUE (playbook_id, version_number)`.
**Mechanism:** a row lock, not a retry. `MintVersion` and `DeletePlaybook` both begin with
`SELECT … FROM playbooks WHERE id = :id AND deleted_at IS NULL FOR UPDATE`.

Why a lock and not "insert and retry on `IntegrityError`": the mint is a read-compare-write
across several tables. Under a retry loop, two concurrent identical saves would *both* read
the same current version, *both* conclude "changed", and both succeed — producing exactly the
duplicated history entry decision 18 exists to prevent. The lock makes the second request
read the first's committed result and answer 409.

Under the default **READ COMMITTED**, `SELECT … FOR UPDATE` re-reads the row after the lock
is granted, so the waiter sees the winner's `current_version_id`. Under REPEATABLE READ it
would raise a serialization failure instead. The isolation level is load-bearing; if anyone
changes it, this breaks.

The unique constraint remains the backstop, and **its intended outcome is a 500, not a domain
error.** `translate_integrity_error` (`repositories/user_repository.py:38-42`) maps named
constraints it knows and returns the original exception otherwise;
`uq_playbook_versions_playbook_id_version_number` is deliberately left unmapped. Reaching it
means the row lock was not held, which is a defect in this code rather than anything a caller
did — so the loud, logged 500 is the correct answer and there is no user-facing code for it
in §6.

Locks are taken **playbook-first, always**, before any CAS write, so there is one global lock
order and no cycle between the two write paths.

### 9.2 The CAS upsert

```sql
INSERT INTO steps (hash_id, payload, module_id)
VALUES (…), (…), …
ON CONFLICT (hash_id) DO NOTHING
```

- **It returns nothing for an existing hash.** `RETURNING hash_id` yields rows only for the
  ones actually inserted, so an empty result must never be read as "not stored". Nothing
  needs it to: we computed the hash ourselves. `store_all` returns `None` on purpose, so no
  caller can misuse a count.
- **Concurrent insert of the same hash:** the statement blocks on the other transaction's
  speculative insertion lock, then either does nothing (they committed) or inserts (they
  aborted). Either way, after the statement returns, the row exists and is visible — which is
  what makes the subsequent `playbook_version_steps` FK check safe.
- **Deduplicate the batch by hash before inserting.** The same step twice in one version is
  legal (`PK (version_id, step_index)`), so the batch can legitimately contain duplicates.
- **Insert in sorted hash order** (S10). Two transactions inserting overlapping sets in
  different orders would otherwise acquire speculative locks in different orders and
  deadlock. A total order on the key removes the cycle. This is why `store_all` takes the
  whole sequence rather than being called per step.
- **`module_id` resolution:** one `SELECT id, name FROM modules WHERE name = ANY(:names)`
  before the batch, raising `ModuleNotRegisteredError` (500) if any name is missing.
  Resolving inline with a correlated subquery would silently insert zero rows for an unseeded
  module and surface three statements later as a confusing FK violation.
- **`steps` rows are never deleted.** `playbook_version_steps.step_id` has no cascade, so a
  deletion attempt fails loudly. Orphan-step GC stays open (`DESIGN §11`).

### 9.3 The deferrable FK and the insert order

`playbooks.current_version_id` is `NOT NULL` and points at `playbook_versions.id`, which
points back at `playbooks.id`. `DEFERRABLE INITIALLY DEFERRED` on the first FK is what makes
the cycle insertable. Both uuids are generated in the use case *before* any statement (§7.2
step 3, S5), and both entity factories take their id as a parameter (§6.2) so that no factory
can quietly mint a second, different uuid.

Order inside `PlaybookRepository.add`, in one transaction:

1. `INSERT INTO steps … ON CONFLICT DO NOTHING` (issued by `store_all`, before `add`).
2. `INSERT INTO playbooks (…, current_version_id = :version_id)` — `NOT NULL` is checked
   immediately and satisfied; the FK is deferred, so pointing at a row that does not yet
   exist is allowed.
3. `INSERT INTO playbook_versions (id = :version_id, playbook_id = :playbook_id, …)` — its
   own FK to `playbooks` is *not* deferred and is already satisfied by step 2.
4. `INSERT INTO playbook_version_steps (…)`.
5. `COMMIT` — the deferred FK is verified here, against a state where both rows exist.

A test must prove the constraint is genuinely deferred rather than merely declared: an insert
of a playbook whose version never materialises must fail at **COMMIT**, not at the INSERT
(§13.19).

Deleting a playbook is the mirror image and needs no special handling: `DELETE FROM playbooks`
cascades to `playbook_versions` (S4), and the deferred FK is checked at commit against a state
where the referencing row is also gone.

### 9.4 Two simultaneous mints on one playbook

Both canonicalise and hash outside the database. The first wins the `FOR UPDATE` lock,
compares against v*n*, mints v*n+1*, updates the playbook, commits. The second is released,
**re-reads the row** (READ COMMITTED) and therefore sees `current_version_id = v(n+1)`, and
then:

- if its payload is identical to v*n+1* (the double-clicked Save) → **409**, nothing minted,
  which is precisely the intent of decision 18;
- if it differs → mints v*n+2*.

There is no interleaving that produces two rows with the same `version_number`, and none that
produces two consecutive versions with identical content.

### 9.5 A mint racing a soft-delete

Both take the same playbook row lock, so they serialise:

- **delete first:** the mint's `SELECT … WHERE deleted_at IS NULL FOR UPDATE` returns nothing
  → `PlaybookNotFoundError` (404). No orphan version.
- **mint first:** the delete waits, then runs
  `UPDATE playbook_versions SET revoked_at = now() WHERE playbook_id = :id AND revoked_at IS
  NULL`, which sweeps the just-minted version too.

Without the shared lock, the second interleaving leaves a **live, non-revoked version on a
deleted playbook** — a working pull URL for content the owner believes they destroyed. That is
the single most damaging silent failure in this slice, and it is a test (§13.23).

### 9.6 Read-only paths

`ListPlaybooks`, `GetPlaybook`, `ListVersions`, `GetVersion` take no locks and call no
`commit()`. The request-scoped session is rolled back by dishka when the scope closes.

---

## 10. The purge job change

`application/jobs/purge_accounts.py` **will break** the moment one playbook exists:
`users.hard_delete()` hits `playbooks.user_id REFERENCES users(id)`, which has no `ON DELETE`
action (S3), and raises an FK violation. That is the designed failure mode — loud rather than
silently deleting content the ghost rule exists to preserve.

### 10.1 What changes

`PurgeAccounts.__init__` gains `playbooks: PlaybookRepository` and `ghost_username: str`
(from settings, default `"ghost"`; wired in `core/di/providers.py`).

**Once per run, before the batch loop:**

```
ghost = await users.get_by_username(Username(ghost_username))
if ghost is None: raise GhostAccountMissingError   # abort BEFORE deleting anything
```

Aborting up front matters: a missing ghost must not let the sweep run and delete accounts
whose content it was supposed to preserve.

**Per user, in this order:**

1. `retire_username(user.username)` — **unchanged, still first.** The reservation must outlive
   the row, and this is already correct.
2. `playbooks.reassign_non_private_to(from_user=user.id, to_user=ghost.id)` — everything that
   is **not `'private'`** moves to the ghost (decision 7), soft-deleted rows included.
3. `playbooks.delete_private_for_owner(user.id)` — hard-deletes exactly the `'private'` ones
   (decision 12). Versions and version steps cascade (S4); `steps` rows survive, because they
   are global and hold no personal data.
4. `users.hard_delete(user.id)` — now succeeds, because nothing references the row.
   `refresh_tokens` still cascade.

Commit stays **per batch**, as today.

**Why the predicates are complement-and-exact rather than two equalities (S14).** Steps 2 and
3 must between them cover **every** row of that user. Two equality matches
(`= 'public'`, `= 'private'`) are total only while the application is the sole writer — which
this spec itself does not guarantee, since §13.21 requires a direct-SQL write to the column.
Any unmatched row leaves a `playbooks` row referencing the user, so step 4 raises on the
NO-ACTION FK, the exception propagates **before** `unit_of_work.commit()`, and the next run
re-reads the same batch and fails identically: **the purge is wedged permanently, for every
user.** `ck_playbooks_visibility` (S14(a)) makes a stray value impossible; the complement on
step 2 makes it harmless if the constraint is ever dropped. They fail in opposite directions
on purpose — the surviving failure mode is a playbook preserved on the ghost, never one
destroyed.

Order is load-bearing: 2 and 3 before 4, or step 4 raises. Step 1 stays first because it is
the step whose omission is unrecoverable.

### 10.2 Why both branches exist, and why only one is reachable through the API

Decision 27 lands `playbooks.visibility`, so decision 12 is expressible exactly as written:
non-private reassigns, private is destroyed with the account.

**But nothing in this slice's API can create a `private` playbook.** `Playbook.create` writes
`Visibility.PUBLIC` unconditionally and has no parameter for anything else (§6.2), there is no
request field and no `PATCH` (decision 27). So `delete_private_for_owner` is **correct but
unreachable through HTTP today**, and becomes reachable in Phase 3 when visibility gets an
API. State both halves plainly, because the two readings lead to opposite actions:

- it is **not dead code** — it is a required half of a data-destroying path whose other half
  is live, and omitting it would leave private rows behind in Phase 3 and wedge the purge on
  the NO-ACTION FK;
- it is **not API-testable today** — its test must set `visibility = 'private'` **directly in
  the database** (§13.21), because no endpoint can produce that state. A test that tries to
  reach it through the API will silently exercise the reassignment branch twice and prove
  nothing.

That direct-SQL requirement is also the concrete reason S14 exists: the spec's own test plan
is a writer that bypasses the application, so "the application is the sole writer" is not a
premise this design may rest on.

This is also why the branch ships now rather than in Phase 3: writing it later means the first
time it runs is against real data, on the one path in the system that cannot be undone.

### 10.3 The ghost is not special-cased in the sweep

`list_purgeable` (`user_repository.py:121`) filters `deleted_at IS NOT NULL`, and the ghost's
`deleted_at` is permanently NULL, so it is structurally invisible to the purge. No extra
`if user.id == ghost.id` guard is added: if an operator soft-deleted the ghost by hand, the
purge would try to delete it and hit the NO-ACTION FK from ghost-owned playbooks — a loud
abort, which is the outcome we want and better than a silent skip.

### 10.4 The knock-on for tests — **three** fixtures, not one

Every fixture that truncates `users` erases the migration-seeded ghost row, after which
`PurgeAccounts.execute` raises `GhostAccountMissingError` **before the batch loop** and every
purge test fails. Truncating `modules` would likewise erase the module seed, after which every
mint fails. All three sites must be fixed in commit **C10**, or §16's "every commit leaves
`make check` green" is false:

| Site | Today | Required |
|---|---|---|
| `tests/integration/conftest.py:26-30` | `TRUNCATE refresh_tokens, users RESTART IDENTITY CASCADE` | add `playbook_version_steps, playbook_versions, playbooks, steps`; **do not** add `modules`; call `seed_system_rows(connection)` after |
| `tests/integration/test_jobs.py:35-44` | `TRUNCATE refresh_tokens, retired_usernames, users RESTART IDENTITY CASCADE` — a fixture **local to that file**, which is why it is easy to miss | same additions and the same `seed_system_rows(connection)` call. Without it all six purge tests (`:79`, `:92`, `:106`, `:120`, `:129`, `:140`) fail on `GhostAccountMissingError` |
| `tests/e2e/conftest.py:21-30` | `TRUNCATE refresh_tokens, users RESTART IDENTITY CASCADE` | same additions and the same `seed_system_rows(connection)` call |

**One test breaks even after re-seeding.** `tests/integration/test_jobs.py:103` asserts
`SELECT count(*) FROM users == 0` after a purge. With a permanently-live ghost row the answer
is `1`. Change it to either `== 1` or
`SELECT count(*) FROM users WHERE username <> 'ghost' == 0`; the second is preferable because
it states what the test means — *the purged user is gone* — rather than encoding how many
system rows happen to exist, which will change again when a second system account appears.
Whichever is chosen, the docstring must say the ghost is expected to survive, or the next
reader will "fix" it back.

`seed_system_rows(connection)` is a helper shared with the migration's seed SQL, so the ghost
row is defined in exactly one place. Because `RESTART IDENTITY` resets the sequence, the
re-seeded ghost takes id 1 in tests and some other id in production — the concrete reason
decision 7 requires lookup by username and forbids a hardcoded id.

---

## 11. Contract changes

### 11.1 `CONTRACT_CHANGE:` reserved usernames answer 409, not 422

**What.** The `RESERVED_USERNAMES` **check** moves out of `Username.__post_init__`
(`username.py:127`) and into `UsernamePolicy.assert_available`, checked **first** (before any
database round trip), raising a new `UsernameReservedError(ConflictError)` with
`code = "username_reserved"`, `field = "username"`. Registering `admin` changes from
**422 `invalid_username`** to **409 `username_reserved`**.

**The frozenset itself does not move.** It stays in
`src/app/domain/users/value_objects/username.py`, because
`tests/unit/domain/test_username.py:6-10` imports it from there and the two route-coverage
tests that must stay green (`:62` siblings of `/api/v1/users/{username}`, `:77` root segments)
depend on that import path. Only the check relocates.

**Why it is forced, not chosen.** `user_mapper.to_domain:13` constructs
`Username(model.username)` on every read. Adding `shell` to a *shape* rule (decision 7) makes
any existing holder's row unreadable — they could not log in and `/users/me` would 500 — and
makes the ghost row unmappable by the very lookup decision 7 requires. It generalises: the
reserved list grows with every new top-level route, and each growth would retroactively break
existing holders. Reserved is an **availability** rule, and the other three availability rules
(taken, retired, confusable) already live in `UsernamePolicy`.

**Compatibility plan.**

- The shape rules (length, pattern, all-digits) stay in the VO and keep answering 422.
- 409 is already a status the registration form handles, and `fields[].field` is still
  `username`, so a client that branches on the field rather than the status is unaffected.
- The change lands in the **same commit** (C2) as all four reserved-list additions — `ghost`,
  `shell`, `version`, `versions` — so there is never a build in which any of them is a shape
  rule.
- **Existing tests that must change.** Three:

  | Test | Today | After |
  |---|---|---|
  | `tests/unit/domain/test_username.py:43-47` | `Username("admin")` raises `InvalidUsernameError` | move to a `UsernamePolicy` test asserting `UsernameReservedError` |
  | `tests/e2e/test_public_profile.py:94-100` | registering a reserved handle → **422** | **409** |
  | `tests/unit/application/test_register_user.py:178-187` | parametrize `["", "   ", "12345", "a--b", "-ab", "admin", "pull"]` all expecting `InvalidUsernameError` | split: the five shape cases keep `InvalidUsernameError`; `"admin"` and `"pull"` move to a second parametrize asserting `UsernameReservedError` |

- `FRONTEND_INTEGRATION.md` §3 and §4 list the code and status; both must be updated (§15).

**Rollback — and the trap in it.** Reverting is a pure code change: move the check back and
drop the error class. But it **must also revert all four list additions — `ghost`, `shell`,
`version`, `versions` — and it is unsafe to perform at all while the seeded ghost row
exists.** `ghost` is the one entry with a *guaranteed* live holder, because §3.2 seeds it.
Putting `ghost` back into `Username.__post_init__` while that row is in the table means:

- `user_mapper.to_domain:13` raises on the ghost row, so any read that touches it 500s;
- `PurgeAccounts`'s `users.get_by_username(Username(ghost_username))` (§10.1) raises while
  *constructing the argument*, before it can look anything up — so **every purge run dies**,
  on the data-destroying path this spec is otherwise careful about.

So the revert is only safe as part of an operation that also removes the ghost row, i.e.
together with §11.2's `alembic downgrade -1`. Reverting §11.1 alone, on a migrated database,
is a broken state. This is recorded in §12 as well, because that is where someone under
pressure will look.

### 11.2 `CONTRACT_CHANGE:` new persistent schema

Five tables, three indexes, three check constraints, one deferrable FK, two seeds (§3),
including `playbooks.visibility` (decision 27) which has **no API surface**. **Additive**: no
existing column is altered or dropped, and no existing row is modified.

**Compatibility.** The API is additive; existing endpoints are untouched except §11.1.
**Rollback:** `alembic downgrade -1` drops all five tables and the ghost row, in reverse
dependency order (`playbook_version_steps` → `playbook_versions` → `playbooks` → `steps` →
`modules`, then `DELETE FROM users WHERE username = 'ghost'`). Verified by the existing
`tests/integration/test_migrations.py` pattern (`upgrade head` then `downgrade base` leaves an
empty schema).

### 11.3 `CONTRACT_CHANGE:` `PurgeAccounts` behaviour

Gains ghost reassignment, a private hard-delete, and a hard precondition (the ghost must
exist, or the run aborts). Both new steps mutate or destroy data on a path that also
hard-deletes.

**Compatibility.** On a database with no playbooks both new steps are zero-row statements, so
behaviour is unchanged for existing deployments.
**Rollback:** revert the code. Already-reassigned playbooks stay ghost-owned; recovering their
original owner is impossible because that user row is gone — inherent to the feature, not to
the rollback. Already-deleted private playbooks are unrecoverable, which is the intent.

### 11.4 `CONTRACT_CHANGE:` `docs/openapi.json`

Regenerated with `make openapi`. `make openapi-check` — part of `make check` and of CI —
**fails the build** until it is committed. The frontend generates its types from this file, so
it is the actual delivery mechanism for §8. `visibility` must **not** appear anywhere in it
(decision 27); if it does, a response schema is leaking the column.

### 11.5 Not a contract change, but the frontend will notice

- `POST /playbooks` and `POST /playbooks/{id}/versions` return payloads **as stored**, with
  defaults materialised and strings NFC-normalised — not byte-identical to what was sent
  (§8.9).
- The effective request ceiling is 1 MiB, and the 413 fires **before** any per-step
  validation, so an over-size save carries no `fields` array (§7.4).
- `docs/FRONTEND_INTEGRATION.md` §8 currently says "Everything past identity … the API is
  auth-only today". That becomes false.

---

## 12. Rollback strategy

| Layer | How | How fast |
|---|---|---|
| API surface | Revert the two routers + `router.py` include, regenerate `openapi.json`. Domain and tables can stay; nothing else calls them | one commit, one deploy |
| Whole slice | `alembic downgrade -1` (drops five tables + the ghost row) then deploy the previous image. **Destroys every playbook and version** | minutes; irreversible for user content |
| §11.1 only | Revert the check move **and all four list additions** (`ghost`, `shell`, `version`, `versions`). **Unsafe while the seeded ghost row exists** — restoring `ghost` to the VO's shape rule makes `to_domain` raise on that row and kills every purge run (§11.1). Safe only in the same operation that removes the row, i.e. together with the downgrade above | one commit, but **not independently deployable** |
| §11.3 only | Revert `purge_accounts.py`. Already-reassigned playbooks remain ghost-owned; already-deleted private ones are gone | one commit |

**Deployment order is migrate-then-deploy, and it is not optional.** New code against an
un-migrated database finds no ghost row and aborts **every** purge run on
`GhostAccountMissingError`. It is a single service, so this is trivial to honour — but it is
stated here because the failure lands on the data-destroying path the rest of this spec is
careful about, and because "the job just stopped running" is a failure nobody notices for
thirty days.

**Point of no return.** Once the first real playbook exists, `downgrade -1` is a data-loss
event, so the slice must be treated as irreversible from first production write onward.
Everything after that is forward-fix.

**The precondition that must not be forgotten.** Versions minted in this slice have never
passed the deterministic gate (`DESIGN §6`), because the gate is Phase 2. That is safe only
while the chain step→script→machine is severed. **`/pull` must not ship before the blocking
gate ships**, or every version minted here becomes executable without ever having been
checked. This is a hard precondition on a *later* slice and must be written into `DESIGN §5.2`
and `FEATURES.md`, not left in this document (§15).

---

## 13. Test plan

Convention (`MEMORY`, `DESIGN §9`): **few tests, each aimed at a specific way this code could
be silently wrong** — not coverage. `tests/unit/test_test_layout.py` requires every
`test_*.py` basename under `tests/` to be **unique**, so the filenames below are chosen not to
collide with the **42** existing ones. Placement is not free either: `client`, `bare_client`
and `mailbox` exist only in `tests/e2e/conftest.py` (`:42-52`, `:55-58`, `:89-97`), so a test
needing any of them **must** live under `tests/e2e/` or it fails at collection.

**Unit — `tests/unit/domain/test_canonical_json.py`** (the highest-value file in the slice;
write it first, before anything persists):

1. The same `raw_shell` script written decomposed (NFD) and precomposed (NFC) produces **one**
   hash, and the stored document is the precomposed form.
2. Nested key order does not affect the hash — and specifically a reordering **inside a nested
   object**, which a top-level-only sort would pass.
3. **Golden hashes**: one pinned literal hash per module for a fixed payload. This is the
   tripwire for every accidental change to the algorithm *or to a default*.
4. `{"owner": null}` and an omitted `owner` hash identically; and a schema-level assertion
   that **no** optional field in any payload model defaults to `[]` or `{}`.
5. A schema-level assertion that **no** payload field resolves to `float`.
6. A lone surrogate and a NUL in a string field are **422 at validation** — never a
   `UnicodeEncodeError` from the hasher and never a jsonb error at insert.
7. A Cyrillic package name hashes stably and the encoded length matches UTF-8, proving
   `ensure_ascii=False` is in effect.
8. An extra key is 422 (`extra="forbid"`) — not dropped, and it does not silently produce the
   hash of the rest.
9. Against the raw canonicaliser, since no shipped schema can reach either case: a post-NFC
   key collision **raises** rather than dropping an entry; and a mapping with **non-ASCII
   keys** serialises in **code-point order** — not locale collation, and not jsonb's
   length-then-value order. The second assertion discharges the rule §4.3 states and r2 left
   unpinned.
10. `canonical_step` has no parameter through which context could enter, and no `StepPayload`
    variant declares a context field — the CAS-purity invariant, asserted structurally.
11. `env` key order does not change the canonical context bytes used by the 409 comparison.

**Unit — domain and application**

12. `tests/unit/domain/test_version_fingerprint.py` — equal when hashes, contexts and
    `os_target` all match; **not** equal when two different steps are swapped (order is part
    of identity).
13. `tests/unit/domain/test_playbook_version.py` — `mint` rejects 0 steps and 257 steps, and
    rejects non-contiguous indices.
14. `tests/unit/application/test_mint_version.py` — with fakes: an unchanged mint raises
    `VersionUnchangedError`, **writes nothing and never calls `commit()`**; and
    `os_target=None` inherits while `context={}` clears (the `null`-means-inherit rule).
15. `tests/unit/application/test_playbook_access.py` — a non-owner actor gets `ForbiddenError`
    from **each** of get / rename / mint / delete / list-versions / get-version. One
    parametrised test, so a new use case that forgets the check fails.
30. `tests/unit/domain/test_step_payloads.py` — the `raw_shell` validator body order (S13): a
    CRLF script is normalised to `\n` and accepted, a lone `\r` likewise, a literal `\x1b` is
    still rejected, a whitespace-only script is rejected, and **a script with leading and
    trailing whitespace round-trips with that whitespace intact** (the check-not-rewrite rule
    of §5.4 step 3, which is a hash-visible property).

**Integration (testcontainers)**

16. `tests/integration/test_module_seed.py` — the `modules` rows equal `ModuleName` exactly.
    Catches "enum grew, migration didn't".
17. `tests/integration/test_step_store.py` — the same payload stored from two playbooks yields
    **one** `steps` row and two `playbook_version_steps` rows; and the same step twice in one
    version yields one row and two indices.
18. `tests/integration/test_mint_concurrency.py` — two real sessions minting on one playbook:
    exactly one version per number, no `IntegrityError` escapes as a 500, and the loser 409s
    when identical / gets n+2 when not.
19. `tests/integration/test_deferred_fk.py` — a playbook whose version never materialises
    fails at **COMMIT**, not at the INSERT (proves the constraint is deferred, not just
    declared).
20. `tests/integration/test_step_store.py` (same file) — two transactions inserting
    overlapping step sets in opposite input order do **not** deadlock.
21. `tests/integration/test_purge_with_playbooks.py` — a user owning **one public and one
    private** playbook purges cleanly: the public one is ghost-owned, the private one and its
    versions are gone, the ghost survives, the user row is gone, `steps` rows survive,
    `retired_usernames` holds the handle. **The private row must be created by setting
    `visibility = 'private'` directly in the database** — no endpoint can produce that state
    (§10.2), and a test that goes through the API would exercise the reassignment branch twice
    and prove nothing.
22. same file — with the ghost row deleted, the purge **aborts before deleting anything** (the
    user still exists afterwards).
32. same file — **the partition is total (S14)**: a direct-SQL attempt to write
    `visibility = 'unknown'` is refused by `ck_playbooks_visibility`. That is the constraint's
    whole job, and it is the one assertion that keeps the "two predicates cover every row"
    claim honest rather than assumed.
23. `tests/integration/test_delete_revokes.py` — a mint concurrent with a soft-delete: in both
    interleavings there is no live, unrevoked version on a deleted playbook.
24. `tests/integration/test_payload_roundtrip.py` — **two** round trips, not one:
    (a) read `steps.payload` back out and re-canonicalise → `hash_id` is reproduced;
    (b) read `playbook_versions.context` and `playbook_version_steps.context` back out and
    rebuild the `VersionFingerprint` → it equals the fingerprint of the version as minted,
    using a **non-trivial `env` map** so jsonb's key reordering is actually exercised.
    (b) is what decision 18 rests on: a false negative mints a duplicate version, a false
    positive refuses a legitimate save, and neither is visible without this assertion.

**End-to-end**

25. `tests/e2e/test_playbooks.py` — the full flow: register → create (201, version 1) → get
    (steps present, defaults materialised) → mint identical (**409**) → mint changed (201,
    version 2) → list (`total` 1, **no steps**) → list versions (2) → get version flat → patch
    title → delete with matching `confirm_title` (204) → get (404) → get version (404).
26. same file — a second user gets **403** on get / patch / mint / delete, and the first user's
    playbook does not appear in their list.
27. same file — boundaries: 256 steps accepted, 257 → 422 naming `steps`; a 64 KiB + 1
    `raw_shell` → 422 naming the step index.
31. same file — **no response anywhere in the flow contains a `visibility` key** (decision 27).
    One assertion over the create, get, list and version bodies; the cheapest guard against the
    column leaking into a schema later.
28. Extend the existing `tests/e2e/test_error_envelope.py` (do **not** add a second file with
    that basename) with one new failure per new code, asserting the §4 envelope.
29. **`tests/e2e/test_ghost_account.py`** — the unreachability claims of §3.2 asserted, not
    just reasoned: login with `ghost@ghost.invalid` (any password) is the blind 401;
    `POST /auth/password/forgot` for that address mails nothing (asserted via `mailbox`);
    `check-email` reports it as existing; `GET /users/ghost` returns the public profile. This
    is a live row with a NULL password in the production `users` table — the claims should not
    stay untested. **It lives under `tests/e2e/` because four of its assertions need `client`
    and one needs `mailbox`, neither of which is reachable from `tests/integration/`.** The
    fifth claim — that the ghost is never purged — is not a fixture question and belongs with
    the purge: assert it as an observable in §13.21, *a purge run leaves the ghost row
    present*, rather than by reaching into `list_purgeable` from an HTTP test.

Also update, not add: the three fixtures in §10.4, `tests/integration/test_jobs.py:103`
(§10.4), the three reserved-handle tests in §11.1, and `tests/integration/test_container.py`
(resolve every new use case in a REQUEST scope, so incomplete dishka wiring fails in CI rather
than at runtime).

---

## 14. OUT OF SCOPE

Explicit, each with where it lands. Anything here that appears in a pull request against this
slice is scope creep.

| Not in this slice | Lands in |
|---|---|
| **AI generation** (prompt → typed steps, OpenAI Structured Outputs) | Phase 2 |
| **Compiler backends** (apt / apk, subshell isolation, guard-before-act) | Phase 2 |
| **The deterministic validation gate** (binary allowlist, `bashlex`, `shellcheck`) — **blocking** | Phase 2 |
| **`GET /pull/<version_id>`** and `/pull/<playbook_id>` | Phase 2. **Hard precondition: not before the gate above.** Versions minted here have never been checked; shipping pull first makes them executable unchecked |
| **Context layering / merge semantics** (`{**version, **step}`) | Phase 2 — it is a compile-time operation. This slice stores both layers verbatim |
| **Any API surface for `visibility`** — request field, response field, `PATCH`, list filter, OpenAPI entry, and any entity method that changes it | Phase 3. The **column** lands now (decision 27) because the purge job branches on it; nothing a client can see does |
| **`playbook_ip_rules`, `assert_can_pull`, and every visibility-driven access decision** | Phase 3 |
| **`version_analyses`** and the advisory AI validator | Phase 3 |
| **Generation quota** (the real abuse lever, decision 22) | Phase 3 |
| **Structured audit events + HIBP breach screening** | Phase 1b's last item, deliberately deferred (decision 1) |
| **Orphan-step GC** over unreferenced CAS rows | still open, `DESIGN §11` — and note it gains a live producer here, since §10.1 step 3 deletes versions |
| **Version diff** | Phase 4 |
| **Restoring a soft-deleted playbook / un-revoking a version** | unscheduled. The rows survive, so a restore is possible later — but un-revoking a link that was deliberately killed is a separate decision, not an automatic consequence |
| **Named or movable version tags** | never (decision 15) |
| **Reading a step by hash** | never (decision 25) |
| **Domain events** (`VersionPublished`) | Phase 3, when AI analysis becomes the second context that reacts |
| **Multi-tenancy** | Phase 6. The only thing required today is that ownership goes through `assert_can_access` — done (§7.6) |

---

## 15. Document amendments owed

Docs first, so no later commit contradicts them (the C1 pattern from the identity slice).

**`docs/DESIGN.md`**

- **§3 DDL** — `playbooks.current_version_id` becomes `NOT NULL` and the FK becomes
  `DEFERRABLE INITIALLY DEFERRED`, with the decision-23 reason. Add the cascades (S4) and the
  no-cascade note on `playbooks.user_id` (S3). Drop `DEFAULT gen_random_uuid()` and record
  that both ids are application-generated, `playbooks.id` v7 and `playbook_versions.id` v4,
  with the reason (decision 8). Add **`ck_playbooks_visibility`** with the S14 reasoning —
  `NOT NULL` is not a partition, and the purge depends on one. Mark `playbook_ip_rules` and
  `version_analyses` as **Phase 3, not created yet**. **`visibility` itself needs no change —
  it lands as written** — but add a note that it has **no API surface until Phase 3**
  (decision 27) and that its only consumer today is the purge job. Remove
  `ix_versions_playbook` and `ix_version_steps_version` as redundant, and change
  `ix_playbooks_user` to non-partial `(user_id, created_at DESC)` with the purge reason.
- **§3 "Why these shapes"** — add the limits: 256 steps/version, 64 KiB/step payload (measured
  on the canonical bytes), no version cap, no playbook cap, and the 1 MiB request-body ceiling
  that actually binds and fires first.
- **§4** — replace the free-form `context` block with the typed model and its field rules
  (§5.6), `extra="forbid"` on everything, and the note that payload defaults are
  **materialised** into the hash.
- **§5.1** — replace "normalize payload (recursively sort keys, canonical JSON)" with the
  semantic rule: validate with the module model, re-serialise the **model**, defaults
  materialised, `None` dropped from mappings, NFC, recursive key sort, `(',',':')`,
  `ensure_ascii=False`, UTF-8, then sha256. State the accepted consequence that hash identity
  is bound to the schema's defaults, and the NFC caveat that a stored string may differ from
  what was typed and may change length. Add that the CAS batch is deduplicated and inserted in
  sorted hash order.
- **§5.2** — add the hard precondition: **`/pull` may not ship before the blocking
  deterministic gate**, because versions minted in Phase 1 were never checked.
- **§6** — note that the gate is not built, and what that implies for existing versions.
- **§7** — the **ghost account** (handle, `.invalid` address, `password_hash NULL`, never
  purged, seeded by migration, looked up by username, why no `is_system` column is needed);
  the **private-playbook cascade**, now live (decisions 12 + 27), including that the
  reassignment predicate is the *complement* of private rather than an equality on public, and
  why; the new **soft-delete revokes every version** rule and its deliberate contrast with the
  ghost rule; and the **403 vs 404** split (403 on the authenticated owner API via
  `assert_can_access`, 404 on `/pull` via `assert_can_pull`).
- **§7 / `AUTH_HARDENING.md` D8** — this is a **correction of a self-contradiction, not a
  reversal**, and should be worded that way. D8 (`AUTH_HARDENING.md:146-150`) says "this is
  **not** the ghost-user model", but **§4 of the same document (`:264-268`) already mandates
  exactly the ghost model**: "A migration seeds one system user to be the detach target. It
  has `password_hash IS NULL` … Its handle goes in the reserved list." Decision 7 is therefore
  closer to D8's own stated intent than D8's prose admits. Rewrite `:146-150` to say what it
  meant — the departed user's own row is genuinely deleted; the *content* moves to a separate
  ghost account — and fix "public published **versions**" to **playbooks**, since ownership
  lives on `playbooks.user_id`.
- **`AUTH_HARDENING.md` "Deviations"** — retire the two entries (`:614-618`, `:627-628`) that
  say D8's detach step and the system-user seed are not built. They are built here.
- **§11** — **close** the "draft vs published lifecycle" item (decision 4: no drafts, every
  save mints). Keep orphan-step GC open and note it now has a live producer: §10.1 step 3
  deletes versions, leaving their steps unreferenced.

**`docs/FEATURES.md`**

- Phase 1 (continued): mark **CAS steps store** and **Playbooks + immutable versioning** ✔,
  with a one-line note on what shipped (hand-authored IR, no drafts, four schemas, no
  compiler, `visibility` as a column with no API).
- Phase 1b: note that **audit events + HIBP** is now the only outstanding item and was
  deliberately deferred past this slice.
- Phase 2: note that **Step modules** and the **`context` block** are now *partly* delivered —
  the schemas and storage exist, the compiler does not — so they do not read as untouched; and
  restate that `raw_shell`'s dependency on the blocking gate is unchanged, and that shipping
  its schema early is safe only because `/pull` does not exist.
- Phase 3: note that the **`visibility` column already exists**; what Phase 3 adds is its API
  surface, the transition that can set it to `private`, `playbook_ip_rules` and
  `assert_can_pull`.

**`docs/FRONTEND_INTEGRATION.md`**

- §3: add the eight endpoints, request/response shapes and the `A` markers.
- §4: add the new error codes (`playbook_not_found`, `version_not_found`, `version_unchanged`,
  `empty_version`, `too_many_steps`, `step_payload_too_large`, `invalid_os_target`,
  `invalid_playbook_title`, `confirmation_mismatch`, **`username_reserved`**) and move reserved
  handles from the 422 row to the 409 row (§11.1). **Do not** list
  `ambiguous_payload_keys` or `invalid_step_hash` — no caller can cause them (§6). The same
  applies to `ModuleNotRegisteredError`, named as a class because it has no code of its own:
  it extends `AppError`, whose `code` is `internal_error` (`core/errors/base.py:15`), and
  that code is already documented at `FRONTEND_INTEGRATION.md:213`.
- New note on payloads: they come back **as stored**, with defaults materialised and strings
  NFC-normalised, so a response is not byte-identical to the request.
- New note on the body cap — the 1 MiB limit at `:201` is already documented, so what must be
  added is the **ordering**: *"The 1 MiB body cap is enforced by middleware before any
  per-step validation runs, so an over-size save answers 413 with no `fields` array and
  nothing naming a step. Check the serialised body size client-side before POSTing a large
  step array; 256 steps × 64 KiB is far above the request ceiling."*
- §8: remove "playbooks, the CAS" from *Not built yet*; leave generation and `/pull`.
- **Nothing about `visibility`** — it has no API surface (decision 27), so it does not appear
  in this document at all.

**`docs/openapi.json`** — regenerate with `make openapi`. It is committed and
`make openapi-check` (in `make check` and in CI) fails on drift.

**`CLAUDE.md`** — "Only the `users` slice is scaffolded today" is no longer true. The
access-control bullet describes `playbooks.visibility` and `playbook_ip_rules` as if both
exist; the column now does, the table and the policy do not — mark the latter two Phase 3.

**`README.md`** — add the playbook endpoints to whatever endpoint table it carries, and note
that the ghost account is seeded by migration and must exist before the purge job runs.

---

## 16. Commit sequence

Thirteen commits. **Every commit leaves `make check` green**; no commit depends on a later one
to compile or pass. C7, C9, C10, C12 add tests that need a Docker daemon.

| # | Subject | Contains |
|---|---|---|
| C1 | `docs: amend design for the playbooks and CAS slice` | Every edit in §15 except `openapi.json`. Docs first, so nothing later contradicts them |
| C2 | `refactor(users): make reserved handles an availability rule` | §11.1 in full — the check moves to `UsernamePolicy` (the frozenset stays in `username.py`), `UsernameReservedError`, all four list additions (`ghost`, `shell`, `version`, `versions`), and **all three** affected tests updated. **One commit**, so no build exists in which any of them is a shape rule |
| C3 | `feat(domain): canonical json, step hash and module payloads` | `domain/steps/` — `StepHash`, `ModuleName`, the four payload models (the `raw_shell` single merged validator, S13), `StepContext`, `canonical_json.py`, `step_factory.py`, step errors. Tests §13.1–11, §13.30. **No persistence.** The load-bearing unit, built and pinned in isolation first |
| C4 | `feat(domain): playbook aggregate and repository ports` | `domain/playbooks/` — VOs (incl. `Visibility`), `Playbook` (no `visibility` parameter on `create`), `PlaybookVersion`, `VersionStep`, `VersionFingerprint`, errors, both ports incl. the S14 partition pair, `StepRepository`. Both factories take an explicit `id`. `Playbook.owner_id` and `UserId.actor_id`. Tests §13.12–13 |
| C5 | `feat(infra): playbook and step tables with the module and ghost seeds` | Models (incl. `visibility` and `ck_playbooks_visibility`), the migration (deferrable FK, both seeds, the widened `username`-or-`confusable_skeleton` pre-flight abort), `test_migrations.py` extension, `test_module_seed.py` |
| C6 | `feat(infra): playbook, version and step repositories` | Mappers and the three SQLAlchemy repositories: `FOR UPDATE`, the sorted-hash `ON CONFLICT DO NOTHING` batch, `get_with_playbook`, `reassign_non_private_to` (complement) and `delete_private_for_owner` (exact), integrity translation. **`tests/integration/conftest.py`** truncate + re-seed (§10.4) |
| C7 | `test(infra): concurrency and round-trip guarantees of the store` | §13.17–20, 24 — dedup, deadlock-freedom, the deferred FK proven deferred, and **both** jsonb round trips (payload and fingerprint) |
| C8 | `feat(application): playbook use cases` | All eight use cases, DTOs, commands; the use case owns uuid generation (§7.2 step 3). Tests §13.14–15 |
| C9 | `feat(di): wire the playbook slice` | `core/di/providers.py` REQUEST-scope providers; `test_container.py` resolves every new use case |
| C10 | `feat(jobs): settle a departing account's playbooks before deleting it` | §10 — `PurgeAccounts` gains the ghost lookup and abort, the non-private reassignment, the private hard delete, and the setting. **Fixes the remaining two truncate fixtures** (`test_jobs.py`, `e2e/conftest.py`) and `test_jobs.py:103` (§10.4). Tests §13.21–22, §13.32 |
| C11 | `feat(api): playbook and version endpoints` | Both routers, `playbook_schemas.py`, `FORBIDDEN` in `responses.py`, `router.py` include. No `visibility` anywhere |
| C12 | `test: end-to-end playbook lifecycle` | §13.23, 25–29, 31 |
| C13 | `docs: regenerate the OpenAPI schema and document the playbook API` | `make openapi`; `FRONTEND_INTEGRATION.md` and `README.md` finalised against what actually shipped; mark this spec delivered |

C10 is the commit most likely to be left red: it is the only one that must touch test fixtures
it does not otherwise own (§10.4). Treat the three truncate sites and `test_jobs.py:103` as
part of its definition of done, not as follow-up.

---

## 17. What the spec cannot make safe on paper

Eight places where the first execution is the first proof. None is a defect in this
document; each is a thing a document cannot establish, carried here so it is read at
implementation time rather than rediscovered afterwards.

1. **The `ck` naming convention has no precedent in this repository.** All five existing
   migrations contain only `pk_`, `uq_`, `fk_` and `ix_` constraints, so C5 creates the
   first `CheckConstraint` here and `ck_%(table_name)s_%(constraint_name)s` is
   derived-correct but never exercised. §16 C5 says "`test_migrations.py` extension"
   without saying what to extend it with: extend it the way
   `tests/integration/test_migrations.py:68-77` already asserts pk and uq names, reading
   all three `ck_` names back from the catalogue. A wrong name makes a later
   `drop_constraint` fail on a database that can then no longer be downgraded cleanly.

2. **`NOT NULL` on `visibility` is load-bearing for S14's totality, not tidiness.** The
   complement is total *because* three-valued logic cannot arise. Relax that column to
   nullable in some later migration and both predicates evaluate UNKNOWN for a NULL row,
   and the permanent wedge returns — with the `CHECK` still passing, since `CHECK` admits
   NULL. Nothing else in this document records that it must never be relaxed.

3. **The golden hashes (§13.3) are the one test here that cannot fail on first write.**
   They will be produced by running the implementation once and pasting the output, which
   certifies whatever the code happened to do, bug included. Derive at least one of the
   four by hand, or against an independent RFC 8785 / JCS implementation, before trusting
   the other three. Everything downstream of a wrong golden hash looks green forever.

4. **§5.4's validator body order is correct and one keystroke from being silently wrong.**
   `\r\n` → `\n` must precede lone `\r` → `\n`; reversing them turns every CRLF into
   `\n\n`, doubling the line count and changing the hash of every Windows-authored
   script, with no error raised anywhere. §13.30 catches it — write that assertion before
   the validator, not after.

5. **A7 is now inert, which is exactly when it becomes dangerous.** The merged single
   validator removes the dependency on Pydantic's declaration-order convention. If anyone
   later splits it "for readability" the dependency returns silently, and no test in this
   repository pins it: §13.30 tests behaviour, not structure. A comment in the function
   body saying why it is one function and not two is worth more than this paragraph.

6. **§10.3's deliberate wedge is in tension with S14's fear of wedges, and is resolved
   correctly but quietly.** A hand-soft-deleted ghost aborts the purge loudly and
   permanently — by design, because the abort *is* the alarm. The distinction from F-r2-1
   is that this follows a deliberate human action rather than data drift. An operator
   reading only §10.3 will not realise they have stopped the sweep for every account, so
   the runbook §15 asks `README.md` to carry must say so.

7. **`test_jobs.py:103` has two acceptable fixes and one good one.** Take the
   `WHERE username <> 'ghost'` form rather than `== 1`, and write the docstring §10.4 asks
   for. `== 1` encodes how many system rows happen to exist today, and will be "fixed"
   back the moment a second system account appears.

8. **The 409 no-op rule rests on a jsonb round trip that only §13.24(b) exercises.** A
   false negative mints a duplicate version; a false positive refuses a legitimate save.
   Neither raises, neither logs, and both look correct from outside. Make that test's
   `env` map genuinely adversarial — mixed-length keys, so jsonb's length-then-value
   storage order actually differs from code-point order — or the assertion passes without
   testing anything.

## 18. Open questions

**OQ-1 is resolved and removed.** The product owner answered it with **decision 27**
(`visibility` lands as a column, with no API surface); §10.2 implements decision 12 as
written, and S14 makes its partition total. The labels below keep their original numbers so
that review notes against r1 and r2 still resolve.

| # | Question | Who answers | Blocking |
|---|---|---|---|
| **OQ-2** | **Confirm the four payload models and the canonicaliser live in `domain/steps/` as Pydantic models** (S1), accepting that as a deliberate reading of "domain depends on nothing framework-specific". The alternative is a dataclass domain model plus a Pydantic API mirror — two definitions of the thing the hash is computed from. *Review accepted the rationale as stronger than layering purity; kept open only for the owner's sign-off.* | Caller / reviewer | No — assumption recorded (S1) |
| **OQ-3** | **May a version contain zero steps?** S7 says no (a permanent URL serving a script that does nothing is almost always a client bug, and "nothing here" is better expressed by deleting the playbook). If yes, drop `min_length=1` and `EmptyVersionError`. | Product owner | No — assumption recorded (S7) |
| **OQ-4** | **Is `POST /playbooks/{id}/delete` with `confirm_title` the right weight** for decision 11's "must not read as a casual DELETE"? Alternatives: a plain `DELETE` (rejected — reads casual), or requiring the account password (rejected — heavier than an action that does not lose the account). *Review accepted the `POST /users/me/deactivate` precedent as real.* | Product owner | No — assumption recorded (S12) |
| **OQ-5** | **Do we accept that the 1 MiB body cap is the real ceiling**, so the 64 KiB × 256 limits are only jointly reachable for ~16 steps, and that the 413 fires before any per-step 422 (§7.4)? The alternative is raising `MAX_REQUEST_BYTES`, which weakens a platform-wide DoS control. Specified as: accept, and document the ordering (§15). | Product owner | No |
| **OQ-6** | **`AUTH_HARDENING.md` D8 contradicts itself**, not just decision 7: `:146-150` says "this is **not** the ghost-user model" while `:264-268` already mandates a seeded system user with a NULL password and a reserved handle. §15 specifies rewriting `:146-150` as a correction of that self-contradiction, and fixing "versions" to "playbooks". Confirm the rewrite. | Caller | No |

---

## 19. Assumptions made

| # | Assumption | Why | Reversible |
|---|---|---|---|
| A1 | `uuid.uuid7()` is available from the standard library | `requires-python >= 3.14`; v7 was added to `uuid` in 3.14 | Yes — a 12-line generator, no dependency |
| A2 | Postgres runs at the default **READ COMMITTED** isolation | Nothing in settings or `providers.py` changes it. §9.1 depends on `FOR UPDATE` re-reading after the lock | Yes, but changing the level breaks §9.1 — a documented dependency |
| A3 | Neither `ghost` nor any handle folding to the skeleton `ghost` (e.g. `gh0st`) is currently held in any live database | Verified for the repository; production data cannot be inspected from here. §3.2's pre-flight checks **both** columns and aborts loudly rather than guessing if it is wrong | Yes — the abort is the reversal |
| A4 | No other slice is mid-flight against `docs/openapi.json` | It is committed and CI-gated; a concurrent change would collide in C13 | Yes |
| A5 | Retaining a departed user's **non-private** playbook `title` and `context` under the ghost is acceptable; their **private** ones are destroyed | `DESIGN §7` already holds that a playbook is not personal data, and decision 12 draws the line at exactly the visibility boundary — which decision 27 makes expressible and S14 makes total | Yes, by narrowing `reassign_non_private_to` |
| A6 | The four `DESIGN §4` module shapes are complete as written — no `version` field on `package`, no `group` on `directory` | Adding a field later changes no existing hash (old rows keep theirs); adding a *default* does. So under-specifying now is the cheap direction | Yes, in that direction only |
| A7 | *(explanation, not a dependency)* Pydantic v2 documents `mode="after"` field validators running in declaration order | True, and it is why r2 could specify two ordered validators. §5.4 no longer relies on it: the order lives in one validator's function body, because no test in this repo pins the convention and the failure mode is an unrecoverable dedup fragmentation | n/a — the dependency was removed |
| A8 | Pydantic applies core-schema constraints (`max_length`) **before** `mode="after"` validators | §5.4 and §7.4 describe the character bound as measuring the string *as submitted*. If this were wrong, the bound would measure the post-rewrite string — slightly more permissive, and harmless, since the byte check in §7.2 is the binding one either way | Yes — the binding check does not depend on it |

---

## 20. Project rules loaded

| Source | What it constrained |
|---|---|
| `CLAUDE.md` | CAS purity (context never hashed — made structural in §4.2); canonical normalisation as load-bearing; immutable versions and `PK (version_id, step_index)`; layered context; one authorization policy, never inlined; DDD ceremony kept proportional; `timestamptz` + `deleted_at`; port → adapter → `core/di` for anything external; ruff 100 cols, mypy strict, uv |
| `docs/DESIGN.md` §3 | Table shapes as the source of truth; every deviation itemised in §3.4 — and `visibility` lands exactly as written (decision 27), with only the `CHECK` added |
| `docs/DESIGN.md` §4 | The four payload shapes and the `context` block, typed in §5 |
| `docs/DESIGN.md` §5.1 | The write path this slice implements, minus generation and validation |
| `docs/DESIGN.md` §5.2 | Constrains the design without being in scope: `/pull` takes `version_id`, so version ids must be unguessable (decision 8) and revocation must be reachable (§8.6); shallow context merge is Phase 2's |
| `docs/DESIGN.md` §6 | The gate is blocking and is Phase 2 — hence the §12/§14 precondition on `/pull` |
| `docs/DESIGN.md` §7 | Account lifecycle and the system owner; single policy fn; 404-not-403 for `/pull` only |
| `docs/DESIGN.md` §9 | "Canonicality is critical" → the test plan's centre of gravity |
| `docs/DESIGN.md` §11 | Draft/published closed by decision 4; orphan-step GC stays open and gains a producer; tenancy needs only the policy seam |
| `docs/FEATURES.md` | Phase 1 (continued) is this slice; Phase 1b's last item deferred; landing phase for every OUT OF SCOPE row |
| `docs/AUTH_HARDENING.md` D8 (`:146-150`), §4 (`:264-268`), D13, §10, Deviations (`:614-618`, `:627-628`) | The system-owner promise this slice keeps, the self-contradiction §15 corrects, the retire-then-delete order, and the two "not built" notes that retire here |
| `docs/FRONTEND_INTEGRATION.md` (incl. `:201`) | Error envelope, status conventions, `A` notation, the "not built yet" list, and the already-documented 1 MiB cap whose *ordering* §15 adds |
| `.claude/docs/basic-auth/PLAN.md` | Document shape: verified starting state, decision table with rationale, non-obvious correctness points, commit-sized breakdown, deferred-work table |
| `src/app/core/errors/base.py` + `presentation/api/errors/handlers.py` | Every new error subclasses the existing hierarchy, so it maps to a status with **no new wiring** |
| `application/common/policies/access_policy.py` | `Actor`/`OwnedResource` satisfied by two one-line properties; the policy file itself is not modified |
| `domain/users/**` (`username.py:19`, `:25-101`, `:127`), `infrastructure/persistence/**` (`user_mapper.py:13`, `user_model.py:29`, `user_repository.py:38-42`, `:121`, `database.py` naming convention) | Entity/VO/port/mapper/repository style copied; the reserved-handle trap in S2/§11.1; the `confusable_skeleton` unique constraint in §3.2; `translate_integrity_error`'s unmapped-constraint behaviour in §9.1; `list_purgeable`'s filter in §10.3; the `ck_` name pattern in §3.1 |
| `application/jobs/purge_accounts.py`, `application/users/use_cases/reset_password.py:47` | The exact change in §10, including retaining retire-first and commit-per-batch — and the fact that commit is per batch is what makes an unmatched row a permanent wedge (S14); and the short-circuit that keeps the ghost out of the reset flow |
| `core/di/providers.py` | Explicit construction, no introspection; REQUEST scope for repositories and use cases |
| `tests/unit/test_test_layout.py` | Unique `test_*.py` basenames — every filename in §13 checked against the **42** existing ones |
| `tests/conftest.py:64-79`, `tests/integration/conftest.py`, `tests/e2e/conftest.py:42-52`, `:55-58`, `:89-97` | Which fixtures exist where — `client`/`bare_client`/`mailbox` are e2e-only, which fixes the placement of §13.29 |
| `tests/integration/conftest.py:26-30`, `tests/integration/test_jobs.py:35-44` and `:103`, `tests/e2e/conftest.py:21-30` | The three truncate sites and the user-count assertion that §10.4 must fix in C10 |
| `tests/unit/domain/test_username.py:6-10`, `:43-47`, `:62`, `:77`; `tests/e2e/test_public_profile.py:94-100`; `tests/unit/application/test_register_user.py:178-187` | The import path the frozenset must keep and the three tests §11.1 breaks |
| `tests/integration/test_migrations.py:75` | The `uq_users_confusable_skeleton` assertion that §3.2's widened pre-flight protects |
| `Makefile`, `.github/workflows/ci.yml` | `make check` = lint + typecheck + **openapi-check** + test; `openapi.json` drift fails CI |
| `pyproject.toml` | Python 3.14, ruff/mypy config, migrations excluded from both, `asyncio_mode = "auto"` |
| `src/app/core/config/settings.py:295` | `max_request_bytes` = 1 MiB, the ceiling that actually binds (§7.4) |
