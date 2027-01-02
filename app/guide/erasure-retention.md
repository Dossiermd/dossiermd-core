# Architecture: erasure & retention

Safeguards: `devdocs/docs/explanation/security/backup-and-erasure-safeguards.md` and
ADR-0039. Family/person/login erasure is **one core**, never a second
row-deleting loop in an endpoint or CLI.

- **Request model** (`app/models/erasure.py`):
  `ErasureRequest` is both work queue and permanent erasure record. Scopes are
  `family | person | login`; states are `accepted | running | retrying | completed |
  stuck`. The `target_family_id` / `target_member_id` / `target_user_id` names
  deliberately avoid `family_id`, so erasure history survives family sweeps and
  is excluded from patient archives/backups. Login parents wait for their children.
  Ordinary family/person cuts share `new_request(reject_duplicate=True)`: targeted
  PostgreSQL/SQLite ON CONFLICT DO NOTHING RETURNING identifies their open-target
  conflict without driver text. No returned row means LookupError/404; other
  integrity errors propagate. Replay uses its own unchanged partial indexes.
  Store ids, timestamps, fixed choices and counts only — never names, emails,
  health data or user-supplied free text. `last_error` is the exception class plus
  a fixed message, at most 200 characters; the same rule covers outbox, mirror and logs.
  `GET /erasure-requests/{id}` is authenticated: the requester or recorded subject
  (`target_user_id`) may read it, before and after completion; others get 404.
  Closed logins have no unauthenticated status endpoint. Family/close responses keep
  `erased: true` / `closed: true` and existing fields, adding `request_id`; 202 cuts
  access while deletion runs, rather than promising all rows have already gone.
- **Cut versus sweep** (`cut.py`, `engine.py`, `sweep.py` under
  `app/services/erasure/`): the API commits the access cut before **202 Accepted**.
  Family cut destroys `FamilyKey`, removes memberships and all capability-token
  rows discovered by `capability_tables()`, marks `erasure_requested_at`, and queues the
  extension's cut effects (a hosted subscription's cancellation). Cloud integrations use direct connectors; their rows and encrypted
  credentials are deleted AT THE CUT by `units.remove_connectors` — the family cut, the
  person cut, and `detach_login` (for the persons that login claimed: leave, membership
  removal, closure) as well as move-out — so no departed person keeps feeding the family
  while the sweep runs. Recorded readings follow the chosen retention.
  Polar deregistration remains an accepted gap (`SECURITY.md`). Active survivors left
  without a family are re-provisioned by
  `create_unit`; the erasing caller gets `new_family_id`, others get a notice.
  Pending families are skipped by digest crons; their encrypted data is already
  unreadable because the key is gone. Plaintext demographics remain readable until
  the sweep deletes them. The worker's `sweep_family` removes bridge
  rows, child rows, all family-owned rows, then the family last, checkpointing
  counts/heartbeat and committing between table batches. Person and login sweeps do the same
  (`sweep_person(checkpoint=…)`, `execute_login`), then repeat the whole sweep in the ONE
  transaction that completes the request: a commit releases the family lock and the member row,
  so a row can land in a table already swept. Only that last pass removes the person or the
  login, or shows the placeholder again. All erasure row deletes
  go through the shared helpers in `sweep.py`, including login deletion.
  Before deleting measurements, the same transaction clears `origin_id` on mirrors
  in other families; those independently encrypted copies become ordinary readings
  there. This applies to both family and person sweeps, for every data-removing choice.
  File refs must be collected at **sweep time**, in the deleting
  transaction, with a `blob_delete` receipt before the source row disappears;
  collecting only during the cut would miss in-flight uploads. `delete_rows` records
  the refs returned by DELETE ... RETURNING for the request; family/person/login
  sweeps and cascade-child deletes all use that production path. There are no separate
  read-only blob collectors.
  **Email in:** `cut_family` takes the family crypto lock first (serialising inbound
  receipt and a key change with the key destruction) and DISABLES `inbound_addresses`
  instead of deleting them — deleting would cascade their Inbox items before the sweep
  records `raw_storage_ref` receipts. `cut_login` takes `lock_user_inbound_families`
  before any user-row write. It freezes one sorted set of membership and
  retained-mail families per transaction, serializes on the login row, and checks
  the set again. Growth rolls back and retries from discovery (three attempts,
  then a plain retryable 409); nested cuts and purges reuse the frozen set.
  A retryable first acquisition refuses pending ORM writes with that same 409.
  Request authentication keeps the caller id/token version as plain values; callers
  refresh their specific rows after locking, so rollback expiration cannot cause
  lazy async reads or replace the authenticated version with a newer database value.
  At the cut, `purge_user_inbound` disables the
  login's address and discards all its OPEN Inbox mail across every family, clearing
  payloads and notifications. It reuses email-in's `purge_payload` with a receipt
  callback: each offloaded raw blob gets a durable `blob_delete` effect on the login
  request, never session-info cleanup. Rollback keeps both payloads and bytes. The
  later login sweep deletes the tombstones and any residual mail with receipts.
- **Person scope / leave / move-out** (the parallel person-scope implementation,
  `app/services/erasure/person.py`, `app/api/erasure.py`, `app/api/members.py`
  and `app/api/units.py`): `stays` is exactly `everything` (retain all as a
  managed record), `placeholder` (name/photo/relationships, relationship label,
  sex, birth year and deceased status; clears exact birth date, blood type and
  date of death), `placeholder_hereditary` (the same profile plus hereditary
  records, never their documents), or
  `nothing` (also remove the person, relationships, MemberLinks and SharedRecords).
  The drift gate walks **every FK to family_members**, requiring a sweep or
  written exclusion; the sweep includes former SET NULL health rows and
  person-linked export artifacts. `POST /families/{id}/leave`
  accepts `stays`, `take_copy`, `new_owner_user_id?`, password/TOTP. Any role
  may leave, self only, no owner veto; sole login gets 409 `sole_login` (use
  family erase), last owner without a chosen successor gets 422 `new_owner_required`
  when an active selectable successor exists. An explicit pending-role successor must
  belong to the same family and have a trusted email; the handoff confirms that role.
  Automatic promotion excludes every `pending_role`, including verified active invitees.
  With only inactive confirmed survivors, leave auto-promotes the best one through the
  audited owner-promotion fallback. With no confirmed selectable survivor, the family may be ownerless.
  A requested copy stages its archive/blob reads and recovery material before the
  final family locks. `prepare_move_out` then takes the complete sorted family set.
  The caller rechecks authority, person state and the staged source revision,
  then uses `move_out_member(retention="full_copy")` with a fresh transaction-bound
  cipher **before** removal in the same transaction and reveals its recovery phrase
  once. Meal-photo warm scans run during staging; pending imported
  documents and profile photos stay quarantined until scans dispatch after commit.
  Writes during staging invalidate the source revision and require a retry before
  any copy or departure mutation.
  Leave verifies credentials without writes before staging, then consumes recovery
  codes from the refreshed login only after the frozen family set is held.
  Leave and move-out record the person's original login before that copy
  detaches it, so the request and mirror can re-detach the same login after restore.
  A login-addressed departure with an already pending person reuses the open request
  and still detaches/reprovisions; it neither creates a second request nor weakens
  the accepted choice. A weaker existing choice returns 409 `erasure_pending`;
  equal or stronger choices are reused. The reused request is locked and refreshed
  before linking a closing login parent; a child that already completed is not linked.
  A closing login waits for the reused person request for non-`everything` choices;
  default `everything` closure only detaches the login and does not attach that child.
  An `everything` leave of a pending person promotes a chosen successor only once.
  Well-formed member-addressed reads and repeated person deletion still return 404
  while pending.
  If no membership remains without a copy, `create_unit` provisions an empty
  personal family, discards its phrase, and returns `new_family_id`. Inactive
  closing logins are not reprovisioned. The existing move-out endpoint maps `full_copy` to `everything` and
  otherwise maps retention 1:1 onto the engine. `DELETE /members/{mid}` becomes
  202 with `stays=nothing`, still refusing self/confirmed links. A pending person
  reads as 404 on well-formed member-addressed requests (including repeated deletion)
  and is omitted from the member list. Person selectors in paths, queries, forms and bodies resolve through
  `app/services/members.get_member`, which refreshes the row and treats a pending
  marker as absent. List/archive filters retain empty results for unknown or foreign
  ids; reads with no person selector do not run member resolution. Lab trends and
  trigger analysis use the same resolver through an explicit dependency before other
  query-field validation. Inbox filing rechecks after preparation as well as before it,
  and workout updates validate their body person. Both assistant chat endpoints resolve
  explicit body person selectors before an existing-thread return or streaming response.
  Pending people are 404 on well-formed person-addressed requests; malformed requests
  answer 422 first.
  Aggregate and resource-detail reads are not filtered
  during the pending window; the shared family's key remains live. Owner notices
  use an in-app notification for claimed people except `nothing` (the schema
  requires a member); data-removing choices send generic, health-free email when
  configured. Unclaimed departures have no person notice.
- **Pending-erasure report fence** (`guard.py`, `report_share.py`,
  `breakglass.py`, `report_schedule.py`, `private_egress.py`): pending erasure
  denies every NEW report release while the shared key still exists. The one
  decision is `pending_erasure_predicate` (missing/foreign family or person, a
  family/person timestamp, any open family/person request, an open login request for
  the person's current login; open = `completed_at IS NULL OR status != 'completed'`).
  A3 `subject_live` and A5 `_family_live`/`_subject_live` delegate to it — never write a
  second copy. `subject_erasure_pending` reads it fresh under the caller's family freeze,
  taking family then person FOR SHARE (fences raw marker writers). Report mint, assembly,
  public read/meta, hub header, lazy break-glass release, reissue, schedule dispatch and
  the A5 mail guard all check before secrets, password checks, decrypt, body or
  transport; `ReportUnavailableError` maps to 404 "This report is unavailable." (public:
  "This link has expired or is unavailable."), raised outside per-section catches so a
  denial never becomes an empty report. `cut_family`/`cut_person` call
  `cancel_subject_report_egress` before capability/grant deletion (pending requests
  cancelled, their bells deleted, subject schedules paused with
  `SUBJECT_DELETING_STATUS`, live links revoked); rollback restores both together.
  **The grantee never tells erasure from revocation:** reissue answers one 404
  (`emergency_unavailable()`) for unknown, foreign, switched-off, ended, unreleased,
  lapsed and erasing; request create answers that same 404 for unknown, foreign,
  ungranted, switched-off and erasing people (an erasing person's grant is excluded in
  `active_grant_for`, the same lookup a switched-off grant fails), while create on an ENDED
  connection still answers 400 "connection is not active" — a connection state, the same
  for every person. Switching a grant off retires its requests and bells at once
  (`retire_grant_requests`), exactly as a cut does; an erasing person's grant leaves the
  grantee's list like a switched-off one. **An earlier pause keeps its status:** the mail
  guard and the schedule's post-mint recheck write `POLICY_DENIED` only over an ACTIVE
  schedule, never over a cut's or access pause. **Lock order (binding, PostgreSQL):** the
  sorted family crypto advisory locks (`acquire_family_crypto_locks`,
  `lock_source_egress_families`) → the `families` row (SHARE / NO KEY UPDATE / UPDATE) →
  `family_members` rows → target rows (schedule, request, link). Never hold a families or
  family_members row lock while waiting for a family advisory lock: `quota.lock_family`
  (seat/storage/edge checks) takes the crypto lock first for that reason. The same holds for
  the caller's `users` row: an Idempotency-Key receipt INSERT takes FOR KEY SHARE on it, and
  a cut's successor check takes `users FOR UPDATE` under the advisory lock, so every
  keyed create, quick logs included, takes the family lock before its receipt
  (`require_locked_family_member`; quick-log proof: `tests/test_quick_log_lock_order_pg.py`).
  Owner grant writes (edit, switch-off, delete) freeze through `lock_grant` before the
  grant row and its links/requests, the order the cut uses. Race proofs:
  `tests/test_report_erasure_pg.py`; SQLite regressions: `tests/test_report_erasure.py`,
  `tests/test_breakglass_release.py`. Downloaded copies and sends already started cannot
  be recalled.
- **Login closure** (`login.py`, `cut_login`, `app/api/auth.py`): `erase_login` is the
  shared sequence for self closure, operator erase, CLI login erase, legacy-closure
  cleanup and login replay. It locks inbound/membership families first, locks the
  user with FOR NO KEY UPDATE and `populate_existing` (compatible with FK KEY SHARE),
  rechecks existence and pending erasure, and runs
  caller-specific eligibility under that lock before classifying sole families.
  Ordinary repeated login cuts are refused; replay keeps its distinct request rules.
  Auth checks activity and token version, without querying pending erasure on each
  access/sign-in request. The accepting transaction deactivates and bumps the version;
  every existing-login activation path (operator PATCH and demo seed/adoption, also
  reached by CLI/demo console seeding) refuses pending login erasure under the user
  lock. New registrations/invitations and demo personas mint fresh ids, and operator
  account activation belongs to the separate admin realm.
  It runs self-service validation and password/TOTP re-auth before mutations,
  calls `cut_login`, then writes the appropriate audit row. Self
  close and leave share the API-layer `SharedChoiceError` HTTP mapping. Legacy
  cleanup uses one transaction per login, preserving lock order across targets, and
  skips targets that are no longer inactive audited closures without any erasure request.
  Its output counts only queued targets (or eligible candidates with `--dry-run`). Deactivate,
  bump `token_version`, revoke PATs/devices, queue solely-used families and chosen
  shared-family person requests; then wait for children, let extensions sweep the
  login's own rows (`ErasureParticipant.on_login_sweep`), then hard-delete `users`. Credentials, devices and memberships cascade; other attribution clears via SET NULL. The
  engine captures the address only in memory before deletion, and
  attempts the completion email exactly once after that transaction commits. Failed
  or rolled-back deletes send nothing. The notice is best-effort, only runs when
  `email_delivery_configured()`, and skips console delivery; no address is
  persisted in requests, counts, logs or the outbox. A crash after commit can lose
  this in-memory notice; it does not retry or certify external-effect completion.
  The closed copy is exactly **"Your account is
  closed. Deletion finishes within minutes."**, without an email promise.
  `GET /auth/close-account/preview` from the parallel client/API tasks lists `erase`
  and `shared` families and their owner candidates; `POST /auth/close-account`
  accepts `shared_families: [{family_id, stays, new_owner_user_id?, accept_no_owner?}]`.
  The preview's `left_without_owner` marks a family that would have no owner left because nobody
  else can become one yet (`cut.leaves_without_owner`). Leave and closure refuse it with 409
  `no_owner_left` unless the request says `accept_no_owner: true` for that family, so no client can
  skip the warning. Closure checks every shared family, also one the request does not name.
  Missing choices default to
  `everything`; if that leaves a shared family without an owner, prefer active
  candidates with no `pending_role`, then admin before member before viewer, oldest
  membership within its role. If none is active, promote the best inactive login
  with no pending invitation or login erasure. If only pending invitees remain, promote
  nobody; login-erasure audit reasons and operator/CLI results list the ownerless ids.
  Promotions are audited as `membership_role_change`, with the closed literal template
  `auto-promoted on owner closure` and the successor UUID as resource/evidence. Manual
  owner promotion uses the distinct closed template `owner`. Explicit
  leave and explicit close choices require a chosen successor when an active selectable
  candidate exists (pending invitees require `trusted_email`, as does CLI `--new-owner`);
  otherwise they use that same inactive fallback. The close preview
  sets `is_last_owner` false when no candidate can be selected, so every client's existing
  chooser permits submission. Leave, close choices and CLI `--new-owner` require any
  explicitly named successor to be active and not pending login erasure.
  A membership counts for sole/shared classification unless its login has a pending
  login erasure: suspended logins and legacy closed logins without a request still
  count. The API, operator tools and legacy-closure cleanup use this same rule.
  Every closure requires the current password and an enrolled two-factor code, even
  when everything stays or no memberships remain. Request-local `close_account` proof
  is prepared before domain locks and consumed from the refreshed credential row inside
  the locked `erase_login` prepare callback, before share revocation or access cuts.
  Missing/invalid password or factor confirmation returns 400, changed proof 409;
  neither ends a mobile session.
  Classify sole families once under FOR UPDATE and pass that set to the cut;
  mismatch returns 409 `membership_changed` with rollback.
- **Worker / durable outbox** (`outbox.py`, `app/worker/main.py`): immediate
  `erasure_wake` after commit plus minute `erasure_sweep` / `erasure_effects_sweep`
  crons recover a missed wake. Requests are claimed FIFO; an unready login parent
  reschedules without using a failure attempt. A completing child sets its waiting
  parent due now in the same transaction, reading the parent link from SQL even if it
  was added after the worker loaded the child; completed/stuck parents are untouched.
  Person writes flush before request completion, preserving the cut's person-before-request
  lock order; the reuse lock is FOR NO KEY UPDATE so FK receipts remain compatible.
  Login execution locks the parent request before checking blockers and holds that
  lock through its waiting commit, so a child wake serializes after it. The waiting
  update also rechecks blockers atomically, keeping a ready parent due now on SQLite,
  which has no row locks. The inline dispatcher runs while request work remains due
  (including passes that complete nothing), up to 50 passes, then drains side effects.
  A sole-family close hard-deletes both family and login in that wake when the due
  queue drains within the bound; larger queues need another wake or cron.
  A running heartbeat older than
  **10 minutes** is reclaimed. A sweep refreshes its heartbeat at every checkpoint and, for a
  table that takes long, once a minute from a session of its own, for at most an hour
  without a checkpoint (a hung sweep is reclaimed after that). The heartbeats a worker wrote
  name its claim: `_hold_claim` locks the request on it before every checkpoint, completion, reschedule or
  failure write, and a worker whose request was reclaimed rolls back and writes nothing. Both requests and effects retry at **1 minute**,
  doubling to **60 minutes**, stopping after **12 attempts** (a request: 12 in a row that
  deleted nothing). Effects are
  `blob_delete` ({backend, ref}, always the recorded backend), `notice` ({user_id, template},
  address read at send time), `ledger_mirror`, and any kind a loaded extension registers
  (`ErasureParticipant.side_effects`). Unknown blob backends retry. Console notices are
  skipped and completed, never printed with an email address. Request row-sweep
  completion and side-effect completion are tracked separately: inspect both
  when operating a stuck erasure. Patient pending copy is "Deleting…" / "is being
  deleted"; only completed copy says "Deleted" / "has been deleted".
- **Ledger / restore guard** (`ledger.py`, `guard.py`, `app/main.py`,
  `app/backup/archive.py`): one `erasure-ledger/<request_id>.json` per accepted
  request, ids/timestamp plus person `stays` only. fs/S3 use the blob prefix; db-backed blobs use
  `DM_ERASURE_LEDGER_DIR=/var/lib/dossiermd/erasure-ledger` on the separate Docker
  `erasure-ledger` volume. Never roll back that volume/prefix with Postgres. v2/v1
  restore checks both database history and mirror before writing, refusing an
  erased family without override (`ErasedFamilyError`). After **ANY database
  restore**, run `python -m app.cli reapply-erasures` before opening traffic.
  Reapply records missing mirror history in the same transaction as the cut and
  runs those restored targets through the engine. Family restore explicitly passes
  its id to reapply that family’s person history. Person replay uses recorded `stays`,
  escalating to `nothing` only for legacy history without a choice, and detaches
  only the original login. Before detaching a restored last owner, it uses the same
  owner-promotion helper as closure (excluding every pending invitation), audited with the
  distinct closed template `auto-promoted on owner erasure replay` and successor UUID evidence.
  If the restored snapshot has no eligible successor, replay still detaches the login
  and completes the recorded choice. `ReapplySummary.ownerless_families` lists
  affected live families with no non-pending owner, including on reruns; each gets an
  ids-only warning. `app/services/family_owner.py` is the one operator way out: it makes an
  EXISTING member the owner (console `POST /admin/families/{id}/memberships/{id}/owner`,
  super_admin + `destructive` step-up on the membership id; CLI `assign-owner`), only while no
  owner's login is live or merely deactivated, and only for a member with a
  usable key wrap. It bumps the member's `token_version`, audits `owner assigned by operator`
  and mails the family. Completed ownerless replay
  does not block startup.
  An open ordinary request covers its target only when it
  removes at least as much — a stronger recorded `stays` waits for it, then runs. It retries
  stuck reapply requests. `everything` leaves record no erasure, so a whole-DB
  restore may restore those memberships.
  **Indexed ledger (`ledger_index.py` + `ledger_index_store.py`):** `write_mirror(entry, session=)` also appends to an
  append-only `erasure-ledger-index/` (identity, immutable SHA-256-chained pages, CAS head;
  S3 conditional writes or closed) under the `(7400, 4)` writer lease; SQL keeps a
  backup-excluded cache + checkpoint whose `history_revision` triggers fire on request/cache
  deletes and identity changes. Startup (API + worker) runs ONE bounded pass (2 s / 32 pages
  / 5,000 rows / 8 MiB); anything short of complete commits the sentinel fence generation
  `UUID(int=0)` and the API refuses to start in every environment while the worker's
  `resume_restore_replays` drives passes + `reapply_erasures` (fed by
  `iter_missing_history`) and completes it last. `guard.assert_not_erased` uses
  `find_family_erasure` (an absence counts only when verification is current).
  `read_mirror`/`missing_from_db` are offline legacy tools only. Unfinished reapply
  requests still refuse production startup and warn elsewhere. `DM_BACKUP_MAX_DAYS=35`
  binds all operator backup kinds (`app/backup/regional.py` expires its own sets). The post-commit mirror
  window remains an open gap, tracked as an issue. Portable import
  still mints new ids; user-downloaded copies and sent emails cannot be recalled.
- **Restore/replay fence** (`restore.py`, `app/models/restore_replay.py`, `app/db.py RestoreGuardedSession`, `app/api/restore_gate.py`):
  `apply_validated_backup` (both formats) requires the current task's live exclusive
  `recovery_scope` and commits `mark_restore_pending` WITH the rows. `RestoreReplay` is keyed
  `target_family_id` with NO FK (survives replay deleting the family), ids/fixed states only,
  installation state excluded from backups/archives, retention `kept`. Every
  `SessionLocal` transaction's `after_begin` runs `check_serving_gate` on its OWN connection:
  PostgreSQL `pg_try_advisory_xact_lock_shared(7400, 2)` (`RESTORE_REPLAY_LOCK_KEY`, the
  two-integer namespace, never a bigint) then the one `replay_incomplete_predicate` (the literal
  `INCOMPLETE_SQL`, also the partial index `ix_restore_replays_incomplete`'s predicate); a
  refused transaction keeps refusing (execute/flush/commit/`session.connection()`) until
  rollback. EVERY `AsyncSession(`/`async_sessionmaker(` in `app/` passes
  `sync_session_class=RestoreGuardedSession` (side sessions in portable export, move-out,
  search index, compaction too) — gate `test_every_app_session_construction_is_guarded`; the one
  exemption is the read-only `restore_status`. Refusals: `RestoreReplayPendingError` → JSON 503
  `restore_replay_pending` + `Retry-After: 5`; `RestoreGateBusyError` → JSON 503
  `restore_gate_busy` + `Retry-After: 1` (both 503 so every client's 5xx policy keeps session,
  offline vault and queue; native replay drains stop at the first one and record nothing); an
  ordinary pool timeout is NOT mapped — only the fence path's own bounded checkout
  (`bounded_connection`, 1 s) is busy; `/shared/…` capabilities → the generic link 404; `/api/v1`
  uses its `{"error": …}` shape; all no-store, never 401/403; the outermost `RestoreGateMiddleware`
  stamps the security headers itself. Readiness checks the fence before KMS; startup refuses in
  every environment. Only `recovery_scope` (worker startup, CLI `restore`/`reapply-erasures`)
  opens ONE size-one control connection and WAITS for the exclusive lock (`SET LOCAL
  lock_timeout` 5 s, 3 attempts, then busy — PostgreSQL queues new shared try-locks behind the
  waiter, so serving answers busy instead of starving recovery), holding it across every replay
  commit; sessions built in
  that task carry the lease (`bind_recovery_lease`) — HTTP (`ordinary_session`), spawned tasks
  and stale leases never do. `resume_restore_replays` = running/restored → real
  `reapply_erasures(restored_family_id=…)` → replayed → `verify_replay_complete` (same
  generation, readable mirror, nothing missing, no open request for the family or any open
  reapply request) → complete/verified LAST; failures record a fixed `last_error`. SSE checks the
  fence at open (its own check, before the ticket is spent) and then inside the one short
  session each heartbeat or forwarded hint already opens for `current_stream_scope` (that
  transaction's own gate, never a second session), closes it before waiting and ends a live
  stream with ONE `event: recovery` frame. Operators:
  `python -m app.cli restore-status` (markers, `last_error`, blocking request ids; exit 1 while
  any is unfinished).
  The pending-erasure report predicate also treats an unfinished generation as pending.
  SQLite: restore/replay refuse (`SQLiteRecoveryRefusedError`) unless the test-only gate is set. Raw DB/PITR: `reapply-erasures --restored-database`. Tests:
  `tests/test_restore_replay.py`, `tests/test_events.py`; PG: `tests/test_restore_replay_pg.py`. Direct test restores use
  `tests/restore_helpers.py restore_in_scope` and, for guarded readers, `replay_restored()`.
- **Retention registry** (`app/services/retention.py`): `RETENTION_RULES` maps
  table to `Rule(action, window_days, clock, where, scrub, reason)` with
  `delete | scrub | with_login | kept | existing`; the daily 04:50
  `retention_sweep` commits 5,000-row batches. Revoked devices/invitations/completed
  effects, ended MCP tokens (`coalesce(revoked_at, expires_at)`) and revoked MCP grants (tokens
  cascade): **30 days**. Invitations use terminal `updated_at` or expiry. The hosted extension
  merges its own tables' rules into the registry. These schema simplifications are tracked as an
  issue.
  Login-owned attribution uses FK cascade/SET NULL; operational jobs keep their
  existing prune paths; staff accounts are kept outside patient closure.
  `audit_retention.py` uses **90/365/730 days** routine/standard/security,
  `exempt_security=False`. Each window is independent, including routine when
  standard is 0. Hosted positive env/instance windows are clamped upward before
  every bounded prune batch; zero retains indefinitely. Explicit self-hosted
  deployment policy may use shorter windows. Malformed/unreadable policy refuses
  deletion. A row the off-database sink has not taken yet outlives its window by up to
  `SINK_PENDING_GRACE_DAYS` (90). `ip` and `client` follow `actor_id` here and survive login
  erasure until the window ends. Manual mutations remain closed pending genuine operator MFA; scheduled
  prune retains attributable security request/batch/result evidence. Audit resources
  are UUID/null, reasons fixed templates and evidence bounded UUIDs. All operator
  roles receive generic actor labels and safe legacy projection.
- **Operator tools**: `app.cli erase --scope family|person|login`
  (`--family` / `--member` / `--email`, fixed non-personal `--reason`) calls
  the same cut/sweep. Admin "Stuck erasures" includes requests and side effects
  with retry; list/retry require admin, user-detail "Erase account" requires
  super_admin plus typed reason/confirmation, and is audited as ActorType.admin.
  `erase-closed-accounts [--dry-run]` queues audited legacy closures once after
  upgrading; it ignores admin-deactivated users without an `account_close` audit.
  Operator login erase retains shared-family data by default; verified person
  requests must be cut separately per shared family. No operator tool receives a
  family key.

**Drift gates (binding):** `tests/test_family_erase.py` (family mapper walk and
four bridge tables), `tests/test_erasure_person_sweep.py` (member FKs, any ondelete),
`tests/test_erasure_blobs.py` (all storage_ref/artifact_ref columns and capability
registry), `tests/test_erasure_engine.py` (cut, resume and request lifecycle),
`tests/test_retention_registry.py` (personal columns outside non-null family scopes),
`tests/test_scaling_backup.py` + `tests/test_viewer_emit.py` (explicit history/outbox
exclusions). Keep the ledger/restore/outbox and audit-retention regression suites green
as well. A new model needs a sweep or a written exclusion, retention rule and archive
classification in the same PR.
