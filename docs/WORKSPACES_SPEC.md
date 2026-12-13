# Workspaces, roles and invitations

**Written:** 2026-10-30. **Status: built** 2026-10-30 (migration `d2f8b6a4c1e9`). **Governs:** `ORGS_WAVE.md` W1–W3, W8–W11 (PR 1 of the wave);
`FEATURES.md` Phase 6 "Multi-tenancy". **Supersedes:** the `CLAUDE.md` rule "do not build tenant
tables now". The customer asked for organisations, and the single-policy seam was kept for exactly
this change.

A playbook stops belonging to a person and starts belonging to a **workspace**. Every user has a
personal one; an organisation is a workspace with several members. Who may do what is a **role**
in that workspace, decided in one place.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **K1** | `workspaces(id uuid, kind, name, personal_owner_id, organization_id, created_at, deleted_at)`. `kind` is `personal` or `team` (`organization` until `ORGANIZATIONS_SPEC` r5 renamed it; `organization_id` is NULL for a standalone team, and only a team may have one); `personal_owner_id` is set exactly when the kind is personal (CHECK) and is **unique**, so a user has at most one personal workspace by construction | W1, W8. The uniqueness is the database's, not a hope of the registration code |
| **K2** | `workspace_members(workspace_id, user_id, role, created_at)`, PK `(workspace_id, user_id)`, both foreign keys cascade. Roles: `owner`, `admin`, `editor`, `viewer` (CHECK) | W2 |
| **K3** | `playbooks.workspace_id` NOT NULL. `playbooks.user_id` stays and now means **author**: who created it. It decides nothing about access | The author is still shown and is still what the purge settles; access moved to the workspace |
| **K4** | The migration creates a personal workspace for **every** existing user (active, deactivated, the ghost), makes them its owner and moves their playbooks into it. Registration creates the workspace in the same transaction as the user | Every playbook has a workspace from the first second; there is no "legacy owner" branch anywhere |
| **K5** | One pure policy: `can(actor, workspace_id, permission)`. The actor is a `Principal` - the user id plus its role in each workspace - loaded **once per request** from the database, never from the token | W11: a removed member loses access on the next request. The policy stays a pure function, so it is tested as a table |
| **K6** | Permissions: **view** (playbook, versions, script, runs, analysis, targets, explain - which spends the caller's own allowance) - viewer+; **edit** (create, rename, tags, mint, retry analysis) - editor+; **manage** (access settings, IP rules, delete a playbook, move a playbook out, members, invitations, rename the workspace) - admin+; **own** (delete/restore the workspace, grant or remove `owner`) - owner | Access settings decide who may run the script on a server, which is a policy, not authoring |
| **K7** | A non-member asking the owner API about a playbook gets **403**, as a non-owner does today. `/pull` keeps answering **404** | `CLAUDE.md` access rules, unchanged |
| **K8** | A personal access token opens a private playbook when its owner is **a member with any role** of the playbook's workspace. A deny rule still wins. Membership is read on every pull | W4 (first half), W11. Machine tokens are PR 2 |
| **K9** | Listing, tags and the overview are **per workspace**: `?workspace=<id>`, defaulting to the caller's personal workspace. Asking for a workspace you are not in is 403 | The UI switches workspace; an omitted parameter keeps every existing client working |
| **K10** | `POST /playbooks` takes an optional `workspace_id` (default: personal) and needs **edit** there. Generation and explain quotas stay **per user** | The cost is the person's, wherever they work |
| **K11** | A personal workspace has one member forever: no invitations, no role changes, cannot be deleted or renamed | W8 |
| **K12** | An organisation may have several owners. A member acts only on members ranked strictly below them and grants only roles strictly below their own; an owner may do anything. Anyone may lower their own role or leave; nobody raises their own role. The **last** owner cannot be demoted, removed or leave (`409 last_owner`). Ownership transfer is "make them owner, then step down" | W10 without a separate transfer endpoint |
| **K13** | Deactivating an account is refused (`409 sole_owner`) while the user is the only owner of a live **organisation** or standalone team that has other members. One where they are the only member is soft-deleted with the account (an organisation takes its live teams along). Organisations are walked first, in id order, then standalone teams; each is locked and recounted before the decision. A team inside an organisation never blocks (D9) | A one-person team is just a folder; blocking on it would trap people |
| **K14** | Deleting a team is soft (`deleted_at`): its playbooks stop resolving at once, so `/pull` answers **410** for their versions. `POST /workspaces/{id}/restore` within 30 days; a team of a deleted organisation answers `409 organization_deleted` until the organisation is restored. The purge job hard-deletes after 30 days, cascading its playbooks, then deletes organisations past 30 days that have no team row left | W10 |
| **K15** | Invitations live in Postgres: `workspace_invitations(id, workspace_id, email, role, token_hash, invited_by, created_at, expires_at, accepted_at, revoked_at)`. The token is 32 random bytes, stored as sha256 (as for PATs: 256 bits cannot be reversed), valid **7 days**, mailed as `<frontend>/invite?token=…` | W3. Postgres, not Redis: admins list and revoke pending invitations |
| **K16** | An invitation names a role among admin/editor/viewer - never owner. Inviting needs **manage** and follows K12: an admin invites editors and viewers, an owner may also invite admins | Nobody can hand out more than they hold, except owners |
| **K17** | Accepting needs a signed-in user whose **verified** email equals the invited address. Otherwise `403 invitation_mismatch`; an unknown, expired, used or revoked token is `404 invitation_not_found` | A forwarded or leaked link must not let a different account in |
| **K18** | Re-inviting a pending address revokes the old invitation. At most 50 pending invitations and 100 members per team; at most 20 invitations per inviter per hour; at most 10 standalone teams owned per user (teams inside organisations do not count). A team inside an organisation takes no email invitations (`409 organization_managed`) | Email is sent on our domain: bounded spam, bounded rows |
| **K19** | Moving a playbook (`POST /playbooks/{id}/move {workspace_id}`) needs **manage** in the source and **edit** in the target. Version ids, links, IP rules, tags, pulls and runs move with it | W9. The module-policy check of W9 arrives with the policy in PR 3 |
| **K20** | The purge: the departing user's playbooks in **teams** keep their workspace and get the ghost as author. In the personal workspace the old rule holds - non-private ones move to the **ghost's personal workspace**, private ones are destroyed. The personal workspace then cascades with the user | The ghost rule keeps its meaning; team content was never the person's to take |

## Teams and organisations (`ORGANIZATIONS_SPEC` r5, PR 1-4)

An account is a person and a shared workspace is a **team**: `kind` is `personal` or `team`, and what
this spec calls an organisation in its older rows is a team. A team stands alone or belongs to an
**organisation** (`workspaces.organization_id`), which has org roles (`owner` > `admin` > `member`),
members, invitations, an audit log (`organization_events`, a year, `prune-activity`) and the providers its
teams share (one wallet). `GET /users/me` carries `onboarding_intent` (`solo`, `team`, `company`,
null), overwritten by `PUT /users/me/onboarding-intent` at any time.

- **An org role grants nothing inside a team (D3).** `can()` reads team roles only; `Principal.organizations`
  feeds a sibling policy (`OrgPermission` VIEW / MANAGE / OWN, `can_in_organization`). The five reads that
  bypass `Principal` (pull identity, chat visibility, `approvers_in`, notification email channels) read
  `workspace_members`, so an org owner who has not joined a team is a stranger there. They enter a team by
  an explicit, logged join: `POST /organizations/{oid}/teams/{wid}/members {user_id, role?}` (org admin+),
  capped by the caller's org role (owner: team `owner`; admin: team `admin`), defaulting to the cap for
  oneself and `editor` for others; it inserts or raises a role, never lowers one.
- **Team members are a subset of org members.** `POST /workspaces/{wid}/members {user_id, role}` (team
  admin+, role strictly below their own) adds only org members; there is no email path into a team of an
  organisation. Removing someone from the organisation (or leaving) deletes their membership in **every**
  team of it, archived ones included, in one transaction (D9), so a removed owner cannot restore an
  archived team. Only the organisation's last owner blocks it (`409 last_owner`).
- **Routes.** `GET|POST /organizations`, `GET|PATCH|DELETE /organizations/{oid}`, `POST
  .../restore`, `GET|POST .../teams` (aggregates: members, machines, month spend, owners; creating takes
  `{name, user_id?}` and gives that person `GRANT_CAP[caller]`), `DELETE|POST .../teams/{wid}[/restore]`
  (org admin+, no join), `GET .../members`, `PATCH|DELETE .../members/{user_id}`.
- **Organisation invitations (D8, mirroring K15-K18).** `POST /organizations/{oid}/invitations {email,
  role: admin|member, team?: {workspace_id, role: admin|editor|viewer}}` (org admin+; only an owner invites
  `admin`), `GET` pending, `DELETE .../{id}`; `POST /organization-invitations/inspect|accept {token}`. Same
  token (sha256, 7 days), same verified-address match (`403 invitation_mismatch`) and verified inviter
  (`403 email_unverified`), same limiter key `invite:user:{id}` (20 per hour, shared with team invitations,
  fails closed), one pending per address (re-inviting replaces it), at most 50 pending and 500 members plus
  pending (`409 invitation_limit`). The team must be a live team of the organisation when invited; a team
  role is never `owner`. **Accept** takes the organisation row first: the organisation membership is always
  applied (`409 invitation_limit` at 500 members, nothing written); then the team row, and the team grant
  is applied only if the team is still a live team of this organisation and the person is already in it
  (a role is raised, never lowered, with no new row) or it has fewer than 100 members. Otherwise it is
  skipped and `team_granted` is false. An organisation deleted since the invite makes the token
  `404 invitation_not_found`; a purged team nulls `team_id`, which reads as "no team". Logged as
  `org_invitation.sent|revoked` and `org_member.joined` in `organization_events`, and `member.joined` /
  `member.role_changed` (`via: organization_invitation`) plus `team.member_granted` for the team grant.
- **Delete and restore.** Deleting an organisation soft-deletes it and its live teams with one timestamp;
  restoring it returns exactly those, so a team archived on its own earlier stays archived.
- **One wallet, move in, detach (D11-D17).** An organisation's providers are written by its **owner** only
  (`/organizations/{oid}/ai/providers`, `AI_PROVIDERS_SPEC` AP7); a team inside it reads them and its own
  provider routes answer `409 organization_managed`. `POST /organizations/{oid}/teams/{wid}/move` (org owner
  and team owner; one transaction, organisation row then team row) re-homes the team's providers to the
  organisation under the same ids (a name an organisation provider already holds becomes `name (8-char id)`,
  logged in `organization_events` `team.moved_in`), makes the team's members organisation `member`s, revokes
  its pending email invitations and refuses `409 invitation_limit` past 500 members; the organisation may
  then exceed ten providers and only its next add is refused. `POST .../detach` (org owner) refuses
  `409 team_without_owner`, otherwise deletes the team's chat-model and assignment rows that point at the
  organisation's providers, makes the platform chat model the default (inserting the row when the team had
  removed it) and leaves; both sides log `team.detached`.
- **Lock order.** Organisation row, then the team, then (team paths) the provider row; the caller's org role
  and a team's `organization_id` are read again under the locks (a detach may commit between the read and
  the lock: add-member answers `409 organization_required`, archive and restore start over).

## Endpoints `A` (all authenticated)

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces` | - | `{items: [{id, kind, name, role, member_count, created_at, organization}]}`; personal first, then standalone teams by name, then the teams of each organisation by the organisation's name; `kind` is `personal` or `team`, `organization` is `{id, name, role} \| null` (`ORGANIZATIONS_SPEC` r5) |
| `POST` | `/api/v1/workspaces/{id}/members` `{user_id, role}` | manage | `201` the member; adds an organisation member to a team of that organisation, at a role strictly below the caller's; `409 organization_required`, `409 not_organization_member`, `409 already_member`, `409 invitation_limit` |
| `POST` | `/api/v1/workspaces` `{name}` | - | `201` a standalone team, caller is owner; `409 workspace_limit` past ten owned |
| `GET` | `/api/v1/workspaces/{id}` | view | the workspace |
| `PATCH` | `/api/v1/workspaces/{id}` `{name}` | manage | the workspace; `409 personal_workspace` |
| `DELETE` | `/api/v1/workspaces/{id}` | own | `204`; `409 personal_workspace` |
| `POST` | `/api/v1/workspaces/{id}/restore` | own (of the deleted one) | the workspace; `404` once purged or never deleted |
| `GET` | `/api/v1/workspaces/{id}/members` | view | `{items: [{user_id, username, email, role, joined_at}]}`; email only for manage |
| `PATCH` | `/api/v1/workspaces/{id}/members/{user_id}` `{role}` | manage (own for owner changes) | the member; `409 last_owner` |
| `DELETE` | `/api/v1/workspaces/{id}/members/{user_id}` | manage, or yourself | `204`; `409 last_owner` |
| `GET` | `/api/v1/workspaces/{id}/invitations` | manage | pending ones |
| `POST` | `/api/v1/workspaces/{id}/invitations` `{email, role}` | manage | `201`; `409 already_member`, `409 invitation_limit`, `409 organization_managed` (a team inside an organisation), `429` |
| `DELETE` | `/api/v1/workspaces/{id}/invitations/{invitation_id}` | manage | `204` |
| `POST` | `/api/v1/invitations/inspect` `{token}` | signed in | `{workspace_name, role, invited_by, expires_at, email}` |
| `POST` | `/api/v1/invitations/accept` `{token}` | signed in | the workspace with the new role |
| `POST` | `/api/v1/playbooks/{id}/move` `{workspace_id}` | manage → edit | the playbook summary |

Every playbook shape gains `workspace_id`. `GET /playbooks`, `GET /tags`, `GET /overview` take
`?workspace=`.

## Out of scope (later PRs of the wave)

Machine tokens and the pull audit (PR 2), workspace IP rules, module denylist and the activity log
(PR 3), four-eyes (PR 4), notifications (PR 5). SSO, domain auto-join, custom roles: never in this
wave.

## Tests that must exist

- The policy as a table: every role × every permission, plus "not a member" and a deleted
  workspace.
- A viewer cannot mint, rename or change access (403); an editor cannot change access or delete.
- A removed member's token stops opening a private playbook on the very next pull; a member's
  token opens a private playbook of the organisation; a deny rule still wins.
- Last owner: cannot demote, remove or leave; can once a second owner exists. An admin cannot
  grant owner or touch an owner.
- Invitation: wrong account (different verified email) → 403; unverified email → 403; reuse after
  accept → 404; expired → 404; revoked → 404; re-invite revokes the first.
- Migration: every user has exactly one personal workspace and every playbook lands in its
  author's; downgrade restores the column-free shape.
- Purge: organisation playbooks survive with the ghost as author; personal non-private ones land
  in the ghost's workspace; private ones are gone.
- Deleting an organisation answers 410 on its pulls; restore brings them back.
- Moving: links still pull after a move; a viewer of the target cannot move into it.

## As built

- `Principal` is loaded by the `CurrentPrincipal` dependency (`LoadPrincipal`): one query for the
  personal workspace, one for every live role. Use cases take it instead of a `UserId`; the
  quotas that are per person read `actor.user_id`.
- `/pull` and run reports resolve a bearer through `PullIdentity`, which answers the token
  owner's role **in the playbook's workspace** - so a removed member, or a deleted organisation,
  is a stranger on the next request. A deleted organisation answers 410 before the policy runs.
- The purge order per user: retire the handle, move the personal workspace's non-private
  playbooks to the ghost's, delete its private ones, hand every remaining authored row to the
  ghost, delete the personal workspace, delete the user. Organisations past the restore window
  are hard-deleted in the same sweep (`PurgeReport.organizations`).
- Invitation mail goes through `InvitationMailer`; the per-inviter limit fails **closed**.
- Mutation-checked: role lookup on pull, the deleted-organisation 410, the verified-email check,
  re-invite revocation, the lone-organisation soft delete, the live-only role read, the rank rule.

## Security gap S11 (2026-11-27)

Sending an invitation needs the inviter's **own verified address**: `InviteMember` reads the inviter before
anything else is checked or spent and answers `403 email_unverified` otherwise, so an unverified account
cannot mail strangers from our domain with a workspace name it chose (W14). Test:
`test_workspaces.py::test_an_unverified_owner_sends_no_invitation_until_they_verify` (mutation-checked).
