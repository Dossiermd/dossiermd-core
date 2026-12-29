# Architecture: login security (devices) & offline vault

- **Signed-in devices + new-device alerts** (`app/models/device.py`,
  `app/services/security_alerts.py`, `app/api/devices.py`): every token-minting path
  resolves the calling install (client-minted random `X-Device-Id`, stored OUTSIDE token
  storage on all clients so logout never resets it; `X-Client`/`X-Device-Name` label it).
  Unknown/absent device at sign-in → alert email (queued with the sign-in, see **Queued security
  emails** below) + a user-scoped `kind="security"` bell notification (one
  unread row per device, replaced with a fresh id). Tokens carry the device row id as a
  `did` claim; access requests, `/auth/refresh` and SSE tickets reject revoked devices
  immediately. Open SSE streams re-check the session before every hint and on heartbeats,
  so a revoked device's stream ends before its next hint; web+Android+iOS probe
  the session on `devices` events and on reconnect. Surfaces:
  `GET /me/devices` / `POST /me/devices/{id}/revoke` / `/me/devices/revoke-all`
  (token_version bump = everywhere) / `POST /auth/logout`; a "Devices" card in Settings →
  Security on web+Android+iOS. Registration **seeds** the device silently; password reset
  and account recovery return 204 without tokens or device seeding (a held reset: 202). Sign in
  separately with the new password and any enrolled factor; demo sessions are device-less and
  excluded. A sign-in with no usable device id gets an "Unknown device" row
  (`services/sessions.py`), so dropping the header skips neither the alert nor the hold.
  When you add a NEW token-minting path, wire it through `_finalize_signin` (or
  `resolve_device`) — a quieter login path is a regression (the old passkey gap).
  Operator logins (admin realm) email on EVERY sign-in instead (no admin device registry).
- **Account rescue** (`app/models/account_rescue.py`, `app/services/account_rescue.py`): mailed "this wasn't me" links. `AccountRescueLink` has no
  `family_id`; `purpose` is `email_change` | `new_device` | `reset_hold`, `token_hash` the SHA-256,
  `restore_email` plaintext like `users.email`. TTL 72 h; the daily
  retention sweep drops rows 7 days past expiry. `rescue_url` puts the token in the fragment of
  `/secure-account`; the public web page clears it and posts `POST /auth/rescue` only on a button
  press (`AccountRescueRequest` → `AccountRescueOut{outcome}`: `email_restored`, `account_secured`,
  `reset_cancelled`; 400 `rescue_invalid`, 409 `rescue_email_taken`; `rescue` budget 20/hour per
  network). `secure_account_locked` is the one definition of the secure steps: sessions and PATs
  revoked, password replaced by a random hash, passkeys from the last 24 h removed, TOTP cleared
  when `User.totp_enabled_at` is that recent, hold deleted, email challenges discarded, the
  login's recovery-phrase holds cleared (`units.clear_recovery_holder(notify_holder=True)`, under
  the membership family locks `lock_user_inbound_families` froze; recovery stays off until an
  owner reissues), `account_rescued` audited. A `new_device` link restores the address it was
  mailed to: the earliest live `email_change` link issued after it (same 409 and verification as
  an `email_change` redemption). Redis and mail follow the commit, which mails a normal reset link
  to the (restored) address through the ordinary issuer, so the reset's hold rule still applies.
  `_secure` is the only caller of `secure_account_locked`. Lock order: families →
  account → devices → sessions → credentials → the link → PATs → passkeys; the KDF runs before any
  lock. Redeeming a securing link retires every link issued at or after it (older ones stay, so an
  attacker's link can't kill the owner's); a `reset_hold` link cancels the hold and nothing else.
  Every "is this address free" path treats `email_reserved(session, email, holder=)` as taken.
  Mail copy: `security_mail.RESCUE`. Web-only page copy, since the link
  opens in a browser on every platform.
- **Queued security emails** (`app/models/email_outbox.py`, `app/services/email_outbox.py`, texts in
  `app/services/security_mail.py`): `queue_email` / `queue_rescue_email` run INSIDE the
  transaction of the change, before its commit; the `send_queued_emails` worker cron sends. A row
  holds a kind, the address at that time and allowlisted display facts, never a code, link, token or
  text: `renew_rescue_token` makes a rescue link's token only once the mail event is won. A
  new security email is a new kind there, not a `spawn_email`. Codes and links that somebody asked
  for stay on `spawn_email`, because storing them would put a live secret in the database.
- **Passkey as a second factor** (`passkeys.passkey_is_only_factor`, `auth.py`): on the password
  path of `/auth/opaque/login/finish` a passkey with no TOTP yields `PasskeyFactorChallengeOut`, never a session
  (signed `passkey_factor` token, `twofa` lifetime and jti rules). `POST /auth/passkey-factor/begin`
  → `/complete` (one attempt per ceremony; `begin_factor`/`verify_factor`/`consume_factor_assertion`)
  answers as `/2fa/verify` does and runs the shared tail. Failures spend the TOTP ledger. Only
  the password sign-in passes `password_path=True`: a new password-accepting session path must too. Passkey
  sign-in never takes this branch. Old builds get the challenge with no access token
  (tracked as an issue).
- **Password reset hold** (`app/models/password_reset_hold.py`, `app/services/password_reset_hold.py`):
  every reset by mailed link is held. `stage_opaque_reset_locked` stages the whole next credential in
  `users.staged_credential`, changes nothing else and restarts `release_at` on a replacement
  (`RESET_HOLD_HOURS = 72`); the route answers 202. `place_hold_locked` queues the mail with a
  `reset_hold` rescue link; `notify_hold_placed` writes the `security_reset_hold` bell after the commit. The minute `release_password_reset_holds` cron takes account then hold (`SKIP
  LOCKED`), one commit per hold, and rechecks `_still_bound`. `cancel_hold` audits one of the six
  fixed reasons in `_FIXED_REASON_TEMPLATES`. A password change, an email change and a
  phrase-only reset (immediate, not an inbox proof) cancel it. `/me` carries `reset_hold_release_at`; a 72-hour recovery that released keys
  sets `family_keys.recovery_released_at`, which only a key change clears, and `/me` `keys_released` lists it to the owners until then; `DELETE /auth/reset-hold` is the signed-in
  cancel. A release that cannot apply (sign-in settings changed, or a family's key did) goes through
  `_refuse_release`: cancelled, and the owner is mailed. A reset that leaves a member waiting for a family's key records its day in
  `rekeyed_family_wraps`; `GET /units/{id}/member-keys/public` gives it to an owner or admin as
  `reset_on`, and web's `ShareFamilyKeyDialog` shows it. The bell row carries `reset_hold_kind`, so
  the phones' system notification names a recovery without reading `/me`.
- **Audit evidence** (`app/audit/context.py`, `app/audit/log.py`): `AuditContextMiddleware` is pure
  ASGI on the main app, so `/api/v1` runs inside it; `record_audit` reads the `ContextVar` and writes
  `ip` (verified `client_identity` only), `client` (`derive_label`, null for an unknown client, never
  a raw user-agent) and `sink_pending`, and `subject_key` on `login_failed` only
  (`audit_subject_key`, HMAC under `jwt_secret`). `_record_auth_signal` commits `login_failed` /
  `password_reset_requested` in their own short transaction; unknown address = `system` / `anonymous`.
  `AuditEntryOut` must not gain these fields, and `audit_logs` stays out of backups and archives.
  New actions are all `security` class. Rows built by hand get `sink_pending` from the column default.
- **Off-database sink** (`app/services/audit_sink.py`): settings `audit_sink_s3_*`,
  `audit_sink_object_lock_days` (400), `audit_sink_enabled` = a bucket is set. The minute
  `audit_sink_flush` cron, single flight, copies up to `MAX_BATCHES_PER_RUN` (10) of `BATCH_SIZE`
  (500) rows through `ix_audit_logs_sink_pending`, one COMPLIANCE-locked NDJSON object each, with no
  transaction open across the PUT. `_advance` clears the flags and moves `audit_sink_chain` together.
  `single_flight` (shared with detection) stores a random token and releases by compare-and-delete
  (`_RELEASE`), so an overrun cannot free a later run's lock; a run starts a batch only while
  `BATCH_SECONDS` (80) of `LOCK_SECONDS` (120) are left, on the monotonic `_clock`. At-least-once; `_FIELDS` is the closed list of what leaves. `prune_audit_log` keeps pending rows up
  to `SINK_PENDING_GRACE_DAYS` (90) past their window. Metric `audit_sink_failed`. See
  `devdocs/docs/explanation/security/operator-access.md`.
- **Detection** (`app/services/secops/audit_rules.py`, ADR-0082): the minute `secops_audit_rules` cron
  runs five rules (`_RULES`) over `ix_audit_logs_security_signal`, capped at `GROUP_CAP` (100),
  whatever `DM_SECOPS_ENABLED` says. A run stops at `RUN_BUDGET_SECONDS` (45) and the next one takes
  what is left; the job itself ends before its lock. `_alert` writes the `security_alert` row and, for two rules,
  queues the owner mail; `_notify_operator` then sends one message per rule through the secops
  webhook (the fields of `notify._payload`, plus `rule` and `count` per alert) and to `secops_alert_emails` only. The module touches no `secops_*` table, so console
  mutes, closures and caps never reach it: keep it so. `ip_stuffing` groups on
  `ratelimit.network_bucket` (IPv4 /32, IPv6 /64) in Python over at most `STUFFING_ROW_CAP` rows, so
  its `Finding.key` is that opaque bucket; keys never leave the module, and a message holds rule
  names and counts. One alert per rule and key per hour in Redis, none suppressed without it; the
  owner's `account_failures` mail has its own day-long key (`OWNER_MAIL_COOL_DOWN_SECONDS`). Metric
  `security_alert_failed`.
- **New-device hold** (`app/services/device_hold.py`): call `require_settled_device` straight after
  authentication, before any KDF, secret or state change, on a route that changes the way back in.
  Current list in `SECURITY.md`; not change-password. Hold responses are declared with
  `SECURITY_HOLD_RESPONSES`, and native clients must keep the session on 403 `security_hold`.
  `UserDevice.reactivated_at` starts the hour for a revoked row, and `POST /auth/logout` revokes the
  calling row, so a sign-out and sign-in counts as new. One `security_hold_refused` row a minute per
  actor. No `did` means no hold.
- **Sharing step-up** (`recent_auth.require_sharing_auth`, `SHARING_RESPONSES`): any route that hands
  authority outward calls it after its own 403/404 gates, before any reservation, write, mint or
  mail, with no family lock held (it raises otherwise). Mints with a preflight use
  `preflight_then_prepare(prove=)`; invitations use `_prove_sharing_then_lock`. The receipt is read,
  never spent, for 5 minutes, and binds purpose, family, access token, device and credential
  fingerprint. The passkey prompt before it binds the session instead of the access token, because
  the app may renew its token while the person answers. A new outward share MUST call it and sit
  outside `/api/v1`; on web it goes through `withSharingAuth`, and
  `web/src/lib/sharingSites.test.ts` fails on an unwrapped caller. Two
  routes gate only a widening change: `PUT /families/{fid}/sharing-policy` (`enabled` on,
  `only_hereditary` off, or a higher `max_degree`; audited `sharing_policy_update`, a
  `sharing_policy` bell to every owner) and `PATCH …/report-templates/{id}` when the template has
  an active schedule and gains a section or a window that is not strictly shorter (other people's
  schedules on it pause; only their creator may resume, else 409 `report_review_required`). Known
  ungated routes are tracked as an issue.
- **Security activity** (`app/api/users.py`): `GET /me/security-activity` → `SecurityActivityOut`,
  own rows by `actor_id` (worker rows about the login included), keyset `(created_at, id)` through
  `ix_audit_logs_actor_security`, `security_read` admission, `SECURITY_ACTIVITY_ACTIONS`, limit max
  100. The only surface that returns `ip` and `client`. A new action shown to people joins that
  tuple, `SECURITY_ACTIVITY_PREDICATE` (the partial index, so a migration) and
  `tests/fixtures/security_activity_v1.json`.
- **Share-used bell** (`security_alerts.notify_share_used`, `record_share_used`): a public read's
  `BackgroundTask` writes `Notification.kind = "share_used"` for the link's creator, after the bytes
  left, for document, collection and report content only, never `/meta`. One unread row per link
  (`uq_notifications_share_used_unread`), re-armed after 7 days. Failures count
  `share_used_bell_failed`. `/me` also carries `mfa_enrolled`, which drives `MfaPromptCard`,
  and `recovery_phrase_needed`: the families the caller owns whose recovery phrase nobody holds
  (`FamilyKey.recovery_holder_user_id` is NULL). `RecoveryPhrasePromptCard` (web Home, Android and iOS
  Today) asks for a new phrase until an owner makes one; it has no "Not now".
- **Export notice** (`security_alerts.notify_export_ordered` + `announce_export_ordered`): the four full-export handlers in `app/api/data.py` (`export_data`,
  `download_backup`, `download_archive`, `request_export`) write a user-scoped
  `security_export` bell row and queue a mail for every owner login in the export's own
  transaction (`security_mail.EXPORT_ORDERED`, fixed, no names).
  A new bulk route calls both or is named exempt in
  `tests/test_export_owner_notice.py::test_every_full_export_route_orders_the_notice`. Client
  copy twin: web `NotificationsBell.tsx` ↔ Android `ui/AuthMessages.kt` ↔ iOS
  `UI/AuthMessages.swift` (`EXPORT_ORDERED_TITLE`/`EXPORT_ORDERED_NOTICE`, inside
  `securityNoticeCopy` on both phones).
- **Sign-in step-up** (`auth.py`, `passkeys.py`, `ratelimit.py`): `AUTH_POLICIES`
  owns admission. Verified network admission precedes global admission and lookup;
  signed-in writes use validated session/user ceilings. Login, passkey and reauth failures
  share one first-failure-anchored 900-second ledger: attempts 0–4 are ordinary, then
  2/10/30-second waits at 5/10/20 failures. Refused polls never renew that window.
  There is no Redis-none bypass outside an explicit injected test policy; outages return
  retryable 503. Admission and completion each share a one-second absolute store deadline.
  The invitation routes (start, verify, accept) separate their two admission stages by
  database reads, so they spend a `StoreBudget` (`auth_store_transaction(budget=...)`)
  charged only while inside a stage: a slow read, KDF or cold SQL compile between stages
  is not store time and cannot 503 an admission that never reached the store.
  Confirmed completion precedes credential locks/mutation and session issuance.
  A signed factor jti has five misses, one-use success and a fixed expiry; malformed
  or expired proofs use local 400, pacing uses 429, never a session-ending admission error.
  Missing/cancelled reauth proofs do not count. Setup/passkey begin share five enrollment
  starts/hour. Begin never consumes a recovery code; only its hash rides the server-side
  ceremony, and completion consumes it with credential storage after rechecking the snapshot.
  Auth/credential request bodies are capped at 64 KiB before JSON parsing. WebAuthn JSON
  is capped at 64 KiB/64 members, each binary field at 16 KiB with canonical base64url.
  KDF work has two process slots and one known-family PG lease; passkey verification,
  logout and internal move-out transport use immediate two/process work admission.
  Move-out additionally holds one nonblocking source-family PG lease and checks the
  portable importer's expanded member/total limits before scan reads. No record truncation.
  Logout uses authoritative DB revocation and stays available during Redis outages.
  429 responses carry canonical retry detail and authoritative `Retry-After`; 503 carries
  typed store/capacity detail. Neither ends a session. Mobile retry/copy twins are
  Android `ui/AuthMessages.kt` / `ui/AuthRetryState.kt` ↔ iOS `UI/AuthMessages.swift` /
  `UI/AuthRetryState.swift` ↔ web `lib/authMessages.ts` / `lib/useAuthRetry.ts`.
- **Owner sign-in admission** (`auth_links.py`, `ratelimit.py`): verified inbox links/codes
  exchange only on explicit user action for one process-local nonce-bound attempt grant.
  They admit a password plus enrolled-factor attempt, never create a session themselves.
  At sign-in the grant goes with `/auth/opaque/login/start`, which claims it; the stored
  ceremony carries the admission to `/finish` (`owner_ceremony` / `resume_owner`), so
  neither step waits. The attempt is charged like any other.
  On a password-confirmed form the grant goes with the start of the password proof
  (`/auth/opaque/reauth/start`, `/auth/opaque/change-password/start`, and `/auth/strict-tno` with
  `rebind_ke1`), the step that waits; the form that carries the proof needs no admission. All
  three apps move it there. A form that also needs the passkey works with the same one grant:
  `/auth/step-up/passkey/begin` only hands out a challenge, so it does not wait. The apps ask for the
  passkey before the start, so a cancelled prompt leaves the grant unspent. A grant never
  stands in for the password: a request confirmed by a passkey alone waits, and is refused with one.
  Primary factor continuation is in the signed challenge; clients do not resend a consumed
  grant or send an unpaired nonce on factor verification. Reauth proof stays scoped to the
  current session. Web `authLinkMemory.ts` strips the new `/signin-link` fragment before
  importing the application; the landing remains outside `PublicOnly`. Native clients paste
  the separately labelled code. The same prior-mail/code evidence can request a fresh reset
  link through its protected mail lane; it never renews reset authority by itself.
  Owner evidence, failure ledgers and grants are Redis-only ephemeral authority, excluded
  from family backups/archives; no archive data keys or offline-viewer route are needed.
- **Offline vault (mobile)** — ADR-0031 and `devdocs/docs/explanation/security/devices-and-offline-data.md`; the vault rules are binding. Android
  `data/offline/` ↔ iOS `Data/Offline/` twins: AES-256-GCM per-dataset snapshot under a
  Keystore/Keychain device key (AAD `offline:<user>:<family>:<dataset>`), network-first
  reads falling back only when DossierMD could not be reached (`OfflinePolicy.isUnreachable`:
  transport failure, deadline, any 5xx, an appliance's non-JSON 401/403 — never DossierMD's
  own 4xx) with a global offline banner,
  and an encrypted FIFO queue replaying fifteen quick-logs (the five legacy ones —
  supplement intake / measurement / dose / sleep / new workout — plus food entry, meal
  preset, check-in, stand test, episode, newborn log, pregnancy log, intimacy, cycle day
  and the journal PUT) with `Idempotency-Key` — honoured server-side via
  `app/services/idempotency.py` (`idempotency_keys`, ids-only, discriminator
  `<kind>:<family hex>`; **every queue kind's receipt keeps a year-long window**
  (`QUEUE_RETENTION_DAYS`) because the queue has no expiry — a bound, not permanent
  retention, since every quick-log writes a receipt (the key rides the online call too); the phones
  stop resending a week earlier (`QUEUE_RETRY_MAX_AGE_MS`) and hold the entry for review;
  the 7-day prune cron is only for what is left over; replay answers
  `{id, idempotent_replay}` BEFORE the person or item is checked, so an entry that landed leaves
  the queue even when its person was deleted since). The vault is wiped on logout/duress/env-switch and
  holds no tokens/DEKs. If you add a quick-log write path, stamp capture-time timestamps
  into the body and route it through the repository wrappers so it queues offline; if you
  add a vaulted dataset, add it to `VaultSync` on BOTH mobile clients. The food diary's copy
  (`FoodSnapshot` on both, 30 days, whole family) carries the days it covers: read it through
  `foodHistory`, and a day outside it is a failed read, never an empty one. A supplement intake
  sent with only `taken_at` (an offline replay, a widget drain) is filed under that
  instant's day on the schedule's own basis — its `tz`'s date, or the caller's account-day date
  (`account_day`; UTC without an account zone) for a zoneless legacy schedule (a naive time is UTC; clamped to the schedule's today) — never
  the replay day (`intake_day`). The public API's log honours the same `supplement_intake` receipts but
  answers a replay with the dose itself, and 409 when the key named another item or a removed dose.
- **Form creates** — the user-facing create forms take an `Idempotency-Key` too:
  `FORM_KINDS` in `app/services/idempotency.py` (a sibling of `QUEUE_KINDS`, discriminator
  `form_endpoint` = `<kind>:<family hex>`, the ordinary 7-day window). They call `reserve`
  (before any write, after the upload is validated and sized; the malware scan runs later, in the worker) and on `Replayed` re-read the resource and answer
  with the route's full `response_model`, not the queue's `{id, idempotent_replay}`.
  A create passes `resource=<model>`, so a key whose row was deleted since creates again
  instead of answering 404; the kinds that must keep replaying, each with its reason, are in
  `tests/test_idempotency_deleted_resource.py`.
- **A replay answers only for its own person.** Both `reserve` and `reserve_idempotent` take
  `subject={Model.member_id: req.member_id}` and answer 409 when the stored row names another
  person or item; a kind that skips it says why in `tests/test_idempotency_subject.py`. An
  invitation replay also compares email and role, an upload replay its files' names and sizes.
  `/api/v1` `POST /events` rides the same path (kind `event`). Details:
  ADR-0031.
- **Session refresh** (`POST /auth/refresh`) checks revocation (account, device, session)
  before expiry, so `refresh_expired` means
  the credential is otherwise valid — the one refusal the mobile clients answer by HOLDING the
  offline vault and queue for the same user — and an expired
  token never stamps its device (`last_seen_at`/`last_ip`). A password change
  (`/auth/opaque/change-password/finish`) answers 200 with a fresh session.
  A client whose answer was lost refreshes with the `change_id` it sent and gets that session
  again for 24 h, or rules the change out (`_recover_change_locked`, ADR-0074). Two-factor changes and
  a Secret Key change take the same `change_id` (ADR-0079); recovery codes are never sent twice.
  The password-reset mail (`/auth/request-reset`) is spawned (`spawn_email`, labelled with the
  recipient), never awaited.
- **Other degraded-network rules (backend).** Break-glass keeps one pending request per
  grant by locking the grant row (`FOR UPDATE` in `app/services/breakglass.py`
  `create_request`), and the unique index `uq_break_glass_requests_pending_grant` holds the
  same rule. The assistant stream (`chat_stream`, `app/api/assistant.py`) creates a new thread
  only just before it persists an answer, so a stopped or failed stream leaves no empty
  "New conversation".
