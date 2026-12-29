# app/ — FastAPI backend (CLAUDE.md)

The backend conventions the test suite enforces, the encryption flow, and the index of the
subject guides in `app/guide/`, which hold the architecture of every domain. The `ai/` and `kms/`
sidecars are covered in the encryption section and the background-jobs and voice guides. The root
CLAUDE.md's binding rules (cross-platform parity, twins list, contract codegen,
security invariants) apply here. Client-side detail lives in the `web/`, `android/`,
`ios/`, `admin/` CLAUDE.md files — but before feature work on ANY client, read the
subject's guide first (the index is below): each one names the feature's models,
services, endpoints, and client components.

**Schema changes go through Alembic — `create_all` is gone.** On startup, when
`DM_AUTO_CREATE_SCHEMA=true` (dev) the app runs the core chain and each extension's itself
(`app/main.py:_apply_migrations`), so new tables/columns/enum values apply
automatically; a legacy create_all database (tables but no `alembic_version`) is
adopted by stamping `head`. In production `DM_AUTO_CREATE_SCHEMA=false` and the
operator runs `python -m app.cli migrate` at deploy (the core chain, then each extension's
own chain). `migrations/versions/0001_core_baseline` is the baseline: it runs the fixed
SQL in `migrations/baseline/`, the schema the pre-split chain built, without the hosted tables;
diffs build on it. **If you add a
column/enum value and forget the migration, dev startup won't reflect it** —
always generate one. (Note: Alembic doesn't autogenerate Postgres enum-value
additions; high-churn enums like `AuditAction` are stored `native_enum=False`
(varchar) so new values never need a migration.)

## Architecture: the subject guides

Each "Architecture: …" section lives in its own file in `app/guide/`. These files are NOT loaded
for you. **Before you change a subject, on any client, read its guide in full:** it names the
feature's models, services, endpoints and client components, and it holds rules that the code
alone does not show. A change that touches two subjects needs both. A note elsewhere that says
`app/CLAUDE.md` → "Architecture: X" means the row with that title.

| Section | Guide | Covers |
|---|---|---|
| Architecture: extension points | [`extensions.md`](guide/extensions.md) | `app/extensions.py`, its hooks, separately installed packages |
| Architecture: agentic / background processing | [`background-jobs.md`](guide/background-jobs.md) | `app/worker/`, `app/rag/`, the `ai/` sidecar, anything that decrypts without a request |
| Architecture: backup & export (first-class) | [`backup-export.md`](guide/backup-export.md) | `app/backup/`, `app/export/`, `restore_runner/`; every new table or field, because it must ride both |
| Architecture: units, identity & the health tree | [`units-tree.md`](guide/units-tree.md) | families, memberships, invitations, connections, links, family tree, hereditary sharing |
| Architecture: assistant conversations | [`assistant.md`](guide/assistant.md) | saved assistant threads and who may read them |
| Architecture: erasure & retention | [`erasure-retention.md`](guide/erasure-retention.md) | `app/services/erasure/`, `app/services/retention.py`, leaving, closing an account, departed logins |
| Architecture: device-sealed outward sharing | [`outward-sharing.md`](guide/outward-sharing.md) | doctor links, scheduled reports, emergency snapshots |
| Architecture: calendar & reminders | [`calendar.md`](guide/calendar.md) | events, notifications, recurrence, reminders |
| Architecture: measurements (time-series) | [`measurements.md`](guide/measurements.md) | readings, units, ranges, rollups, compaction, summaries, imports, health sync, connectors |
| Architecture: treatment cycles (chemo / biologics / infusions) | [`treatments.md`](guide/treatments.md) | `TreatmentCycle` |
| Architecture: clinical assessments (standardized questionnaires) | [`assessments.md`](guide/assessments.md) | the questionnaire engine and catalog |
| Architecture: lifestyle (social history + weight goals) | [`lifestyle.md`](guide/lifestyle.md) | `SocialHistory`, weight goals |
| Architecture: daily journal | [`journal.md`](guide/journal.md) | `JournalEntry`, mood insights |
| Architecture: sleep (nightly log + sensor corroboration) | [`sleep.md`](guide/sleep.md) | `SleepEntry`, device nights |
| Architecture: quotas & medical taxonomy | [`quotas-taxonomy.md`](guide/quotas-taxonomy.md) | seats, storage limits, code systems, condition catalog |
| Architecture: lab / test results | [`labs.md`](guide/labs.md) | panels, flags, ranges, report parsing |
| Architecture: nutrition / diet diary | [`nutrition.md`](guide/nutrition.md) | food catalog, diary, goals, meals |
| Architecture: exercise / workouts | [`exercise.md`](guide/exercise.md) | sessions, sets, routes, routines |
| Architecture: supplements (regimen + intake log) | [`regimen.md`](guide/regimen.md) | supplements AND medications, doses, schedules, supply |
| Architecture: real-time updates | [`realtime.md`](guide/realtime.md) | SSE topics, optimistic writes; every new mutation publishes one |
| Architecture: login security (devices) & offline vault | [`login-security.md`](guide/login-security.md) | devices, sessions, passkeys, app lock, offline vault |
| Architecture: email verification | [`email-verification.md`](guide/email-verification.md) | sign-up and email-change codes |
| Architecture: documents | [`documents.md`](guide/documents.md) | uploads, the malware scan gate, text extraction, DICOM, photos; every path that returns file bytes |
| Architecture: admin console & feature flags | [`admin-flags.md`](guide/admin-flags.md) | the operator realm, `KNOWN_FLAGS`; every new feature flag |
| Architecture: security operations | [`secops.md`](guide/secops.md) | detections, cases, the audit seal |
| Architecture: hosted-only features (billing, support, the signup market gate) | [`hosted-only.md`](guide/hosted-only.md) | what the core leaves to an extension |
| Architecture: voice assistant (hands-free logging) | [`voice.md`](guide/voice.md) | `voice_intent.py`, the confirm card, capture |
| Architecture: onboarding (first-run setup + per-page setup) | [`onboarding.md`](guide/onboarding.md) | `User.onboarding`, goals, first steps, setup cards |
| Architecture: health-history intake questionnaire | [`intake.md`](guide/intake.md) | intake links and submissions |
| Architecture: email in (forwarded mail → Inbox) | [`email-in.md`](guide/email-in.md) | `app/services/inbound_mail/`, the Inbox, filing |
| Architecture: record explanations | [`record-explanations.md`](guide/record-explanations.md) | `app/services/record_explanations/` |
| Architecture: hubs (DIY condition dashboards) | [`hubs.md`](guide/hubs.md) | `app/services/hubs/`, tiles, templates |
| Architecture: public developer API | [`developer-api.md`](guide/developer-api.md) | personal access tokens, `/api/v1` |
| Architecture: MCP servers (AI assistants) | [`mcp.md`](guide/mcp.md) | `app/mcp_patient/`, OAuth grants, scopes |
| Architecture: two-factor proofs and factor changes | [`two-factor.md`](guide/two-factor.md) | `app/services/factors.py`, step-up |

## Architecture: the encryption flow (the core idea)

Each family has its own keys, and the server stores them only sealed (ADR-0059, ADR-0089):

```
a member's own key, or the recovery phrase  --opens-->  the family's keys  --encrypts-->  Tier 1/2 fields
```

A request brings the keys it needs (`X-Vault-Grant`); a background job gets a short-lived ticket
sealed to the worker. The KMS master key wraps the server's own secrets and never a family key.

- **`app/security/kms.py`** — KMS interface + `LocalKMS` / `ServiceKMS`, the root
  of trust for the server's own secrets. `LocalKMS` holds the master key in process memory for the process lifetime — in the
  same process that parses uploaded PDFs/images/zips — so **production deployments run
  `DM_KMS_BACKEND=service`**: the `kms/` component holds the key and the app gets only a token
  letting it ASK for wraps/unwraps, over the deployment's PRIVATE network
  (`http://kms:8002`, no public hop). Its wrap format is byte-identical to `LocalKMS`, so switching
  needs **no re-wrap**; `validate_for_production` refuses to boot if `DM_MASTER_KEY` is still
  set alongside it. `local` is refused in prod/staging unless `DM_ALLOW_LOCAL_KMS_IN_PROD=true`.
  Remote backends override `wrap_async`/`unwrap_async` so a network round trip never blocks the
  event loop — **use the async variants at every call site**. See **`devdocs/docs/how-to/self-hosting/run-the-kms-sidecar.md`** and ADR-0032. Docker Compose also runs `service` (the key only in the `kms`
  container). The `kms/` process is where bulk-theft tripwires live, because an api
  compromise can't touch it: separate api/worker tokens (`DM_KMS_WORKER_TOKEN`), an
  alert on any request for a family's key (always refused) and one on a sweep of 2FA or Email-in
  secrets — logged as `kms.alert`, and counted for
  `GET /tripwires`, which the worker's token reads. Fair
  admission lives there too (`kms/budgets.py`: 600/family in 5,400 patient, 540 identity, 60
  probe; closed canonical AADs; inbound calls carry `owner_id`): a refusal raises
  `app.security.kms.KMSBusy`, which root/v1 map to 503 `kms_busy` + `Retry-After` and which
  workers retry within their bounds — never convert it to a failed parse/provider error, raw
  text or an incorrect-factor answer. Readiness uses `get_readiness_kms()` (the API-only
  `DM_KMS_PROBE_TOKEN`); operator bulk work waits via `app/security/kms_preparation.py`
  `OperatorPacer` with no transaction or lock held. The api and
  worker install `app/security/exec_guard.py` (`security.unexpected_exec`): if you add a new
  kind of child process, state it exactly in `is_expected` or it will raise an alert. The same hook is the **wider tripwire**
  (`security.tripwire`, record-only): a new outside service joins
  `app/security/outbound_hosts.py` (the ONE list of hosts; the outbound allowlist reads it too,
  and `tests/test_outbound_hosts.py` fails on a URL or address setting it does not know), a new
  library that builds code from text while the service runs joins `_CODE_BUILDERS`, and a fetch
  of an operator- or user-supplied address goes through `net_guard` (which calls
  `exec_guard.declare_host`), or it raises an alert.
- **`app/security/envelope.py`** — `FamilyCipher`, the per-family AES-GCM
  cipher. Holds the family's open keys; treat instances as secrets. **Crypto-agility:**
  every blob starts with its version; new writes are envelope 2.1, which also names the key's slot
  (standard or private) and epoch, so a new scheme is a localized change and never a big-bang
  re-encrypt.
- **`app/security/rotation.py`** — key-lifecycle ops. `rewrap_all` rotates the KMS
  **master key** (re-wraps every secret the server holds: `User.totp_secret`, pending `totp_pending_secret`,
  Email-in address tokens, connector credentials. Family keys are never under it;
  CLI `rewrap-master`). Stop ingress/workers first; a retry verifies/skips envelopes already under the new key.
  Retain both old/new keys after interruption, rerun with the same keys, and switch the
  configured key only after completion (TOTP/Email-in tokens commit together last).
  `rotate_tno_family_keys` changes ONE family's keys (the owner starts it in the app, under Security)
  by re-encrypting every Tier-1/2 field under the new keys via the declarative `ENCRYPTED_MODELS` registry
  (a drift test asserts every `*_ciphertext` column is covered or explicitly special-cased —
  keep it green when you add an encrypted column) and bumps `key_version`. Replaced files go through `defer_blob_delete`. Recovery-phrase reissue is `boundary.reissue_recovery_phrase`.
- **`app/security/boundary.py`** — **the only sanctioned path to plaintext.**
  `open_family_cipher(...)` is an async context manager that takes the family keys
  the request brought (or a job's ticket), writes a `key_unwrap` audit row, yields a `FamilyCipher` for a single
  unit of work, then drops the key. The row outlives a rollback: `request_session` saves it for a
  request, `RestoreGuardedSession.close` for a job. New code that needs to read/write encrypted
  data MUST go through this — never open a key bundle directly.
  Write scopes take the family advisory transaction lock (exclusive) before a refreshed key
  read; `for_write=False` takes it SHARED and cannot encrypt. Pure-read paths (GET handlers,
  their list/summary services) pass `for_write=False` so reads of one family don't serialize;
  a transaction that writes after reading must open its write scope first (no upgrade). A test
  whose GET takes the exclusive lock fails; `tests/read_locks.py` lists the few that may. Injected ciphers must belong to the same family,
  Session and root transaction. Commit/rollback/close invalidates leases immediately;
  rolled-back savepoints invalidate leases created inside them. Discover all families
  and acquire their sorted lock set before target row locks or encrypted mutations.
  Recovery/password KDFs, scanner/parser, embedding, model and vendor preparation run
  outside crypto locks. Commit coherent read audits first, then recheck revisions and
  authority under fresh locks before applying. Dispatch scan/parse/export follow-ups only
  after the owning commit, in a fresh Session.
- **`app/security/key_commitment.py`** + **`grant_context.ensure_vault_bundle_checked`** — every
  key bundle is checked against `family_keys.kc_std`/`kc_priv` before
  use: at sign-in (`get_current_user` → `check_request_grant`) and at `open_family_cipher`. Never
  read a bundle through `_resolve_raw_bundle` outside `grant_context`
  (`tests/test_vault_bundle_callers.py`); `resolve_vault_bundle_for_family` refuses an unchecked
  grant bundle (`UncheckedVaultBundleError`). The device that makes a family's keys sends both
  commitments at sign-up (`kc_std`/`kc_priv`, required on `/auth/opaque/register/finish`); the
  server computes them wherever it holds the keys (`build_tno_family_key`, rotation, restore,
  demo). Nothing records them later, and the check never writes. Without them a family's keys
  may not write (409 `vault_keys_not_recorded`, `grant_context.vault_keys_unrecorded`) and a read
  does not fold. Refusal: 403 `vault_keys_unrecognised`. A write lease records
  its epoch; a `before_commit` hook in `boundary.py` refuses the commit with 428
  `vault_key_epoch_mismatch` if the family's epoch moved (`StaleKeyEpochError`). Backups carry
  the commitments and restore checks them. See `SECURITY.md`.
- **`app/security/tiers.py`** — `Tier` enum (0 operational / 1 medical /
  2 private). Tier 2 + `MedicalRecord.exclude_from_processing` means "no agent
  may ever read this."
- **`app/security/principal.py`** — `Principal` (user vs worker). Every boundary
  access is attributed to one; this is what makes the audit log meaningful.

GCM **AAD binds ciphertext to context**: field encryption binds to table, row AND column, `record:<id>|title_ciphertext`, built
only by `app/security/field_aad.py` (`model.aad_context(column)`; ADR-0067). Moving a blob
between families, records or columns fails decryption by design — preserve this when adding
encrypted fields: name the column you are writing, never reuse one column's context for another.

## Data model orientation

- **Family** = tenant = unit of encryption (`is_personal` marks the auto-created
  personal unit). Carries optional quotas (`member_seats`, `user_seats`,
  `storage_quota_bytes`; NULL = unlimited) and `preferred_taxonomy` — see
  "Architecture: quotas & medical taxonomy". **Membership** links a login `User`
  to a Family with a `Role`.
  **FamilyMember** is a tracked person (may have no login — e.g. a child). The stored
  `is_self` **column** marks the family's *root* person; but **`FamilyMemberOut.is_self`
  and `TreeNode.is_self` are computed PER-CALLER** (`m.user_id == current.user.id`, via
  `_member_out`) — so on a shared family each co-login sees their *own* person flagged as
  "you" (avatar/initial, member-picker defaults, "(you)" labels, Android `selfMemberId`).
  Never use the stored `is_self` column to mean "the caller"; resolve by `user_id`.
  **Invitation** drives co-membership. The members list/detail (`GET /members`, `/members/{id}`) compute
  a transient `linked_unit_name` (`FamilyMemberOut`, via `_attach_link_info` —
  confirmed `MemberLink` → the other unit's name) so a person identity-linked into
  a connected unit shows a **"Linked · <unit>"** badge instead of "Managed"
  (PeoplePage/PersonPage). Confirm/remove publish `members`+`tree` (see
  `_publish_links`) so the badge updates live on both sides. A member's **profile photo** follows the same tiering as
  everything else: `has_photo`/`photo_content_type` are Tier-0 (the UI shows an
  avatar without a key); `photo_ciphertext` is Tier-1 (AES-GCM, AAD-bound to the
  member, `deferred` so it never loads on normal member queries). Served via
  `GET …/members/{id}/photo` through the crypto boundary (`app/services/
  photo.py`); the frontend `MemberAvatar` fetches the blob (Bearer auth) and,
  until a photo is uploaded, falls back to a **deterministic generated avatar** —
  the person's initials on a seeded muted gradient (`web/src/lib/avatar.ts`
  `generatedAvatar(name)` + the shared `GeneratedAvatar` SVG renderer). It's
  **seeded on the normalised display name** (not an id) so the same person looks
  identical on *every* surface — the top-right account menu (`AppShell`), people
  list, both tree views, person page, and the users list — including name-only
  contexts that don't have a member id; the identical hash/palette is mirrored in
  Android `MemberAvatar.kt` (so it matches across clients too). `MemberAvatar` /
  `GeneratedAvatar` are the one shared avatar pair — never render a
  photo/initials/placeholder circle by hand.
- **Measurement** (`app/models/measurement.py`) is the encrypted time-series —
  see "Architecture: measurements".
- **MedicalRecord** shows the tiering: Tier-0 columns (`record_type`,
  `occurred_on`, `member_id`) are plaintext/indexable; `title_ciphertext` /
  `body_ciphertext` are AES-GCM blobs.
- **FamilyKey** stores the family's public keys, key commitments and recovery copy, and
  **FamilyMemberKey** one sealed copy of the keys per member. **RecordChunk** is the assistant's index (encrypted text and vectors, ranked in memory).
  **AuditLog** is append-only; write to it via `app/audit/log.record_audit`. Every
  privileged action is recorded — user, `worker` (RAG/cron/parser/propagation), or
  `system` — including the crypto-boundary `key_unwrap`, record/document/measurement/
  lab/event/photo/sharing/connection ops, and member/relationship/unit CRUD. Read it
  via `GET /families/{id}/audit` (`app/api/audit.py`; newest-first, `limit`/`offset` +
  `action`/`actor` (`people`|`system`)/`q` (substring on action/projected resource UUID/fixed reason)/`start`/`end`
  date-range filters, user actors resolved to display names; the read itself is *not*
  audited to avoid recursion). Surfaced as a dedicated, filterable **Activity log** page
  (web `pages/AuditPage.tsx` at `/audit`, Android `AuditScreen` — both in the System nav
  group). The row list is one shared component
  (web `components/AuditLogList.tsx`). When you add a privileged action, record it — that's what
  keeps the audit complete.

## Conventions

- All DB access is async (SQLAlchemy 2.0 + asyncpg). Endpoints depend on
  `get_session` (commits on success, rolls back on error).
- Auth/authorization via `app/deps.py`, three tiers (owner > admin > member >
  viewer): `require_family_access` (any member, incl. read-only **viewer** — use on
  GETs), `require_family_member` (member+, use on every create/edit/delete of health
  data), `require_family_admin` (owner/admin, use on destructive/unit-level actions —
  person deletion, invitations, sharing policy, import, unit update, share
  revoke). Connections/links check roles inline. When you add a mutating
  endpoint, pick member or admin — never leave a write on `require_family_access`.
  **One deliberate viewer exception:** notification read/snooze POSTs stay open to
  viewers (`read_at`/`snoozed_until` are family-shared bell state, an extension of an
  existing member's property, not health data). Viewer write-blocking is mechanized by
  the exhaustive endpoint walker in `tests/test_viewer_permissions.py` — a new write
  endpoint gets coverage automatically (and the walker fails if you leave one open).
- **Site admin is a SEPARATE realm and a SEPARATE app — see "Architecture: admin
  console & feature flags".** The operator console authenticates against the
  `admin_users` table (not patient `User.is_superuser`) via `require_admin` /
  `require_admin_role`, and it ships as a standalone frontend (`admin/`), not inside
  the patient web/Android apps. `User.is_superuser` is retained only as legacy data. Never re-add an admin surface to the patient
  clients, and never gate a new admin endpoint on `is_superuser` — use the admin
  realm.
- Config is centralized in `app/config.Settings` (env prefix `DM_`); read it via
  `get_settings()`, never `os.environ` directly.
- When adding encrypted content: store ciphertext in `LargeBinary`, encrypt/
  decrypt only inside `open_family_cipher`, bind AAD to the row, and add an
  audit entry. Honor `exclude_from_processing` in any code an agent runs.
