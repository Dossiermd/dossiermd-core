# Architecture: real-time updates

Two complementary mechanisms, each the right tool for its case:
- **Optimistic cache writes** for the user's *own* mutations (e.g. upload prepends
  to `["documents", familyId]` via `setQueriesData`, then invalidates). Instant,
  no server round-trip — the correct pattern for your-own-action.
- **SSE over Redis pub/sub** for changes you *didn't* make (the async parser
  flipping `parse_status`, a co-member or your other device). `app/realtime.py`
  `publish_change(redis, family_id, resource)` publishes a tiny `{resource,
  family_id}` event to `mm:events:<family_id>`; `app/api/events.py` (`GET /events?ticket=`,
  since EventSource can't set headers) subscribes the user's CURRENT family channels and
  streams events. **Admission:** every connection mints a one-use opaque ticket with
  the authenticated `POST /events/ticket` (`app/services/sse_tickets.py`: hash-only
  `sse_tickets` row bound to the live session, consumed once within 60 s under the
  shared `sessions.validate_session_authority` locks; PAT or device-less access gets 503
  `realtime_unavailable`). `?token=`, JWTs and every bad ticket get one fixed `401
  sse_ticket_invalid`, never a session end. Before every forwarded hint and on each 20 s
  heartbeat the stream re-runs `current_stream_scope` (session check + current memberships) in
  a short closed session: removed families are unregistered and their queued hints dropped; a
  new family (or a user-scoped `memberships` hint) yields a `profile` hint and closes, so the
  client reconnects with a fresh scope. Malformed/extra-key envelopes never leave the server.
  `sse_tickets` is account auth state (excluded from backup/export/erasure; the minute
  `prune_sse_tickets_job` deletes rows five minutes after expiry). `app.state.redis` is the shared ARQ pool. The
  worker publishes when a queued document parse ends. Resources published today include
  `documents`, `events`, `notifications`, `measurements`, `lab-panels`, and —
  so the people list and tree update live when anyone adds/edits a person or
  relationship — `members`, `tree`, and `relationships` (member/relationship
  mutations commit then publish, in addition to the originating client's own
  optimistic invalidation). There is also a **per-USER channel** `mm:events:user:<user_id>`
  (`realtime.user_channel` / `publish_user_change`) that the stream subscribes to alongside the
  family channels — for user-scoped changes that aren't family data: `PATCH /me` publishes a
  **`profile`** event (payload has NO `family_id`, which is how the client tells a user event from
  a family one) so the signed-in account's OTHER open devices refetch `/me` live (synced settings:
  measurement units, timezone, temperature unit, country → flags). Frontend `RealtimeBridge` opens
  one EventSource and `invalidateQueries([resource, family_id])` per family event; on a `profile`
  event it calls `refreshUser()` + invalidates `["feature-flags"]` (auto-reconnect + token refresh
  on error). Android mirrors this: `data/RealtimeClient.kt` forwards `resource`, and `AppRoot.kt`
  maps `profile` → `vm.reloadSession()`. Android/iOS `memberships` events and reconnect resync
  bump the dedicated `MembershipsRefresh` signal read by Users/pending-role notices, never
  `MembersRefresh` (local person edits only). Confirmation/decline also publishes the invitee's
  user-scoped `profile`, so their role updates via `/me` without changing the selected person.
  Shell selection is invalidated only by a successfully loaded roster, never loading/failure.
  Every API process runs one `RealtimeSubscriber` from startup (`app/main.py` `_arm_redis`), with or
  without open streams: an event whose resource is in `_SEARCH_INVALIDATING` drops that family's
  in-memory search index there, and a new subscription drops all of them. `publish_search_change`
  does the same on `mm:events:search:<family_id>`, which no stream listens to, for a write that
  tells clients nothing (a new record, a custom series logged by hand). Batch readings leave the
  index to its TTL: phones sync custom series all day, and a rebuild decrypts a family's whole index.
  **Gaps:** pub/sub has no replay, so after the subscriber loses Redis and is subscribed again it
  ENDS every stream that was open across the gap (`RealtimeSubscriber._end_missed`); each client
  reconnects with its jittered backoff and resyncs. For the same reason `GET /events` waits (2 s at
  most) for `RealtimeSubscriber.ready()` before it opens. The heartbeat is a real `event: ping` frame
  (`data: {}`, no `resource`), sent as the stream opens and then every 20 s, because EventSource
  hides comments from the page: web resyncs on the first delivery, not on `onopen`, and closes and
  reopens a stream that delivers nothing for `STREAM_LIVENESS_MS` (three heartbeats); the phones
  have a read timeout for that and ignore the ping.
  **Own echoes:** the web sends a random per-tab id (32 hex characters) as `X-Event-Origin` on its
  writes; `EventOriginMiddleware` keeps it for the request and the family events that request
  publishes carry it as `origin` inside Redis. The tab names the same id when it opens
  `GET /events`, and that stream alone gets `own: true` with the event; the id never leaves the
  server, so no member can see or claim another's. The tab absorbs only `own` events (`ownWrite`
  in `web/src/lib/realtime.ts`). Worker events have none, and the phones neither send nor read it.
  Events carry NO sensitive data — clients refetch through
  the normal audited endpoints. Best-effort: a publish failure never breaks the triggering request.
- **Cross-family changes (connections, links, tree, shares, emergency access).** Server rules:
  **commit, then publish** (a hint sent before commit lets the refetch read the old state), and
  target families come from DB rows (`conn.other_family(...)`, the share row, the grant) — never
  from request input. A connected tree also shows people of families farther away, so a change to
  people, relationships or links sends `tree` to every family the confirmed links reach
  (`tree_families` in `app/services/family_live.py`), and `family-history` too when kinship
  changed (`KINSHIP`; a corrected name does not, because that read is costly).
  Read those families BEFORE the commit: a query after it could fail and lose an answer that is
  shown only once, and a cut link leaves nothing to follow. When a person
  or family is going, `going_from` reads everyone who must hear it: `members` and `links` go with
  the tree hints, `connections` and `break-glass` to connected families, `shares` to families that
  share a record with it in either direction. When the worker has finished (or stopped), it sends
  `members`, `links`, `tree` and `shares` again, and `break-glass` and `notifications` to connected
  families (`publish_swept`): the person's place may be shown again without their name, or the
  links and emergency requests are gone. Closing an account also sends `shares` for every
  record it takes back.
  A change that touches two families publishes to BOTH: disconnect
  (`connections`, `links`, `notifications`, `shares`, `break-glass` and `members` — the
  last because it clears the other family's "linked" badge and may copy preserved people),
  record share revoke (the `shares`
  resource, to owner + recipient), the worker's `propagate_record_job` (`shares` to the record's
  family + each new recipient, `notifications` to each family holding a first-degree nudge), and
  every break-glass grant/request/veto/release/reissue (`break-glass` to owner + grantee). Those
  views are keyed differently from the resource, so the web maps each resource to every view
  built from it — `REALTIME_FANOUT` in `web/src/lib/realtime.ts` (`links` → connected tree +
  family history; `tree` → connected tree + hereditary risk; `members` → each
  person page; `shares` → family history + the
  sharing overview; `connections` → the sharing overview; `break-glass` → grants, requests,
  availability + the sharing overview). The bridge cancels any in-flight fetch THEN invalidates
  (`refreshQuery`), so a response requested before a revoke can't land as fresh, and after the
  stream re-opens `resyncAll` refetches every active query once (pub/sub has no replay).
  `NEVER_AUTO_REFRESH` keys are never auto-refetched or cancelled: `break-glass-outgoing` (its
  GET mints a one-time capability URL) and `extract` (re-runs a document extraction and would
  wipe the user's review edits).
