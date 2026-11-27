# Public catalog

**Written:** 2026-10-31. **Status: built** 2026-10-31. **Governs:** `NEXT_WAVE.md` B4, `FEATURES.md` Phase 7
"Marketplace" (its first half: a catalog, without the vetting the full marketplace implies).
**Builds on:** `FORK_SPEC.md`, `INSIGHTS_SPEC.md` (tags, pulls), `MACHINES_SPEC.md` (`pull_events`),
`ANALYSIS_SPEC.md`.

A playbook somebody wrote for nginx on Debian is useful to the next person setting up nginx on
Debian. Today it can only be found by being sent its link. A catalog lets people find public
playbooks, read their steps before running anything, and fork one to make it theirs.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **L1** | **Listing is opt-in, per playbook**: `PUT /playbooks/{id}/listing` lists it, `DELETE` unlists it, `GET` → `{listed, listed_at}`; admin and up (`Permission.MANAGE`, as access is). Public is not listed | Playbooks are created public by default, and people make them public so a server can `curl` them without a token - not to be shown to strangers. Finding is a further disclosure than fetching by an unguessable id |
| **L2** | Only a **public** playbook can be listed (`422 listing_requires_public`), and making it private **unlists** it in the same transaction | Otherwise turning it public again would silently put it back in front of everybody |
| **L3** | What is shown is the playbook's **current version**, and only while an anonymous fork would be allowed (`FORK_SPEC.md` K2): not deleted, its organisation not deleted, the version neither revoked nor without a compiled script, nor rejected or waiting for approval. A playbook that stops qualifying drops out by itself | One rule for "may a stranger read this", already settled for forks |
| **L4** | `GET /catalog?q=&tag=&os_target=&author=&sort=popular\|recent&limit=&offset=` with **no credentials**: title search, an exact tag, the target OS, the author's username. `popular` orders by pulls of the playbook in the last 30 days (`pull_events`), then by recency | The pull count is the one signal the platform has that people actually run something |
| **L5** | An item: playbook id, title, author (a username, or an organisation's name - never an email), tags, OS, current version id and number, step count, when it was published, pulls in 30 days, and public forks | Enough to choose without opening; counting only public forks reveals nothing about private ones |
| **L6** | `GET /catalog/{playbook_id}`: the item plus the current version's **steps** (as stored), its required variables, and its **advisory review** (verdict, risk score, summary) when one has completed. Anything not listed is `404` | Reading the steps before running is the point; the script itself is already at `/pull/{version_id}` |
| **L7** | Forking from the catalog is the existing `POST /playbooks/fork`; running it is the existing pull link. Neither changes | A listed playbook already passes both |
| **L8** | One per-IP window for the catalog (`CATALOG_RATE_LIMIT_PER_IP`, 120 a minute) that fails **open**, as the pull's does | Anonymous and read-only; a cache outage should not take a public page down |
| **L9** | Stated, not hidden: the catalog does not evaluate a playbook's IP rules, its workspace's analysis gate or a link's limits - the pull still does, so a listed playbook can answer `403`/`410` to some callers; the review is advisory, and nothing here is vetted | A catalog that claimed more than the platform checks would be the dangerous kind |

## Contract

```
PUT    /playbooks/{id}/listing          → {listed: true, listed_at}        (MANAGE)
DELETE /playbooks/{id}/listing          → 204                              (MANAGE)
GET    /playbooks/{id}/listing          → {listed, listed_at}              (VIEW)
GET    /catalog?q&tag&os_target&author&sort&limit&offset → {items, total}  (anonymous)
GET    /catalog/{playbook_id}           → CatalogDetail                    (anonymous)

CatalogItem = {playbook_id, title, author: {kind: "user"|"organization", name}, tags,
               os_target, version_id, version_number, step_count, published_at,
               pulls_30d, forks}
CatalogDetail = CatalogItem + {steps: [{index, hash_id, payload, context}], required_variables,
               review: {verdict, risk_score, summary} | null}
```

`catalog_listings(playbook_id → playbooks ON DELETE CASCADE PRIMARY KEY, listed_at, listed_by)`.

## As built

- `domain/catalog/listing.py` (the listing and its errors), `CatalogReader` port with
  `SqlAlchemyCatalogReader` - one query per page, the counts as correlated subqueries;
  `application/catalog/use_cases.py` (`ManageListing`, `BrowseCatalog`, `ReadCatalogEntry`);
  `CatalogThrottle` is the pull's throttle under its own key.
- `SetPlaybookAccess` unlists in the transaction that makes a playbook private.
- Mutation-checked: without the unlisting, privacy and back leaves it shown; without the approval
  condition a version waiting for approval is shown; counting every fork counts a private one.

## Out of scope

Vetting or curation, ratings and comments, a profile page of its own (`?author=` serves it),
semantic search, listing an older version than the current one.

## Tests that must exist

- e2e: a public playbook is not in the catalog until listed; a private one cannot be listed; making
  it private unlists it; a viewer cannot list.
- e2e: the catalog answers without credentials; search, tag, OS and author filter; `popular` puts
  the more-pulled playbook first; a revoked current version and a deleted playbook drop out; a
  version waiting for approval is not shown; private forks are not counted.
- e2e: the detail carries the steps and the required variables, and `404` for anything unlisted.

## Security gap S10 (2026-11-27)

A move into another workspace **unlists** (`MovePlaybook` calls `ListingRepository.unlist` in the move's
transaction): listing was the source admins' decision, and the target's admins list it again if they want.
Test: `test_catalog.py::test_a_move_into_another_workspace_unlists`.
