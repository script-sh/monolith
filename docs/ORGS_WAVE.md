# Organisations, RBAC and pull security — decision log

**Started:** 2026-10-30 (grilling session). **Status:** decided. PR 1 built (`WORKSPACES_SPEC.md`), PR 2 built (`MACHINES_SPEC.md`), PR 3 built (`POLICIES_SPEC.md`), PR 4 built (`FOUR_EYES_SPEC.md`), PR 5 built (`NOTIFICATIONS_SPEC.md`), PR 6 built (`REFINE_CHAT_SPEC.md`).

## Round 1 — settled

| # | Decision |
|---|---|
| **W1** | Every user gets a personal workspace (backfilled); an organisation is also a workspace. A playbook belongs to a `workspace_id`; authorisation is always "membership + role in that workspace" |
| **W2** | Four fixed roles: Owner (everything, incl. delete org / transfer ownership), Admin (members, policies, tokens), Editor (create/change playbooks, mint versions), Viewer (read, pull private with own token, see history). The matrix lives in code |
| **W3** | Joining is by email invitation only: a one-time link valid 7 days, role chosen by the inviter. No reusable links, no domain auto-join |
| **W4** | A member's personal token opens the private playbooks of every workspace where they are Viewer+. Plus **machine tokens**: owned by the workspace, not a person, named ("prod-web-01", "github-ci"), optionally limited to chosen playbooks, pull + run reports only, with an optional mandatory expiry |
| **W5** | Pull audit: every successful pull (200/304) records time, version, who (member / machine token / anonymous), IP, User-Agent, cached or not. Kept 90 days. An anonymous pull of a **public** playbook shows a truncated address (/24, /48) to the author; everything else is shown in full |
| **W6** | Policies this wave: workspace-wide IP rules (workspace deny beats any playbook allow), module/binary policy per workspace, four-eyes approval of versions, pull gate on an analysis `danger` verdict (admin override), link expiry and pull limits (down to one-time links) |
| **W7** | Also this wave: notifications (failed run, new version, `danger` verdict) and refine-by-chat. Backlog: rollback generation, fork, Ansible, drift check, MFA, signed scripts |

## Round 2 — settled

| # | Decision |
|---|---|
| **W8** | A personal workspace has exactly one member, ever. Collaboration means creating an organisation |
| **W9** | A playbook can move between workspaces by someone who is Admin+ in the source and Editor+ in the target. Version ids and links do not change. The playbook's own IP rules travel with it; the target's workspace policies apply on top. A move that would violate the target's module policy is refused with the violations |
| **W10** | The only Owner cannot leave or deactivate their account until ownership is transferred or the organisation is deleted. Deleting is soft: pulls answer 410 at once, restorable for 30 days, then the purge job removes it |
| **W11** | Membership is checked on every pull, never cached. A removed member's personal token stops opening that workspace at once and keeps working elsewhere |
| **W12** | The author sees a **Machines** tab: one row per identity (token, or IP for anonymous pulls) with the last pulled version and when, the OS and status of the last run report, the pull count; a row opens its full pull + run timeline. No time-window heuristics to match pulls to runs |
| **W13** | Four-eyes is an organisation toggle, allowed only with ≥ 2 Admin/Owner. Every new version needs approval by **another** Admin/Owner. Until then `/pull` answers 404 with `# awaiting approval`; "latest" stays on the last approved version; a rejected version is never served |
| **W14** | Module/binary policy is a **denylist**. Checked at mint (the gate refuses with the violations) and at pull (cached per version + policy revision), so a new ban covers old versions |
| **W15** | Link expiry and pull limits are per version (`expires_at`, `max_pulls`), set at mint or later and only ever tightened. Exhausted or expired → 410 with a comment. 200 and 304 both count. A one-time link is `max_pulls=1` with an atomic counter |
| **W16** | Notifications: HMAC-signed webhook and email, configured per workspace. Events: run failed, version awaiting approval, `danger` verdict, member joined/removed, machine token created. Delivered by a background job with retries; admins see the delivery log |
| **W17** | Workspace activity log of admin actions (invites, roles, policies, tokens, approvals): insert-only, kept a year, Admin+ only |
| **W18** | Order, each PR backend + frontend (desktop only) with a spec in `docs/` first: (1) workspaces, roles, invites, switcher, moving playbooks; (2) machine tokens, pull audit, Machines tab; (3) workspace IP rules, module denylist, analysis gate, link expiry, activity log; (4) four-eyes; (5) notifications; (6) refine-by-chat |
