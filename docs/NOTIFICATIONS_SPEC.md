# Notifications: webhooks and email

**Written:** 2026-10-31. **Status: built** 2026-10-31 (migration `b9e4f1a2c6d3`). **Governs:** `ORGS_WAVE.md` W16 (PR 5 of the wave).
**Builds on:** `POLICIES_SPEC.md` (the activity log), `FOUR_EYES_SPEC.md`.

The platform knows things the team wants to hear about without watching a page: a server's run
failed, a version waits for approval, a review rated something dangerous, somebody joined. A
workspace sends them to a webhook or to a member's inbox.

## Decisions

| # | Decision | Reason |
|---|---|---|
| **N1** | A **channel** belongs to a workspace: `notification_channels(id, workspace_id, kind, target, secret, events, created_by, created_at)`. `kind` is `webhook` (target an `https://` URL) or `email` (target the address of a **member**). At most 10 per workspace; **manage** to create, list, remove or test | W16. Email only to members, so a channel cannot be pointed at a stranger's inbox |
| **N2** | Events: `run.failed`, `version.awaiting_approval`, `analysis.danger` (a completed review at `high` or above), `member.joined`, `member.removed` (removed or left), `machine_token.created`. A channel subscribes to a non-empty subset | W16's list |
| **N3** | **Outbox**: an event writes `notifications(id, workspace_id, event, payload, created_at)` and one `notification_deliveries` row per subscribed channel, **in the transaction of the change** that caused it | A notification exists exactly when the change was committed; nothing is lost between a commit and a send |
| **N4** | Delivery is a job, `python -m src.app.jobs deliver-notifications` (cron every minute): claims due deliveries with `FOR UPDATE SKIP LOCKED`, at most 100 a run; a failure retries after 1 min, 5 min, 30 min, 2 h, 12 h, then the delivery is `failed` | W16. Replicas or overlapping runs never send one delivery twice |
| **N5** | A webhook is a `POST` of `{id, event, workspace_id, occurred_at, data}` with `X-ScriptSh-Event`, `X-ScriptSh-Delivery`, `X-ScriptSh-Timestamp` and `X-ScriptSh-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>`. Any 2xx is delivered; 5 s timeout; redirects are not followed | The timestamp in the signed text lets a receiver refuse replays; not following redirects keeps the target what the admin typed |
| **N6** | The secret is 32 random bytes, `whsec_…`, returned **once** at creation and stored as it is (it must be, to sign) | A receiver checks the signature with it; we cannot sign with a hash |
| **N7** | Before connecting, a webhook's host is resolved and **every** address must be public: loopback, private, link-local, multicast, reserved and the metadata range are refused and the delivery fails with `blocked_address`. `WEBHOOK_ALLOW_PRIVATE=true` lifts this for local development only | SSRF: an admin of any workspace must not be able to make the platform call its own network |
| **N8** | An email channel sends a plain-text message through the existing `EmailSender` | One mail path |
| **N9** | `POST /workspaces/{id}/channels/{channel_id}/test` queues a `test` event to that channel alone | An admin checks a receiver without waiting for a real failure |
| **N10** | `GET /workspaces/{id}/deliveries` (manage): newest first, with channel, event, status, attempts, last status code and error, next attempt | W16: admins see the delivery log |
| **N11** | Notifications and their deliveries are pruned after 30 days by the existing `prune-activity` job. Channel creation and removal go to the activity log | Bounded tables; who added a webhook is an audit question |

## Endpoints `A`

| Method | Path | Needs | Answers |
|---|---|---|---|
| `GET` | `/api/v1/workspaces/{id}/channels` | manage | `{items: [{id, kind, target, events, created_by, created_at}]}` - never the secret |
| `POST` | `/api/v1/workspaces/{id}/channels` `{kind, target, events}` | manage | `201` the channel plus `secret` for a webhook (once); `422 invalid_channel`, `409 channel_limit` |
| `DELETE` | `/api/v1/workspaces/{id}/channels/{channel_id}` | manage | `204` |
| `POST` | `/api/v1/workspaces/{id}/channels/{channel_id}/test` | manage | `202` |
| `GET` | `/api/v1/workspaces/{id}/deliveries?limit=` | manage | `{items: [{id, channel_id, event, status, attempts, last_status, last_error, next_attempt_at, delivered_at, created_at}]}` |

## As built

- `Notifier.emit` writes into the request's session, so it commits or rolls back with the
  change. `run.failed` is emitted by `RecordRun`, `analysis.danger` by `AnalyzeVersion`,
  `version.awaiting_approval` by `RequestApproval` (the four-eyes request); the membership and
  token events come from `NotifyingActivityLog`, which wraps the activity log and emits beside
  the entries it already writes.
- `HttpxWebhookSender` resolves the host itself, refuses the request if **any** address is not
  public, and connects to the checked address with the name as Host and as the TLS server
  name - so a name cannot resolve to a public address for the check and a private one for the
  connection.
- Creation refuses `http://` and literal private addresses; delivery checks names again.
- The job settles a whole batch under one transaction; a run's clock is the `now` it was given.
- Mutation-checked: the timestamp in the signature, and the private-address refusal.

## Out of scope

Per-user notification preferences, Slack or Teams formats (a webhook receiver can translate),
digest emails, notifying on every successful run.

## Tests that must exist

- An event fans out to exactly the channels subscribed to it, inside the change's transaction (a
  refused change queues nothing).
- The webhook body is signed as specified and a receiver can verify it; a 2xx marks delivered, a
  500 schedules a retry with the next delay, the sixth failure marks it failed.
- A webhook to a private or loopback address is refused at delivery, and at creation for a
  literal private IP.
- An email channel only accepts a member's verified address.
- Two runs of the job never deliver one row twice.
- Only manage handles channels and reads deliveries; the secret is never listed.
