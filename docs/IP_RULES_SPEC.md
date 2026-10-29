# IP allow/deny rules on a playbook

**Written:** 2026-10-29. **Governs:** `DESIGN.md` §3 (`playbook_ip_rules`) and §6 "Evaluation",
`FEATURES.md` Phase 3 "Public/private visibility + IP allow/deny policy".

`DESIGN.md` already decided the shape: allow and deny CIDR rules on the playbook, evaluated live in
`assert_can_pull`, a private playbook default-deny, a public one open unless denied, a denied
private pull answering 404. This document settles what that leaves open, and corrects one thing it
gets wrong.

## 1. The correction

`DESIGN.md` §3 declares `playbook_id uuid NOT NULL REFERENCES playbooks(id)` with **no cascade**. The
purge job hard-deletes a departing user's private playbooks with a plain `DELETE`
(`playbook_repository.py`, `delete_private_for_owner`), so the first departing user who owned a
private playbook with a single rule would fail the purge on the foreign key. The key is
**`ON DELETE CASCADE`**, as `compiled_scripts` and the version tables already are.

## 2. Decisions

| # | Decision | Reason |
|---|---|---|
| **D1** | **Deny rules apply in both visibilities; allow rules only to a private playbook** | `DESIGN.md` names deny for public abuse and allow for private, but says nothing of the other two combinations. Deny-always means an owner who blocked an abuser does not unblock them by going private. An allow rule on a public playbook opens a door that is already open, so it is inert rather than refused — refusing would make the visibility switch fail for a playbook that has allow rules |
| **D2** | **Deny wins.** An address matching both an allow and a deny rule is refused | The conventional order, and the safe one when the two were added by different people for different reasons |
| **D3** | An **unresolved** client address: a public playbook is served, a private one is not | Mirrors `PullThrottle`. A misconfigured `TRUSTED_PROXY_HOPS` returns `None` for every request, and failing closed on a public playbook would take every public link down to enforce a deny rule. A private playbook is default-deny, so not knowing the address is simply not being on the list |
| **D4** | A CIDR with **host bits set is refused**, not normalised: `10.0.0.1/8` is a 422 naming both readings | In an access-control list, silently widening `10.0.0.1/8` to the whole `/8` turns a probable typo for `/32` into sixteen million addresses. A bare address is accepted as a single host (`/32`, `/128`) |
| **D5** | An IPv4-mapped IPv6 client (`::ffff:203.0.113.7`) is matched as its IPv4 address | Dual-stack proxies report it that way; without unwrapping, an IPv4 rule would never match a client that is plainly inside it |
| **D6** | At most **50 rules** per playbook; a duplicate `(mode, cidr)` is a 409 | Evaluation is linear and runs on every pull. Fifty is far more than a company's egress ranges and keeps the worst case trivial |
| **D7** | Rules are read **on every pull**, uncached | Access policy is live (`DESIGN.md` §6). The pinned form already answers `private, no-cache` and compares its ETag after the policy, so a rule takes effect on the next request, including against a client holding a matching ETag |
| **D8** | A pull refused by a rule is the **same 404** as an unknown id | Saying "your network is not allowed" confirms the playbook exists to somebody outside it |
| **D9** | The rule list is owner-only, behind `assert_can_access` (403 for someone else's playbook) | The same split as every owner API: a known actor is not lied to |

## 3. Endpoints

| Method | Path | Body | Answers |
|---|---|---|---|
| `GET` | `/api/v1/playbooks/{id}/ip-rules` | — | `200` `{items: [{id, mode, cidr, created_at}]}`, oldest first |
| `POST` | `/api/v1/playbooks/{id}/ip-rules` | `{mode: "allow"\|"deny", cidr}` | `201` the rule; `422 invalid_cidr`; `409 ip_rule_exists`; `409 ip_rule_limit` |
| `DELETE` | `/api/v1/playbooks/{id}/ip-rules/{rule_id}` | — | `204`; `404` if the rule is not on this playbook |

`cidr` is returned in canonical form (`2001:db8::/32`, `203.0.113.7/32`), which is what the store
holds, so a client never has to normalise to compare.

## 4. Structure

Domain: `IpRuleMode` and `IpRule` (with the `IpNetwork` parsing D4 and D5 need) in
`domain/playbooks`, and a pure `ip_rules_allow(is_public, rules, client_ip)` beside the existing
policy. `assert_can_pull` takes the rules as a third argument defaulting to none, so its existing
callers and tests mean exactly what they meant. Persistence: `playbook_ip_rules` with the native
`cidr` type, a CHECK on `mode`, a unique `(playbook_id, mode, cidr)` whose leading column also
serves the per-playbook lookup.

## 5. Test plan

| # | Under test | Mutation |
|---|---|---|
| 1 | Public, no rules → served; public, client inside a deny rule → refused | ignore deny rules |
| 2 | Private, client inside an allow rule → served; outside → refused | treat private as public when it has any rule |
| 3 | Private, client inside both an allow and a deny rule → refused (D2) | evaluate allow first and return |
| 4 | Public with only allow rules → served to everyone (D1) | apply allow rules to public |
| 5 | Unresolved address: public served, private refused (D3) | refuse public when the address is unknown |
| 6 | `::ffff:203.0.113.7` matches `203.0.113.0/24` (D5) | match without unwrapping |
| 7 | `10.0.0.1/8` refused; `10.0.0.1` stored as `/32` (D4) | `strict=False` |
| 8 | Over HTTP: a deny rule turns a 200 into a 404 on the next pull, **even with a matching `If-None-Match`** (D7) | cache rules / compare ETag first |
| 9 | Purging a user whose private playbook has a rule succeeds (§1) | drop the cascade |
| 10 | Someone else's playbook: list and add answer 403 (D9) | skip `assert_can_access` |

## 6. Rollback

One table. Dropping it loses the rules, which re-opens every private playbook that relied on an
allow rule to… nothing: with no rules a private playbook is refused to everyone, the fail-safe
direction. A public playbook loses its deny rules and is served to the addresses they blocked.

## 7. Out of scope

Rule labels or expiry; per-version rules; rate-limit exemptions by IP; a frontend screen (the
contract is in `FRONTEND_INTEGRATION.md`, and the client is a separate change).
