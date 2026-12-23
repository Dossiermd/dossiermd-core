# app/ — FastAPI backend (CLAUDE.md)

Backend + ALL domain architecture for DossierMD. This file also covers the `ai/` and
`kms/` sidecars (documented inside the encryption / agentic / voice sections),
`migrations/`, and the backend conventions the test suite enforces. The root
CLAUDE.md's binding rules (cross-platform parity, twins list, contract codegen,
security invariants) apply here. Client-side detail lives in the `web/`, `android/`,
`ios/`, `admin/` CLAUDE.md files — but before feature work on ANY client, read the
relevant "Architecture:" section HERE first: each one names the feature's models,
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

## Architecture: extension points

`app/extensions.py` is how a separately installed package adds to the server (ADR-0063). The
loader imports ONLY the modules named in `DM_EXTENSIONS` (comma-separated, default empty) and
never looks for installed packages, because whatever it imports runs beside the master key. Each
named module defines `EXTENSION`, an `Extension`, built for `EXTENSION_API_VERSION`; any other
version, a name that cannot be imported and a flag key the core already has all stop start-up
(`ExtensionError`). **Bump `EXTENSION_API_VERSION` whenever an extension point changes shape.**

Extension points so far, each empty with no extension: model modules (imported at the end of
`app/models/__init__.py`), routers (`app/api/__init__.py`, before the wildcard routes), worker
functions and crons (`app/worker/main.py`, wrapped by the worker's `instrument`), a settings check
run inside `validate_for_production`, feature flags appended to `KNOWN_FLAGS`, on-demand OCR
capacity (`ocr_burst`, used by `documents.vision_read`), an `ErasureParticipant` (family-cut
effects, the two-family bridge sweep and its table names, the login sweep, and handlers for outbox
side-effect kinds), retention rules merged into `RETENTION_RULES` (a rule may carry `clock_expr`),
tables left out of the encrypted backup and the portable archive, openers for mailed-link
capabilities (`capability_openers`: purpose to opener; a purpose with none answers the uniform 404),
and whole-database restore policies merged into `recovery/registry.py` `TABLE_POLICIES`. Also: the
security-monitoring database decoy (`Decoys`: the collector, the flusher, the engine tick and the `db.decoy_credential` detector
ask `extensions.decoys()`; none means no decoy row and no decoy match. Its `table` is the only place
the decoy table is named: the DB sensors watch it and the regional backup's `pg_dump` leaves its
rows out, and the core names no decoy table, model or migration) and agent triage
(`OperatorAgent`: called when an operator's sessions are revoked, in the secops login scrub and in
the secops prune). A registry entry for a key
the core already has stops start-up. An outbox side-effect kind with no handler loaded fails and
is retried, never completed: the kind names stay in the core's `SIDE_EFFECT_KINDS`.

The API and the worker log the loaded set at start-up. An extension's top-level module may import
`app.extensions` and nothing else from `app` (it is imported while `app.models` is still loading);
everything else comes from callables that run later. Nothing under `app/` imports an extension
by name. The stand-in `tests/fixtures/sample_extension/` uses every extension point and
`tests/test_extensions.py` runs it: extend both when you add an extension point.

**The hosted edition is one more extension**, kept outside this tree. The hosted image and test
configuration name it in `DM_EXTENSIONS`; run the suite with `DM_EXTENSIONS=` (empty) for the core
alone. The source-scanning gates (`test_audit_callsites.py`, `test_form_write_inventory.py`,
`test_security_foundation_workflow.py`, `test_export_recent_auth.py`, `test_mcp_realm_guard.py`)
read every extension's sources as well as `app/`. The reviewed route policy lives once, in
`tests/snapshots/route-policy-review.json`: the types and checks are in `scripts/route_policy.py`,
the tests load the review through `scripts/generate_route_policy.py`, and none of it ships in the
server. `route-policy.json` beside it is the generated inventory: how each route is registered
(order, middleware, dependencies, direct calls, cost evidence). An extension keeps the review,
sealed baseline, debt ledger and inventory of its own routes in `route_policy_review/` in its
package, so no file under `app/` names an extension package and the core's files describe only core
routes. The reviewed limiters are in `scripts/limiter_policy.py`; an extension's own are in its
`limiter_policy` module (`limiters(settings)`, and `CAPABILITY_ADAPTERS` for the handlers it mounts
under /capabilities). Run the check with
`DM_EXTENSIONS` empty and with the hosted extension: both must pass.

**The public demo is in the hosted extension.** The core reaches it through four extension points:
`demo_enabled()` (the demo-family key check in `app/security/boundary.py`), `demo_user_resolver()`
(`POST /auth/demo-session` and `GET /instance-info`, both still declared in the core, answer "not
available" and false without it), `run_queue_ready(pool)` (start-up work once the job queue is
reachable: the demo's auto-seed) and `extension_cli_commands()` (commands added to
`python -m app.cli`). The `is_demo` column, the read-only refusal in `app/deps.py` and the demo
exclusions in core services stay.
The source-scanning security gates walk the extensions too (`tests/source_roots.py`): use
`python_sources()` in a new gate instead of globbing `app/`.
**An extension's tables must not outlive it unnoticed** (`app/services/extension_guard.py`). Each
start records in `instance_settings` (`extension_tables_v1`) the tables mapped by every loaded
extension's `model_modules`. When a recorded extension is not loaded and one of its tables still
exists, the API, the worker, the daily retention sweep and the `erase`, `erase-closed-accounts`,
`restore` and `reapply-erasures` commands refuse in production and warn elsewhere, because erasure and retention
would skip those tables and report success. `python -m app.cli purge-extension --name <module>`
(typed phrase, one `extension_purge` audit row) drops them on an instance that will not load the
extension again; it never drops a core table. Pinned by `tests/test_extension_guard.py` (one
test per entry point). An erasure side effect whose kind no loaded extension handles is never
completed: it logs an error, retries and goes stuck (`tests/test_erasure_outbox.py`).

**An extension migrates its own tables** (`app/extension_migrations.py`).
`Extension.migrations` names an Alembic script directory and a version table
`alembic_version_<suffix>`; `upgrade_extensions()` runs every loaded chain after the core's, at API
start-up (`DM_AUTO_CREATE_SCHEMA`) and in `python -m app.cli migrate`. An extension's baseline
creates its missing tables and never drops one. A change to an extension's table is a revision in
that extension's chain, not in `migrations/`.
Every deploy and CI step runs `python -m app.cli migrate`. The core chain starts at
`0001_core_baseline`, built from the core alone; there is no upgrade path from a database
made by the pre-split chain, which is dropped and recreated. Pinned by `tests/test_extension_migrations.py`.

**A moved route keeps its reviewed policy.** A route that moves into an extension moves its
review row to that extension's `route_policy_review/route-policy-review.json`. Sealed baselines
and debt ledgers are not edited for a move: list old name to new name in the extension's
`route_policy_review/route-policy-moved-handlers.json` (checked by the extension's own seal
test), then run `scripts/generate_route_policy.py --write`.

## Architecture: the encryption flow (the core idea)

Everything sensitive flows through a **two-level key hierarchy**:

```
KMS master key  --wraps-->  per-family DEK  --encrypts (AES-256-GCM)-->  Tier 1/2 fields
```

- **`app/security/kms.py`** — KMS interface + `LocalKMS` / `ServiceKMS`. The root
  of trust. `LocalKMS` holds the master key in process memory for the process lifetime — in the
  same process that parses uploaded PDFs/images/zips — so **production deployments run
  `DM_KMS_BACKEND=service`**: the `kms/` component holds the key and the app gets only a token
  letting it ASK for wraps/unwraps, over the deployment's PRIVATE network
  (`http://kms:8002`, no public hop). Its wrap format is byte-identical to `LocalKMS`, so switching
  needs **no re-wrap**; `validate_for_production` refuses to boot if `DM_MASTER_KEY` is still
  set alongside it. `local` is refused in prod/staging unless `DM_ALLOW_LOCAL_KMS_IN_PROD=true`.
  Remote backends override `wrap_async`/`unwrap_async` so a network round trip never blocks the
  event loop — **use the async variants at every call site**. See **`devdocs/docs/how-to/self-hosting/run-the-kms-sidecar.md`** and ADR-0032. Docker Compose also runs `service` (the key only in the `kms`
  container). The `kms/` process is where bulk-theft tripwires live, because an api
  compromise can't touch it: separate api/worker tokens (`DM_KMS_WORKER_TOKEN`), a
  distinct-family alert and api-only cap per window, and canary units
  (`app/services/canary.py`, CLI `create-canary`) — all logged as `kms.alert`, and counted for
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
  cipher. Holds an *unwrapped* DEK; treat instances as secrets. **Crypto-agility:**
  new writes are `version(1)||nonce||ct`; `decrypt` dual-reads (versioned first, GCM-auth
  fallback to the legacy `nonce||ct` framing), so old data reads unchanged and a future
  `version 2` scheme is a localized change — never a big-bang re-encrypt.
- **`app/security/rotation.py`** — key-lifecycle ops. `rewrap_all` rotates the KMS
  **master key** (re-wraps every family DEK + every `User.totp_secret` and pending `totp_pending_secret`; DEK/data untouched;
  CLI `rewrap-master`). Stop ingress/workers first: family rewrap commits one family at a
  time under its crypto lock; a retry verifies/skips envelopes already under the new key.
  Retain both old/new keys after interruption, rerun with the same keys, and switch the
  configured key only after completion (TOTP/Email-in tokens commit together last).
  `rotate_family_dek` rotates ONE family's **DEK** by re-encrypting
  every Tier-1/2 field under a fresh DEK via the declarative `ENCRYPTED_MODELS` registry
  (a drift test asserts every `*_ciphertext` column is covered or explicitly special-cased —
  keep it green when you add an encrypted column), mints a new recovery phrase, bumps
  `key_version` (CLI `rotate-dek`). Replaced files go through `defer_blob_delete`. Recovery-phrase reissue is `boundary.reissue_recovery_phrase`.
- **`app/security/boundary.py`** — **the only sanctioned path to plaintext.**
  `open_family_cipher(...)` is an async context manager that unwraps the family
  DEK, writes a `key_unwrap` audit row, yields a `FamilyCipher` for a single
  unit of work, then drops the key. New code that needs to read/write encrypted
  data MUST go through this — never unwrap a DEK directly.
  Write scopes take the family advisory transaction lock (exclusive) before a refreshed key
  read; `for_write=False` takes it SHARED and cannot encrypt. Pure-read paths (GET handlers,
  their list/summary services) pass `for_write=False` so reads of one family don't serialize;
  a transaction that writes after reading must open its write scope first (no upgrade). Injected ciphers must belong to the same family,
  Session and root transaction. Commit/rollback/close invalidates leases immediately;
  rolled-back savepoints invalidate leases created inside them. Discover all families
  and acquire their sorted lock set before target row locks or encrypted mutations.
  Recovery/password KDFs, scanner/parser, embedding, model and vendor preparation run
  outside crypto locks. Commit coherent read audits first, then recheck revisions and
  authority under fresh locks before applying. Dispatch scan/parse/export follow-ups only
  after the owning commit, in a fresh Session.
- **`app/security/key_commitment.py`** + **`grant_context.ensure_vault_bundle_checked`** — every
  `tno_v3` key bundle is checked against `family_keys.kc_std`/`kc_priv` before
  use: at sign-in (`get_current_user` → `check_request_grant`) and at `open_family_cipher`. Never
  read a bundle through `_resolve_raw_bundle` outside `grant_context`
  (`tests/test_vault_bundle_callers.py`); `resolve_vault_bundle_for_family` refuses an unchecked
  grant bundle (`UncheckedVaultBundleError`). The device that makes a family's keys sends both
  commitments at sign-up (`kc_std`/`kc_priv`, required on `/auth/opaque/register/finish`); the
  server computes them wherever it holds the keys (`build_tno_family_key`, rotation, restore,
  demo). Nothing records them later, and the check never writes. Without them a family's keys
  may not write (409 `vault_keys_not_recorded`, `grant_context.vault_keys_unrecorded`) and a read
  does not fold. Refusal: 403 `vault_keys_unrecognised`. A `tno_v3` write lease records
  its epoch; a `before_commit` hook in `boundary.py` refuses the commit with 428
  `vault_key_epoch_mismatch` if the family's epoch moved (`StaleKeyEpochError`). Backups carry
  the commitments and restore checks them. See `SECURITY.md`.
- **`app/security/tiers.py`** — `Tier` enum (0 operational / 1 medical /
  2 private). Tier 2 + `MedicalRecord.exclude_from_processing` means "no agent
  may ever read this."
- **`app/security/principal.py`** — `Principal` (user vs worker). Every boundary
  access is attributed to one; this is what makes the audit log meaningful.

GCM **AAD binds ciphertext to context**: KMS binds wrapped DEKs to `family:<id>`,
field encryption binds to table, row AND column, `record:<id>|title_ciphertext`, built
only by `app/security/field_aad.py` (`model.aad_context(column)`; ADR-0067). Moving a blob
between families, records or columns fails decryption by design — preserve this when adding
encrypted fields: name the column you are writing, never reuse one column's context for another.

## Architecture: agentic / background processing

The deliberate trade-off (see `SECURITY.md`): a server can't process data it
can't read, so decryption is kept **narrow, per-family, and audited** rather
than making the host blind.

- **`app/worker/main.py`** — ARQ worker: queued jobs (`reindex_family_job`,
  `propagate_record_job`, `parse_document_job`) and cron (`nightly_reindex`).
  This is where new background/agentic jobs go.
- **`app/tasks.py`** — the dispatch seam between request handlers and background
  work. Both dispatchers stage follow-up intents in the producer's transaction;
  only a successful root commit makes them eligible. The transaction owner calls
  `commit_and_run_followups` to commit and drain them: `ArqDispatcher` enqueues to
  ARQ; `InlineDispatcher` (tests, or when Redis is down) and enqueue fallbacks run
  in fresh Sessions — except a document parse: a failed ARQ wake leaves its durable
  `ai_jobs` row for `ai_queue_sweep` and never parses in the request. Every parse
  producer goes through `document_preparation.enqueue_document_parse` (one row per
  document content version, unique `dedup_key`); `/reparse` never uses the dispatcher and
  previews read stored extraction only (409 `extraction_not_ready` when there is none).
  A plain `session.commit()` does not drain follow-ups, and
  queue delays are not the commit fence. Rollback discards its scoped intents.
  Chosen at startup in `main.py` lifespan
  (graceful fallback to inline); injected via `deps.get_dispatcher`. Hereditary
  propagation goes through this — the API enqueues, the worker runs the fan-out.
  The lifespan logs the Redis DSN as `host:port/db` only (`_redis_label`), never with its
  userinfo/password, and on shutdown drains spawned mail (`drain_spawned_emails`) for up
  to `_SHUTDOWN_EMAIL_DRAIN_S` (5 s) before the loop is cancelled. The worker's `on_shutdown`
  does the same.
- **`spawn_email`** (`app/services/email.py`) — best-effort background send for mail a
  request path must not wait on (the SMTP timeout is per socket operation, so an awaited
  send held the response past the client's deadline and the retry duplicated the write).
  Call it AFTER the commit; a failure is logged with its `label` (e.g. the recipient),
  never raised. The sends live only in memory: a hard kill loses one not yet run.
- **`app/services/ai_queue.py`** — the **durable, plan-prioritised queue for AI
  work** (document parsing/OCR today). The `ai_jobs` row commits
  in the same transaction as the work it describes, so a Redis flush can't lose a
  queued parse — the ARQ job (`ai_queue_wake`) is only a wake-up, and the 5-minute
  `ai_queue_sweep` cron re-drains lost wake-ups + requeues crash-orphaned jobs.
  Claiming is `FOR UPDATE SKIP LOCKED` ordered by `(priority, created_at)`;
  priority is stamped at enqueue from the family's billing plan (premium first;
  billing disabled ⇒ same priority for all). New queued AI work should ride this
  (add a kind + `run_ai_job` dispatch), not a bare ARQ job.
- **`app/rag/indexer.py`** — canonical audited-processing example: runs as a
  `worker` principal, opens the crypto boundary, decrypts Tier-1 content, embeds
  **locally**, stores embedding next to re-encrypted chunk. Skips Tier-2.
- **`app/rag/embeddings.py`** — `Embedder` interface; default `StubEmbedder` is
  a deterministic placeholder (no model download, no network). Replace with a
  real *local* model; do not route PHI to an external API unless
  `DM_AI_EXTERNAL_ENABLED` is set (off by default = no PHI egress).

## Architecture: backup & export (first-class)

Three distinct guarantees — keep them distinct (`devdocs/docs/how-to/self-hosting/back-up-and-restore.md`):

- **`app/export/portable.py`** — *the* **portable archive** (`dossiermd.archive.v2`,
  a ZIP) for GDPR/longevity: decrypted, browsable, and re-importable. Currently
  `SCHEMA_VERSION = 6`, the only version an import accepts (ADR-0081). Contains the **offline viewer app** (`index.html` at the zip root
  + `viewer/` — see the next bullet; opens by double-click, no server, no network),
  structured `data/*.json` (one file per resource —
  members/relationships/records/measurements/metric_ranges/events/documents), the **raw
  ingested files** in original format under `documents/<person>/`, profile
  `photos/`, a FHIR bundle, and a `manifest.json` (format + schema version +
  counts). Built through the crypto boundary (audited, includes Tier-2).
  `import_portable_archive` reconstructs everything into a unit, **re-encrypting
  under that unit's key** — additive + id-remapped (ignores unknown extras), so it survives
  crypto-scheme changes. `GET /families/{id}/archive` (download) +
  `POST /families/{id}/archive/import` (multipart). This is what the **Data → "Your
  data"** page (`DataExportPage` web / `DataExportScreen` Android) and the CLI
  `archive`/`import-archive` use. Member rows carry the exact `birth_date` (import
  restores it) — the readable exporter/importer
  too. Event `treatment_cycle_id` remaps through exported treatment-cycle ids. Events also carry internal Tier-0 `exclude_from_processing`:
  canonical private-document or private-record deletion
  marks every linked event before its FK clears, in the same transaction. PAT/hub egress
  filters the marker in SQL; session calendars and the offline copy retain the events.
  The marker rides generic encrypted backup and archive/viewer shards, with no writable client control.
  `EventOut` exposes it read-only so web/Android/iOS refuse Reschedule when cloning would
  lose private-source policy; recurrence inherits it. PAT document/lab lists also filter
  in SQL before caps/decryption.
  Private journals ride only as `readable_journal_member_ids` allows for the
  principal the archive is built under (see "Architecture: daily journal"). The async
  **"Prepare archive"** job (`POST /families/{id}/exports`, `app/services/export_jobs.py`)
  is built under its REQUESTER's user principal, and `app/api/data.py` lists / downloads /
  deletes an archive job for its requester only (anyone else: 404 `export job not found`;
  deleting still needs owner/admin, so a non-admin gets the 403 role gate first);
  a job past `expires_at` 409s on download. Schema 4 adds fixed `dataset_omissions`: intake answers require current
  member+ access before query/decrypt, even for one's own person. Workers use the
  actual requester; only explicit internal operator and exact member-scoped transport
  modes bypass patient roles. Ready archive metadata binds the version-2 authorization
  snapshot to requester/family; downloads recheck it before bytes and return 409
  `export_authority_changed` if included intake is no longer readable. **Stored artifacts are ciphertext**: a finished
  archive/backup and a waiting import source are sealed under the family key with
  `ExportJob.aad_context()` by `store_artifact` and opened only by `open_artifact`
  (`load_artifact` returns the bytes as stored). File-store refs of sealed artifacts end
  `.zip.enc`; a `.zip` ref, or a `db` value starting with the ZIP magic, is a readable artifact
  from an earlier release. `rotate_family_dek` retires them rather than re-encrypting
  (`_retire_export_artifacts`: db bytes cleared, file refs left to the pruner, a running import
  left to its worker, its file queued for deletion). A failed import deletes its source; an unopenable source fails with
  `SOURCE_GONE_ERROR`; one artifact is at most `max_artifact_bytes()` (2 GiB, or just under
  1 GiB on the `db` file store). A running job touches its row every minute (`_sign_of_life`);
  the `end_stale_exports_job` cron fails one that has been silent for 15 minutes and deletes an
  import's source. Cleanup retains refs on storage failure, returns 503
  `artifact_cleanup_deferred` on explicit DELETE and lets cron retry. Completed imports
  keep their results while source cleanup retries; import sources are not downloadable.
  Backup/import jobs keep family-wide visibility; encrypted backups remain complete.
  **Archive *import* is OFF by default at launch**
  (`DM_ARCHIVE_IMPORT_ENABLED`, default false): the HTTP import endpoints
  (`POST /archive/import` **and** the async `POST /exports/import`) 404 when disabled, and all
  three clients hide the "Import an archive" UI via `UsageOut.archive_import_enabled` (a
  reversible instance gate — flip the env to re-enable everywhere). **Export/download and the
  CLI `import-archive` are unaffected** (the CLI is the operator/self-hoster restore path).
- **`app/export/viewer.py`** — the **offline archive viewer**: the app the archive ships and
  this archive's data, emitted side by side. Four parts:
  - **The bundle is a committed build artifact.** `load_viewer_assets()` reads
    `app/export/viewer_assets/` (`index.html`, `app.js`, `app.css`,
    `viewer-manifest.json`, `THIRD-PARTY-LICENSES.txt`) through `importlib.resources`, so it works from a wheel and
    **pip/CLI/pytest never need Node**. It is built from `viewer/` (`npm run build:viewer`)
    and COMMITTED; a missing or stale bundle raises a `RuntimeError` naming that command.
    `render_index_html` only substitutes the family name into `__TITLE__`.
  - **Data arrives as shards, never inlined.** A `file://` page cannot `fetch` a sibling
    file, so every dataset is written as a classic script — `viewer/data/<key>-NNN.js`
    pushing `{"rows": […]}` onto `window.__DMD_DELIVER__` (compact ASCII JSON with `</`
    and `<!--` escaped), split at a 4 MB budget, `measurements` ordered by series-then-time
    so a chart window can skip whole shards. `viewer/data/boot.js` carries the manifest,
    the viewer context, the dataset index and the previews, and is written **LAST** so a
    truncated archive fails closed. Shard rows are API-shaped COPIES (`VIEWER_DATASETS`
    declares each dataset's `*Out` schema + adapter, validated by
    `tests/test_viewer_emit.py`); `data/*.json` stays the canonical, re-importable record.
    `BOOT_PROTOCOL` versions the shape and the bundle stamps the number it was built
    against, so the two halves can never silently disagree.
  - **`viewer_context`** (`app/services/viewer_context.py`) is the requesting user's
    feature-toggle + prefs snapshot, taken at export time (at **enqueue** time for async
    `ExportJob`s, since the worker has no request to derive it from). The viewer shows a
    section iff `(flags[key] ?? true) AND key not in hidden_features`, with a control to reveal the
    rest. `None` (CLI, operator, move-out transport) means **show everything**, with the
    provenance said in the UI. Data is never dropped from the archive on account of it.
  - **DICOM previews.** Nothing offline can decode a scan, so `_collect` rasterises each
    exported slice to `viewer/previews/<doc-id>.png` in a **spawned child process holding
    no keys** (`app/export/dicom_preview.py`), recording `{path,w,h}` or the reason there
    is none. Support is per transfer syntax (JPEG-LS / JPEG 2000 / lossless-JPEG are
    declined by name — adding one means adding a decoder to the image), and the count is
    capped by `DM_ARCHIVE_DICOM_PREVIEWS_MAX`.

  **A new domain is not done until BOTH the archive drift test AND the viewer coverage
  gate pass.** The gates: `tests/test_viewer_assets.py` (**Gate A** — every `_DATA_KEYS`
  dataset and every `KNOWN_FLAGS` key is rendered, excluded with a written reason, or in
  the allowlisted `FLAGS_WITH_NO_VIEWER_SURFACE`), the `viewer-gate.yml` workflow's "Committed viewer
  dist is fresh (rebuild-and-diff)" step (**Gate B** — what makes A and C sound), and
  `web/src/lib/viewerCoverage.test.ts` (**Gate C** — the SPA's nav/hideable registries vs.
  the same manifest). Sibling: `tests/test_viewer_emit.py` holds `_DATA_KEYS ⊆
  VIEWER_DATASETS`. Full workflow in `viewer/CLAUDE.md`.
- **`app/export/exporter.py`** — older *decrypted, readable* JSON/FHIR export
  (records + members + relationships + doc metadata, no raw bytes). Audited,
  includes Tier-2. Superseded for portability by the archive above, kept for the
  simple `GET /export` JSON/FHIR feed.
- **`app/backup/archive.py`** — *encrypted, restorable* archive (ciphertext only,
  bound to this version's crypto scheme). The builder copies ciphertext as-is and
  **never opens the crypto boundary** (no plaintext exposure). Restore preserves
  family/member/record ids (field AAD is bound to `record:<id>|<column>`) and re-keys via
  `rewrap_from_recovery`. Use this for same-version disaster recovery; use the
  portable archive for cross-version migration and human-readable export.
  **Format is now `dossiermd.backup.v2`** — a **streamed ZIP** (`manifest.json` +
  raw `documents/<id>.bin` ciphertext members, built one document at a time so it
  never buffers the corpus in RAM), not the old base64-in-one-JSON. Restore
  **sniffs v1 JSON vs v2 ZIP** (PK magic) and reads either. v2 **covers ~all
  family-scoped domains** (measurements/labs/events/supplements/workouts/sleep/
  doses/assessments/nutrition/relationships/genetics/photos/collections/…), where
  v1 covered only members/records/documents; a coverage test fails when a new
  family-scoped model is neither backed up nor explicitly excluded, so DR can't
  silently fall behind feature growth again. `FamilyMember` rides without
  `user_id` and `journal_author_user_id` (login links aren't part of a family
  backup), so a restored journal is tied to no login and reads as a never-claimed
  person's — every journal ROW still rides.
  Restore permission is explicit in `app/backup/validation.py`: every covered
  model, column and FK has a pinned policy and drift gate. Normalize v1/v2 into
  detached typed rows before KDF/unwrap; reject supplied login authority,
  foreign ownership/FKs, duplicate/destination IDs and unknown fields. Only the
  documented origin/source/global-catalog reference fixups survive. Both wrappers
  and the CLI use `apply_validated_backup`: prepare KDF outside locks, acquire
  the family lock outside an owned savepoint, recheck erasure/existence/PKs,
  flush Family/FamilyKey, then apply dependency-ordered batches with delayed
  nullable FKs. Failure/cancellation removes all restore writes without ending
  the caller's root transaction. Documents flush one member at a time.
  Connector credentials are omitted on dump; admitted legacy credential bytes
  and installation actor/registration/attempt/error state are discarded.
  Every restored integration keeps its ID/AAD/history but is disabled with a
  fresh encrypted `{}` bundle. Dispatcher and provider entry points refuse it;
  an explicit reconnect supplies a new grant. Stored-file refs become DB-backed,
  explanation jobs cancel, private reminder titles repair and rollups go stale.
  Bounded input uses stdlib-only `limits.py`/`inventory.py` in `restore_runner/`;
  `runner.py` reuses the parser runner's staged `parser_runner/runtime.py` isolation controls,
  reserves ciphertext spool capacity and independently revalidates the child's
  graph before the same atomic apply. CLI admission precedes the destination
  Session and whole-restore timeout; no same-UID production fallback exists,
  except the Compose `restore-runner` (ADR-0072): `SocketRestoreRunner` speaks the
  same frames over a Unix socket to `restore_runner/sidecar.py`, a network-less,
  same-UID container whose first process serves one worker and then exits.
  `preflight_backup` streams bounded ciphertext/JSON in one refreshed snapshot;
  FS/S3 objects and DB document columns stream in chunks. Actual runtime and
  frozen/largest-corpus resource/recovery gates remain owner release evidence.
- **`app/services/family_claim.py`** — getting into a restored family (which has no logins).
  `claim-link --family` stores a hashed one-time token (24 h). `POST /family-claims/start`
  (signed in) returns the recovery wrap and an X-Wing possession challenge; the browser opens the
  family bundle with the phrase, seals and signs its own v3 wrap and proves possession
  (`dm-claim-pop-v1`, web `tnoCrypto.claimPossessionProof`). `POST /family-claims/finish` is
  re-authenticated like a family erase and, in one transaction, makes the claimant owner and
  erases the claimant's own family (refused unless they are its sole login). Web only so far
  (Android/iOS tracked as an issue).
- **`app/security/recovery.py`** — the linchpin. A one-time **recovery phrase**
  (24-word BIP39 mnemonic = 256-bit entropy; words are just a friendlier,
  checksummed encoding — no security loss vs the old base32 code) feeds an
  Argon2id KDF whose key wraps a *second* copy of each family DEK. Powers both
  account recovery and master-key-independent restore. Provisioned in
  `auth.register`; surfaced once in `RegisterResponse`. Never stored server-side
  in reversible form. **Reissuable:** `POST /units/{id}/recovery-phrase` (owner/admin
  + current-password re-auth, rate-limited) rewraps the DEK under a fresh phrase and
  invalidates the old one — `boundary.reissue_recovery_phrase`, surfaced in Settings →
  Security on both clients (shown-once, like registration). **A phrase the server
  showed to a non-owner can't reset the owner's password** (
  `FamilyKey.recovery_phrase_disclosed`, never serialized): set by
  a historical admin-run move-out (now refused; see Move-out below) and by an
  admin's reissue, cleared by an owner's reissue; `/auth/recover-account` refuses a flagged family (uniform 400,
  same per-family KDF work). **Account recovery is bound to one login** (
  `FamilyKey.recovery_holder_user_id`, Tier-0 and never
  serialized): the login shown the phrase must still be a confirmed owner. Registration,
  unit creation, graduation and self move-out name that login; admin reissue,
  historical admin-run move-out and discarded reprovisioning phrases have no holder. Departure, removal,
  closure and owner demotion clear the holder under the family transaction lock and
  email remaining owners a generic Settings → Security replacement notice after commit
  when email delivery is configured (console mail is skipped).
  Admin reissue and operator DEK rotation also clear an existing holder and notify owners;
  rotation does not assign its operator-held phrase to a patient login. Recovery and reissue
  use the same family locks, with refreshed authority and wrap reads after preliminary
  verification; negative verification never takes locks. CLI rotation/erasure/restore commands
  drain committed notices before shutdown. The migration backfills the latest user reissue
  actor, or the earliest `unit_create` actor if no reissue exists; that
  actor must still be an owner, otherwise NULL. Conflicting normalized actors at the latest
  reissue timestamp (or earliest creation timestamp) also yield NULL and require owner reissue;
  repeated rows naming the same actor remain eligible. Only when neither audit exists does
  the sole owner become the holder. This prevents ownership transfers from authorizing a phrase the
  new owner never saw, and never falls back from a departed reissuer to a superseded creator.
  SQLite downgrade rebuilds `family_keys` without the holder FK/column, preserving other schema
  and data on both migration-added and ORM-created shapes; PostgreSQL drops the column directly.
  NULL disables account recovery until an owner reissues. These controls guard account recovery
  only — the phrase still unwraps the DEK, so backup restore works; restored keys have no
  login holder until an
  owner reissues. (DEK/master-key *rotation*
  and a versioned ciphertext envelope for crypto-agility are still deferred — tracked
  as issues.)
- **`app/cli.py`** (`dossiermd`) — operator surface for `gen-key` / `export` /
  `backup` / `restore` / `archive` / `import-archive`, wrapping the same core the
  API uses.

## Architecture: units, identity & the health tree

See **`devdocs/docs/explanation/design/family-model.md`** (the
*why* — what a family is, the three ways people relate, and **why one account maps
to exactly one family**, now enforced — `apply_acceptance` rejects an existing
account trying to join a second family; co-membership is reached only by a fresh
`register-and-accept`). **A single user IS a family unit of one**
(`Family.is_personal=True`) — there is no separate solo entity; never add a
parallel code path for solo users.

**New-account policy (2026-10-03):** `/auth/register`, `/auth/register-and-accept` and
`/auth/register-and-graduate` all require `AccountAcceptanceRequest`: three strict-true
confirmations (18+, terms/privacy, explicit health-data processing) and current versions
from public `GET /auth/account-policy`. `app/services/account_acceptance.py` builds the
policy from `Settings` (`DM_ACCOUNT_*`: controller name, terms/privacy URLs and versions —
the controller defaults to "the operator of this server" and the links to none; each installation names its own) and records exact
wording, versions and server timestamps on `User`, with an ACCOUNT-level (no `family_id`)
`account_acceptance` audit event in the security retention class. Bump
the relevant version when accepted wording or linked policy text changes. The 18+ age rule
(`MINIMUM_ACCOUNT_AGE` in `app/schemas`, the only place the number lives) binds wherever a
login becomes a person: `apply_acceptance` (claim invites, both accept paths, under its
member lock), `claim_self_member`, register-and-graduate, and the invite-minting and resend
endpoints (refused there with an inviter-facing sentence). Each refusal names what was
refused (`UNDERAGE_SIGNUP_MESSAGE` / `_CLAIM_` / `_INVITE_`). A stored DOB/year that
establishes under-18 (`is_underage`) is judged on the actor's own calendar day
(`AccountAcceptanceRequest.timezone` = the signing DEVICE's zone, else `User.timezone`, else
UTC). The teen-handover nudge fires from that same age (`TEEN_HANDOVER_MIN_AGE`), judged on
the day before the UTC date so the person is of age in every zone; a nudge dated before it
is stale (deleted by the daily pass, hidden at read until then). Existing users are neither prompted nor backfilled;
managed child records, demo and operator logins are unaffected. Native apps currently
offer sign-in only; invitation links use the web creation flow. Regressions:
`tests/test_account_acceptance.py`, `tests/test_schedule.py` (handover nudge),
`AccountAcceptanceFields.test.tsx`, `RegisterPage.test.tsx`, `AcceptInvitePage.test.tsx`.

Two distinct kinds of "together":

- **Co-membership** (built): several logins on *one* unit, sharing its key.
  `Invitation` (owner/admin issues, invitee accepts by token) → `Membership`.
  Owner/admin join invitations create a viewer with `pending_role`; an owner confirms or
  declines via `POST .../memberships/{user_id}/confirm-role` or `/decline-role`. Declining
  keeps viewer access. The role PATCH follows the same gate: an admin raising
  someone to admin only records `pending_role: "admin"` for an owner to confirm, and an owner
  raising someone to admin/owner needs their email trusted (else 409 `email_unverified`).
  Only owners manage owner-role invitations (create/resend/cancel).
  Only owners change or remove another owner/admin membership; admins retain control over
  members/viewers. Patient person delete/move-out refuses another login-owned person with
  409 `person_has_login`; that person departs through their own flow. Person delete
  (`DELETE …/members/{mid}`) re-authenticates like leave, with a JSON body
  (`MemberDeleteRequest`: password, TOTP code, owner-admission pair). Role-change, removal, move-out, leave and closure last-owner guards count active
  logins not awaiting login erasure. Default closure prefers an active successor.
  Pending invitations are revoked when their inviter departs or loses the required role,
  and acceptance rechecks the surviving inviter's authority, including graduation invites.
  Membership changes, departures, pending-role resolution and invitation mutations/acceptance
  take the family crypto transaction lock before fresh authority reads and row locks. Login
  closure, leave, move-out and existing-account acceptance freeze all of the affected login's
  existing families in sorted order before serializing the login row; growth retries the transaction.
  Member/viewer joins and graduation invitations keep their existing acceptance flows.
  Confirmation requires `trusted_email(user)`; an untrusted address returns 409
  `email_unverified`, while decline stays available. Completed email changes clear every
  pending elevation, audit ids and publish to each affected family. `MembershipOut.email_status`
  shares `/me`'s verified/unverified/unchecked vocabulary.
  Waiting-role copy and owner-action gating are twins: Android `ui/PendingMembership.kt`
  ↔ iOS `UI/PendingMembership.swift`, mirrored by web `UsersPage.tsx` + `AcceptInvitePage.tsx`
  (including email-verification copy, the disabled Confirm gate and the 409 refusal), using each
  client's `roleLabel`; web's shared label helper is `web/src/lib/roles.ts`. Pinned by
  `PendingMembershipTest.kt`, `PendingMembershipTests.swift` and
  `UsersPage.test.tsx`; native row/action behavior by `UsersRemovalConfirmationTest.kt`.
  Session/family-scoped `resolvedActivePerson`: Android `ui/PersonNavigation.kt` ↔ iOS
  `App/PersonSelection.swift`; realtime mapping/application `realtimeEffects`/`applyRealtimeEffect`: Android
  `ui/AppRoot.kt` ↔ iOS `App/AppSignals.swift` (remote events never refresh person rosters).
  Production callback wiring is `applyShellRealtimeEffect` ↔ iOS
  `App/MainShell.swift` `applyMainShellRealtimeResource`, pinned by `MembershipsRealtimeTest.kt`
  and `RealtimeClientTests.swift`.
  Pending-successor `newOwnerLabel`: Android `ui/StaysChooser.kt` ↔ iOS `UI/StaysChooser.swift`
  ↔ web `components/RetentionChooser.tsx` (web inlines the label and helper copy); choosing a pending candidate makes them an owner,
  and an unverified candidate's 422 detail is shown by the close/leave dialogs.
  - **Managed vs. login members:** a `FamilyMember` with `user_id` set has their
    own login; `user_id is None` = a *managed* person (child, grandparent). An
    invite with `Invitation.member_id` lets the invitee **claim** that exact
    person on accept (sets `user_id`) — so a manually-added relative who later
    makes an account keeps all history already recorded for them. "Self" lookups
    (tree root, family-history) match `user_id == caller` (preferring `is_self`),
    so a claimed member roots their own view.
  - **Email invite flow (built):** issuing an invite emails the invitee a link
    (`{web}/accept-invite?token=…`) via a pluggable sender (`app/services/email.py`
    — `ConsoleEmailSender` default *prints* the link so it works with no SMTP;
    `DM_EMAIL_BACKEND=smtp` + `DM_SMTP_*` to send real mail; best-effort, the token
    is still returned). The mail is sent AFTER the commit (`_send_invite_email` in
    `app/api/units.py`), spawned and waited on for at most `EMAIL_WAIT_S` (3 s) — never
    smtplib's per-operation 15 s: a stalled relay held the response past the client's
    deadline and the retry minted a second invitation. The create / graduation-invite /
    resend responses say what the send did — `InvitationOut.email_delivery`: `sent` (an
    SMTP relay accepted it — never proof of receipt), `not_configured` (console backend or
    no SMTP host: nothing left the server), `failed` (the send raised); `None` on lists and
    replays, and when the relay has not answered within the wait (the send carries on in
    the background) — so no client claims an email that didn't go. A failed send logs only
    the exception class, never the address or SMTP text. A resend keeps the replaced link
    (`invitations.previous_token`, its original expiry) until the relay accepts the new mail,
    so a failed send never strands the invitee; every use still needs a pending `status`, so a
    cancel stops both. The `AcceptInvitePage` previews the
    invite via the public
    `POST /capabilities/invite/preview` (whose `family_id` identifies the family for join invites
    only, so web can recover a lost accept response; `keep_connected` flags a graduation invite
    that will send a pending connection request and person suggestion, so the page discloses
    the separate confirmations before sharing) then either
    starts inbox proof with a uniform 202 (`POST /auth/register-and-accept` or
    `/auth/register-and-graduate`). The newest code or mailed fragment link, with the
    recipient-chosen ceremony password, completes `/auth/invitations/verify` before any
    login, claim, session or handover phrase is created. A join creates no separate personal
    family. Existing accounts sign in normally, request fresh invite-bound inbox proof at
    `/invitations/accept/start`, then submit it to `/capabilities/invite/accept`; a graduation to an
    existing account requires a different invited address. Accept logic remains shared in
    `app/services/invitations.py` (`apply_acceptance`). Claiming a person (accept, claim-self) goes through
    `journal.claim_journal_for`, and minting an invite for a person whose journal a
    removed login wrote is refused up front when it would go to a different account (an
    invite back to that login's own account is the rejoin path; a graduation invite always
    goes to a new account, so it is always refused) — 409 `person_reserved` (see
    "Architecture: daily journal"). Web renders every invite result through `InviteLinkResult` (the
    copyable link + `inviteDeliveryMessage`).
  - **Move-out & graduation (built — `app/services/moveout.py` +
    `moveout_purge.py`):** the reverse of claiming — a person leaves with their
    own copy of the data instead of joining a household. `POST /families/{id}/
    members/{id}/move-out` builds a per-member portable archive, stands up a
    fresh personal family via `create_unit`, imports it re-encrypted under the
    new DEK, then detaches the old membership *last* (one transaction, atomic).
    `MoveOutRequest.retention` picks what the OLD family keeps: `full_copy`
    (default) / `placeholder` / `placeholder_hereditary` (also keeps records
    flagged hereditary); a placeholder mode purges the rest via
    `moveout_purge.py`, drift-tested against every member-scoped model.
    Self move-out hands back the new family's recovery phrase, so `MoveOutRequest` also carries
    the leave re-auth fields (`password`, `totp_code`, `preauth_nonce`, `attempt_grant`, plus the
    passkey assertion on a passkey-only account), checked by `prepare_reauth` after the person
    checks and before any archive work. `POST /units` re-authenticates the same way.
    **Graduation** is the same machinery for a *managed* person who never had a
    login: `Invitation.kind='graduation'` + `POST .../graduation-invite` →
    `POST /auth/register-and-graduate` starts independent inbox proof;
    `/auth/invitations/verify` completes it with the bound ceremony password before
    creating the login, running move-out and revealing the recovery phrase once to the
    graduate. The sender-held invitation alone authorizes none of these effects. Both optionally
    create a **pending** `UnitConnection` and person suggestion via `connection_authority.request_bridge`.
    Self move-out proposes new→old under the actual departing login; graduation proposes
    old→new under the still-authorized inviter. Neither fills the other side's responder,
    confirmed person or confirmer. The other family must accept and separately confirm the
    person before sharing. Both families are pre-locked in sorted order before final import;
    accept/confirm/revoke refresh rows and current authority under those same family locks. The per-member transport archive is built
    under `Principal.worker("moveout")` (`_TRANSPORT_PRINCIPAL`), so the person's
    private journal always travels whoever runs it; the old family's copy is then
    sealed (or released to the caregivers when it has no entries), and a person whose
    journal a different login wrote can't be moved/graduated to another account (409
    `person_reserved`; register-and-graduate then creates nothing). A login-owned person must run their own departure: owner/admin person delete or move-out
    for another login refuses with 409 `person_has_login` before staging and again under
    the final locks. Owners/admins manage only people without a login; their handover uses
    the separately proven graduation invitation. Self move-out and graduation reveal the
    new family's phrase only to that login. Legacy `FamilyKey.recovery_phrase_disclosed`
    protection remains for phrases previously disclosed by admin-run moves. Web: the
    person page's "Move to a separate family" (`MoveOutDialog`) and "Hand their record over"
    (`GraduateDialog`) sections share the 3-option `RetentionChooser`;
    `AcceptInvitePage` has the graduation accept branch; `UsersPage` badges a
    pending graduation invite "Own account"; the `moved_out` notification kind
    covers the person-becomes-managed side. Android/iOS `MoveOutDialog` and
    `ConnectionsScreen` carry the same pending-request ceremony and one-time phrase result.
  - **Erasure / leaving / account closure:** one request engine cuts access before
    returning 202 and finishes deletion asynchronously. See "Architecture: erasure &
    retention" below for the shared core, choices, restore safeguards and drift gates.
- **Connection** (built — `app/api/connections.py`, `UnitConnection`): *separate*
  units link into a graph via two-sided consent (request → accept/reject, either
  side may revoke). They do NOT share keys. At most one active connection per pair
  (partial unique index + app-level both-directions check); revoked rows stay as
  history.

**Biological tree (built — slices 3–4).** The genetic graph is over *people*
(`FamilyMember`), not units. Non-login relatives (Mother/Father/grandparents)
are ordinary `FamilyMember` rows with optional demographics (`sex`, `birth_year`,
`is_deceased`); record their conditions like anyone's, flagging `is_hereditary` +
`inheritance_pattern` (Tier-0; the condition name stays encrypted).

- `app/models/relationship.py` `MemberRelationship` — `parent`/`sibling`/`partner`
  edges within a unit (`CHILD` is just inverse of `PARENT`, never stored).
  **Shared-parentage maintenance:** creating a relationship auto-adds the implied
  parent edges so full siblings actually sit under the same parents — a new
  `sibling` edge links both to each other's parents; a new `parent` edge links
  that parent to the child's existing siblings (so adding a parent *later* still
  reaches them), but never to a recorded half-sibling or as anyone's third blood parent
  (an edge that makes linked full siblings clash, over parents or a half link, is a 422, `splits_full_siblings`).
  An import or backfill (`closure_parent_edges`) has nobody to ask, so it shares parents
  only between people RECORDED as full siblings, never because two children share a parent. Pure logic in `app/services/tree.py` `shared_parent_edges`
  (mirrors the parent→sibling inference, the other direction), applied in
  `create_relationship`, gated by `RelationshipCreate.link_shared_parents`
  (default on). The extra edges are ordinary, individually removable parent edges.
  **Half-/step-siblings:** `MemberRelationship.half` marks a
  sibling edge as half; `shared_parent_edges` excludes half edges from its
  full-sibling set, so propagation skips them *permanently* (a parent added later
  won't reach them either). Turning off the "share parents" toggle when adding a
  sibling records them as half (`AddMemberDialog`/`AddRelationshipDialog`/
  `RelationshipsCard` send `half`; the card labels them "Half-sibling"). `half`
  affects propagation/layout only — half-siblings are still degree-1 relatives in
  `compute_tree` (relatedness goes through `_adjacency`, which counts them), though the
  walk never continues from a half-sibling into their OTHER parent.
  **Adoptive/step (non-blood):** `MemberRelationship.biological` (default true) is the *opposite* of `half` — a parent/sibling edge with
  `biological=false` is shown in the tree and spans generations for layout, but is
  **excluded** from `_adjacency` (no degree-of-relatedness) and from
  `shared_parent_edges`, so no heritable variant travels it and no auto-share/nudge
  fires. The "Biological relative" toggle (default on; parent/sibling only, hidden
  for partner) on `AddMemberDialog`/`AddRelationshipDialog`/`RelationshipsCard`
  (web) and `PeopleDialogs`/`PersonScreen` (Android) sets it; non-biological edges
  read "Adopted …". `biological` (and `half`) ride export/import + the portable
  archive.
  **Write guards (`app/api/members.py`):** `POST /members` takes an optional
  `relationship` (`NewMemberRelationship`) created in the SAME transaction as the
  person (`_add_relationship`, shared with `POST /relationships`), so a failure — e.g. a
  target outside the path family, 404 — leaves no unlinked person behind. A new edge,
  explicit or implied by shared parentage, that would make someone their own ancestor
  (EVERY parent edge counts, biological or not) or make two people both BLOOD siblings and
  BLOOD ancestor and descendant is a 409 (`tree.EdgeGuard`; checked per unit only — a
  cross-unit check would reveal another family's edges) under a per-family row lock
  (`quota.lock_family`). Create and PATCH refuse impossible life dates (a future birth or
  death, death before birth) with a 422 list detail (`services/life_dates.py
  life_date_errors`); PATCH validates the MERGED values, and only when a life-date field is
  sent, so legacy rows stay editable. Web assist twin (never the guard):
  `web/src/lib/lifeDates.ts`. **Every path that writes people or edges goes through these
  two**: intake leaves an impossible birth out, both importers and disconnect-keep leave out
  what they refuse (counted as `life_dates_skipped` / `relationships_skipped`, clients:
  `importLeftOut`), and the data-quality page lists what is already stored (`problems`).
  A backup restore and a move-out copy keep stored data as it is.
- `app/models/member_link.py` `MemberLink` — cross-unit *identity* ("my Brother
  person" == "his self"), two-sided over an accepted connection. This is how two
  units' graphs merge without sharing keys.
- `app/services/tree.py` `compute_tree` — pure degree-of-relatedness over
  **consanguineous** paths only (full sibling = 1; implicit siblings from a shared
  parent). The BFS is *phased* over `(node, can_ascend)`: up to a parent only while
  ascending, sideways to an explicit full sibling, down to a child (which locks ascent
  off). A HALF sibling move — an explicit `half` edge, or an implicit sibling through
  one shared parent — is "up to the shared parent, then down": taken only while
  ascending and landing descending, so a half-sibling's other parent and their line get
  no degree (vectors in `tests/fixtures/blended_family_degrees_v1.json`, shared
  with the viewer's port). That
  "descending forbids further ascent" rule is what stops a path going down to a
  shared child and back up to a **co-parent**, so spouses/in-laws are NOT blood
  relatives — a condition in you reaches your kids/parents/siblings but not your
  spouse's lineage (your spouse's diagnosis reaches *their* blood relatives). This
  drives auto-share **and** the family-history nudge, both via
  `assemble_connected_tree`. Still approximate (a half-sibling still counts as degree 1).
  Note: `generation` (layout) is computed separately and *does* span partner edges
  to place spouses on the same row — that's display only, not relatedness.
  APIs in `app/api/members.py` (`/tree`) and `app/api/links.py`.

**Cross-unit tree & sharing (built — slices C–F).**
- `app/services/family_tree.py` — union-find collapses linked members into one
  logical person; households are loaded level by level across confirmed links over
  accepted connections, nearest first (ties by family id), with `max_units` (default
  50) a HARD load budget spent before the next level is read — `AssembledTree.truncated`
  records that a reachable household was left out; `max_degree` bounds the degree walk.
  `GET /families/{id}/tree/connected` trims its output with **`visible_logical_ids`** (the
  ONE scope rule): the root household and the households it is itself linked with
  (`direct_units`) are shown whole; farther households only as the root's blood relatives
  (degree ≤ `DEFAULT_MAX_DEGREE`, whatever `max_degree` was asked). `units` and each node's
  `representations` list direct households only — a farther family id
  never leaves the server, so a farther-only person has
  `representations: []` — edges run only between shown people, and `truncated` is set
  (clients show a partial note, never a count). Never put a hereditary or medical fact on
  a tree node. Propagation and family history walk the same tree and so share its
  50-household budget; disconnect-keep copies only `visible_logical_ids`, loads the disconnected
  household first and skips anyone the caller's tree still shows without that connection.
  A link between someone copied and someone skipped can't be stored (both ends must be in one
  family), so `ConnectionRevokeOut.relationships_not_kept` counts it, with the links the
  caller's own tree contradicts or holds in a weaker version, and every client says so (`linksNotKeptMessage`). It counts
  only links between people the caller was shown.
- **Frontend member-linking (built):** the Connections page shows a "Linked
  people" panel per accepted connection (`ConnectionLinks`): you propose one of
  your members, the other side confirms with one of theirs (`app/api/links.py`;
  `MemberLinkOut` now carries resolved `a_member_name`/`b_member_name` — Tier-0,
  so both sides display without cross-tenant member access). The combined tree is
  surfaced as a degree-grouped `ConnectedFamilyCard` (from `/tree/connected`),
  shown once ≥2 units are linked. This is the keystone that lets a connected
  family actually *appear* — and, being a confirmed link, also unblocks
  hereditary auto-share/nudges. Proposing a link creates a **`link_request`**
  `Notification` for the other unit (shown in `NotificationsBell`) that
  **deep-links to a focused review page** — `GET /connections/:connectionId`
  (`ConnectionReviewPage`), which renders just that one connection via the shared
  `ConnectionCard` with its linking panel expanded (`ConnectionLinks defaultOpen`).
  The notification resolves its `source_record_id` (the proposed `MemberLink`) to
  carry `connection_id`/`link_id` (`NotificationOut`) so the bell can target that
  page directly. Proposing also publishes realtime `links` + `notifications`
  events to both units, so the request appears live without a reload;
  confirm/remove clears it. `ConnectionCard` (row + accept/reject + links panel)
  is shared by `ConnectionsPage` and `ConnectionReviewPage` — one component, not
  duplicated. `MemberLinkOut`'s names are resolved so each side sees who's linked.
  If you need to link a relative who isn't in your tree yet, `ConnectionLinks`
  offers inline person-creation via `AddMemberDialog` (custom `trigger` +
  `onCreated`) on both the propose and confirm sides.
  **Proposer-side suggestion:** `GET /connections/{id}/candidate-members`
  (`app/api/links.py`, `LinkCandidateOut`) exposes the *other* unit's roster
  (Tier-0 only — no login/photo leak) once a connection is accepted, to an
  **owner/admin** of either side only (403 `requires owner/admin on your unit`
  otherwise — proposing and confirming need that role, so nobody else needs the
  roster), so the proposer picks *both* their person and the likely match on the
  other side. The web discloses this roster, and what linking shows, with the
  canonical `ConnectionScopeNotice` before a request is sent or accepted and before a
  link is proposed or confirmed. The UI auto-suggests by name (`bestMatchId` in `ConnectionLinks`); the choice is
  stored as `MemberLink.suggested_b_member_id` (validated to be
  in the other unit, `ON DELETE SET NULL`) and surfaced as
  `MemberLinkOut.suggested_member_id`/`_name`. It only **pre-fills** the
  confirmer's dropdown — `b_member_id` stays null until the other unit confirms,
  so two-sided consent is preserved.
- `app/models/share.py` `SharedRecord` + `app/services/sharing.py` — per-share
  **CEK**: payload encrypted under a fresh CEK; the CEK is wrapped under each
  unit's DEK via the boundary, so the recipient reads with *its own* key, never
  the owner's. Revoke nulls `cek_wrapped_recipient`. `app/api/sharing.py`.
- **Revoke-vs-keep** on disconnect: `POST /connections/{id}/revoke?mode=&revoke_shares=`
  — two INDEPENDENT choices. Send `expected_status` (the status on screen): anything else by
  then is a 409 `connection_changed` and nothing changes. A received pending request is
  declined (`/reject`), never revoked. `mode=preserve` copies the other family's people the tree
  shows into the caller's family as managed members (`remove`, the default, just
  severs). The caller's family decides how a copy's name is stored: a tno_v3 family seals it
  to its own vault key. The other family's sealed names can't be read, so those copies are
  named "Relative from {family}" (twins `keptNamesNote`); `revoke_shares=true` revokes only the records the CALLER's family shared with
  the other (`sharing.revoke_outgoing_shares`) — incoming shares stay until their owner
  revokes them. Whatever is chosen, emergency access ends in both directions
  (`breakglass.sever_emergency_access`: grants off, pending requests cancelled, released
  report links revoked). The audit reason carries counts only; the endpoint commits, then publishes (see
  "Architecture: real-time updates"). And `POST /auth/close-account {shared_data:
  revoke|keep}` (revokes only shares the closing user created).
- **Emergency (break-glass) access** (`app/api/breakglass.py` +
  `app/services/breakglass.py`): the owner family keeps standing grants under
  `/families/{fid}/break-glass-*`; the grantee works under `/connections/{cid}/break-glass`.
  Only an owner/admin of the grantee side can request, and only THEIR `GET …/break-glass`
  poll resolves a due request — releasing it mints the one-time, password-less report link;
  anyone else's poll is a pure read (`url` null; the request stays vetoable). A lost link is
  replaced by `POST /connections/{cid}/break-glass/{request_id}/reissue` (owner/admin,
  rate-limited, audited): same scope and the SAME `expires_at`, no new veto window, the
  previous link revoked; 409 once the connection, grant or link is gone or expired. Disconnect
  severs every grant between the pair; a grant whose connection is no longer accepted is FROZEN —
  `PATCH …/break-glass-grants/{id}` accepts only `active=false` (anything else → 409 "this
  connection has ended — emergency access can only be switched off"), so the ex-family's request
  history can't be fed new terms. **A released link never outgrows its grant:** a
  POST upsert or PATCH that changes sections or `include_private` revokes every live link beyond the
  new terms (`link_exceeds` → `end_links_beyond_terms`, audited `report_link_revoke`, bells deleted);
  widening or a window/expiry change leaves it alone, and a reissue whose old link goes beyond the
  current terms is `emergency_unavailable()`. `BreakGlassGrantOut.live_release` (owner view only)
  carries the live link's scope so each client's grant dialog asks first (twin `web/src/lib/breakGlass.ts`).
  `BreakGlassRequest.member_name`/`sections`/`include_private` snapshot the request
  (sections/private overwritten with what was minted at release); the grantee's history reads them.
  The services never publish — the API publishes after commit, to owner AND grantee (the other
  family only while the connection is accepted). Create/edit stay owner/admin, but the covered person's own login (member role
  or higher; viewers only list) can list, veto and delete grants and requests about themselves.
  `include_private` for a person with a login other than the caller is refused 403
  `include_private_subject_only` (rechecked under the grant row lock). The `break_glass` flag is
  enforced on the server: off, create/edit/request/poll/reissue answer 404 "feature not available",
  a due request in a family whose flag is off is cancelled, and list/veto/switch-off/delete still
  work.
- **Family history** (`GET /families/{fid}/family-history`, `app/api/history.py`):
  incoming hereditary shares with provenance, degrees counted from `root_member_id`
  (default the caller's own person; checked against the path family before any share is
  decrypted — 404 `root member not in this unit`). `relatedness_known` is true for a blood
  degree, or for a recorded relationship path in a tree NOT cut by the budget (then a null
  degree means "not a close blood relative"); false = unknown, never "unrelated".
  `occurred_on_approximate` rides new share payloads (older shares read exact) and the
  hereditary-risk items (`GET …/members/{id}/hereditary-risk` + the report).
  `GET /families/{fid}/records?is_hereditary=` narrows on the Tier-0 flag, so hereditary
  views (the pedigree) reach old or undated records past the capped page.
- **Export/import** of the tree: exporter includes relationships + hereditary
  flags; `POST /families/{id}/import` rebuilds members/relationships/records with
  id remapping (`app/export/importer.py`).

**Policy-based auto-share (built — `app/services/propagation.py`, `app/models/policy.py`):**
creating a hereditary record hands it to `dispatcher.propagate` (the worker's
`propagate_record_job`), which shares it as an ordinary audited `SharedRecord` with each
connected unit holding a blood relative of the subject within the owner unit's
`SharingPolicy.max_degree` — gated by an enabled policy (hereditary-only by default), a
record not `exclude_from_processing`, an accepted connection and a confirmed link, and skipped
for a unit already holding an active share of it. Recipients read it through the Family
history endpoint above.

`create_unit` in `app/services/units.py` is the single path for making any unit
(personal or not): Family + owner Membership + optional "self" FamilyMember +
provisioned key + one-time recovery code. Both `auth.register` and `POST /units`
go through it — keep it that way.

**UI model: one account = one family (enforced).** An account belongs to exactly
one family. `apply_acceptance` rejects an existing account joining a second family
(409, "use a separate login"); the only co-membership on-ramp is a fresh
`register-and-accept` (a new person joins the inviting family as their *only* one).
`CreateUnitDialog` and the dashboard "units" grid are gone, and `UnitSwitcher` is a
no-op (renders nothing) — one account = one family, so there is nothing to switch.
(A legacy account that somehow holds >1 family is a data anomaly to clean up, not a
case to build switching UI for.) The backend `POST /units` still exists (register uses
`create_unit`; tests/programmatic use remain) but isn't a product surface. A "unit"
*is* a family; prefer "family" in user-facing copy. See `devdocs/docs/explanation/design/family-model.md`
for why the caregiver/custody/record-keeping cases don't need multi-family.

Key endpoints: `GET /me` (user + units), `POST /units`, `GET /units`,
`POST /units/{id}/invitations`, `POST /invitations/accept`.

## Architecture: assistant conversations

`app/models/assistant.py`, `app/services/assistant_threads.py`, `app/api/assistant.py`. Conversations use the existing `created_by` author and family DEK;
family membership or ownership never grants another author's history. The shared
`lock_assistant_access`/`load_author_thread`/`list_author_threads` checks refresh current
authority and verify complete, currently processing-eligible subject/source dependencies
before titles, history, model work or tokens can leave. A viewer may read their own
eligible history; writes and unavailable history return generic 404 rather than ending
the session. One exception: the author may still delete a conversation that is no longer
readable because a cited source was deleted or made private (204). Null authors
and incomplete legacy provenance are never adopted.

`AssistantThreadSubject` and `AssistantThreadSource` contain operational ids only, with
no clinical labels or ciphertext. Dependency sets accumulate across turns; whole-family
context records every eligible person, not just a nullable selected member or citation.
Evidence deliberately has no source/member FK that could discard it before cleanup.
`erase_person_threads` runs before source/person deletion and removes affected parents
and all incomplete family history, including whole-family conversations. All child
evidence and messages cascade with explicit thread/family deletion. A keep-everything
departure retains the conversation; dependencies and completeness have no age-based TTL.

Threads, messages and both dependency tables are explicitly excluded from encrypted
backups, JSON/FHIR exports, portable archives and the viewer; originals and authorized
journals keep their existing export paths.
No conversation archive dataset exists.

## Architecture: erasure & retention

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
  receipt and DEK rotation with the key destruction) and DISABLES `inbound_addresses`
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
  a cut's successor check takes `users FOR UPDATE` under the advisory lock, so member and
  relationship creates take the family lock before `reserve()` (as documents do).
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
  accepts `shared_families: [{family_id, stays, new_owner_user_id?}]`.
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
  owner's login is live or merely deactivated, and in a `tno_v3` family only for a member with a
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
  fence at open and at each heartbeat only (never per forwarded hint), closes each check's
  session before waiting and ends a live stream with ONE `event: recovery` frame. Operators:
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

## Architecture: device-sealed outward sharing

ADR-0061 (Accepted); security summary in `SECURITY.md` → "Device-sealed
outward sharing". In a `tno_v3` family a recipient carries no vault grant, so doctor links,
document/collection links, scheduled runs and emergency snapshots are assembled during a member's
grant-carrying request, SEALED ON THE DEVICE, and stored as ciphertext. Server-custody families
keep live links (`require_sealing_family` → 409 `sealing_not_available`); the legacy one-shot mint
in a `tno_v3` family answers 409 `sealed_mint_required`.

- **Models** (`app/models/outward.py`): `OutwardBlob` (state
  reserved → ready → released/deleted, 10-minute lease, `flags`, `as_of`, `include_private`,
  `owner_id` = link/run/grant; bytes in the DB column or offloaded at `outward/{family}/{id}.dmos`),
  `OutwardSource` (the Tier-0 manifest: `SourceRef`s, one row per measurement SERIES, the
  `empty_manifest` marker, the subject), `ReportScheduleRun`, `EmergencySnapshot`. New columns:
  `sealing`/`blob_id`/`auth_salt`/`auth_verifier`/`activated_at` on both link tables;
  `sealing`/`kdf_salt`/`auth_verifier`/`wrapped_schedule_key`/`not_prepared_since` on
  `report_schedules`; `key_epoch`/`epoch_released`/`wrapped_emergency_key` on
  `break_glass_grants` (plus `sealed_approval`) (whose existing `wrapped_share_a`/`wrapped_share_b` now hold the v4/v5
  shares; `wrapped_vault_bundle` stays for server custody only). All four tables are excluded from backup and the
  portable archive with written reasons; erasure retires them in `cancel_subject_report_egress`.
- **Services:** `app/security/outward_seal.py` (the `DMOS` v1 envelope, password KDF, CEK with the
  flags byte in `info`, the family-key wraps, emergency shares; the server uses only
  `parse_header` and `verify_auth`, the rest is reference + fixture generator
  `scripts/gen_outward_sharing_vectors.py`); `app/services/outward_manifest.py` (`collect_manifest`
  contextvar that `assemble_report` fills); `app/services/outward.py` (reserve, upload checks,
  `manifest_eligible` view-time check, `retire_*` + `sweep_outward` cron `outward_sweep`,
  `pending_work`, `sealed_auth_gate`); `report_schedule.prepared_run`/`_record_not_prepared` (never
  mail an unprepared run; notify, retry 72 h, skip); `breakglass.apply_emergency_keys`,
  `_release_sealed`, `_move_snapshot_to_release` (MOVE, never copy), `reissue_sealed_release`.
  Hooks: `private_egress.retire_source_egress`, the lab/supplement delete paths
  (`retire_sealed_for_sources`) and measurement edits/deletes (`retire_sealed_for_series`).
- **Endpoints** (`app/api/outward.py`, under `/families/{fid}`): `members/{mid}/report-links/prepare`,
  `documents/{id}/share-links/prepare`, `collections/{id}/share-links/prepare`,
  `PUT outward-blobs/{blob_id}`, `report-links/{id}/activate`, `share-links/{id}/activate`
  (`SealedLinkActivate`: auth salt + verifier only, NO email fields), `GET outward/pending`,
  `report-schedules/{sid}/runs/prepare` + `…/runs/{run_id}/activate`,
  `breakglass/grants/{gid}/snapshot/prepare` + `…/snapshot/activate`. Elsewhere: schedule
  PATCH takes `sealed_keys` (`app/api/reports.py`; create refuses them, since their AAD binds the
  schedule id, so a sealed schedule is created password-required); grant create/PATCH take
  `emergency_keys`;
  `GET /families/{fid}/break-glass-contacts/{cid}/key` (`app/api/breakglass.py`). **Approval:**
  `EmergencyKeys.approval` (required, b64u, ≤ 1,024 bytes, same slot as the emergency
  key) is the device-sealed record of the settings a person approved (AAD
  `dm-outward-eapproval-v1|{family_id}|{grant_id}`; JSON `{"v":1,"seq":N,…}`;
  `seal_approval`/`approval_json` are the reference). The server stores it in `sealed_approval` with the epoch, never opens it, clears it
  in `clear_emergency_keys` and the recovery registry, and returns it as
  `BreakGlassGrantOut.sealed_approval` to the owner family only (`_grant_out(owner_side=False)`
  for the grantee's list). `BreakGlassGrantOut.can_set_keys` is true only when the CALLER is the
  grant's creator (never names the creator; false on the grantee side), so clients offer Review
  only to the login that may send keys. Devices check a grant against it (twin `checkEmergencyApproval`) and
  show `safety_code` before making keys; fixture blocks `safety_code`/`approval`. Release returns
  `EmergencyReleaseOut`. Public: `POST /capabilities/report/sealed` and `/capabilities/document/sealed`
  (`app/api/capabilities.py`; `x-share-auth`; octet-stream, attachment, no-store); the meta routes
  add `sealed`/`as_of`/`kdf`/`needs_link_key`. Prepare = mint authority minus step-up for
  runs/snapshots; snapshots are owner/admin, a private grant's only its creator. A prepare grant
  carrying `DK_Private` is 400 `grant_scope_too_wide` unless it is a private snapshot. Hub-scoped
  sealed links are 409 `sealed_hub_unavailable`.
- **Clients:** web `lib/outwardSeal.ts` (crypto twin), `lib/outwardSharing.ts` (copy twin),
  `lib/outwardFlows.ts`, `lib/outwardOpen.ts`, `lib/outwardKdf.ts` + `workers/outwardKdfWorker.ts`,
  `lib/useOutwardRefresh.ts`; Android `security/OutwardSeal.kt`, `data/OutwardShares.kt`,
  `ui/OutwardSharing.kt` (pending work from `MainViewModel.refreshOutwardPending` and the reminder
  worker); iOS `Security/OutwardSeal.swift`, `Security/OutwardScope.swift`, `Data/OutwardShares.swift`,
  `UI/OutwardSharing.swift` (foreground only). One fixture: `tests/fixtures/outward_sharing_v1.json`.
  Tests: `tests/test_outward_{seal,links,schedules,emergency,migration}.py`,
  `tests/test_tno_outward_reports.py`.

## Architecture: calendar & reminders

`app/models/schedule.py` (`CalendarEvent`, `Notification`), `app/services/
schedule.py`, `app/api/schedule.py`. Events are appointments/tests/vaccinations
with Tier-0 scheduling fields (date, type, status, recurrence) and Tier-1
encrypted title/notes/location. **Event outcomes**: `EventStatus` is `scheduled`
→ `completed` (attended) / `cancelled` / `missed` (no-show). `resolve_event`
(`app/services/schedule.py`) sets the outcome and — for a recurring event —
spawns the next occurrence **regardless of outcome** (a missed/cancelled
occurrence still rolls the series forward). `POST …/events/{id}/resolve
{status, scheduled_for}` is the one endpoint; `scheduled_for` is required and names the
occurrence the person answered for. `missed` is a native-enum value.
**Resolve under a lost response:** a resolve takes the row with `lock_event`
(`SELECT … FOR UPDATE` + `populate_existing`, so the lock re-reads the row the request
already loaded). A living reminder is one row that moves on, so only the named date decides:
on its current open date it logs and rolls; on a date of its recurrence it has already left
(`recurs_from`, at most `LATE_RESOLVE_DAYS` back and not before the row was created) a "taken" logs that day's dose unless the
day's doses are already recorded, and nothing rolls.
The dose records which occurrence it answered (`supplement_intakes.reminder_event_id` +
`reminder_on`, unique together in a family; no foreign key, because a schedule edit re-creates the events),
so a repeat without a key can neither log twice nor touch the next occurrence. Editing the
reminder back onto a logged date is a new dose and detaches the old one. Any other date, and
any date but its own for an appointment, is a 409 with nothing stored. The two columns ride
the backup; the portable archive leaves them out, because an import re-creates the reminders.
The endpoint takes an `Idempotency-Key` (form kind `event_resolve`): a replay answers 200 with
the current `EventOut`, and a key replayed on a DIFFERENT living reminder or a
still-scheduled event is a 409 ("Idempotency-Key reused for another event"); a one-off
series' retry still answers with the spawned next occurrence.
**Recurrence** is a fixed interval (every N days/weeks/months/years) with optional
**specific weekdays** (`recurrence_weekdays`, CSV of Mon=0..Sun=6, weekly only),
and an **end condition** — `recurrence_until` (stop date) and/or `recurrence_count`
(occurrences remaining, decremented as the series rolls forward). `next_occurrence_date`
computes the next date (weekday-aware); resolving a recurring event spawns it
(re-encrypting content under the new row's AAD) unless an end condition is hit.
The living self-log roll and tick prefilter use that same next-date/end-condition
calculation; rolling decrements the remaining count. Automatic exhaustion leaves the
final occurrence scheduled and the tick skips it for roll work. Explicitly resolving
the final occurrence records its outcome under the row lock; later resolves return
that row without another intake. The bell and next-due hide every resolved event's reminder;
the tick structurally expires those notifications. Reopening re-arms generation only when
no reminder notification remains, so reopening before expiry reuses the existing row.
Calendar PATCH, email-in update and treatment sync share `update_reminder_timing`: a changed
date, time, timezone or lead time deletes the old reminders and re-arms generation; unchanged
timing preserves them. Callers hold family → event → notification locks and publish
`notifications` after commit when a row was deleted. Treatment anchors skip linked resolved
dates (completed/cancelled/missed), and their remaining count excludes those dates.
Rolls preserve an exact event-recurrence candidate; explicit reopening excludes its own
history row. Both use `next_unresolved_infusion`, counting only unresolved dates within
the recurrence count cap and the stored series end. Delaying an infusion shifts that end
by the delay while retaining the unresolved count; earlier moves never extend it. A real
course schedule change re-derives the series from the course grid. A move whose shifted
dates cannot retain the unresolved count is refused atomically with 409.
Counting takes at most `MAX_RECURRENCE_COUNT` (the existing 1,000 bound) plus resolved
dates plus one steps; larger totals return no count, leaving the end date in control.
The timing helper also applies the requested status, so reopening with a move retires
the old reminder and re-arms once; an unchanged reopen reuses a surviving reminder.
The tick takes PATCH's family transaction lock before roll/generate event-row locks and
expiry selection/delete. Contended families retry after the uncontended ones, joining the
lock queue with a three-second local timeout. A timeout rolls back, increments
`reminder_lock_timeouts` and logs a warning before retrying on the next tick.
The `AddEventDialog` "Repeat & details" section
builds it (interval+unit, weekday chips, Ends never/on-date/after-N). **Reminders**: a `Notification`
is generated once an event enters its `reminder_days_before` window by the `tick_reminders`
ARQ cron (every 5 minutes; it also rolls self-log reminders forward, expires stale rows and
pushes a `notifications` real-time event). `GET /notifications` is a **pure read** — generating
there took write locks on a hot read path and once drained the connection pool. It **drops acknowledged
notifications 24h after they're read** (`read_at < now-24h` filtered out; unread reminders
stay until the event resolves or a self-log day passes) so the bell self-clears without
manual dismissal. **Snooze:**
`POST /notifications/{id}/snooze?minutes=` sets `Notification.snoozed_until`; the list
hides a notification until that time, then it re-surfaces (snooze action in the web bell +
Android notifications). **Timed delivery:**
`CalendarEvent.timezone` (Tier-0 IANA zone) makes the event's `scheduled_time` a wall-clock time in
that zone. It is a supplement schedule's `tz`, a forwarded invitation's zone, or what the client
sent with the time: every form sends the account zone for a new time and an existing event's own
zone on edit and reschedule (`eventTimezone`), `EventOut` returns it, and an unknown zone is a 422.
Clients never convert the time; `eventTimeLabel` adds "Tokyo time" when the zone is not the
account's. An event without a zone keeps the day-granular path exactly (the UTC day). For a timezone event "today" is its zone's date
(`dose_schedule.local_today`): it rolls forward when `scheduled_for` is before that LOCAL today,
it is generated when `scheduled_for − reminder_days_before` ≤ local today, and a same-day timed
reminder gets **`Notification.due_at`** (Tier-0, `ix_notifications_due_at`) = the slot's instant in
the zone as UTC (DST-safe). The read path gates on it: `list_notifications` hides a row until
`due_at <= now` and judges "a past day" by the event's local date, and stale expiry gives a
`due_at` row a one-day grace, so a 21:00 Los Angeles dose survives UTC midnight. A zone tzdata no
longer knows degrades to legacy delivery instead of raising (one bad row must not stall the tick
for every family). The tick runs at one `now`, keeps idle families free (the roll pre-filter
reads the distinct zones in play and bounds each at its own local date), and afterwards publishes
`notifications` for every family whose reminder fell due in the last 6 minutes
(`families_with_newly_due_reminders`), so a hidden 08:00 dose appears at ~08:00 on open clients.
The same publish covers `supply_low`/`supply_out` refill alerts (also `due_at`-gated, see "supplements"),
so an overnight alert appears at 09:00 on open clients.
**`EventOut.reminder_due_at` / `reminder_due_on`** come from the same resolver (`reminder_due`): the
clock time on the day itself, else local midnight (untimed, or days before), in the event's zone,
else the account's, else the client's `viewer_tz`, else UTC; null once the event is resolved. The
clients' Reminders pages bucket and sort by it and never work a due time out themselves.
**`GET /families/{id}/notifications/next-due`** → `NextDueOut {next_due_at}`: the earliest
`due_at > now` among reminders and refill alerts the bell would show once due (same user scoping,
snooze and inactive/satisfied/deceased and non-null unknown/unavailable questionnaire filters — both
endpoints share `_surfacing_reminders` and `_surfacing_supply_alerts`; key-less assessment reminders
keep their legacy behaviour; no cipher opened). **Android** arms a one-shot poll just after it once every
reminder poll finishes
(`notify/ReminderWake.kt` `nextWakeDelayMs`: at most 24 h ahead, +30 s slack, counted from the
answer's own `Date` header so a phone clock that runs ahead can't lose it; `Reminders.pollAfter`,
unique work `reminder-next-due`) with the periodic poll's CONNECTED constraint — deliberately not
Wi-Fi-gated, the reminder poll's medical-safety exemption. iOS has no background poll (so no
wake; tracked as an issue). For a **supplement**
reminder, `NotificationOut` carries `supplement_id` so the client shows the exact
regimen/dose and offers "taken as prescribed" or "taken (adjust)" — the latter logs
an intake with an overridden `dose` (Tier-1 `SupplementIntake.dose_ciphertext`) and/or `taken_at`. A **`sleep`** event type
powers a recurring "log your sleep" reminder created from the Sleep page (reuses the
generic events/recurrence infra; tapping it opens the sleep logger). Notifications
store no sensitive text; the client composes the message from the decrypted event.
**`Notification.kind`** is
`reminder` (an event; `event_id` set) or **`family_history`** — a gentle "consider
discussing with your doctor" nudge sent to a **first-degree** relative in a
connected unit when a hereditary condition is logged (`source_record_id` references
the trigger, for dedup; no condition text is stored). The nudge is generated inside
`propagate_record` (so it runs on the same async seam as auto-share, before the
share-policy gate — awareness isn't gated by the sender's sharing choice), gated by
accepted connection + confirmed link + degree==1 + the **recipient's**
`SharingPolicy.receive_history_alerts` opt-out (default on, toggle in Settings →
Automatic family sharing). It stays generic; if the record was also auto-shared the
client shows specifics via the Family History page (`shared` flag). Note: under the
ARQ worker, propagation (and thus the nudge) is deferred a few seconds. Frontend:
`SchedulePage`
(agenda grouped Overdue/Upcoming/**Past** — Past = completed/cancelled/missed,
each row badged; rows open the detail dialog) + `NotificationsBell` in the header
(unread badge, live via SSE). The **dashboard home** shows a `CalendarWidget` —
a month grid of **everyone's** events (one query, `listEvents` with no member
filter; per-member colour dots), and clicking any event opens the reusable
`EventDetailDialog` (full details + mark-done / cancel / missed / delete / jump to
the person). For a **past, still-scheduled** event the dialog prompts "what
happened?" (Attended / Cancelled / Missed) and offers inline **reschedule** (clones
the event to a future date) and a link to the person to add a follow-up record /
reading / document.
Cells overflowing 3 events show "+N more" → a day list.
**Past reminders are hidden by default** — when the per-unit `Family.hide_past_reminders`
setting is on (default true; on `UsageOut`, PATCHed via `/units/{id}`,
toggled in **Settings → Calendar**), the widget skips drawing past occurrences of the
recurring **reminder** types (`measurement`/`supplement`) so daily nudges don't paint
every elapsed day; one-off past appointments/tests stay as history. **Android has parity:**
a month grid (`ui/CalendarMonth.kt` — a Kotlin port of `occurrencesInRange` + `MonthGrid`
in `CalendarScreen`) and the Settings → Calendar `hide_past_reminders` toggle applying the
same filter.

## Architecture: measurements (time-series)

`app/models/measurement.py` (`Measurement`, `MetricType`), `app/services/
measurement.py`, `app/api/measurement.py`. Per-person readings over time (weight,
height, BP, glucose, …). Tier-0: `metric_type` + `unit` + `measured_at` (so a
series can be ordered/filtered without a key). **Tier-1: the value(s)** — encrypted
as JSON `{value, value2}` under the family DEK (`value2` = diastolic for blood
pressure); decrypted through the audited boundary so the client charts them
(`MeasurementChart`, dependency-free SVG). `MetricType` is stored
`native_enum=False` (varchar) so new metrics never need a migration. **Reminders
reuse the calendar** and are **decoupled from logging (same living-schedule model as
supplements)**: a "take this measurement" reminder is a recurring `CalendarEvent`
with `event_type=measurement` + a `metric_type` (and the `day` recurrence unit for
daily). Logging a reading **never** completes/advances the reminder; instead a
measurement reminder's per-day doneness is computed from the readings
(`satisfied_measurement_days` — any reading of that metric for that member on the
day, cut in the reminder's own `timezone`, else the UTC day), `list_notifications` suppresses it once satisfied (or past), and the recurring
row rolls itself forward via `app.services.schedule.advance_due_reminders`
(`SELF_LOG_REMINDER_TYPES` = measurement + supplement + sleep + cycle + assessment +
checkin + journal, plus a custom reminder: an `other` event with `is_reminder`; ask
`is_reminder_event` / `reminder_event_sql`) from the cron + lazy gen. The "log your sleep" reminder (`event_type=sleep`)
is decoupled the same way
(`satisfied_sleep_days` — a sleep entry whose `night_of` == the reminder day).
Completing a measurement reminder from the calendar (`_resolve`) just rolls the row
forward (no reading is logged — readings need a value; use the notification's "log a
reading" deep-link). Shared roll-forward/advance live in `services/schedule.py`
(`roll_reminder_forward`, `advance_due_reminders`); the satisfied-day helpers are
per-domain (`satisfied_measurement_days`, `satisfied_supplement_days`). BMI is derived client-side from latest
weight+height (`computeBmi`) but can also be logged directly. Frontend:
`MeasurementsCard` on the person page (metric picker + chart + recent list +
`AddMeasurementDialog`); `AddEventDialog` gains a metric selector + daily repeat.

**Charts scale + interpret (built).** `GET /measurements` takes `start`/`end`/`limit`/
`offset`/`max_points`/`custom_metric` (the last narrows `metric_type=other` to one custom series —
see "Sparse series" below); `max_points` **min/max-decimates** each metric series after decryption
(values are Tier-1) so years of dense data (CGM) don't ship in full — clients request
`max_points=1000`. **Decimation emits BOTH extremes of every bucket** (`_minmax_decimate`),
never one representative point: it replaced LTTB, which chose one point per bucket by triangle
area and — despite its docstring — gave no guarantee the bucket's extreme survived (measured on
noisy series it dropped the global maximum outright; `tests/test_measurement_downsample.py`
pins the replacement). A paired series (blood pressure) keeps each bucket's `value2` extremes too, in the
same budget. Whole readings are emitted, so `value2` stays paired with its own
systolic and per-reading id/unit/provenance stay truthful. Note `max_points` bounds the
PAYLOAD, not the server's work — the window is read and decrypted in full before decimation,
which is why wide charts should use the rollup grains below instead
(ADR-0023 and `devdocs/docs/explanation/design/measurements.md`; the binding contract: hourly + daily buckets carrying
each bucket's EXACT min/max, the coverage envelope that stops a client rendering an unbuilt
cache, and the list of statistics — time-in-range, histograms, order statistics, time-of-day
bars — that may NEVER be computed from a bucket). **The endpoint DEFAULTS to the last 90 days** when `start`, `end` and
`limit` are all absent (an explicit `start` far in the past = the all-time escape hatch), so
an unbounded call never decrypts a decade of CGM; the per-row decrypt loop runs off the event
loop via `asyncio.to_thread`, and `offset` gives server-side pagination (bounded `le=1_000_000_000`
on the internal AND `/api/v1` routes — v1 calls the internal function directly, so its own `Query`
must carry the bound — so an absurd value is a 422, not an overflow 500 once `offset + limit`
reaches SQL `LIMIT`; `MeasurementUpdate.unit` is `max_length=20` like create, since the column is
`String(20)`). The shared chart
(`web/src/components/MeasurementChart.tsx` ↔ Android `PersonScreen.kt` `MeasurementChart` ↔ iOS
`UI/MeasurementChart.swift`) has **preset windows (7D/14D/30D/90D/1Y/All) + custom range**, a
**reference band** (built-in `metricNormalRange`, or explicit `refLow`/`refHigh` for lab analyte
ranges) + optional **target** line, and a **trend insight** (newer-half vs older-half mean).
Android uses one pointer to scrub the nearest visible point continuously and two pointers to
pinch-zoom; web and iOS temporarily retain drag-to-select-a-span zoom (web also has mouse hover
and iOS tap inspection). The gesture parity gap is tracked as an issue.
`showControls=false` where a parent owns its own window selector (Sleep). **The visible window
now drives a server-side refetch** (so 7D/30D presets show that window's dense data, not a
slice of one all-time downsample): the parent owns a controlled range and refetches with
`start`/`end` per selection — web `rangeFetchBounds` (`web/src/lib/timeRange.ts`) ↔ Android
`TimeRangeSel` (`ui/TimeRange.kt`) ↔ iOS `UI/TimeRange.swift` — rather than the `onRangeChange`
callback (the parent, not the chart, knows the preset→date mapping incl. "All"→`1900-01-01`). Most other time-series list endpoints are
bounded the same way: `events`/`sleep-entries`/
`doses` default to a 366-day lookback (events keep all future), `notifications` to 30 days,
and `workout-sessions`/`records`/`assessments`/`lab-panels`/`supplement-intakes` take a
`limit`; clients pass explicit windows for lifetime views (PR boards fetch all-time).

**Measurement chunk compaction (built — ADR-0026).**
Device/health_app readings older than a watermark (`DM_MEASUREMENT_COMPACT_AFTER_DAYS`, default
30 — beyond the connectors' 2-day incremental overlap; a full-lookback pull dedups against chunks
too — LibreView via `open_chunk_reading_keys`, direct OAuth connectors via the source-scoped
`connector_ingest.persist_pulled_samples`, `/measurements/batch` `overwrite` via
`overwrite_chunk_readings` — so neither re-inserts a packed reading, unless the packed day can't be
read: that day is never rewritten, and what a phone, LibreView or cloud sync brings is stored as rows
beside it (if the day ever becomes readable, the row wins over a packed reading of the same source, unit and instant); a non-overwrite batch item
still doesn't dedup, against rows or chunks) are packed by a nightly cron
(`compact_measurements`, 03:30, gated in-body on `DM_MEASUREMENT_COMPACTION = off|shadow|on`,
default off in code, `on` in the hosted deployment and `.env.example`) into one immutable **`MeasurementChunk`** per (member, metric, custom_metric, unit,
source, source_id, UTC day): a delta-encoded, zstd-compressed, encrypted document
(`app/services/measurement_codec.py`; AAD `measurement_chunk:<id>`; Tier-0 = identity + window +
`count`, NEVER value aggregates) — ~50-100× less storage and ~100× fewer GCM ops for wearable/CGM
history. The packed rows are then deleted; recent data always stays as editable rows.
**One shared reader** (`read_series` in `app/services/measurement.py`) merges rows + exploded
chunks for `GET /measurements`, the trigger engine, and the physician report (the latter two
inject their already-open cipher — one unwrap preserved); on an exact-timestamp collision the
ROW wins, the same dedup rule rollup maintenance applies (`_refresh_rollups`/`backfill_rollups`
are chunk-aware — the rollup always equals the merged view; a day with a reading that can't be
read is never summed without it: the write goes ahead, the day's buckets are dropped and the
family's cache is marked stale, while the rebuild still stops there). Exploded readings carry
**synthetic resolvable ids** (chunk-id prefix + sample index): `PATCH`/`DELETE
/measurements/{id}` fall back to chunk rewrite (delete = new chunk without the sample; edit =
extract to an ordinary row), so per-reading affordances and GDPR erasure keep working with
**zero client changes and zero contract changes**. Scope rules (binding): only device/health_app
sources pack; noted rows, mirrors (`origin_id`), primaries with live mirrors, demo families, and
groups < 24 readings never pack. The compactor (`app/services/measurement_compaction.py`)
verifies every chunk in memory before commit, takes the per-family advisory crypto lock that
`rotate_family_dek` also takes (`app/security/locks.py` — never interleave chunking with DEK
rotation), and opens a fresh lease for each group, committing that group's `key_unwrap` audit
through an independent Session BEFORE decrypting (shadow mode rolls every group back but keeps
the audit trail). Chunks are **primary data**: in `BACKUP_TABLES` (ciphertext
verbatim, ids preserved), in `ENCRYPTED_MODELS` (DEK rotation), and the portable archive
**explodes them into plain readings** (import recreates rows; the compactor re-packs). Bulk
`DELETE /measurements?source=` deletes matching chunks too. When adding a new raw-row reader
over measurements, go through `read_series` or it silently misses compacted history.
(`read_series` also backs `GET /api/v1/measurements/latest` — the Home Assistant
plugin's polling primitive; see `integrations/CLAUDE.md` — and its session twin
`GET /families/{id}/measurements/latest`, the web tiles' headline read, which carries its own
closed per-family budget `measurements.latest.family` rather than cost debt.)

**The 90-day index names series without reading them in full** (`GET /families/{id}/measurements/index?member_id=`,
`app/services/measurement_index.py`; web `measurementIndexQuery`). The Measurements page, the person card and the
tiles share it. A window of at most 1,000 readings comes back whole (`complete`). A larger one comes back as the
first and newest nine readings of every series, the newest in each unit, and every weight, height, waist or hip
reading left out of calculations, so the picker, the latest figures, the person card's list and the body
composition come out as they would from the whole window. Every weight, height, waist and hip reading, and on
`tno_v3` every custom one, is still opened, because only opening a reading tells whether it needs review or which
name it carries. A new use of the index must be added to `_part_of` first: `tests/test_measurement_index.py`
compares it with the full read. Both phones use it too: the Measurements screen for a window inside the 90 days,
and the person page through `personReadings` (Android `ui/TileSeries.kt` ↔ iOS `UI/TileSeries.swift`), with day
buckets for the lines of a dense series and the raw read only when the buckets cannot draw. Offline, the saved
measurements answer as a complete index.

**Window summaries are computed SERVER-SIDE (`GET .../measurements/summary`).** A client may
not derive a statistic from the series it was handed to plot: `max_points` min/max-decimation
keeps both extremes of each bucket and throws the middle away, so CV taken from a 90-day CGM
payload read **25.3% against a true 16.5%** and "readings" reported the payload size (999) rather
than the window's 8,640 — and because the error scales with how hard decimation bites, widening
14D→90D made glycaemic variability appear to worsen when nothing had changed
`app/services/measurement_summary.py` therefore aggregates
once, over every reading, inside the same boundary open that already decrypts the window:
mean/min/max/median/IQR, **both** spreads (`sd` sample + `sd_population` — the consensus %CV is
defined against the latter), a histogram, by-hour/by-weekday breakdowns cut in the caller's `tz`,
optional time-in-range `bands` (integrated BETWEEN consecutive readings, never interpolated across
a gap over `TIR_MAX_GAP_SECONDS` = 30 min), and an optional **AGP day-overlay `profile`**
(`agp_slots=N`: every day collapsed onto one 24-hour axis as a p5/p25/p50/p75/p95 envelope, slots
cut in the caller's timezone, **empty slots omitted rather than interpolated** so a gap reads as a
gap). A paired metric's second value (`value2`, `PairedSummary`) carries its own `histogram`,
`by_hour` and `by_weekday` (same `hist_bins` and `tz`, over the readings that HAVE a `value2`, so
its histogram sums to `value2.n`), so a BP panel never reduces a decimated payload for its
diastolic charts; `bands`/`profile` are deliberately not paired (time-weighted TIR and AGP mean
nothing for spot BP readings). The same rule as the rollup contract applies one level up: reading-level statistics may come
neither from a bucket nor from a `max_points` response. Siblings on the same router:
`GET /measurement-bounds` (the plausibility table the clients validate against — hard bounds
reject, soft bounds only flag) and `GET .../measurements/outliers` (readings outside their metric's
*soft* band, honouring a personal `MetricRange` override). Clients: web `MetricAnalyticsPanel` /
`GlucoseAnalyticsCard` / `AgpChart`; Android computes the equivalent on-device from the raw
readings it already holds (`ui/Analytics.kt`, `ui/GlucoseAnalytics.kt`, `ui/AgpChart.kt`) — see the
root CLAUDE.md twins list. Android and iOS call the summary only on the Measurements screen, for a
raw (≤14-day) window over exactly the chart fetch's start/end, and read only `n` (a
`SeriesSummaryOut(metric_type, custom_metric, n)` subset DTO): the chart's true reading count
("n = 3948 (showing 950)") and the panel's header/tier/"Readings". The person card, hubs and the
coverage-fallback path make no summary call (tracked as an issue).

**Dedicated Measurements page + per-person reference ranges (built).** A standalone
**Measurements** page/screen (web `pages/MeasurementsPage.tsx` + nav; Android
`ui/MeasurementsScreen.kt` + `Dest.Measurements`; iOS `Screens/MeasurementsScreen.swift`) is the one place to pick a person +
metric, chart the series (shared chart with the 7D/…/Custom selector), and edit the
metric's reference band inline; the person-page `MeasurementsCard` is a compact summary
that deep-links here (`/measurements?member=&metric=` / `measurements/{memberId}`). The
band a chart shades is the **person's own range** (user-owned ranges, 2026-11-05): `MetricRange`
(`app/models/metric_range.py`, **Tier-0** — thresholds aren't PHI) stores one
`{low, high, target}` per `(member, metric_type, custom_metric)`. A reading is judged ONLY against a range
the person set or accepted — a stored bound IS the acceptance (audited `metric_range_set`), so there is no
extra column. `resolve_measurement_policy` returns `resolved_range` with PERSONAL components only (label
`Personal target`, else `No reference`: no verdict, shaded band, range share or hub `in_range`), and a
separate `suggested_range` (condition-based, else the general adult reference) that is NEVER judged
against: it only pre-fills the editor / the **Choose a range** offer and is nulled for reports, non-app
hub modes and the archive (a condition-based suggestion would disclose a condition). A within/normal
verdict needs BOTH edges personal (one edge reports only high/low; a paired BP verdict needs both pairs).
The built-in numbers (`_GENERAL`, client `metricNormalRange`) survive only as that suggestion and the
editor's offline fallback; DELETE removes the row (and the star), "Remove my range" PUTs null bounds for a
favourite. Fixed-limit judgements (BP staging, urgency, glucose consensus bands) are
NOT gated yet — an open decision (tracked as an issue); the lab panic
thresholds were removed 2026-11-13. **The log dialog offers the range** (2026-11-13): while the person has no
personal bound for the series being logged (and it is not a per-day total), the capture line reads "No range
set yet" with **Choose a range**, opening the canonical `EditRangeDialog` pre-filled from the delivered
`suggested_range`; it never gates Save, is disabled while the reading saves, and is not shown when the policy
is unavailable (offline/failed) or in compact review rows (`offersRangeChoice` twin: web `lib/ranges.ts` ↔
Android `ui/Ranges.kt` ↔ iOS `UI/Metrics.swift`). `GET/PUT/DELETE
.../metric-ranges` (`app/api/measurement.py`, realtime resource `metric-ranges`,
audited `metric_range_set`/`_delete`). The row also carries the diastolic band
(`value2_low`/`value2_high`), and **PUT REPLACES it** — a body that omits `value2_*` clears a stored
diastolic band — so every client's editor sends the diastolic pair for blood pressure (Android/iOS
since 2026-09-27; an inverted band is a 422 and an inline error). Pinned by
`tests/test_metric_range.py`. The override→default resolution + the shared
`EditRangeDialog` live in one place per client (web `lib/schedule.ts` `effectiveRange`/
`findRangeOverride` + `components/EditRangeDialog.tsx`; Android `ui/Metrics.kt`
`effectiveRange`/`metricNormalRange` + `MeasurementsScreen.kt` `EditRangeDialog`; iOS
`UI/Metrics.swift` + `Screens/MeasurementsScreen.swift` `EditRangeDialog`) and are
reused by both the page and the person-page card. The page's range row captions the band " · your range" (all clients; there is no default to be "custom" against) for a
personal target — an unset metric reads "none set" with a **Choose a range** button (writers only) that
opens the editor pre-filled from `suggested_range`; the editor offers **Use suggested range** (fills only the
sides the person has not set, keeps `target`) and **Remove my range**. A stored override carries the `unit` it
was entered in; `effectiveRange` **auto-converts** it into the unit the series is currently
shown in (and `EditRangeDialog` prefills converted, saving in the current unit), so a glucose
band saved in mmol/L still reads right if readings switch to mg/dL — via the
`convertMetricValue` twin (`web/src/lib/units.ts` ↔ `ui/Metrics.kt`; glucose/temperature/
mass/length, unknown units pass through unchanged). Defaults are already unit-aware in
`metricNormalRange`, so only overrides need conversion.

**At-a-glance sparklines (built).** `MeasurementSparklines` (web `components/MeasurementSparklines.tsx`
↔ Android `ui/MeasurementsScreen.kt` `MeasurementSparklines` ↔ iOS `Screens/MeasurementsScreen.swift`
`MeasurementSparklines`) shows a tile per metric for the **5
most recently-updated series** — latest value + a mini sparkline (a tile with fewer than 2 values
shows a text line instead — see "Sparse series" below). Shown above the person-page
`MeasurementsCard` (tiles link to the detailed Measurements page) and atop the Measurements page/screen
(tiles switch the active metric in place via an `onPick` callback). The full measurements section + chart
stay; the snapshot is an overview. **Web reads a dense person's tiles without decrypting their window**
(`web/src/lib/tileSeries.ts`): day buckets draw the line and `GET .../measurements/latest` supplies the
headline, since a bucket has no reading identity, timestamp or systolic/diastolic pair. A daily total's
headline comes from the one-day policy summary's `daily_totals.total` (the account day, never a UTC bucket):
it reads "—" until that lands and says the total is unavailable if it fails, while a raw tile keeps its own
sum only when no summary answers. A window holding at most
`RAW_PROMOTE_MAX_READINGS`, a custom series on two scales (which `/measurements/daily` splits into ordinary
rows) and a failed read take the shared index, which holds a sparse window whole. Only a dense window whose
buckets cannot draw (an unbuilt, rebuilding or truncated cache, or mixed units) keeps the raw 90-day read. A dense tile's line is therefore
one daily mean per day. On both phones the person page, and Android's Me page, draw the same way from `personReadings`;
iOS's Measurements screen reads its tiles' lines apart from the chart, by the same rule. iOS's Me page still reads raw, because its readiness card needs every reading (tracked
as an issue).

**Per-metric analytics panel (built).** Below the chart on the Measurements page each metric shows an
analytics panel: **blood_glucose** renders the richer `GlucoseAnalyticsCard` (Time-in-Range/eA1c); every
other **preset** gets a bespoke insight block (blood_pressure → paired avg + ACC/AHA category +
"Below 130/80", the stage-1 share of readings with BOTH values, both adults' cut-points: someone known
to be under 18 (at death for the deceased) gets the average alone. The server summary withholds them
(`is_known_minor`: `bp_below_stage1` null, no stage verdict, only the person's own range judges;
twin `isKnownMinor` in the viewer and both phone apps), so web, shared reports and the AI connector
follow it, and the phones pass `minor` to `metricInsightTiles`;
heart_rate → resting/peak/% in 60–100; weight → net change + lowest; bmi → category (adult cut-points, so only for an adult or an unknown age —
a known child under 18 — aged at death for the deceased — gets `BMI_CHILD_NOTE` pointing to Growth instead, here and on the body-composition
tile; `bmiCategory(bmi, ageYears)` twin in `web/src/lib/analytics.ts` ↔ Android `ui/Analytics.kt` ↔ iOS
`UI/Analytics.swift`); temperature →
feverish-reading count; oxygen_saturation → lowest + #below-95; respiratory_rate → % in 12–20); **custom**
metrics (and presets without a block) get generic stats + reference-range adherence. **Panel layout is
progressive-disclosure (all three clients, kept in lockstep; tiered by how many readings the window holds —
see "Sparse series" below):** it **leads with the plain-language insight**
(category / % in range / TTR), then a few **key figures** (latest/avg/range + a **semantically-toned recent-trend
pill** via the `metricGoodDirection`/`trendTone` twin — a rise in steps/HRV is sage-good, a rise in resting HR
ochre-concerning, a direction-neutral metric steel-informational; the chart-header trend pill uses the same
tone), then the **time-in-range bar** always visible; the **raw statistics** (median/**middle-50% (IQR)**/**spread
(SD)**/**consistency (CV)**/readings — plainer labels with hover/`title` explanations) collapse under a **"More
statistics"** disclosure, and the **value-distribution histogram** + **time-of-day/weekday pattern bars** +
population-percentile block collapse under **"Distribution & patterns"** (web `Disclosure` ↔ Android
`ExpandSection`, collapsed by default). Charts carry axis labels + a text alternative (histogram/pattern bars set
`role="img"`/`contentDescription`). Shared math is a twin: web `lib/analytics.ts` +
`components/MetricAnalyticsPanel.tsx` ↔ Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` (`analyzeSeries`,
`seriesValues`, `histogram`/`histogramBins`, `rangeDistribution`, `bpCategory`, `bmiCategory`,
`analyticsTier`/`analyticsTierCount`/`sparseStatsHint`) wired in `MeasurementsScreen`. **Blood
pressure is a pair:** paired key figures (Latest "120/80 mmHg" from one reading;
on web the Average/Range and the insight's Average BP + Category come from the server summary when
there is one), a range bar judged on both bands with a caption, six titled systolic/diastolic
distribution and pattern charts (web reads the diastolic ones from `summary.value2`), " (systolic)" on the "More
statistics" labels; web hides the paired shares when the payload is decimated. Panel props gain
`low2`/`high2` (the diastolic band) and, on mobile, `readingCount`. A generic panel (not BP,
cumulative, bucketed or sparse) notes when extreme readings pull the average (C4 fences), and the
shared chart offers "Focus on usual readings" on raw non-cumulative charts — see the root
CLAUDE.md twins.

**Chart gap-breaking + cumulative snapshot (built).** The line chart (`MeasurementChart` web ↔ Android
`PersonScreen.kt` ↔ iOS `UI/MeasurementChart.swift`) **breaks the line across long gaps** (threshold = max(2h,
4× the typical inter-reading gap)) so a watch taken off overnight doesn't draw a misleading straight jump
between clusters — dots still render. `MeasurementSparklines` (all three clients) is **cumulative-aware**:
for steps/distance/calories the tile headline + sparkline use **daily totals** (matching the chart's daily
bars), not the last partial reading.

**One source per day (ADR-0076).** The phone's merged total and a cloud wearable's report the same day,
so every sum of a cumulative day goes through `day_total_sources.counted_in_day_total` (twins in the root
CLAUDE.md list): the summary's `daily_totals`, rollup buckets (chosen per UTC day before the hours are
cut, so hour totals add up to the day), hub tiles, triggers, the doctor report's rows, the archive's
buckets and the viewer. A bucket whose readings were all left out has `total: null` while its count and
extremes stay.

**Sparse series (built 2026-09-26).** One mood reading logged 32 days ago rendered as a broken
dashboard: a "Latest" headline over an empty 14-day plot, a lone dot in a ±12-hour void at 30D,
"hourly mean · n = 1 hour" at 90D, and "Range 4–4 · Spread ±0 · Consistency 0%". Everything below is on
web, Android and iOS and is derived from data the clients already
fetch, plus one additive filter. The constants are twins — `SPARSE_READINGS = 5` and
`RAW_PROMOTE_MAX_READINGS = 1000` in `rollup.ts` ↔ `Rollup.kt` ↔ `Rollup.swift`:
- **`custom_metric` filter.** `GET /measurements` and `GET /measurements/summary` take an optional
  `custom_metric` (Tier-0, filtered in SQL through `read_series`). Every custom series shares
  `metric_type=other`, so without it a denser sibling (hydration logs several a day) crowded a mood reading
  out of "the newest 50", an exact total was unknowable, and a promoted `other:*` window decrypted every
  custom reading the person ever logged. Clients pass it whenever the active series is `other:<name>`;
  `/api/v1` passes `custom_metric=None` explicitly (it calls the internal endpoint function directly, so every
  param must be passed). Pinned by `tests/test_measurement_custom_filter.py`.
- **Auto-fit** (`autoFitPreset`, `timeRange.ts` ↔ `TimeRange.kt` ↔ `TimeRange.swift`). The window becomes the
  narrowest of 14D/30D/90D/1Y/All, at or above the platform's own default (`floor`: web `"14d"`,
  Android/iOS `"90d"`), that holds the series' newest reading. A preset holds it only if the reading is at
  least one day inside its edge, because the fetch floor is a local date the server reads in its own zone.
  It fits ONCE per (person, series) scope, and only after that scope's newest-reading source has answered
  (web: the 90-day index and the probe; Android/iOS: the member-wide fetch and the probe — until the
  member-wide fetch lands the active series is only the `"weight"` placeholder). A newer reading in the same
  scope (e.g. one logged from the nudge) never re-fits or snaps the window back. The newest reading comes
  from ONE all-time probe per series — `GET /measurements?member_id&metric_type[&custom_metric]&limit=50`,
  no start/end (limit-only reads all-time; the 50 is web `RECENT_LIMIT` in `MeasurementsPage` ↔ Android
  `SERIES_PROBE_LIMIT` ↔ iOS `seriesProbeLimit`) — keyed on member + series (plus the refresh tick), never
  on the window, or auto-fit loops. Web's newest is the later of the index's and the probe's. A pick (a
  chip, a custom range, the empty-window button, the glucose card's range control) is visit-scoped: it
  stops auto-fit for the rest of the visit and survives metric changes. On a person change web keeps the
  window, while Android (`remember(memberId)`) and iOS (`onChange(of: memberId)`) reset it to 90D — and
  after a pick that next person is not auto-fitted either. setRange runs only when the preset changes.
- **Empty window.** Shown only when the newest reading PREDATES the CHOSEN window's own fetch floor (it
  lies outside the window) — never because a coverage-fallback clamp emptied the fetch, where the reading
  may sit inside the chosen window and "no readings in the last year" would be false. A newest reading
  AFTER a custom range's end proves nothing (older readings can still sit inside the range), so it
  doesn't count. The gate is a twin: Android `ui/TimeRange.kt` ↔ iOS `UI/TimeRange.swift`
  `newestPredatesWindow` (web inlines it as `emptyWindow` in `MeasurementsPage`). The plot reads
  "No {series} readings {`windowPhrase`} · latest {reading} on {date}" with a
  `showWindowLabel(autoFitPreset(latest))` button that sets that window (mobile hides the button when
  that preset is already the window). The nudge still shows under this line — the total is about the
  series, not the window.
- **Sparse → raw promotion.** After a USABLE bucket fetch (coverage gate passed, no mixed units, and NOT
  `coverage.truncated` — a truncated response didn't count the whole window), a window
  whose buckets hold 1…`RAW_PROMOTE_MAX_READINGS` readings (`shouldPromoteToRaw`) is re-fetched raw and
  reported as `grain = "raw"`. It is decided in the SAME load as the bucket fetch that counted it (a
  separate load reads the previous window's count and can fire a decade-wide raw fetch for a dense series).
  The raw fetch starts at the bucket fetch's clamped start with NO `end` for presets/All (an end DATE is read
  as midnight and drops today); a custom range keeps its own bounds — what was counted is what is fetched.
  The page's analytics (raw query AND, on web, the summary) then use exactly that window instead of
  `RAW_ANALYTICS_DAYS`, and the "Analytics cover the last 30 days" note is suppressed. The coverage
  fallback, its clamp and "Show anyway" are unchanged. Why this is safe: a promoted window holds at
  most 1000 readings, the raw fetch's `max_points`, so it is never decimated.
- **Sparse chart domain.** The chart takes an optional `domain`: the window the series fetcher ACTUALLY
  fetched, `{ startMs: number | null, endMs }` — never the selected range, because in a coverage fallback the
  data is a bounded raw window while the range says 1Y/All. It is
  passed only to a RAW-grain chart: a few buckets can hold thousands of readings (after promotion a
  bucketed chart always holds > 1000), so they are not sparse. Live apps pass `startMs: null` for All (the
  chart then starts at the first reading, not at a clamp years earlier). Below `SPARSE_READINGS` points the
  x-window is `[min(startMs ?? first, first), max(endMs, last)]` — the `min` because a fetch floor is a local
  DATE, so a reading from the morning of the first day can precede a precise `startMs`, and cutting it
  would re-create the one-reading "No readings in this range" bug — then a zero span widens to ±½ day and
  the plot is padded 3 % each side. The x-axis dates and the text alternative name the UNPADDED window;
  only the plot is padded. Zoom still wins; a caller that passes no domain (Sleep, Labs, Nutrition,
  Exercise, Assessments, …) keeps its data-extent x-axis. Regimen-lane detail (`DOT_MAX_DAYS`) is decided
  from the widened window. With a domain, Android/iOS draw one reading as a dot instead of "Add another
  reading to see a trend." The pure window maths is a twin — Android `ui/PersonScreen.kt`
  `chartWindow`/`ChartWindow` ↔ iOS `UI/MeasurementChart.swift` `chartWindow`/`ChartWindow` (web inlines it
  in `MeasurementChart.tsx`'s `view` memo), pinned by `SparseSeriesTest.kt` ↔ `SparseSeriesTests.swift`. A
  unitless custom series now gets a Y-axis title (`seriesLabel`) — it had none, against the binding
  axis-label rule. A sparse chart also **marks every reading** with the marker the `discrete` mode draws,
  not only the newest: one to four markers ARE the data, and a bare line through three readings with
  only the newest marked reads as a trajectory. The connector width and the area fill still follow
  `discrete` alone, and a dense chart keeps its latest-only marker. Twin: Android `PersonScreen.kt` ↔ iOS
  `MeasurementChart.swift` `appliesSparseDomain(count, domain)` (the condition `chartWindow` spans the
  domain on) + `markEveryReading(discrete, sparse)`; web inlines them as `sparse`/`markEvery` (plus a
  `grain === "raw"` check the mobile callers make by passing the domain only to a raw-grain chart), and a
  web `discrete` chart (Assessments) now draws exactly one marker per reading — it used to stack a second
  titled one on the newest. iOS has no `discrete` mode, so it passes `false`.
- **Withheld below `SPARSE_READINGS` points:** the 7-day moving-average switch AND its `trendLine` prop (a
  persisted "on" would otherwise still draw it), and the chart-header trend pill on the web page and
  person card (it showed at 4 while the panel said patterns start at 5). On Android and iOS the trend
  caption lives INSIDE the shared chart (`trendInsight` in `PersonScreen.kt` ↔ `trendInsightValues` in
  `MeasurementChart.swift`), so the ≥ 5 gate applies to every caller: Labs, Exercise, Assessments and the
  rest lose that caption at exactly 4 points even though they pass no domain. The web chart's
  accessible-direction text ("steady" / "trending up/down") likewise needs 5 points on every caller.
  The analytics twins' own `< 4` trend guard is unchanged.
- **Person-page card.** Web `MeasurementsCard` is today-anchored, so it auto-fits too (floor 14D, from its
  own 90-day index) and passes its fetched `domain`. The Android and iOS cards (`MeasurementsBody` in
  `PersonScreen.kt` / `PersonSections.swift`) are uncontrolled charts whose presets anchor on the latest
  reading and clamp to the first, so they never open empty; they get no domain, so one reading there
  still reads "Add another reading to see a trend." (tracked as an issue).
- **Analytics tiers** (`analyticsTier`/`analyticsTierCount`/`sparseStatsHint`). n = the summary's `n` when
  given, else the raw count — DAYS for a cumulative metric. `hidden` (n < 2): the panel renders nothing and
  the page renders no analytics column at all (no stray disclaimer or window note). `sparse` (2 ≤ n < 5):
  header count, insight block, key figures and the `sparseStatsHint` line; the trend pill, time-in-range
  bar, "More statistics" and "Distribution & patterns" are hidden, and the insight block keeps its
  categories, counts, extremes and ratios but drops every percentage-of-readings share — BP "Below
  130/80" (was "Readings in normal" / mobile "In normal" until 2026-09-27), heart-rate "In 60–100 bpm", respiratory "In 12–20 /min", INR TTR +
  "Interpolated over" (a Rosendaal interpolation across 2–4 readings; "Latest INR" stays) and the generic
  "Within range" — because "100% · Within range" of three readings is the claim the hidden time-in-range
  bar avoids; a block left with nothing renders nothing. Twin: web `MetricAnalyticsPanel` `Insights`
  (`sparse` prop) ↔ Android `ui/Analytics.kt` ↔ iOS `UI/Analytics.swift` `metricInsightTiles`, pinned by
  `MetricAnalyticsPanel.test.tsx` ↔ `SparseSeriesTest.kt` ↔ `SparseSeriesTests.swift`. `full`: unchanged. A
  bucketed panel is never tiered, and the glucose card has no tier. The clinician report (`ReportView` —
  share link, print, PDF) passes `sparseHint={false}`: the tiers apply there too, but "appear once there
  are 5 readings in this window" means nothing in a report.
- **Single-reading tile.** A sparkline tile with fewer than 2 values shows a muted
  `1 reading · {short date}` — or `Latest · {short date}` when the tile's data holds more than one reading
  (one day of step readings folds to one value; a sparkline-days preference can leave fewer than 2) — and
  no trend row. The count is the series' readings in the tile's data, never `values.length`; a
  reference-band status still shows. The date is the newest reading's, in the account's format and timezone. This lives in
  `MeasurementSparklines`, NOT the `Sparkline` primitive — the Home briefing and the digest use that. The
  line is a twin: Android `ui/MeasurementsScreen.kt` `singleReadingTileLine` ↔ iOS
  `Screens/MeasurementsScreen.swift` `singleReadingTileLine` (web inlines it in `MeasurementSparklines`);
  mobile formats the date with `fmtDay` (`DateFormat.kt` ↔ `DateFormat.swift`, the full date format).
- **Nudge.** Below the chart (and under the empty-window line), whenever `sparseNudge(total)` is non-null:
  "1 reading so far · log another to start a trend" /
  "{n} readings so far · statistics and patterns appear at 5". `total` is passed only when known EXACTLY
  (the all-time probe returned fewer than its 50-row limit) and only from a LIVE response — a vault-served
  one ignores `limit` and holds 90 days, so mobile skips it (and promotion) while offline. The whole line is
  write-gated (web `WriteGate`, Android `editable`, iOS its equivalent); its `+ Log {series}` button opens
  the add dialog pre-set to the series (web: `defaultMetric="other"` + the RAW custom name, never the
  humanised label, with `key={activeKey}` because the dialog's state is initial-only). Not on the person
  card, not in the viewer.
- **`isCumulativeMetric`** (`schedule.ts` ↔ `Metrics.kt` ↔ `Metrics.swift`): a bare `energy` is a
  self-rated score (the check-in writes 0–10), not a tally — only `(active|total|basal|resting) energy` and
  `energy burned|expended` sum as kilocalories.
- **Viewer** (read-only): the shared chart + panel carry the tiers and the sparse domain; it promotes by the
  same predicate over the window's day buckets, passes the domain to a raw-grain chart only (as live), and
  its domain is the UNCLAMPED preset window anchored on the
  series' last reading (the archive, never the wall clock, is its "now"; All starts at the series' first
  UTC day, `seriesDomain` in `viewer/src/data/series.ts`). That is safe offline because the archive is
  complete on disk, so an empty stretch really is empty. Until every shard of a promoted window has
  arrived (`rangeDelivered`) it keeps drawing the day buckets it counted, as web's fetcher keeps its
  bucket points while the promoted raw read is in flight. No auto-fit, no nudge, no empty-window line.

**Extended analytics (built).** The Measurements analytics also show **time-of-day** + **day-of-week**
pattern bars (`partOfDayAverages`/`dayOfWeekAverages`), an optional **7-day moving-average overlay** on the
chart (`trendLine` prop + a toggle; trailing window, dashed line; both withheld below `SPARSE_READINGS` points),
and a **workout-type breakdown** (`ActivityBreakdownCard` — sessions per `activity_type` over 90 days).
(**Not built:** a general cross-metric correlations card. The primitives exist and are twinned —
`pearson`/`dailySeriesMap`/`alignByDay`/`correlationLabel` in `lib/analytics.ts` ↔ `ui/Analytics.kt` —
but they are wired ONLY into the episode-trigger path (`lib/episodes.ts`). A general "what affects my
X" sweep needs a pairing heuristic first, or it dredges noise out of every metric pair — tracked
as an issue.) The
**Nutrition** page shows a **calorie-balance** card (intake from the diary vs expended from synced
`other:calories_burned` readings vs net) — web `pages/NutritionPage.tsx` `CalorieBalance` ↔ Android
`NutritionScreen.kt` `CalorieBalanceCard`.

**Wearable vitals are first-class metrics (built).** HRV, resting heart rate, VO₂ max and the
calorie tallies used to arrive from connectors as CUSTOM series (`metric_type='other'` +
`custom_metric='hrv'`), which meant no reference band, no semantic trend direction and no
bespoke analytics. They are now `MetricType` values: **`hrv`** (RMSSD), **`hrv_sdnn`** (Apple's
SDNN — kept SEPARATE on purpose, the two statistics are not interchangeable and conflating them
invents trends), **`resting_heart_rate`**, **`vo2max`**, **`calories_burned`**, **`active_calories`**.
`MetricType` is `native_enum=False`, so adding them needed no enum migration. **Legacy rows keep
the old spelling**, so the series key normalises: `promotedMetricFor` +
`measurementSeriesKey` (web `lib/schedule.ts`) ↔ `promotedMetricFor` + `seriesKeyOf`
(Android `ui/Metrics.kt` / `MeasurementsScreen.kt`) fold `other:hrv` onto `hrv` — correctness does
NOT depend on the stored rows having been relabelled. Deliberate calls: **no
population band for hrv/hrv_sdnn/vo2max** (they vary too much with age/sex/method for a fixed band
to mean anything — only a personal baseline does, same reasoning as `peak_flow`), and
`resting_heart_rate` bands **50–90** rather than the clinical 60–100 so a trained person isn't
flagged. When you add a promoted name, update BOTH `PROMOTED_CUSTOM_METRICS` twins and the
migration's `PROMOTED` map.

**Readiness score (built — `web/src/lib/readiness.ts`).** The daily "how recovered are you"
number, built to the `holisticSleepQuality` contract: weighted 0-100, **every sub-signal returned
alongside the score** (`contributors[]` with a plain-language `detail`), `null` rather than a guess
when the signal isn't there. Explicitly NOT a black box — the UI can always answer "why 72?".
Two scoring strategies, on purpose: **HRV and resting HR are z-scored against the person's own
trailing baseline** (`BASELINE_WINDOW_DAYS` 30, `BASELINE_MIN_DAYS` 7 — below the minimum the
signal is SKIPPED, not scored against a noisy mean; readings are **collapsed to one value per
day before averaging**, so a day that synced twenty readings can't outvote twenty ordinary
days), while **sleep duration uses an absolute curve** because there IS a valid population
sleep need and a personal baseline would award a chronic five-hour sleeper full marks for
sleeping five hours. `zToScore(0) = 70` — being normal
for you is "ready", not a mediocre 50. The subjective `readiness_checkin` questionnaire is folded
in at low weight but **can never produce a score alone** (that would just be the questionnaire
wearing a readiness badge). All on-device. **Twins: `web/src/lib/readiness.ts` ↔ Android `ui/Readiness.kt` ↔ iOS
`UI/Readiness.swift`** — keep the weights, z→score mapping, sleep curve and band thresholds
byte-identical (the twin tests pin the blended score at **82** for a specific input; if that
number moves on one client only, the twin has drifted).

The same module carries **`computeResilience`** — a 7-night HRV **coefficient of variation**
(SD/mean of nightly RMSSD, ≥5 valid nights else null). CV is the right statistic precisely
because absolute HRV isn't comparable between people: dividing by the person's own mean makes
it self-normalising, so a 20ms-HRV and a 90ms-HRV person with equal relative spread score the
same. The 0-100 mapping (CV 3% → 100, 20% → 0) is **ours and stated as invented** — no
published consumer-HRV CV bands exist, so it is never implied to be clinical.

Surfaced by `components/ReadinessCard.tsx` at the top of the **Me** briefing, above "what
needs you" (that's about everyone; this is about you). The score is a button that expands into
`contributors[]` — **if that expansion is ever dropped, the feature has lost its point**, since
inspectability is the whole differentiator against closed recovery scores.

**Anything that REFERS to a promoted metric by name must use the first-class key.** This is
the sharp edge of the promotion: a stale `other:hrv` reference doesn't error, it silently
matches nothing. Three places were caught this way and all are now guarded —
condition-hub `pinnedMetrics` (test in `tests/test_hub_templates.py`), condition-pack
`Feature.metric` in the trigger engine (test in `tests/test_triggers_engine.py`; the server-side
fold lives in `promoted_metric_for`, `app/models/measurement.py`), and the demo seeder's
`WEARABLES`. Add a new reference → use the promoted spelling, and prefer folding through
`promoted_metric_for` / `promotedMetricFor` over string-matching `other:` yourself.

**Biological age (built — `app/services/phenoage.py`).** Levine 2018 PhenoAge over nine routine
blood markers plus chronological age, computed from the person's own `LabPanel` history through
one boundary open (`lab.phenoage_for_member`) and served by
`GET .../members/{id}/biological-age`. **404 rather than a partial number** when any marker is
missing/stale or the person has no birth date — the model never imputes. The unit trap is CRP:
the catalog stores mg/L, the formula wants mg/dL, and it sits inside a `ln()`. Web
`BiologicalAgeCard` sits beside Labs on the person page and always offers "How?" — the nine
inputs with their individual effects, the Levine citation, and an explicit "not a diagnosis".
This is the most anxiety-inducing number in the product; treat its copy with trigger-finder-grade
care. Android/iOS surfacing is a recorded gap.

**Weekly digest email (built).** `/digest` was in-app only, so it could only be read by
someone who had already opened the app — it could never bring anyone back. `weekly_digest`
(worker cron, Sundays 18:00, no-ops other days like `caregiver_digest`) emails the unit owner
when something is waiting. Opt-in per unit via `Family.digest_email_enabled` (on `UsageOut`, PATCHed via `/units/{id}`, toggled in **Settings → Calendar & care**) — **off by
default**, because unsolicited email is the wrong default here. **The counts are Tier-0 only**
(`app/services/digest.py`: overdue reminders, appointments inside 7 days, unread notifications)
— appointments count only appointment/test/screening/vaccination/treatment/review events,
excluding self-log reminders, medication nudges, fitness classes and unspecified other events.
The rich interpretation in `lib/signals.ts` reads DECRYPTED measurements, so the server can't
run it without opening the crypto boundary for every family every week just to build an email.
**The email carries counts and a link, never a title/reading/diagnosis** — same rule as the
caregiver digest and support-reply pointers, regression-tested in `tests/test_digest.py`. A
family with nothing waiting gets no email at all.

**High-contrast accessibility mode (built).** A Settings → Appearance toggle (web `ThemeProvider`
`highContrast` → `.high-contrast` class + index.css overrides, no-flash script in index.html; Android
`DossierMDTheme(highContrast=)` colorScheme override + `TokenStore`/`MainViewModel` pref) boosts text,
border and focus contrast for low vision / colour-blindness. The Settings → Profile timezone field
auto-fills from the device (`Intl.resolvedOptions().timeZone` / `TimeZone.getDefault()`) when unset.

**Ad-hoc dose log + chart annotations (built).** Two Tier-1 models, endpoints
inlined in `app/api/measurement.py`, all crypto via `open_family_cipher`:
- **`DoseLog`** (`app/models/dose.py`) — a one-off dose taken at a time (insulin units, a
  painkiller, a rescue inhaler), distinct from the supplement regimen. Tier-0: `taken_at`, `kind`
  (insulin/medication/other), `source`. Tier-1 payload `{name, amount, unit, notes}`. `GET/POST/DELETE
  .../doses` (realtime `doses`, audited). `amount` is above zero, or absent: blank means the
  usual dose and is never stored as zero (the form, the voice card and both endpoints agree). The person page **`DosesCard`** (web) / Doses section
  (Android `DosesBody`+`LogDoseDialog`) logs + lists doses and **charts insulin** (kind=insulin,
  amount over time) by mapping into the shared chart. `source` is the seam for a future connected
  insulin-pen / CGM import (insulin pens report to CGM apps) — the insulin chart aggregates *all*
  insulin doses regardless of source; only the manual-entry path is built today.
- **`MeasurementAnnotation`** (`app/models/annotation.py`) — a dated note marker on a metric's chart
  (e.g. "started insulin"). Tier-0: `metric_type`+`custom_metric`+`at`; Tier-1: `note`. `GET/POST/DELETE
  .../measurement-annotations` (realtime `measurement-annotations`, audited). `MeasurementChart` draws
  vertical dashed markers (web `annotations` prop / Android `annotationsAt`); add/remove from the
  Measurements page (web `ChartNotes`) / screen (Android "Chart notes" card).
Both round-trip through the **portable archive** (`app/export/portable.py`, re-encrypted on import).

Every reading also carries an `ObservationSource` (`manual`/`home_test`/`device`/
`lab_import`/`health_app`, Tier-0, `native_enum=False`). `POST .../measurements/
batch` is the **integration seam** for device/wearable/health-platform sync (CGM,
step counters, Apple Health, Google Health / Health Connect): a sync agent
bulk-posts readings stamped with a source. **Inbound health data — file import (built):** a provider-agnostic parser registry
(`app/services/health_import.py`, `IMPORTERS`) ships **seven** parsers — `csv`,
`apple_health`, `google_fit`, `libreview`, `dexcom`, `fitbit`, `garmin` — each turning
file bytes into `ImportedSample`s. Two helpers live beside them and deliberately have
**no client twin** (the format list has drifted 4-vs-7 twice; a heuristic in three
languages is that same mechanism): `FORMAT_LABELS`, the one server-side display map, and
`detect_format()`, which sniffs an upload and answers `certain` / `ask` / `unknown` — a
bare CSV never reaches `certain`, and a bare-JSON Fitbit export splits between the two
(the unambiguous weight shape is `certain`; the resting-heart-rate/steps shape is
genuinely ambiguous without a zip member name, so it's `ask`).
**Import is two-phase.** `POST .../measurements/import/preview` (multipart `member_id` /
`format` / `file`, **no `source_id`**) parses, dedups, rejects implausible rows,
normalises units, caps, and stages the run — an `ImportRun` row in `pending`
(`app/models/import_run.py`) whose staged samples and parser messages are **Tier-1
encrypted**, because parser errors quote raw cell values — then answers
`ImportPreviewOut`: the five counts (`rows` / `staged` / `duplicates` / `skipped` /
`truncated`), the itemised `rejected`, `normalised_units`, the date span, per-series
value ranges **in canonical units** (so a lb/kg mis-parse is visible *before* commit),
and `limits` (`ImportLimits` — `max_import_rows` / `max_parse_rows` / `max_upload_mb`,
carried in the payload so no client hardcodes a ceiling). `POST
.../measurements/import/{run_id}/commit` takes **no body**, writes the staged samples,
clears `staged_ciphertext`, and flips the run to `completed`; the run's `member_id` is
immutable (every displayed figure was deduped against that person, so re-targeting would
leave them all false — changing person re-runs the preview). `GET .../import-runs` is
the **Tier-0** history list (`created_at DESC`, always excludes `pending`, never opens
the crypto boundary). The **legacy one-shot** `POST .../measurements/import` kept its
request/response **shape**, not its behaviour — this branch gave it a feature-flag 404, an
owned `source_id` 404, a `skipped` fix and a post-dedup row cap. It stays a published
`openapi.json` route for older installed app versions, though no first-party client calls
it any more (describe it by that ROLE, never by naming current callers: that phrasing has
already gone stale twice).
The three write paths are gated on the
`integration_file_import` flag; `GET .../import-runs` is **not** (history of imports that
already happened stays readable when an operator switches new imports off).
**Provenance is fixed at the data layer:** commit get-or-creates a
`HealthDataSource(kind=file_import)` per (member, format)
(`app/services/measurement_import.py get_or_create_file_import_source`) and stamps every
row's `source_id`, so the Tier-0 `HealthDataSource` registry (`SourceKind`; `GET/POST/DELETE .../health-sources`) fills in for web, Android **and** iOS
with zero client change — the mobile clients never send a `source_id`. Surfaces:
**Data → "Import data"** (`ImportDataPage` web / `ImportDataScreen` Android + iOS) is the
single home for file-based ingest — drop surface, in-page preview, run history and the
provenance inventory; `/integrations` keeps only live automated connections. The
**mobile companions are built** (Android + iOS): they read Health Connect/HealthKit
**on-device** and POST `/measurements/batch`, which accepts an optional `source_id` and
bumps its `last_synced_at`/`reading_count` — there's no server-side Google pull (Fit REST
is deprecated; Health Connect is on-device only). No external credentials/egress
server-side. (**On-device LibreView CGM** and **on-device screen-time sync** are
Android-client paths — see `android/CLAUDE.md`.)
**Custom metrics**: with
`metric_type=other`, a Tier-0 `custom_metric` name gives the reading a canonical
identity; reusing the same name groups it into one series (the UI keys series by
`other:<custom_metric>`). The measurement time is optional (date-only allowed;
omitted → now).

**Profile mirroring across co-owned units (built — `app/services/profile_sync.py`).**
A person who belongs to >1 unit has a "self" `FamilyMember` (same `user_id`) in
each. Only the real current actor's actual self (`user_id`, never stored `is_self`)
with readable source access and writable destination access may propagate a reading;
caregiver ingestion does not impersonate the subject. An eligible reading is
**mirrored** into their selves in the others, **re-encrypted under each unit's own
DEK** (no key sharing — the per-family boundary holds; the mirror write is audited
in the target family). A mirror carries `Measurement.origin_id` = its primary's id;
only primaries are mirrored (loop guard) and deleting a primary
cascades its mirrors (FK). Whatever deletes primaries takes `mirror_rollup_keys` BEFORE the delete, locks
those families with its own and calls `refresh_mirror_rollups` after it, or the other unit's rollups keep
counting the reading (`tests/test_mirror_rollups_after_delete.py`). An `overwrite` whose
only match is a mirrored copy already holding the same writer's equal reading keeps that copy and
stores nothing (`find_held_copies`): a second primary here would mirror a duplicate back. The unit's
own packed sample at that instant is replaced only when it differs. An API token without
`measurements:read` always overwrites: keeping the copy would tell it that its value is the stored one.
A changed value replaces this unit's rows and is mirrored out like any new reading, so the unit that logged
the original lists both values until it is corrected there. ALL ingest paths mirror via `mirror_measurement*` — the three
manual/companion paths (`log`/`batch`/`import`) AND the server-pull connectors
(`oauth_health.sync_oauth_integration` + `libreview.sync_integration`, mirrored on the
stored `Integration.connected_by_user_id` actor, rechecked before credentials/vendor work
and again before persistence); `POST .../profile-sync` backfills currently readable history
(idempotent), surfaced as Settings → "Your profile across units" (`ProfileSyncCard`,
shown only for >1 co-membership). **One `measurements` event per family per write:** the mirror
fan-out `publish_member_families(..., skip=family_id)` skips the writing unit, which already got
its own publish (single create, batch, one-shot import, import commit); profile-sync passes no
`skip`, because its backfill can write into the calling unit too. The web client's own-write echo
coalescing (`web/CLAUDE.md` → `lib/realtime.ts` `ownWrite`) relies on exactly one echo. Pinned by
`tests/test_measurements.py::test_mirrored_create_publishes_once_per_family`. **Scope today: measurements only** — records/
documents/labs/events follow the same shape (tracked as an issue); managed
duplicates (a non-login person tracked in two units) aren't `user_id`-linked so
aren't mirrored. Unknown and restored connector actors require authenticated reconnect;
workers never infer an actor.

## Architecture: treatment cycles (chemo / biologics / infusions)

`app/models/treatment.py` (`TreatmentCycle`),
`app/services/treatment.py`, `app/api/treatment.py`. A cycle-based regimen — "C3D8 of
FOLFOX". Tiering: the **schedule is Tier-0** (`started_on`, `cycle_length_days`,
`cycles_planned`, `status`) so the current cycle/day computes client-side and works
offline; the **regimen name + notes are Tier-1** (`payload_ciphertext`, AAD
`treatment_cycle:<id>`) because a regimen name is a diagnosis in a word. Feature flag
`treatments`, gated at ROUTER level so a new endpoint here cannot forget it. In navigation it
is **Treatment cycles**, a child of the Regimen hub on web, Android and iOS. That grouping is
presentation only: it keeps its own model, route and flag, and is never a `Supplement.kind`,
because a course of several drugs has no per-dose adherence to score.

**The infusion-reminder schedule is owned by the SERVER, not the clients.** This is the
essential change from an earlier review: each client
used to compose its own `POST /events` body, and all three anchored the series at day 1 of
**cycle 1**, so a patient mid-course got a recurring series in the past and a calendar of
red OVERDUE treatment days. The schedule is Tier-0, so there is no reason for three copies
of the rule that decides when a chemo patient is told to turn up.

- `POST /families/{fid}/treatment-cycles/{cid}/reminders` arms them (**201** first time,
  **200** on re-arm — idempotent), `DELETE` disarms (204, never an error when unarmed).
  **409** when there is no upcoming infusion day (a finished course, or a non-active
  treatment) rather than arming a series that can never fire.
- `next_infusion(cycle, today)` is the one anchor definition: the next cycle boundary on or
  after today, with `recurrence_count` reduced by the elapsed cycles and `recurrence_until`
  set from the planned end, so shortening the series never extends the course.
- `CalendarEvent.treatment_cycle_id` (FK, **ON DELETE CASCADE**, plus a **partial unique
  index**) stays on resolved history. The index covers **scheduled rows only**, so each
  cycle has one live series alongside its linked history.
  Deleting a treatment takes every linked occurrence with it. PATCH reopening linked
  history returns **409** unless the course is active, armed, has an upcoming infusion
  and has no other scheduled reminder. `TreatmentCycle.reminders_armed` remembers the
  user's INTENT separately, so pausing suspends the series and resuming re-arms it.
- Calendar PATCH ignores client recurrence fields on every treatment-linked outcome,
  including resolved history. Only a validated infusion delay or a real course schedule
  change can increase the stored series end; full editor bodies cannot replace it.
- Only schedule or lifecycle value changes re-derive the series (`sync_reminders`), so a
  rescheduled course moves its reminders. Disarm, pause, stop, complete and delete clear
  **every linked occurrence's notifications**, including resolved history.
- Reminder titles stay the generic "Treatment day" (and `CalendarEvent.title_ciphertext` is
  encrypted anyway) — the regimen name must never reach a lock screen.

**Tier-2**: `TreatmentCycle.exclude_from_processing` ("Keep private", default False) is the
same primitive genetics and supplements carry. It landed in the SAME unit of work as the
first egress (`report_share.collect_treatments`, filtered in the QUERY) — adding the egress
first and the filter later is how these leaks happen. Any new treatment egress must filter
it. **Bounds/limits**: `started_on` is bounded to 1900 … today + 2 years (an unbounded date
rendered as `C739853D1`); the list takes `limit`/`offset` and orders active-first with a
stable `id` tiebreak; writes go through the shared `rate_limit`; a family caps at
`MAX_CYCLES_PER_FAMILY` (409).

**Agent path**: `rag/structured.py` emits a `Current treatment cycles:` snapshot line for
**active** regimens only (a stopped course is history — answering "what am I on?" with a
finished regimen would tell someone they are still on chemo), filtered on
`exclude_from_processing`, carrying the CxDy position via `services/treatment.cycle_position`.

**Clients** — twins in lockstep: `web/src/lib/treatment.ts` ↔ Android `ui/TreatmentScreen.kt`
↔ iOS `Screens/TreatmentScreen.swift` (`cycleStatus`, `cycleStartDate`, `nextInfusion`,
`cycleSchedule`, `courseProgress`, `relativeDay`, `STATUSES`/`FINISHED_STATUSES`,
`OPEN_ENDED_CYCLES`, `MAX_CYCLE_NUMBER`). `nextInfusion` is a **mirror** of the server's
`next_infusion` so the UI can SHOW the next treatment day offline — the server still decides
when a reminder fires. Pinned by `tests/test_treatment.py` ↔ `web/src/lib/treatment.test.ts`
↔ `TreatmentTwinTest.kt`, all on the same worked example (116 days into 14-day cycles).
Rides the portable archive + the offline viewer (`viewer/src/sections/Treatments.tsx`, which
imports `cycleSchedule` from the web lib rather than keeping its own copy).

## Architecture: clinical assessments (standardized questionnaires)

A cross-cutting primitive: a **generic scored-questionnaire engine** that seeds many
demographic features from one build (depression/anxiety screens, prostate symptoms,
postnatal depression, cognitive/function/fall-risk scales for older adults). One
concept, never N siloed modules.

- **`app/services/questionnaire_catalog.py`** — the ONE catalog + the ONE scoring
  engine. Ships 8 instruments (`phq9`, `gad7`, `phq15`, `auditc`, `mrc`,
  `katz_adl`, `steadi`, `readiness_checkin`); an extension adds more through
  `Extension.questionnaires` (a key the core has is refused), scored by the same engine.
  Anything that names an instrument by key (intake screeners, hub templates) skips one the
  catalog doesn't hold. Definitions are **Tier-0 reference data** (the
  questions aren't secret), served via `GET .../questionnaire-catalog` so the clients
  render each questionnaire **generically — never hardcode question text**.
  `available_for_new=False` retains a definition for completed results but hides it from start
  pickers and refuses new assessments. Its re-take reminders remain stored and dormant: they
  do not surface in the bell or next-due and are skipped by the due-reminder generator, then
  resume if the questionnaire is re-enabled. Unknown non-null keys also stay dormant; key-less
  legacy reminders retain their behavior. Completed results still read/edit/import/export and the
  full catalog stays available for history. Tests of that path install a synthetic retired
  screener (`tests/questionnaire_cases.py`).
  Each `Option` carries an explicit integer `value`, so reverse-scored items and
  weighted items (STEADI q1/q2 = 2 pts) both reduce to `score = sum(values)`. Each
  `Band` carries a `severity` (none→severe, drives client colour) + optional `advice`
  (safety text on high-concern bands). `higher_is_worse=False` for ability scales
  (Katz ADL, where a high score is *good* → full function is severity `none`).
- **`ItemFlag` — a per-item rule that fires REGARDLESS of the total score.** Bands answer
  "how bad is the total"; some items matter on their own. PHQ-9 item 9 (self-harm) is the
  standard example, and before this existed answering PHQ-9 q9 "Nearly
  every day" and nothing else scored 3/27 and displayed a **green "Minimal depression"**
  badge with no advice at all — the product affirmatively reassuring someone who had just
  reported daily suicidal ideation. `fired_flags` / `severity_with_flags` are the engine:
  the stored `severity` is the band's severity **RAISED by any fired flag and never
  lowered**, with the raw `band_severity` kept beside it. Rows written before this shipped
  carry no `flags` key; `_assessment_out` treats absent as **recompute**, never "empty
  because safe". A flag with `crisis=True` also attaches `CRISIS_RESOURCES` — the Tier-0,
  country-keyed table served with the catalog, because "contact a crisis line" used to be
  printed in two band descriptions while the product named no line anywhere. **Never ship
  that instruction without the means.** Twins: `web/src/lib/questionnaires.ts`
  `firedFlags`/`severityWithFlags`/`needsCrisisResources` ↔ Android `ui/Questionnaires.kt` ↔
  iOS `UI/Questionnaires.swift`, pinned by the twin tests.
- **`app/models/assessment.py`** (`Assessment`) — a *completed*
  questionnaire. Tiering **mirrors `DoseLog` exactly**: Tier-0 = `questionnaire_key` +
  `taken_on` + member/family (trendable/filterable without a key); Tier-1 =
  `{answers, score, max_score, interpretation, severity, notes}` in a single
  `payload_ciphertext`, AAD-bound to `assessment:<id>`, via `open_family_cipher`.
- **`app/api/assessments.py`** — `GET .../questionnaire-catalog`, `GET/POST/PATCH/DELETE
  .../assessments`. **Scoring is authoritative server-side**: the client POSTs raw
  answers (`{question_id: value}`); the server validates them against the catalog
  (`score_answers` raises → 422), computes score/band/flags, and stores the encrypted
  payload. The answers are in hand at write time, so there is ONE scoring definition
  and no client twin to drift — the clients only render + show a cosmetic *live
  preview* of the running score. `PATCH` corrects a take's **date and note only**;
  answers are immutable by design (a different set of answers is a different take), so
  delete-and-redo is no longer the only correction path. `GET` carries a
  `DEFAULT_LIST_LIMIT` so an unfiltered call never decrypts a decade of history.
  Realtime resource `assessments`; audited
  `assessment_create`/`_read`/`_update`/`_delete`.
- **Clients** — the "Take" flow renders the **actual questionnaire** (each question +
  its options), not a "type your score" box. Web: `pages/AssessmentsPage.tsx`,
  `components/TakeAssessmentDialog.tsx` (interactive), `components/AssessmentsCard.tsx`
  (person-page summary), nav in the **Track** group (flag `assessments`), route in
  `App.tsx`. Android lockstep: `ui/AssessmentsScreen.kt` (screen + `TakeAssessmentDialog`
  + `AssessmentsPersonSection` + score chart via the shared `MeasurementChart`),
  `Dest.Assessments` in `AppRoot.kt`. **Shared client logic is a twin** —
  `web/src/lib/questionnaires.ts` ↔ Android `ui/Questionnaires.kt` (severity→colour map,
  live-preview score/band, `audienceHint`); scoring stays server-side, so these hold
  only presentation. Assessments **round-trip through the portable archive**
  (`app/export/portable.py`, re-encrypted on import + an offline-viewer tab) and ride the
  encrypted `backup` (`BACKUP_TABLES`); not in the older JSON export (like supplements/doses).
- **Demographic surfacing is suggest-only.** `sex`/`min_age`/`max_age` on a definition
  are *hints* to surface the right instrument for a person — **never a hard gate**; any
  questionnaire can be taken for anyone.
- **Recurring re-take reminders (track changes over time).** After a questionnaire is saved,
  the take flow offers to schedule a recurring re-take (monthly / quarterly / half-yearly /
  yearly). A re-take reminder is a recurring `CalendarEvent(event_type="assessment")` carrying
  a Tier-0 `questionnaire_key` — it reuses the
  **decoupled self-log reminder model** (added to `SELF_LOG_REMINDER_TYPES`): its per-day
  doneness is computed from `Assessment` rows taken that day (`satisfied_assessment_days` in
  `app/services/assessment.py`), so `list_notifications` suppresses it once taken (or past),
  and the row rolls itself forward — no assessment is logged by "completing" it. `NotificationOut`
  carries `questionnaire_key`; the reminder **deep-links to the take flow** for that instrument
  (web bell → `/assessments?member=<id>&take=<key>`; Android and iOS use
  `assessments/<memberId>?take=<key>` for both system and in-app notifications). The take flow
  validates the person and opens once the roster/catalog are ready, retaining the requested
  person rather than falling back to the active person. Twin post-save prompt: web
  `TakeAssessmentDialog` (schedule step) ↔ Android `ScheduleRetakeDialog`.
- **Per-question + overall-score trend.** The overall score trends via the shared
  `MeasurementChart` (existing), and a collapsible **per-question trend** shows each question's
  answer over takes (mini sparkline + better/worse arrow, honouring `higher_is_worse`), computed
  client-side from the returned `AssessmentOut.answers` — no API work. Twin: web
  `AssessmentsPage` `InstrumentSection` ↔ Android `AssessmentsScreen` `PerQuestionTrend`.

## Architecture: lifestyle (social history + weight goals)

`app/models/lifestyle.py`, `app/api/lifestyle.py`. **SocialHistory**
is ONE lazily-created row per person: smoking status/quit date/amount, alcohol
units/week, and substance-use notes — tiering mirrors `Assessment` (Tier-0 identity,
whole payload Tier-1, AAD-bound; in DEK-rotation + backup v2 registries).
**Privacy invariant: the drug-use fields and free-text notes NEVER leave via any
report/share egress** — the report's `lifestyle` section carries smoking + alcohol
STATUS only (regression-tested in `tests/test_lifestyle.py`). Web:
`SocialHistoryCard` on the person page (smoke-free streak from the quit date).
Substance screening rides the ASSESSMENTS engine (`auditc` catalog
entries — clients render generically, zero client code). Ongoing quantities are
ordinary measurements: `MetricType.cigarettes`/`alcohol_units` (label/unit/direction
twins updated web `schedule.ts` ↔ Android `ui/Metrics.kt`). **WeightGoal** is one
Tier-0 row per person (the `MetricRange` "thresholds aren't PHI" precedent):
target + optional start/target date; **adults only, enforced server-side** (children
get growth percentiles); web `WeightGoalCard` on the Measurements weight view shows
progress/pace vs the sustainable 0.5–1 kg/week band + a 7700 kcal/kg daily hint, and
keeps the chart's `MetricRange.target` in sync on save. Android UI for both cards is
a known gap (tracked as an issue).

## Architecture: daily journal

`app/models/journal.py`, `app/api/journal.py`, `app/services/journal.py`. A **private daily diary** — ONE `JournalEntry` per person per day (unique
member+date; the editor upserts in place): Tier-0 identity + `entry_date` (streak/
heatmap/reminder doneness without a key), Tier-1 payload
`{text, mood 1-5, tags, record_ids}` (rotation + backup v2 registered; **no migration** —
JSON payload). **`record_ids` are linked condition/record ids kept INSIDE the encrypted
payload, never a cleartext join** (the association is as sensitive as the diary text) —
validated server-side against the member's OWN records on write (put_entry) and resolved
to names client-side. `text` is now optional so a **mood-only / tags-only / condition-only**
quick entry is valid (Daylio-style); a wholly-empty entry is 422'd.

**A save names the version it replaces.** `JournalEntryOut.updated_at` is the entry's revision (opaque
to clients); `JournalEntryUpsert.expected_updated_at` must match it, and null means "none was saved",
so a missing base never replaces an entry. A mismatch, or losing the race to create the day, is 409
`journal_entry_conflict` with nothing stored and no idempotency receipt spent (an earlier receipt still
answers first). A sealed voice note names it too (`journal_expected_updated_at`). Clients keep the typed
words, show the saved entry and offer "Keep mine" / "Use the saved one"; phones hold a refused capture
and never resend it as it stands.

**A delete names it as well**: `DELETE` on a journal entry or a cycle day requires the query
`expected_updated_at` and answers a stale one with the same 409, nothing deleted. The client reads that
day again, shows the newer entry inside the question and asks again; it never moves the delete to the
newer revision by itself.

**A day that can't be opened is listed, never left out**: `JournalEntryOut.unreadable` is `damaged`
(ciphertext that never opens) or `locked` (its key is missing, as for the earlier diary after a
72-hour recovery), with the revision and no content. Only a damaged one may be replaced, by a save with
`replace_unreadable` after its own question; any other save is 409 `journal_entry_unreadable`. A locked
one may open later, so no client offers to replace or delete it, and an unknown value reads as locked.

**A journal is PRIVATE TO ITS AUTHOR by default**. `FamilyMember.journal_visibility` (Tier-0, `private`|`family`, `native_enum=False`)
gates reads: only the login linked to that person may read it — **not the unit owner, not an
admin** — until the author opts in to `family`, which grants **READ only** (nobody writes in
someone else's diary). A person no login has ever claimed (a tracked child/relative)
stays readable by a caregiver with `member` role or higher, or their record would be
orphaned; a `viewer` is refused. **Authorship is sticky**:
`FamilyMember.journal_author_user_id` (Tier-0, deliberately NOT a foreign key, never
serialized — clients get only `FamilyMemberOut.journal_sealed`) is stamped by a
`@validates("user_id")` hook the first time a login is linked and never cleared on detach.
A journal whose author is not the person's current login is **SEALED**: closed to everyone,
the author included, and any `family` share lapses, until that same account is linked again.
**Every claim path** (invite accept incl. register-and-accept, claim-self) goes through
`claim_journal_for`; direct claim-self additionally consumes a hashed, 24-hour, single-use
grant issued for that person and claimant by a different verified owner/admin, under the
family lock with current authority and stored adult-age evidence rechecked. Invitation
claims retain their independent inbox proof. `claim_journal_for` resets visibility to `private` so a new author starts closed, moves
authorship when the old author wrote nothing, and otherwise refuses with 409
`PERSON_RESERVED` (web maps it to plain language via `friendlyClaimError`); invite /
graduation-invite minting and move-out apply the same check up front (`journal_claim_blocked`).
`release_unused_journal` clears the author of an EMPTY journal right after a login is removed
or moves out, so caregivers can keep one. `app/services/journal.py`
**`require_journal_access`** is the ONE chokepoint every journal path must resolve
through — reads, writes, and visibility changes (a WRITE) — never re-check
`journal_visibility`/`user_id` inline; its bulk twin
`readable_journal_member_ids` filters the **portable archive** (derived from the principal,
so it is correct by default: a user gets what the rules allow; a worker gets NO journals
unless it is an allow-listed transport in `_UNFILTERED_TRANSPORTS` — `cli` or `moveout`; the
async archive job is built under its requester), while the **encrypted backup deliberately
keeps every row** (it is the only complete copy — filtering it would corrupt restore) but not
`journal_author_user_id`, so a restored journal is tied to no login. This is an
*authorization* control over the family DEK, **not** per-user encryption: a recovery-phrase
holder can still read everything via a backup, and the UI copy says so.

**Privacy invariant:
journal entries never ride reports/shares** (no report section exists — regression-tested)
**and stay out of the RAG/assistant index. Journal-derived values (mood series, mood
insights) may be computed by the SERVER only for the journal's authorised reader, in-app
only — the hub resolver (`app/services/hubs/`) does so behind `require_journal_access`
(`forbidden/journal_private` otherwise), never caches the result, and never puts journal
text in any payload; they still never ride a report, share link, print, RAG index or the
assistant.** The "write your journal" nudge is a recurring `EventType.journal`
calendar event on the decoupled self-log model (`SELF_LOG_REMINDER_TYPES` +
`satisfied_journal_days`, exactly like sleep). **Shared logic is a three-way twin**:
`web/src/lib/journal.ts` ↔ Android `ui/JournalScreen.kt` ↔ iOS `Screens/JournalScreen.swift`
(`MOODS`/`moodColor` ramp, `FACTOR_SUGGESTIONS` catalog, writing `PROMPTS`/`promptForDate`,
`streakDays`, `averageMood`, and the on-device `moodInsights` — mean mood on days WITH a
factor vs WITHOUT, min-n guarded both sides — "what affects your mood"). A factor is a typed
tag, a linked condition, or **`derived`** — one the app worked out rather than the person
tagging it. The first derived factor is **`sleep:short`**: a night below *that person's own*
25th-percentile duration (`shortNightThreshold` in `lib/sleep.ts`, linear-interpolated to
match the server's `_percentile` in `services/triggers.py`, so the on-device correlation and
the server-side trigger finder dichotomise sleep identically). `night_of` is the morning you
woke, so it IS that journal day's date — no offset. Costs no model change and keeps the
journal's privacy posture: it's computed on-device from data the screen already holds. All three clients:
guided compose (rotating prompt + mood + curated factor-tag chips + a searchable condition
picker over the person's records), a Mood insights card, condition chips on entries, and a
`journal` reminder. Web additionally has the mood-coloured 13-week calendar + a mood-trend
sparkline + search/tag/condition filters; the mobile mood-calendar heatmap stays a web-only
follow-on (tracked as an issue). Web: `/journal` (flag `journal`, Track
nav, hideable-features registry); the bell deep-links journal reminders to the page.

## Architecture: sleep (nightly log + sensor corroboration)

`app/models/sleep.py`, `app/api/sleep.py`, `app/services/sleep.py`. **ONE `SleepEntry` per
person per night.** Tier-0 is `night_of` (the date you WOKE UP — orderable/filterable
without a key, and exactly the day a morning reminder nudges, so `satisfied_sleep_days`
lines up) plus `source`/`source_app`; everything else — `sleep_start`, `sleep_end`, `duration_min`,
`duration_basis`, `legacy_duration_min`, `quality` 1–5, `awakenings`, `nocturia`,
`latency_min`, `journal`, `tz_offset_min`, `stages` — is one AES-GCM Tier-1 blob listed in `PAYLOAD_FIELDS` (**add a key there or the
portable archive silently drops it**; the mapper-walk drift tests in
`tests/test_scaling_backup.py` + `tests/test_viewer_emit.py` enforce it). Sensor-derived
sleep (a Health Connect / HealthKit `SleepSession`, stages included) and a self-reported
morning check-in share the row. The phones send a night ONLY here, never also as a custom
`sleep` reading.

**Cloud connector seam:** `app/services/connector_activity.py` writes through the canonical
sleep services. Night ownership requires `source=device` and `source_app` equal to the
provider label; a manual, phone-synced or other-source night wins. The internal-only Tier-1
`vendor_sha256` makes an identical replay "unchanged" (no write or invalidation); patient fields
(`journal`, `quality`, latency, awakenings, nocturia) survive vendor corrections. The seam reuses
one cipher per sync via `family_cipher_scope`; the fingerprint never reaches API/portable/viewer
output, while encrypted backup retains it.
**Deleted stays deleted:** both DELETE endpoints call `remember_deleted` under the family crypto
lock; for a connector-owned night or workout it writes a Tier-0 `ConnectorDeletion` (person,
provider, `night:<vendor's date>` or the `external_id`; never a medical value, never expired, kept
across reconnect). `drop_deleted` filters each pull before route requests and again under the lock.
Any new way to delete a night or workout must call `remember_deleted` too. Moving a synced night to
another date records its vendor date the same way and keeps it in `SleepEntry.synced_night_of`;
recreating the night (Undo) forgets the record. Undo, the portable archive and a move-out carry
`synced_night_of` so a recreated night stays moved; never infer it from the night's times, because
the web editor stores a corrected time in UTC. A synced workout has no Undo: create cannot restore
it whole. `log_sleep`
also refuses the phone's copy of a deleted synced night. The records are backed up and follow a
move-out and a claimed profile, but are not in the portable archive.
**Skipped rows withhold coverage:** a mapper reports malformed rows through `_note_skipped`, which
names the endpoint in `FetchResult.skipped`; a night or workout the canonical service refuses goes
in `FetchResult.rejected`. The sync stores the affected kinds in `Integration.coverage_withheld`
(server-only) and `device_precedence` accepts the phone's copy until a clean complete pull. That
pull restores only the period it read (`next_withheld`), so an older skipped row stays the phone's.
A measurement without a value is no data, not a skip; an Oura night without a sleep total is a
skip, because the phone may have it. Never put a skip in `unavailable`: the clients read
that as "reconnect".
**One bad row costs only itself:** a mapper goes through `_map_rows`; only a wrong top-level shape
fails its endpoint. A pulled reading whose stored one can't be corrected safely (another unit, two
stored readings, a stored reading at that time that can't be read, a copy in another
family that was edited, is unreadable or is read-only) is counted in
`PulledCounts.conflicts`, stays as stored and never holds the cursor. A batch is refused, and the
cursor held, only when a retry can help: an incomplete dedup read, or a copy's family that can't be
opened now. A night or workout whose stored row can't be decrypted marks `<kind>:persist`. LibreView
leaves out and counts malformed, future-dated and out-of-range points.
**An unreadable stored row, by path:** an `overwrite` upload replaces the row it matches, readable or
not. It names that very reading and never compares or keeps what it replaces, so nothing more is lost
and the day can be read again. A sync leaves the row: a correction has to compare the old value and
carry its note. On a `tno_v3` family a custom series' exact name is only in the ciphertext, so an
unreadable one is never matched and the upload is stored beside it. A file import leaves out, and
reports, every file reading that unreadable stored data may already hold (`UnreadableStored`).

**Endpoints:** `POST` / `GET` / `PATCH` / `DELETE /families/{id}/sleep-entries`. `PATCH`
(`SleepEntryUpdate`, all-optional, no `member_id` — a night can't change person) is a
read-modify-write of the whole blob inside ONE `open_family_cipher` call, validated BEFORE
re-encrypting so a rejected edit leaves the stored ciphertext untouched. Editing exists
because the alternative — delete-and-recreate — destroys the night's encrypted note.

**`UNIQUE(member_id, night_of)`.** `POST` on a night already logged returns **409** with a
structured `detail` carrying `entry_id`, so the client offers "edit that night" instead of
creating a second row. Before this, a double-tapped Save or a wearable syncing a night the
user had typed in produced two rows that every average double-weighted, and "nights logged"
could exceed the window it was counted over. Naps would make this `(member_id, night_of,
seq)` (tracked as an issue).

**Validation and provenance live in one place** — `services/sleep.py` prepares creates,
merged PATCHes, sensor writes and archive imports. `duration_min` is supplied asleep time:
`device` for independently recorded totals, `reported` for explicit patient totals, `unknown`
otherwise. Bed/wake-only logs derive output-only `in_bed_min` from UTC instants, including
DST and non-whole-hour offsets, and leave asleep time unknown. New/changed totals must be
finite, positive, ≤1440 and no greater than a valid recorded span. Latency is compared with
the span, never subtracted from an asleep total. Unchanged historical fields survive note
edits; imported inconsistencies remain visible and are excluded from calculations.

**Legacy reads are conservative.** `sleep_payload_for_read` preserves an
unqualified old total in `legacy_duration_min`, with unknown basis and null asleep time.
Source labels alone never establish asleep provenance.

Client statistics use `web/src/lib/sleep.ts` ↔ Android `ui/SleepScreen.kt` ↔ iOS
`Screens/SleepScreen.swift`. Asleep means, debt, readiness and short-night factors use only
eligible totals. With none, Sleep shows **Time in bed — asleep time not recorded**, with
separate timed/eligible counts. Exact efficiency requires a device total and valid span;
quality/latency/awakenings remain independent. `holisticSleepQuality` carries coverage/partial.
There is no `/sleep/summary` or rollup path. Physician reports use the same eligibility core,
keep separate averages/counts before their recent-table cap, and share assembly across live,
print and public links. Offline reports use the client reducer. Tests: `tests/test_sleep.py`,
`tests/test_report_builder.py`, portability suites and native twin vectors.

## Architecture: quotas & medical taxonomy

**Per-unit quotas** (`app/services/quota.py`): `Family.member_seats`,
`Family.user_seats`, and `Family.storage_quota_bytes` cap **tracked people**
(FamilyMembers), **login accounts** (Memberships), and total uploaded bytes;
`NULL` == **unlimited** (the self-hosting default). A *member* is any tracked
person; a *user* is a login — `user_seats` limits how many
logins may join. New units are stamped from `DM_DEFAULT_MEMBER_SEATS` /
`DM_DEFAULT_USER_SEATS` / `DM_DEFAULT_STORAGE_MB` in `create_unit`. `GET
/families/{id}/usage` returns member/user/storage usage + the coding preference (Settings →
"Plan & coding" shows People, **Users**, Storage rows).

**One atomic admission.** `admit_quota(session, family_id, *, members,
users, new_bytes, replaced_bytes)` is the ONLY seat/storage algorithm (`ensure_member_seat`
/ `ensure_user_seat` / `ensure_storage` delegate): non-negative ints only (a negative is an
internal error, never credit), the family crypto lock then the `families` row FOR UPDATE,
limits re-read under the lock (no cached unlimited shortcut), usage counted without
autoflush. Growth must fit; equal/shrinking replacements and removal are admitted above a
reduced quota; `replaced_bytes` comes from the freshly locked row, never a request. Storage
is LOGICAL accepted bytes, admitted at the canonical writer before any row/blob write:
`store_documents` (`len(raw)`), `set_member_photo` (accepted bytes, minus the old photo),
`apply_prepared_meal_photo` (the sanitized JPEG), and routes via `exercise.prepare_route` →
`_apply_route` (exact UTF-8 of the canonical `{"points": …}`; replacement minus the old
route; create/PUT/file import/connectors all converge). The four size columns carry `>= 0`
checks. External blobs go through `app/services/blob_mutation.py`: a
new ref is `stage_blob`-ed: a `blob_deletes` row due in an hour is committed apart before the
write and removed in the caller's transaction, so only a commit keeps the file; after a rollback,
a crash or a commit that never landed the worker deletes it (PostgreSQL only: on SQLite, in
tests, an abandoned file stays). Never call `store.put` yourself
(`tests/test_blob_commit_outcome.py` lists the exceptions). The old ref of a replaced or deleted row is `defer_blob_delete`-d: a
`blob_deletes` row in the caller's transaction, which the minute cron `blob_delete_sweep`
works off (`run_due_blob_deletes`: file first, then the row, retried up to hourly without end).
Never call `store.delete` for a committed ref yourself: a store outage would leave the file. The
table has no `family_id`, so erasing a family keeps its queued deletes; the erasure sweep queues
its own files as side effects of the request. Connector sync turns a storage refusal into the
retryable `<kind>:quota` failure (savepoint rolled back, nothing counted, cursor held).
Aggregate imports are all-or-nothing on what they WRITE: `quota_baseline` freezes the
family first and `admit_import_growth` admits the created people and stored bytes after the
last write (portable `apply_portable_import`, move-out copy, backup restore — restored
families get the TRUSTED `DM_DEFAULT_*` limits, never a manifest's); legacy `/import` and
connection preserve count their people up front. Refusals are typed
(`app/schemas/quota.py`, `quota_refusal`): 409 `member_limit_reached` / `user_limit_reached`
/ `family_already_exists`, 413 `storage_limit_reached`, 429 `person_creation_limit` (fixed
sentences; NEVER 401/403). Client twin: web `lib/quotaMessages.ts` ↔ Android
`ui/QuotaMessages.kt` ↔ iOS `UI/QuotaMessages.swift`.

**One account = one family, enforced at creation.** `create_unit(purpose=…)`
(`UnitCreationPurpose`, internal, never a request field): `initial` (default) refuses ANY
existing membership with 409 `family_already_exists` before KDF/key/person work (POST
/units pre-checks before re-auth too); `move_out` (an authorized departure's empty
destination), `survivor` (a cut's reprovisioning, no membership) and `demo_seed` (demo
logins only) are validated against current state.

**Person churn: 20 new people per login per UTC day** (`admit_person_creation`,
`PersonCreationDaily` table `person_creation_daily`): one conditional
upsert in the creator's write transaction, after the family freeze and idempotency replay,
before the first insert. Spent by POST members, named invitations, the registration
self-person, legacy import, connection preserve and person-producing portable imports (the
initiating login; CLI `import-archive --actor-email`). Connection preserve charges at most
one whole day: keeping more than 20 people needs an unused day and uses it up (seats still
bind). Deletion never refunds it; erasure,
survivor reprovisioning, move-out/graduation/leave-copy relocation and disaster restore
never call it. 429 `Retry-After` = seconds to the next UTC midnight; the shared 429
normaliser keeps the code and sentence. Old days pruned by `retention_sweep` after two
complete UTC days.

**Medical taxonomy** (`app/services/condition_catalog.py`): conditions/allergies
can carry a coded concept so they conform to a standard vocabulary for future
processing, while **free text always works**. `Family.preferred_taxonomy`
(`icd10`/`snomed`/`none`, Tier-0) is set in Settings and picks which code a chosen
concept stores. **`Family.nutrition_units`** (`metric`/`imperial`, Tier-0, set in Settings → "Food & nutrition units", returned in `UsageOut`, PATCHed
via `/units/{id}`) is the *food* measurement system — **separate from body-measurement units**.
The **body-measurement default system** is `User.unit_system` (`metric`/`imperial`, on `MeResponse`/`ProfileUpdate`, PATCHed via `/me`, set in Settings → Appearance) — a
**synced per-user** setting (twin holder: Android `UnitSystemPrefs`, set from `me.unit_system` in
`loadSession`) that picks the default unit shown when logging a measurement (`metricDefaultUnit`/
`metricUnitOptions(metric, system)` twins: `web/src/lib/schedule.ts` ↔ `ui/Metrics.kt`;
temperature still follows `temperature_unit`). The unit field allows a **custom free-text unit**
too (web `Combobox`; Android chips + a custom field). The per-metric *last-used* unit stays
device-local (a convenience) and wins over the system default. `nutrition_units` only flips how
the nutrition UI
shows/enters serving sizes (g↔oz, ml↔fl oz, display-only & bidirectional) **and the
displayed macro/nutrient masses** (protein/carbs/fat/fibre/sugar/sat-fat g↔oz via
`massToDisplay`/`formatMass`, twin `web/src/lib/nutrition.ts` ↔ Android `NutritionScreen.kt`);
calories stay kcal and sodium stays mg (no imperial small-mass unit). Water/hydration is
stored in ml and shown in ml↔fl oz (`waterToDisplay`/`formatWater`). The nutrition page can
override the serving system per-view. On `MedicalRecord`, `code_system` is Tier-0; the `{code, display}`
ride in an encrypted `concept_ciphertext` (as revealing as the title). The
catalog has two layers: a small *curated* common-conditions/allergies set (both
ICD-10 + SNOMED codes, in `condition_catalog.py`) **plus** the **full code sets**
bulk-imported into the `medical_codes` table (Tier-0 reference, like the food
catalog — `app/models/medical_code.py`, pg_trgm GIN on
`lower(display)`, upsert by `(system, code)`). `GET .../condition-catalog?q=&category=`
(`condition_catalog.search_concepts`) returns the curated set always, **plus**
matches from the imported full set for the unit's `preferred_taxonomy` when a query
is given (so the picker searches server-side, not over a bundled list). Import is
operator-driven and **searched locally — never an external call at request time**,
exactly like the food DBs: `app/services/code_import.py` parses **ICD-10-CM** (CMS
public-domain *codes* `.txt` — code + long description, dotted for display) and
**SNOMED CT** (operator's **licensed** RF2 `sct2_Description` file — active FSNs
only), via the worker job `bulk_code_import_job`, the CLI (`dossiermd
import-icd10 --file …` / `import-snomed --file …`), and the **admin panel**
(`GET /admin/code-sources`, `POST /admin/code-sources/{icd10|snomed}/import` →
`CodeSourceStatus`). The importer accepts a release **`.zip`** (URL or path): it
downloads to a temp file and extracts the right member (`_pick_zip_member` — the
ICD-10 codes file, not the addenda/order; the SNOMED `sct2_Description` Snapshot).
**ICD-10 is one-click**: with no `ref` it falls back to `DM_ICD10_CODES_URL` (default
= the current CMS release zip, ~74k codes). **A server that has never imported ICD-10
queues that one-click import itself** (`enqueue_icd10_first_import` in the worker: on
startup, and from the daily `catalog_release_check` in case startup raced the migrations).
Once only — every import path writes the `icd10` `code_source_status` row first, so any row
means it was tried (an offline server keeps its one error on the card); a blank
`DM_ICD10_CODES_URL` turns it off. Without it a fresh database offers only the curated set. SNOMED requires a `ref` since it's
licensed. **New releases are watched, never auto-imported**: the daily
`catalog_release_check` cron (`app/services/catalog_releases.py`) compares the release each import
stamped (`imported_release`) with the newest the CDC lists, shows it on the admin Data sources card
and emails operators once per release; `.github/workflows/catalog-releases.yml` does the same monthly
for the `app/config.py` defaults (USDA Foundation and Open Food Facts are checked the same way). On `MedicalRecord`, `code_system` is Tier-0; the
`{code, display}` ride in an encrypted `concept_ciphertext` (as revealing as the
title). `AddRecordDialog` offers a coded **autocomplete** (`components/ui/combobox.tsx`,
a visible filtered dropdown — replaced the native `<datalist>`, which didn't reliably
surface suggestions inside the modal) for condition/allergy, debounced server search,
each suggestion tagged with the code it would apply under the `preferred_taxonomy`;
anything unlisted saves as plain free text. (Android does the equivalent debounced
server search + visible suggestion list in `WriteDialogs.kt`; both clients show the
import status/trigger in the admin screen.) The shared `Combobox` is also used for
custom-measurement names (`AddMeasurementDialog`).

**Records carry structure beyond a title.** `RecordType` includes `intolerance`
alongside `allergy`/`medication`. `MedicalRecord` has `occurred_on` (start/occurred)
+ `ended_on` (end; NULL = ongoing, e.g. a prescription course) as Tier-0, and an
encrypted `details_ciphertext` (Tier-1 JSON) for type-specific fields — medication
`{dose, dose_unit, frequency, route, prescriber}`, allergy/intolerance
`{reaction, severity}`. The JSON shape is open so new types add keys without a
migration. `AddRecordDialog` shows type-specific inputs + start/end dates. **The
record date is required** in the create form; when the exact day is unknown, the
user supplies a best guess and ticks "Approximate date" — `occurred_on_approximate`
(Tier-0) records that, and the UI shows a leading `~` wherever the date appears
(`recordDateLine`, `PersonTimeline`). The coded-concept picker surfaces its result
**live**: `AddRecordDialog` shows "Coded as ICD-10/SNOMED <code>" only when the
title exactly matches a catalog term (the autocomplete suggests but doesn't force
a selection), else "saved as free text" — so the taxonomy is visibly applied, not
silently dropped. `occurred_on_approximate` rides export/import + the portable archive.

## Architecture: lab / test results

`app/models/lab.py` (`LabPanel`, `LabResult`, `ResultFlag`), `app/services/
lab.py` + `lab_catalog.py`, `app/api/lab.py`. The *test results* side, distinct
from measurements (self-tracked vitals): clinician/lab-reported analytes that
arrive in **panels** (one-off HbA1c, lipid panel, full blood count, …), each
analyte carrying a **reference range** and an **abnormal flag**, and trending
across panels. A `LabPanel` is a test event on a date (optionally linked to its
source `Document`); a `LabResult` is one analyte within it. Tier-0:
`panel_type`, `analyte`, `collected_on`, `source` (orderable/trendable without a
key). **Tier-1**: panel/lab names + notes, and each result's value/unit/range/
flag/notes (one encrypted JSON blob per result). `lab_catalog.py` is a catalog of common analytes
(canonical unit + typical adult reference range + category + LOINC) and panel
templates, exposed at `GET .../lab-catalog` so entry pre-fills units and SUGGESTED
ranges. The catalogue's panic thresholds were removed on 2026-11-13 by design: we never call a
result critical from our own numbers.

**Where each range came from (`ref_source`, 2026-11-13).** Every result records the
source of its range inside its Tier-1 payload: `report` (read from a parsed report),
`user` (typed or changed by the person) or `suggested` (our catalogue range, pre-filled
and saved unchanged); null when the result has no range or predates the field — never
guessed. The server stores null whenever there is no `ref_low`/`ref_high`/`ref_text`.
`LabResultOut`, `LabTrendPoint` and `ReportLabResultItem` carry it, and every surface
that shows a result's range appends " (suggested)" for a suggestion (`refSourceSuffix`
twin, `tests/fixtures/lab_reference_ranges_v1.json`) so our number is never read as
the lab's. A parsed report's printed bounds win WHOLE (`seedRange` twin): one printed
side is never completed from the catalogue, and a suggestion holds only in a unit it can be
stated in (`suggestedRangeIn`): a row whose range is still ours re-derives it when its unit
changes, or blanks its bounds (it stays ours, so restoring the unit restores it).
**What the parser reads after a value** (`_read_lab_tail` in `app/services/extract.py`): the
unit, one range ("3.5 - 5.1") or one-sided bound ("< 41", "≥ 90", "up to 5"), and the report's
marker ("H", "LL", "CRITICAL", "↑") as `ExtractedLabResult.report_flag`, which seeds "Flag on the
report". It never returns "normal". Two ranges, a second bare number, a marker that contradicts
the range, words that make it a cut-off ("<25 deficient"), or a value equal to an exclusive bound return neither, with `range_unread: true`: the
seeded row then shows `RANGE_UNREAD_NOTE` and keeps a BLANK range on every client, because a suggested one could call the value
normal against the report. A result printed only as a limit ("< 0.5") is not a candidate. **The report's own flag** is recorded per
result ("Flag on the report": low/high/critical low/critical high/abnormal) through the
existing `flag` input (`flag_source: "user"`) and read back as `LabResultOut.report_flag`
so editors round-trip it. A panel edit still REPLACES its results (a row sent without
`flag`/`ref_source` stores none). The portable archive carries `ref_source` and
`flag_source`; import keeps a recorded flag and never freezes an automatic one. A lab
explanation's revision drops the two new keys while null, so adding them did not make
existing explanations stale.

**Flags are DERIVED on read, never trusted from storage** — by the SERVER
(`resolve_flag` in `app/services/lab.py`). **No client re-derives a stored flag**:
only the server holds the `flag_source` user-override channel (the report's recorded
flag), so every surface (web, Android, iOS, and the offline archive
viewer — whose archive `app/export/portable.py` writes with the RESOLVED value)
renders exactly what it is given. The client twins (`web/src/lib/labs.ts`,
Android `ui/LabsScreen.kt`, iOS `Screens/LabsScreen.swift`) exist only for the
live preview while typing (`rowFlag`: the recorded report flag, else `autoFlag`).
`auto_flag` compares a numeric value with the result's OWN range only — no range and no
recorded flag is `indeterminate`, and "critical" comes only from a flag the report gave;
a result with no
number goes through `compute_qualitative_flag`, which compares `value_text` to
`ref_text` over a closed negative-expectation token set and returns `indeterminate`
whenever the comparison isn't safely decidable — **a false `normal` is the one
outcome that must not happen** (a REACTIVE serology used to be stamped `normal` at
write time). The stored flag survives only as the USER-OVERRIDE channel
(`flag_source: "user"` in the Tier-1 payload); anything else is recomputed, which is
what retro-fixes mis-stamped history without a decrypt-and-rewrite migration. **Every
new lab read path must go through `resolve_flag`** — the API, the report, the
caregiver overview, `rag/structured.py` and the offline viewer all do.

**`LabPanel.exclude_from_processing` ("Keep private", Tier-0)**
mirrors `Supplement`'s flag: a private panel (HIV/STI serology, tox screen, hCG) is
filtered from EVERY third-party egress — the physician report + share links, the
caregiver overview, `rag/structured.py`, and `/api/v1/labs` — while staying fully
visible in-app. The **portable archive and the encrypted backup deliberately keep
it** (the user's own complete, re-importable copy — filtering would corrupt a
round-trip), carrying the flag as a field. When you add a path that reads lab
panels, filter it (the Tier-2-holds-on-every-egress invariant). The report's labs
section is also **windowed + capped** (`LABS_WINDOW`/`LABS_MAX_PANELS`). The caregiver
overview (`GET /families/{fid}/caregiver/overview`, `app/services/caregiver.py`) gives each
row coverage counts next to its flags — `labs_recent` (lab results in the same window, counted
from the same non-private rows, so a private panel stays uncountable) and
`appointments_tracked` (real, non-self-log calendar events, scheduled or completed, any date)
— so a client can tell "nothing on record" from "nothing flagged" (web `lib/caregiver.ts`
`caregiverStatus` ↔ `caregiver_status` here: attention / review / coverage / clear / untracked).
"Overdue" there means an appointment (`digest.appointment_sql`); a missed medication reminder is
the regimen's to report.

Endpoints: `POST/GET/PATCH/DELETE .../lab-panels`, `GET .../lab-results?analyte=` (a
single analyte's trend). `PATCH` replaces results wholesale (a panel is edited as one
unit, the exercise-session precedent) and re-denormalises `collected_on` onto the
result rows. Every free-text field is length-bounded and `collected_on` cannot be in
the future — a 200 KB note once stretched the Labs page to a 1.8-million-pixel
horizontal scroll, and one 2099-dated panel hijacked the whole verdict band.

Frontend: `LabResultsCard` on the person page (panels with abnormal flags +
per-analyte trend chart) + `AddLabPanelDialog` (template → prefilled analyte rows with
live flag preview, create AND edit via a `panel` prop). **A trend chart normalises
units before plotting** (`LAB_UNIT_CONVERSIONS` in `web/src/lib/labs.ts`): HbA1c
recorded 6.2 % then 42 mmol/mol drew a RISING line on a "%" axis when 42 mmol/mol IS
6.0 %. A point whose unit can't be converted is EXCLUDED and said so — never coerced. **Each result keeps its own
range on a trend** (2026-11-13): `labTrendRanges` draws ONE band only when every plotted result shares one
two-sided range of the same kind (a suggested range is never "the same" as a printed one; a suggested band is
labelled "suggested range"); otherwise the shared chart draws each result's own range as a whisker at that
result (`pointRanges` on web `MeasurementChart` / Android + iOS `MeasurementChart`), with a caption and a
sentence in the chart's text alternative. One report's range never judges another report's result.
Lab panels ride the portable archive (structured JSON + a "Test results" tab in the
offline viewer) and round-trip on import.

## Architecture: nutrition / diet diary

`app/models/nutrition.py` (`FoodCatalogItem`, `FoodEntry`, `NutritionGoal`,
`MealPreset`, `Meal`, `NUTRIENTS`), `app/services/nutrition.py`, `app/api/nutrition.py`. A
MyFitnessPal-style food diary. The **diary** is health data: `FoodEntry` keeps
*when/which meal* (member, `logged_on`, `meal`, `position`) as Tier-0 so a day can
be assembled/ordered without a key, and the **food name + nutrients** (already
scaled to the eaten amount) as Tier-1 JSON in `payload_ciphertext` (AAD-bound to
`food_entry:<id>`, decrypted through the audited boundary so the client totals a
day and charts trends). The **catalog** (`FoodCatalogItem`) is Tier-0 reference
data: `family_id IS NULL` = a seeded global/common food, set = that unit's custom
food; search hits both (`GET .../food-catalog?q=`). `NUTRIENTS` is the one tuple of
nutrient columns/keys the catalog columns and the diary payload both agree on (add
a nutrient there + a column). `meal` is `native_enum=False` (varchar). Endpoints:
`GET/POST/DELETE .../food-entries`, `GET/POST .../food-catalog`, `GET/PUT
.../nutrition-goal?member_id=` (one goal per member, lazily created). The baseline seeds ~44 common foods (only when no global rows exist). Realtime resource: `nutrition` (web keys the diary
query `["nutrition", familyId, …]` so SSE invalidation lands). Frontend:
`NutritionPage` (day nav, calorie ring + macro bars vs goal, meals grouped with
per-meal totals, 14-day calorie trend), `AddFoodDialog` (catalog search → scale by
servings, or a custom-food tab that can save to "my foods"), `NutritionGoalDialog`;
shared nutrient/meal helpers in `web/src/lib/nutrition.ts`.

**Meal presets (reusable meals with set macros).** `MealPreset` (Tier-0 like a custom catalog food — a *template*, not a diary record) lets a user save
a meal they eat often (name + default `meal` slot + defined macros JSON keyed by
`NUTRIENTS` + optional `items` memory-text) and re-log it in **one tap**. Family-scoped
(`member_id` notes the creator; any member can log it). Endpoints `GET/POST/DELETE
.../meal-presets` + `POST .../meal-presets/{id}/log {member_id, logged_on, meal?}` —
*log* builds a normal **encrypted `FoodEntry`** from the preset (`log_preset` →
`create_food_entry`; `meal` defaults to the preset's). Realtime resource: `nutrition`.
Frontend: web `AddFoodDialog` "Saved" tab (list + one-tap log + delete + a create-meal
mini-form), Android `NutritionScreen` "Saved meals" card + `CreateMealPresetDialog`.

**External food databases (self-hosted, no per-lookup egress).** The catalog scales
beyond the seeded ~44 by **bulk-importing Open Food Facts + USDA FoodData Central
into `food_catalog_items`** (`app/services/food_import.py`): `source` (`off`/`usda`/
`seed`/`custom`) + `external_id` (dedup/upsert key) + `barcode` columns, plus a
`pg_trgm` GIN index on name so search stays fast at millions of rows. The operator runs `dossiermd import-off/--usda <dump>` (OFF = streamed
JSONL.gz; USDA = streamed native JSON via `ijson`); rows normalise to a per-100 g
serving. **The OFF default is the CSV export** (`iter_off_csv`, reshaped into the JSONL
record so `parse_off` reads both): 1.3 GB gzipped vs the JSONL's 13 GB, and it streams+parses
all 4.5M products in ~2 minutes. **USDA loads from the admin page too**: an empty ref imports
`DM_USDA_DUMP_URLS` (Foundation + SR Legacy release zips), and any USDA `.zip` URL is streamed
straight out of the zip (`iter_usda_zip`, never extracted). **Search ranks by popularity**:
`FoodCatalogItem.popularity` (OFF `unique_scans_n`) orders imported matches
after family-custom and curated foods. Every importer refuses redirects (SSRF guard), so a
default URL must be the final one — OFF's published links 302 to S3. Clients credit Open Food
Facts (ODbL) when an OFF product is on screen, via `FoodCatalogItemOut.source`.
**Lookups never call an external API** — `GET …/food-barcode/{code}`
(`lookup_barcode`) and the existing `food-catalog?q=` search both read the local DB.
The **only** outbound food traffic is the operator's bulk download + an optional OFF
**daily-delta cron** (`off_delta_sync`, gated by `DM_OFF_SYNC_ENABLED`, default off;
tracks a `off:last_delta` marker in Redis). Ingestion is observable in the **admin
panel**: `FoodSourceStatus` (one row per source — status, live
`running_progress`, last import/delta results, schedule, errors) surfaced at
`GET /admin/food-sources` (+ live counts). The admin panel can also **trigger bulk
imports**: `POST /admin/food-sources/{source}/import` ({ref?, max_items?,
require_nutrition?}) enqueues `bulk_food_import_job` (worker, 12h `job_timeout`) which
streams the dump server-side from a URL (OFF defaults to `off_dump_url`; USDA
uses its configured zips) and updates the status row live; `POST …/off/sync` triggers a delta now.
Web `AdminPage` + Android `AdminScreen` "Food databases" card show status + the
import/sync controls. Barcode scanning: Android (ML Kit/CameraX) → `food-barcode` → prefill; web =
search + manual/`BarcodeDetector` barcode entry.

**Estimating a meal (photo or description) + the "approx" data-quality label.** A row now
records HOW its numbers were arrived at: `FoodEntry.source` (`FoodEntrySource`:
manual|catalog|barcode|preset|text_estimate|photo_estimate, varchar so new values need no
migration) + `confidence` (rule-based, NULL unless it is an estimate) + `meal_photo_id`. All
Tier-0, so a day's data quality is summarisable without a key; existing rows read as `manual`.
`MealPhoto` is the plate itself — Tier-1, AES-GCM under the family DEK,
AAD `meal-photo:<id>`, `image_`-prefixed blob columns so the DEK-rotation drift guards see it;
one photo, N entries (`SET NULL`, so deleting a photo never deletes the diary, and deleting the
last entry reclaims the photo). Service: `app/services/food_estimate.py` — tier 1 is
`split_food_description` (pure grammar) + `resolve_fragments` (one bounded catalog query per
fragment, capped at 20); tier 2 asks the sidecar's `POST /food-estimate` for the food NAMES and
re-matches them locally, so our catalog always decides the nutrients. Images are sanitised in a
spawned secret-free child (`app/services/image_sanitize.py` + `image_worker.py`): EXIF/GPS
stripped, ≤1024px, JPEG, **fails closed**. Endpoints (`app/api/nutrition_estimate.py`):
`GET/POST/DELETE …/food-estimate/status|consent`, `POST/GET/DELETE …/meal-photos`,
`POST …/food-estimate` (proposes, writes nothing; an external photo estimate also needs the
photo UPLOADER's consent, `meal_photos.uploaded_by_user_id`, else 409
`ai_photo_uploader_consent_required`) — and the confirm saves through
`POST …/food-entries/batch` in `app/api/nutrition.py` (one boundary open for the whole plate).
Flags: `food_estimate` (tier 1, never plan-disabled — it costs nothing per request) and
`food_estimate_photo` (tier 2, free-tier disabled like `lab_extraction`). Realtime resource:
`nutrition`. Twins: `isApprox`/`FOOD_SOURCE_LABELS`/`foodSourceLabel`/`estimatedShare`/
`estimatedShareLine` in `web/src/lib/nutrition.ts` ↔ Android `ui/Nutrients.kt` ↔ iOS
`UI/Nutrients.swift`. Clients: web `AddFoodDialog` Estimate tab + canonical
`components/FoodEntryRow.tsx`; Android `ui/FoodEstimate.kt` + `NutritionScreen.kt`; iOS
`Screens/FoodEstimateDialog.swift`. Egress + consent posture: `SECURITY.md`.

**Nutrient status/gap math + trends sub-page + "Where to find it".** The single-day Nutrients
section (web `NutrientGrid.tsx` ↔ Android `NutrientsCard.kt`) shows each tracked macro/micro
against its DRI target with a card/list toggle and an explicit `"untracked"` state — a zero
that means "no food in the catalog carries this nutrient yet" (micronutrients ride the USDA
import above, not the seeded/OFF catalog) must never render as a failed target.
`GET /families/{family_id}/food-catalog/sources` (`nutrient_source_foods` in
`app/api/nutrition.py`, service `nutrient_sources` in
`app/services/nutrition.py`) answers "foods commonly high in X" — Tier-0, USDA-sourced rows only
(Open Food Facts branded-product data would surface powders/supplements), capped at 10, returns
`[]` when no USDA data is loaded so the client hides the section; reference information, not a
recommendation. Web `NutrientSources.tsx` renders it as a
"Where to find it" subsection of the Nutrients card. `/nutrition/trends` (web
`NutritionTrendsPage.tsx`, Android `NutritionTrendsScreen.kt`) is a nav-hub sibling of the daily
view: a labelled trend chart per nutrient, window averages, a day-level consistency sentence, and
the relocated hydration history (moved off the daily page). Twins (pure, so the offline viewer
imports the web module directly — `viewer/src/sections/Nutrition.tsx`):
`nutrientStatus`/`nutrientGap`/`lowNutrients`/`SECONDARY_MACRO_KEYS`/`TRACKED_NUTRIENT_KEYS`/
`LIMIT_KEYS`/`dailyTotals`/`dayWithinTarget`/`consistency`, and the constants
`GOAL_MET_FRACTION`/`GOAL_PARTIAL_FRACTION`/`LIMIT_TOLERANCE`/`CALORIE_BAND`, in
`web/src/lib/nutrition.ts` ↔ Android `ui/Nutrients.kt`. `nutritionChartData` is a further twin of
the same web file, but its Android counterpart lives in `ui/NutritionTrendsScreen.kt` instead
(chart-plumbing dependent, not domain math) — stamp it at LOCAL noon on both sides, never UTC, or
the trends chart lands a day off at UTC+12 and beyond. iOS has no counterpart yet
(tracked as an issue).

## Architecture: exercise / workouts

**Exercise is a nav HUB** (like Regimen/Reproductive), split into per-type sub-pages: **Overview**
(`/exercise`, all types — the person-page card + `onOpenExercise` deep-links still land here),
**Strength** (`/exercise/strength`), **Cardio** (`/exercise/cardio`), **Classes**
(`/exercise/classes`, flag `exercise_classes`), **Sport & other** (`/exercise/sport`). One component
+ a `view` prop (web `ExercisePage(view=)` ↔ Android `ExerciseScreen(view=)`, mirroring
`SupplementsPage(kind=)`); each view filters sessions/routines by the `activityView` twin
(`web/src/lib/workouts.ts` ↔ `ui/ExerciseScreen.kt` — every `activity_type` maps to one view;
strength is the catch-all) and composes the shared cards, hiding irrelevant ones (no volume/muscle
on cardio; distance instead of volume; etc.). Logging is **not** fragmented — every sub-page opens
the same `AddWorkoutDialog`, pre-defaulting the activity to the view's family. **Attended classes:**
a class = a `WorkoutSession` with a classes-family `activity_type` + Tier-1 payload
`class_name`/`studio`/`instructor` (the session payload is JSON, so **no migration**) — surfaced in
the logger (shown only for class activities) + a Classes-view stats card. **Booking:** a booked
class is a `CalendarEvent(event_type="class")` — reuses the
calendar's reminders + weekly recurrence + resolve (attended/cancelled/missed); the Classes view
lists upcoming classes, "Book a class" reuses `AddEventDialog(defaultType="class")`, "Attended"
resolves the event. **Book a class for 1+ people at once:** the shared `AddEventDialog` takes
`allowMultipleMembers` (+ `defaultMemberId`) — the class-booking path shows a multi-person picker
(web checkbox list ↔ Android `MultiChipRow`) and **fans out client-side**, creating one independent
`CalendarEvent` per selected member (each its own reminder + resolvable separately; no linked
"booking group", no schema change — the events are independent by design). Web reports partial
failure ("Booked for 2 of 3"); the Android caller loops `createEvent` per id via `onSaveMembers`.
Server-side `activity_type` filtering + auto-logging a session on attend are deferred
(tracked as issues).

**Cloud connector seam:** `app/services/connector_activity.py` writes through the canonical
workout services, with identity `(member_id, source, external_id)` (`source` = provider key,
`source_app` = provider label). The partial unique index `uq_workout_sessions_member_source_external`
applies when `external_id IS NOT NULL`. The internal-only Tier-1 `vendor_sha256` makes an identical
replay "unchanged" (no write or invalidation); patient fields (`notes`, class metadata, exercises)
survive replays, and edits to vendor-owned fields survive until the vendor record changes.
The seam reuses one cipher per sync via `family_cipher_scope`; the fingerprint never reaches
API/portable/viewer output, while encrypted backup retains it.

`app/models/exercise.py` (`ExerciseCatalogItem`, `WorkoutSession` → `WorkoutExercise` →
`WorkoutSet`, `WorkoutGoal`), `app/services/exercise.py`, `app/api/exercise.py`
(5 tables + pg_trgm GIN on `lower(name)` + ~94 seeded exercises). A
workout diary mirroring nutrition, unified across **strength and cardio** by a single
`measurement_type` discriminator on the catalog item (`weight_reps` / `bodyweight_reps` /
`weighted_bodyweight` / `assisted_bodyweight` / `duration` / `distance_duration` /
`reps_only`, stored `native_enum=False`) — it decides which set fields are meaningful and
how volume/e1RM/pace compute. The **catalog** (seeded common exercises + a family's custom
ones; `family_id IS NULL` = global) is Tier-0 reference data, searched server-side with
accents folded and the best name match first (whole name → whole words → start of a word →
letters inside a word, then custom, verified, name). The **diary** is a session hierarchy:
`WorkoutSession` (Tier-0: member,
`performed_on`, `activity_type`, `status`, `source`, ordering) → `WorkoutExercise` (Tier-0:
`catalog_item_id`, `measurement_type` snapshot, `position`, `superset_group`, `rest_seconds`)
→ `WorkoutSet` (Tier-0: `position`, `set_type` warmup/working/drop/failure/amrap,
`completed`). The **performance numbers** (weight, reps, distance, duration, RPE/RIR, set
note; the exercise name; the session title/notes) are **Tier-1**, each row's
`payload_ciphertext` AAD-bound (`workout_session:<id>` / `workout_exercise:<id>` /
`workout_set:<id>`), decrypted only through the audited boundary. **Volume / estimated-1RM /
personal records / MET-calories / active-minutes are computed CLIENT-SIDE** over the
decrypted diary and never stored as authoritative columns (so the three clients can't drift)
— warm-ups and incomplete sets are excluded from stats by default. Goals are **weekly** (WHO
150 active minutes). Endpoints: `GET/POST .../exercise-catalog`, `GET/POST/PUT/DELETE
.../workout-sessions` (PUT replaces the whole session — a workout is edited as one unit),
`GET/PUT .../workout-goal`. Realtime resource: `workouts`. The shared math/labels live in ONE
place per client (`web/src/lib/workouts.ts`; Kotlin helpers in `ExerciseScreen.kt` — e1RM
Epley/Brzycki, volume, MET calories, pace, the measurement_type→set-field map; iOS twin:
`Screens/ExerciseCards.swift`). The exact-seconds core `sessionDurationSeconds` /
`sessionDurationSecondsK` uses supplied route `moving_seconds` (zero included) → Strava
`duration_min` (zero included) → positive started/ended span → positive `duration_min` →
completed duration sets. Minutes wrappers divide by 60 without rounding; pace, PRs, calories
and aggregates keep that precision until display. The report's `duration_seconds` in
`app/services/report_share.py` follows the same rule (an additive report field). Frontend: web
`ExercisePage` + `AddWorkoutDialog` (session→exercise→set editor with "previous" auto-fill
from the last session of each exercise) + `ExerciseGoalDialog` + `ExerciseCard` (person page);
Android `ExerciseScreen` + `PersonExerciseCard`. Workouts **round-trip through the portable
archive** (`app/export/portable.py` build + import + offline-viewer "Workouts" tab) and the
encrypted `backup` (`BACKUP_TABLES`; not in the older JSON export, like supplements) and have
**help articles** on both
clients (web `help/content/exercise.tsx`, Android `HelpContent.kt` "Exercise" category).
**Reusable routines** are built too — `WorkoutRoutine` (Tier-0 template):
"Save as routine" from the editor, "Start" a routine (pre-fills the editor), "Repeat last
workout"; `GET/POST/PATCH/DELETE /workout-routines`, realtime `routines`, web + Android UI, and they
round-trip through the portable archive. **Per-exercise progression + PRs** (nouta-inspired):
pick an exercise → estimated-1RM/top-set chart + a PR board (best weight/e1RM/volume/reps),
computed client-side via `exerciseProgression`/`exercisePRs`/`exerciseNames` in
`web/src/lib/workouts.ts` ↔ Android `ui/ExerciseScreen.kt` (twins). **Multi-day training plans**
— `WorkoutPlan` (Tier-0: ordered `days` JSON, each `{label, routine_id}`);
`GET/POST/DELETE /workout-plans`, realtime `plans`, web `PlansCard`/`CreatePlanDialog` + Android
`PlansCard`/`CreatePlanDialog`, an "Up next" heuristic (day after the one matching your last
session title), "Start a day" pre-fills the editor from its routine; rides the portable archive
(routine ids remapped on import). **Share + copy routines across families** — opt-in
`WorkoutRoutine.shared`: `GET /connections/{id}/shared-routines` +
`POST /connections/{id}/copy-routine` (gated by accepted connection; copies a fresh, private,
owned routine into the caller's family). Web/Android: a "Share" switch per routine + a "Copy from
family" card. A **rest timer** (per-exercise `rest_seconds`,
auto-starts a countdown on set-complete, skips drop sets) and an **interactive live session**
("Start workout" → running clock + tick-as-you-go + auto rest timer + Finish stamps
`started_at`/`ended_at`) are built on both clients. The **device-sync batch** (`/measurements/batch`)
validates each reading individually and skips/logs bad ones (e.g. a future `measured_at` from clock
skew) rather than 422-ing the whole sync. Still deferred (tracked as issues):
rich superset UI, RPE column, device import, profile mirroring, live-session in-progress
persistence, and an exploratory on-device activity classifier.

**GPS routes / maps (cardio: running/cycling/walking) — built.** A `WorkoutSession` optionally
carries a **GPS track**: the coordinates are a **Tier-1** encrypted blob (`route_ciphertext`,
`deferred` so it never loads on the session list; AAD `workout_route:<id>`, distinct from the
session payload AAD), while a **Tier-0 summary** (`has_route`, `total_distance_m`,
`elevation_gain_m`/`_loss_m`, `moving_seconds`, `break_count`) is stored in the clear so the
list/filters/charts work without a key. **NEVER put lat/lng or a bounding box in Tier-0** — a
bbox alone re-identifies home/gym (the Strava-heatmap lesson); the render extent is derived
client-side from the decrypted track. The server computes the summary through the boundary on
write (`app/services/exercise.py` `_route_summary` — Haversine distance, hysteresis-thresholded
elevation gain/loss, moving-time + auto-pause "breaks"). Endpoints:
`POST .../workout-sessions` accepts an optional `route` (points); `GET .../workout-sessions/{id}/route`
lazy-loads the decrypted track (audited); **`POST .../workout-sessions/import`** (multipart)
imports a **GPX or TCX** file (`app/services/route_import.py`, namespace-agnostic XML; **no external
geo calls** — elevation from the file's own `<ele>`, no DEM/geocode; FIT deferred). Routes
**round-trip through the portable archive** (`portable.py` export decrypts + re-encrypts on import).
**Map privacy stance:** web and Android route maps load **OpenStreetMap basemap tiles**.
iOS draws routes on **Apple MapKit** basemaps (`ios/DossierMD/Screens/RouteMap.swift`).
Tile coordinates disclose the approximate route area to the tile server; this trade-off is
disclosed to users. Route coordinates remain encrypted at rest. A self-hosted
MapLibre + `.pmtiles` basemap is a future opt-in `InstanceSetting`. Twin
math: `web/src/lib/workouts.ts` `haversineM`/`routeDistanceM`/`cumulativeDistances`/`elevationStats`
↔ Android `ui/ExerciseScreen.kt`. Renderers: web `components/RouteMap.tsx`
(`RouteMap`/`ElevationProfile`/`RouteCard`) ↔ Android `ui/ExerciseScreen.kt`
(`RouteMapCanvas`/`ElevationCanvas`/`RouteSection`); both surface distance/moving-time/elevation/
breaks. Splits (`routeSplits` and split rows) are web-only; Android `RouteSection` and iOS
`RouteCard` have no split rows. **Still deferred:** the on-device Android GPS **recorder** (live start/pause/auto-
pause/stop — web can't do reliable background GPS, so web is import+viewer only), FIT import, the
MapLibre basemap opt-in, and HR-zone / training-load analytics — tracked as issues.

## Architecture: supplements (regimen + intake log)

**Medications reuse this whole subsystem via `Supplement.kind` (`supplement`|`medication`).** The
regimen/intake/adherence/reminder/history machinery is kind-agnostic; the Medications page is the
Supplements UI parametrized by `kind` (web `<SupplementsPage kind="medication"/>` at `/medications`;
Android `SupplementsScreen(kind=…)` + `Dest.Medications`). List/catalog endpoints take a `kind` filter;
medications add encrypted `route`/`prescriber` payload fields. Reactivating (`active=true`) clears
`ended_on`. When you change supplement behaviour, it applies to medications too — keep them in lockstep.
**Course vs ongoing (`Supplement.is_course`):** a med/supplement is either a
finite **course** (e.g. a 7-day antibiotic — `ended_on` is the planned last day, set at creation,
and its reminders carry `recurrence_until=ended_on` so they stop then via `set_reminders(..., until=)`)
or an **ongoing** regimen (no end). `SupplementOut` derives `course_complete` (past its end) +
`days_remaining` (days left; 0 = today; null for ongoing). Clients show an Ongoing/Course toggle +
"length (days)" input (computing `ended_on` = start + length − 1 inclusive), label "Course · Nd left/
complete", and drop completed courses out of the active stack (`active && !course_complete`).
`is_course` rides the portable archive. Twin UI: web `AddSupplementDialog` (`RegimenState.isCourse/
courseDays`) ↔ Android `SupplementsScreen` (`courseEnd`/`courseDaysBetween`).

`app/models/supplement.py` (`Supplement`, `SupplementIntake`, `SupplementCatalogItem`,
`FREQUENCIES`), `app/services/supplement.py`, `app/services/dose_schedule.py`,
`app/api/supplement.py`. A
supplement-stack tracker: a **regimen** of what you take regularly + a **log** of
doses + adherence review. Tiering mirrors nutrition/medications: a `Supplement`'s
**schedule** (`active`, the `schedule` JSON, the derived `frequency`, `started_on`/`ended_on`)
is Tier-0 so "due today" and adherence compute without a key, while the **name + dose** ride a Tier-1
`payload_ciphertext` (JSON `{name, brand, dose, dose_unit, form, timing, intake_timing,
source_url, notes}`, AAD-bound to `supplement:<id>`, decrypted through the audited
boundary) — revealing, like a medication.
**`SupplementSpan` (Tier-0) is the period HISTORY those two date columns
cannot hold.** Reactivating a supplement clears `ended_on` by design
(`app/services/supplement.py`), so a drug taken Jan–Mar, stopped and restarted in August used
to read as one unbroken band from January — which overstates exposure exactly where a
before/after read of a chart depends on it. The new table records each contiguous period and
is exposed as `SupplementOut.spans` (oldest first, batched via `spans_by_supplement` — never
per row). It was added **additively**: `started_on`/`ended_on` keep meaning "first start" and
"end of the current period", so `course_complete` and `days_remaining` are
untouched; adherence scores only days inside a period (`scored_days`). Maintained from four write paths (create / deactivate / reactivate / date-edit),
rides the portable archive **nested** under its supplement (like `lab_results` under a panel,
so import re-parents it with no separate data file) and `BACKUP_TABLES`. It backs the
measurement-chart **regimen overlay** (twin `web/src/lib/regimenOverlay.ts` ↔ Android
`ui/RegimenOverlay.kt` ↔ iOS `UI/RegimenOverlay.swift`; the offline viewer renders it too).
**`Supplement.exclude_from_processing` ("Keep
private", Tier-0) mirrors `MedicalRecord`'s flag**: a private med (birth
control/HRT/PrEP) is filtered from EVERY supplement egress — the physician report
(`report_share.py`), the caregiver digest + derived adherence signals (`caregiver.py`), and
the assistant's structured context (`rag/structured.py`); rides the portable archive; web
defaults it from `Family.default_private`. When you add a new path that reads supplements,
filter `exclude_from_processing` (the Tier-2-holds-on-every-egress invariant). See
`tests/test_reproductive_privacy.py`. `timing` is the
legacy *when* time-of-day label (morning/noon/afternoon/evening/night/bedtime) — per-dose slot
labels in the schedule replaced its dropdown, and a stored value is shown only where no slot
carries a time or label; **`intake_timing`**
is the food relationship (`INTAKE_TIMINGS` in `app/schemas`: `no_preference`/`with_food`/
`empty_stomach`/`before_food`/`after_food`/`with_water`) — a dropdown that replaced the old
boolean `with_food` (back-compat: a legacy `with_food=true` row reads as `intake_timing=with_food`);
medications carry the same `intake_timing` key in their `details`. `source_url` is an optional
product/source link. Labels live in one helper per client (`web/src/lib/supplements.ts`;
a Kotlin `intakeTimingLabel` in `SupplementsScreen.kt`). A `SupplementIntake` is one logged dose (Tier-0: `supplement_id`
+ `taken_on` + `source`; the sensitive name lives on the supplement). The
`SupplementCatalogItem` is Tier-0 reference data (NULL `family_id` = a seeded common
supplement; ~34 are seeded) for quick-add.

**Structured identity (built — class + FDA UNII + DSLD catalog).** A supplement is no
longer just a free-text name. Two axes, both optional (free text always works — the
`condition_catalog` philosophy): **(1) ingredient class** — a Tier-0 `Supplement.supplement_class`
(`SUPPLEMENT_CLASSES` in `app/schemas`: vitamin/mineral/botanical/enzyme/probiotic/amino_acid/
fatty_acid/protein/other; a class reveals nothing so it's Tier-0), **auto-derived server-side**
from the name via `classify_supplement` (`app/services/supplement.py`) when not supplied, user-
overridable, and always populated in `SupplementOut` (derived from the decrypted name for legacy
rows with a NULL column). Nattokinase → `enzyme`. The name→class rules are a **three-way twin**
(backend `classify_supplement` ↔ `web/src/lib/supplements.ts classifySupplement` ↔ Android
`ui/SupplementsScreen.kt classifySupplement`). **(2) FDA UNII coded substance** — stored exactly
like `MedicalRecord`'s coded concept: Tier-0 `Supplement.code_system` (`'unii'` when coded, reveals
nothing alone), while `unii_code`/`unii_display` ride the Tier-1 `payload_ciphertext` (as revealing
as the name). Both ride the portable archive. The **catalog** mirrors `FoodCatalogItem`: extended
with `source` (`seed`/`custom`/`dsld`) + `external_id` + `unii` + a pg_trgm GIN on `lower(name)`
(curated seeds carry verified UNIIs — Nattokinase `H81695M5OP`, CoQ10, etc.).
Quick-add from the catalog now carries the row's class + UNII onto the regimen. **DSLD bulk import**
(`app/services/supplement_import.py`, mirroring `food_import.py`/`code_import.py`): the operator
loads the NIH ODS Dietary Supplement Label Database (125k+ labels → ingredients + UNIIs) into the
catalog — streamed server-side, searched locally with **no per-lookup external call**. DSLD is
**operator-provided (no default URL, licence-gated like SNOMED)**: CLI `dossiermd import-dsld
--file <dump>`, worker `bulk_supplement_import_job`, admin `GET /admin/supplement-sources` +
`POST /admin/supplement-sources/dsld/import` (`SupplementSourceStatus`). The
ingestion UI lives ONLY in the operator console (`admin/src/pages/DataSourcesPage.tsx`), never the
patient clients. **Medications share the model**, so the class/UNII columns apply to `kind='medication'`
too (a med-specific RxNorm coding path is deferred — tracked as an issue).

**The dose schedule is the source of truth.** `Supplement.schedule`
is a Tier-0 JSON `DoseSchedule` (`app/schemas`): `pattern` (daily | weekdays | interval | monthly |
cycle | as_needed), `every`, `weekdays` (Mon=0), `month_day` (1–28 — the recurrence engine clamps
29–31), `cycle_on`/`cycle_off`, `anchor_date` (the phase reference; the server always fills it),
`slots` (1–12 of `{time "HH:MM" | null, label}` — labels like `with_breakfast`/`bedtime` are Tier-0,
they say no more than the clock time), `remind`, and `tz` (the IANA zone the times are in; null = a
legacy, day-granular schedule). The pure logic is a **five-way twin** — `app/services/dose_schedule.py`
↔ `web/src/lib/doseSchedule.ts` (the offline viewer imports it) ↔ Android `ui/DoseSchedule.kt` ↔
iOS `UI/DoseSchedule.swift` — pinned by one shared fixture table; validation, `effective_schedule`,
`reminder_event_specs` and `local_today`/`due_at` are server-only. **`frequency` is DERIVED**
(`derived_frequency`: daily / twice_daily / thrice_daily / weekly / as_needed, else `custom`) and
rewritten on every schedule write, so old apps and `/api/v1` keep a coarse summary; nothing
computes from it. A row without a schedule or an archive/snapshot
without `schedule` is read through `effective_schedule` → `legacy_schedule` (more distinct reminder
times than the frequency implies add slots, so no stored time is dropped). Every surface renders
`describeSchedule` ("Mon, Wed, Fri · 08:00") — stack cards, Me page, physician report, emergency
card, the assistant snapshot, record-explanation evidence and the offline viewer — and the one
editor is `DoseScheduleEditor` (web ↔ Android `ui/DoseScheduleEditor.kt` ↔ iOS
`UI/DoseScheduleEditor.swift`), in the add AND edit dialogs for both kinds. **Legacy-write
protection** (`apply_schedule_write` — old apps re-send `frequency` + `reminder_times` on
every save): (1) a `schedule` in the request wins and the legacy fields are ignored; (2) else a
`frequency` that differs from the derived one rebuilds the legacy schedule it means in the current
`tz` — never from `custom` (that would erase a rich schedule), and a frequency alone never switches
reminders back on; (3) else `reminder_times` that differ from the current timed slots replace the
slot times (`[]` = reminders off with the slots kept; a label survives where its index and time
still match; untimed slots pad the given times back up to the current dose count — the request's
frequency is by now the current one or absent, so it names no other count; a paused item's echoed
`[]` is ignored, and so are the `reminder_times` of a request whose `frequency` is `custom` — an
older app build shows no reminder picker for a frequency it doesn't know and always sends `[]`,
which would otherwise switch a rich schedule's reminders off); (4) else the schedule is untouched
and **no reminder is rebuilt** — nor is one when a new client re-sends an unchanged `schedule`.
`frequency: "custom"` without a `schedule` is a 422 on CREATE only (`SupplementCreate`); an edit
(`SupplementUpdate`) accepts it as the no-op it is, since old clients echo the derived value back.
**Edits keep the schedule's timezone:** every client's edit dialog sends the stored
`schedule.tz`, and only a tz-less (legacy) schedule takes the editor's zone (account timezone,
else device) — so a family member in London correcting the dose on a Sydney user's item never
moves their 18:00 reminder. The editor's helper line names the zone the schedule will use ("Uses
your time zone: X" when it is the viewer's own, otherwise "Times are in X"); legacy rule (2) keeps
the current `tz` for the same reason. **An emptied optional field clears it:** in a PATCH an
explicit `null` clears an optional payload field (`update_supplement`'s `cleared` list) while an
omitted key is unchanged; web (`x.trim() || null`), Android (`toBody(clear =
EDIT_OPTIONAL_FIELDS)`) and iOS all send `null` for exactly the fields the user emptied on the
form — never for a field the form doesn't show, and never for a non-empty value that fails to
parse (a decimal-comma dose "2,5" is parsed, not nulled).

**One day basis — the schedule's own day.** Every "today" an item is judged or dated on is its
schedule's day: for a schedule with a `tz` that is `local_today(tz, now)` (`schedule_today`), the
same date its timed reminders are keyed on; a tz-less (legacy) row is on the CALLER's account day
(`account_day(User.timezone, now)` — the viewer's day every client counts it on), and on the UTC
date when the account has no zone, as `count_day_zone` reads it (the clients then use the device day,
which the server cannot know). Server-side jobs with no caller (reminders, the caregiver digest, the adherence-drop cron)
keep the server date for a tz-less row.
An item added, resumed or stopped with no date of its own is dated on the same day, so its first dose never precedes its period.
Reminder times sent without a zone, when an item is added or its schedule changes, are stored in the item's own zone, else the account's, so the reminder worker is on that day too.
`list_supplements` computes `doses_today`, `taken_today`, `due_today`, a course's end and the adherence
window per row on it, the bell and the refill-alert scan judge a course's end on it too, the caregiver overview / digest trigger / adherence-drop cron judge each item's window
on it, and every "log now" path — `POST …/supplements/{id}/log`, the public API's
`POST /api/v1/supplements/{id}/log` and voice apply — stamps it when no `taken_on` is sent (the
date of `taken_at` in `tz` when one is sent). Both log routes and the patient MCP share `intake_day`, which
also files a zoneless legacy schedule's `taken_at` under its account-day date and clamps to today — the
offline-replay rule in "login security & offline vault" — so a "Taken" tapped at 21:05 in Los Angeles counts
for the day its 21:00 reminder belongs to, not the server's UTC tomorrow, and the reminder clears. The
clients never trust the server's `due_today` for this (it stays in the API for other consumers):
the `isDueToday` twin decides from the schedule on the schedule's local day —
`isDoseDay(scheduleOf(s), todayIn(schedule.tz))`, a zoneless legacy schedule on the viewer's own
day — so an offline snapshot from yesterday still answers correctly.
`SupplementOut` carries the effective `schedule` (always present), the derived `frequency`,
`due_today` (`is_dose_day(schedule, day)` on that day), `doses_today` + `target_per_day` (doses per
dose DAY = the slot count, so weekly is 1; null only for as-needed) + `taken_today` (`doses_today >=
(target_per_day or 1)`) + **schedule-aware** `adherence_30d` (`compute_adherence`: `min(1, doses
logged / Σ expected_doses(schedule, day))` over the days the item was active in the 30 ending on
that day — twice-daily needs 2 doses/day, Mon/Wed/Fri expects nothing on the other days, a new item
isn't penalised for days before it started, a pause between two `SupplementSpan`s expects nothing,
days before `schedule_from` — the day after the last edit that changed the doses — are left out
because an older schedule set them (an edit on the item's first day, or within a day of creating it
in the app, is a correction and leaves nothing out), and a dose still due today is not missed yet; null for as-needed, and — the minimum-history floors
`_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES` (3 and 3) — for a scheduled item active fewer than 3
days or with fewer than 3 doses expected, so a medication added today never reads 100% or 0%; ONE
definition, shared with the adherence-drop cron and the caregiver overview/digest, which score 14
days and widen to 28 for an item with too few doses in 14 (weekly;
`supplement_adherence_window_days` names the window used); their "tracked" count
uses `has_measurable_schedule` so an unscored monthly item still counts) + `reminder_times` (the distinct clock times
of its reminder events — except a paused `remind` item, which has none: it reports its schedule's
timed slot times, the ones reactivation re-arms, so an old client echoing them isn't read as
"reminders off") + `reminder_event_id`. A non-dose day reads "Not due today", never a 0/1.
**"As needed" means pattern `as_needed`, nothing else:** a scheduled item with
`adherence_30d == null` (too little history, or nothing expected yet — created on a non-dose day,
or between an every-N-weeks item's doses) shows the `ADHERENCE_NO_HISTORY` copy ("Not enough
history") on web, Android, iOS and the viewer, never "As needed"/"PRN".
**The "Today" control is additive (one concept on both clients):** a single "Log
dose" button records one intake per tap (stamped with the time), an `n/target`
indicator shows progress *without ever capping logging*, today's doses are listed as
chips each with its own ✕ to undo, and "Earlier…" backdates a forgotten dose
(`SupplementsPage` web, `TodayControl`/`DoseChip` Android). It never overloads a
second tap as "delete" — removal is always the explicit per-dose ✕. **Logging is
fully decoupled from reminders** (`log_intake` no longer advances/completes any
event — that entanglement caused phantom wrong-day intakes and double counts).
**Reminders reuse the calendar but are a *living schedule*, never "consumed":** when
`schedule.remind`, `set_reminders` creates **one recurring `CalendarEvent` per TIMED slot**
(`event_type=supplement`, via `reminder_event_specs`): `daily` → every day; `weekdays` → every
`every` weeks on those weekdays; `interval` → every `every` days; `monthly` → every `every` months.
**A cycle needs no calendar-schema change: it is N events** — `cycle_on` events per slot, event *i*
starting on the first day ≥ today in phase *i* and repeating every `cycle_on + cycle_off` days, so
every client's existing recurrence expansion draws it (capped at `cycle_on × timed slots ≤ 400`).
Each event carries `timezone = schedule.tz` (clock-time delivery — see "calendar & reminders"),
starts on the first dose day ≥ today in that zone and never before `started_on`, stops at
`recurrence_until = ended_on` for a course (a cycle phase starting after the course ends is never
armed), and is titled `Take {name}` for non-private items, or `Medication reminder` /
`Supplement reminder` for private items. A rename or privacy flip retitles existing events,
including history. Direct calendar edits and recurring-event writes also use the current
regimen's canonical title under the family crypto lock. Backup restore retitles private items'
events inside the restore transaction.
PAT events and search filter linked private reminders before decryption, and cached search
events must still exist in the caller's family and be permissible. Reminders are
rebuilt only when the schedule changes, the item is reactivated, or a course's end moves. A
supplement reminder's per-day doneness is **computed from intakes**: `list_notifications`
suppresses it once the day's expected doses are logged (`satisfied_supplement_days`, target
`max(1, expected_doses(schedule, day))`) or once its day is past, and `advance_due_reminders` rolls
the single row forward to the next occurrence (in place, no spawned rows — `roll_reminder_forward`)
from the `tick_reminders` cron, so daily nudges keep coming without a dose-log having to roll them.
Completing a supplement reminder from the calendar (`_resolve`) just logs an intake for the day the
request names (once per reminder and day) and rolls the row forward (it does **not** spawn a "completed" occurrence the way non-supplement
recurring events do). **Deactivating (`active=false`) clears its reminders** (`clear_reminders`) so
it stops nudging, and **reactivating re-arms them from the stored schedule** (they used to be lost
for good); deletion cascades them via FK. As defence-in-depth, `list_notifications` also suppresses
any supplement reminder whose supplement isn't `active`, so a deactivated supplement never produces
a "no longer available" notification.
Endpoints: `GET/POST/PATCH/DELETE .../supplements`, `POST .../supplements/{id}/log`,
`GET/DELETE .../supplement-intakes`, `GET/POST .../supplement-catalog`. Realtime
resource: `supplements` (+ `events` when a reminder changes). Frontend: web
`SupplementsPage` + `AddSupplementDialog` (catalog search / custom + the `DoseScheduleEditor` + a
"Food" `intake_timing` dropdown), Android `SupplementsScreen`, iOS `SupplementsScreen` — each: a "My
stack" with the additive today control (Log dose + `n/target` progress + removable per-dose chips +
backdate), per-item adherence, and history; an empty page shows the first-run `PageSetup` and, once
skipped (or for a read-only viewer), the canonical `EmptyState` — never a second blurred overlay.
**Quick add → "Log a dose"** (web `QuickDoseDialog` ↔ Android `ui/QuickDoseSheet.kt` ↔ iOS
`Screens/QuickDoseSheet.swift`) logs a dose of an item the header's active person already tracks
(`POST …/supplements/{id}/log`); its "Add a new medication/supplement" links navigate to
`/medications|supplements/<person>?do=add-supplement`. The free-text `LogDoseDialog` (the ad-hoc
`DoseLog`) stays only on the person page / condition hub `DosesCard`.
**Intake history is a GitHub-style calendar heatmap**
(weeks × 7 days) with a **30D/90D/1Y window**, coloured per day **none / partial / full**
from that day's `expectedDoses` (so a twice-daily's morning-but-not-night day reads as partial,
and a non-dose day with no dose is neutral, never a miss — `adherenceDayLevel`),
month labels, and a legend — on every client. **Click-to-backfill:** tap a missed day to
log a dose dated to it (`taken_on=<day>`), tap a logged day to remove the latest — so
forgetting for a few days is one tap per day to fix; web cells hover-show the date + the
day's intake **times**, Android lists recent days with their times; "Earlier…" still logs a
precise past time/dose. Supplements + their intake history **round-trip
through the portable archive** (`app/export/portable.py` build + import; re-encrypted
under the target key) carrying the effective `schedule` (an archive without one falls back to
`legacy_schedule`, as a live row without one does); reminder events aren't exported — the import
re-arms them from the schedule for every ACTIVE `remind` item (`days_before=0`). The offline
viewer renders `describeSchedule` and computes adherence with `expectedDoses`. The encrypted
`backup` carries the rows as they are (`BACKUP_TABLES`: supplements, intakes, spans, and the
reminder `calendar_events` with their `timezone`); the older JSON `export`/`/import` carries
records/docs only.

**Supply and refill alerts** (`app/services/supply.py`, the stock routes in `app/api/supplement.py`, the `supply-alerts`
worker cron). An item can track how much is left, so the app says when a refill is due.
- **The ledger.** `SupplementStockEvent` (`supplement_stock_events`) has four kinds: `count` and `refill`
  (entered by the person), `dose_size` (written by the server whenever `per_dose` is set or changed) and
  `rebase` (written only by archive import). `recorded_at` is the DATABASE clock, so an app/DB
  clock skew can't hide a dose logged after a count; ledger order is `(recorded_at, id)`. The quantity and
  its unit ride a Tier-1 payload (AAD `supplement_stock_event:<id>`); the only Tier-0 data are
  `Supplement.tracks_supply`, the event kind and `recorded_at`. The item's settings (`unit`, `per_dose`,
  `pack_size`, `warn_days`, `warn_left`) are in the supplement's own Tier-1 payload under `supply`.
- **Derivation.** On-hand is never stored. It is the latest count (or rebase), plus the refills after it,
  minus the doses the server recorded after it (`created_at` after the count's `recorded_at`, and not
  dated before the count's day), each at the dose size in force when the server recorded it. Server clocks
  only: a phone's `taken_at` never moves a dose across a count. This lives once, in
  `app/services/supply.py` (`on_hand`, `project`, `supply_by_supplement`), server-side only; every client
  only formats `SupplementOut.supply`. Dose text the server can't read exactly counts as one usual dose.
  The list read COUNTS the doses with no dose text in SQL (per dose size in force) and decrypts only
  the few that carry one, so its cost never grows with doses taken as prescribed since the count.
- **Removal.** Only the latest `count`, or a `refill` recorded after it, can be removed (`removable_ids`,
  and `StockEventOut.removable` is exactly what DELETE accepts). Unit lock: a count that changed the unit,
  or whose previous count or rebase is in another unit, is never removable (`changes_unit`; 409
  `supply_event_locked`). Each entry stores its own `unit` and `StockEventOut.unit` carries it, so a
  history row prints in the unit it was recorded in. A row written before the per-entry unit existed has no stored unit and reads
  as the item's current unit (tracked as an issue).
- **Endpoints.** `GET/POST .../supplements/{id}/stock` and `DELETE .../stock/{event_id}`. Each charges the
  family's closed per-family budget `admit_supply_stock` once the caller is authorised, before any item
  lookup, lock or decrypt. The POST takes an `Idempotency-Key` (form kind `supply_stock`): a replay answers
  with the item as it now stands and writes nothing, and a key reused on another item is a 409. Writes
  take the family crypto lock; 409 `supply_not_tracked` while tracking is off. Settings go through
  `PATCH`/`POST` on the supplement itself (`SupplementUpdate.supply`): a `SupplyIn` object REPLACES all
  five settings, `null` stops tracking.
  The PATCH's `supply.on_hand` is a COUNT, so `edit_supplement` takes the same optional `Idempotency-Key`
  (form kind `supplement_edit`): a replay answers `_find_out`, applies and publishes nothing, and a key
  reused on another item is the same 409.
- **Alerts.** The daily `supply-alerts` cron (`supply_alert_scan`, 05:40; `find_supply_alerts`) works per
  family, takes the family shared read lock first, and decrypts only non-private items
  (`source_predicate`: an `exclude_from_processing` item gets in-app status only, never an alert). It
  raises `supply_low` / `supply_out` `Notification`s: family-shared, textless (`source_record_id` is the
  item), `due_at` held to 09:00–21:00 on the item's own day basis (`alert_due_at`). Dedup is existence:
  any alert of that kind for the item, read or not, blocks another, and a `supply_out` blocks a
  later `supply_low`. They are cleared (`clear_supply_alerts`) on any stock write, supply-settings change,
  flip to private, deactivation and delete, so the next low starts a fresh episode; each of those paths
  also publishes `notifications`. `supply-alerts` is in the secops `WORKER_NAMES`.
- **Archive.** The portable archive carries each item's settings, an export-time `supply` snapshot and the
  ledger nested under it (with units). Import writes the ledger, then one `rebase` per tracked item at the
  snapshot on-hand, stamped by the database clock after the re-created doses, so those doses are never
  subtracted again. Imported instants at or after the import move to just before it
  (`_kept_instants`), so the rebase always outranks every imported count. A malformed `supply` is refused
  before anything is written. The offline viewer shows supply as of export and the ledger.
- **Public egress.** `/api/v1`, the hubs glance, voice and the patient MCP connector (its regimen read
  `app/mcp_patient/reads.py` `regimen`, behind get_medications, search, fetch, the prompts and the
  log_dose preview) never compute or return supply (`list_supplements(include_supply=False)`). The public model is a supply-free `SupplementOut`, so
  the PAT contract and its reviewed digests are unchanged. Voice cannot record a refill or a count.

## Architecture: real-time updates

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
  `sse_tickets` row bound to the live enforced session, consumed once within 60 s under the
  shared `sessions.validate_session_authority` locks; prepare/PAT/device-less access gets 503
  `realtime_unavailable`). `?token=`, JWTs and every bad ticket get one fixed `401
  sse_ticket_invalid`, never a session end. Before every forwarded hint and on each 20 s
  heartbeat the stream re-runs `current_stream_scope` (session check + current memberships) in
  a short closed session: removed families are unregistered and their queued hints dropped; a
  new family (or a user-scoped `memberships` hint) yields a `profile` hint and closes, so the
  client reconnects with a fresh scope. Malformed/extra-key envelopes never leave the server.
  `sse_tickets` is account auth state (excluded from backup/export/erasure; the minute
  `prune_sse_tickets_job` deletes rows five minutes after expiry). `app.state.redis` is the shared ARQ pool. The
  worker publishes from `parse_document_job`. Resources published today include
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
  **Gaps:** pub/sub has no replay, so after the subscriber loses Redis and is subscribed again it
  ENDS every stream that was open across the gap (`RealtimeSubscriber._end_missed`); each client
  reconnects with its jittered backoff and resyncs. For the same reason `GET /events` waits (2 s at
  most) for `RealtimeSubscriber.ready()` before it opens. The heartbeat is a real `event: ping` frame
  (`data: {}`, no `resource`), sent as the stream opens and then every 20 s, because EventSource
  hides comments from the page: web resyncs on the first delivery, not on `onopen`, and closes and
  reopens a stream that delivers nothing for `STREAM_LIVENESS_MS` (three heartbeats); the phones
  have a read timeout for that and ignore the ping.
  Events carry NO sensitive data — clients refetch through
  the normal audited endpoints. Best-effort: a publish failure never breaks the triggering request.
- **Cross-family changes (connections, links, tree, shares, emergency access).** Server rules:
  **commit, then publish** (a hint sent before commit lets the refetch read the old state), and
  target families come from DB rows (`conn.other_family(...)`, the share row, the grant) — never
  from request input. A change that touches two families publishes to BOTH: disconnect
  (`connections`, `links`, `tree`, `notifications`, `shares`, `break-glass` and `members` — the
  last because it clears the other family's "linked" badge and may copy preserved people),
  record share revoke (the `shares`
  resource, to owner + recipient), the worker's `propagate_record_job` (`shares` to the record's
  family + each new recipient, `notifications` to each family holding a first-degree nudge), and
  every break-glass grant/request/veto/release/reissue (`break-glass` to owner + grantee). Those
  views are keyed differently from the resource, so the web maps each resource to every view
  built from it — `REALTIME_FANOUT` in `web/src/lib/realtime.ts` (`links` → connected tree +
  family history; `tree` → connected tree + hereditary risk; `shares` → family history + the
  sharing overview; `connections` → the sharing overview; `break-glass` → grants, requests,
  availability + the sharing overview). The bridge cancels any in-flight fetch THEN invalidates
  (`refreshQuery`), so a response requested before a revoke can't land as fresh, and after the
  stream re-opens `resyncAll` refetches every active query once (pub/sub has no replay).
  `NEVER_AUTO_REFRESH` keys are never auto-refetched or cancelled: `break-glass-outgoing` (its
  GET mints a one-time capability URL) and `extract` (re-runs a document extraction and would
  wipe the user's review edits).

## Architecture: login security (devices) & offline vault

- **Signed-in devices + new-device alerts** (`app/models/device.py`,
  `app/services/security_alerts.py`, `app/api/devices.py`): every token-minting path
  resolves the calling install (client-minted random `X-Device-Id`, stored OUTSIDE token
  storage on all clients so logout never resets it; `X-Client`/`X-Device-Name` label it).
  Unknown/absent device at sign-in → best-effort alert email (fire-and-forget, never on
  the login hot path) + a user-scoped `kind="security"` bell notification (one
  unread row per device, replaced with a fresh id). Tokens carry the device row id as a
  `did` claim; access requests, `/auth/refresh` and SSE tickets reject revoked devices
  immediately. Open SSE streams re-check the session before every hint and on heartbeats,
  so a revoked device's stream ends before its next hint; web+Android+iOS probe
  the session on `devices` events and on reconnect. Legacy tokens without `did` stay
  accepted. Surfaces:
  `GET /me/devices` / `POST /me/devices/{id}/revoke` / `/me/devices/revoke-all`
  (token_version bump = everywhere) / `POST /auth/logout`; a "Devices" card in Settings →
  Security on web+Android+iOS. Registration **seeds** the device silently; password reset
  and account recovery return 204 without tokens or device seeding (a held reset: 202). Sign in
  separately with the new password and any enrolled factor; demo sessions are device-less and
  excluded. A sign-in with no usable device id gets an "Unknown device" row in both session modes
  (`security_alerts.unknown_device`), so dropping the header skips neither the alert nor the hold.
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
  Mail copy: `_spawn_email_changed_notices`, the new-device mail. Web-only page copy, since the link
  opens in a browser on every platform.
- **Passkey as a second factor** (`passkeys.passkey_is_only_factor`, `auth.py`): on the password
  path of `/auth/login` a passkey with no TOTP yields `PasskeyFactorChallengeOut`, never a session
  (signed `passkey_factor` token, `twofa` lifetime and jti rules). `POST /auth/passkey-factor/begin`
  → `/complete` (one attempt per ceremony; `begin_factor`/`verify_factor`/`consume_factor_assertion`)
  answers as `/2fa/verify` does and runs the shared tail. Failures spend the TOTP ledger. Only
  `/auth/login` passes `password_path=True`: a new password-accepting session path must too. Passkey
  sign-in never takes this branch. Old builds get the challenge with no access token
  (tracked as an issue).
- **Password reset hold** (`app/models/password_reset_hold.py`, `app/services/password_reset_hold.py`):
  `needs_reset_hold` = `passkey_is_only_factor`. Both reset paths then call `place_hold_locked`,
  which stores the Argon2 hash and the password and email fingerprints, changes nothing else and
  restarts `release_at` on a replacement (`RESET_HOLD_HOURS = 72`, amendment 2026-11-07); the route answers 202
  `PasswordResetHeldOut`. `notify_hold_placed` writes the `security_reset_hold` bell and mails a
  `reset_hold` rescue link after the commit. `apply_reset_locked` is the one definition of what a
  reset applies. The minute `release_password_reset_holds` cron takes account then hold (`SKIP
  LOCKED`), one commit per hold, and rechecks `_still_bound`. `cancel_hold` audits one of the six
  fixed reasons in `_FIXED_REASON_TEMPLATES`. Change-password, email change and
  `/auth/recover-account` (immediate, not an inbox proof) cancel it; enabling TOTP leaves it for the
  release check. `/me` carries `reset_hold_release_at`; `DELETE /auth/reset-hold` is the signed-in
  cancel. TOTP accounts stay immediate and strip passkeys.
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
  calls `spawn_credential_alert`; `_notify_operator` then sends one message per rule through the secops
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
  fingerprint. A new outward share MUST call it and sit outside `/api/v1`; on web it goes through
  `withSharingAuth`, and `web/src/lib/sharingSites.test.ts` fails on an unwrapped caller. Two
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
  `share_used_bell_failed`. `/me` also carries `mfa_enrolled`, which drives `MfaPromptCard`.
- **Export notice** (`security_alerts.notify_export_ordered` + `announce_export_ordered`): the four full-export handlers in `app/api/data.py` (`export_data`,
  `download_backup`, `download_archive`, `request_export`) write a user-scoped
  `security_export` bell row for every owner login in the export's own transaction, then mail
  each owner after the commit (`EXPORT_ORDERED_SUBJECT`/`EXPORT_ORDERED_TEXT`, fixed, no names).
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
  retention, since every quick-log writes a receipt (the key rides the online call too);
  the 7-day prune cron is only for what is left over; replay answers
  `{id, idempotent_replay}`). The vault is wiped on logout/duress/env-switch and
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
  `/api/v1` `POST /events` rides the same path (kind `event`). Details:
  ADR-0031.
- **Session refresh** (`POST /auth/refresh`) checks user → `token_version` → device →
  expiry, in that order (`decode_token(..., verify_exp=False)`), so `refresh_expired` means
  the token is otherwise valid — the one refusal the mobile clients answer by HOLDING the
  offline vault and queue for the same user — and an expired
  token never stamps its device (`last_seen_at`/`last_ip`). `POST /auth/change-password`
  answers 200 with a fresh `TokenPair` (N7; an older server's 204 is handled by the clients).
  A client whose answer was lost refreshes with the `change_id` it sent and gets that session
  again for 24 h, or rules the change out (`_recover_change_locked`, ADR-0074). Two-factor changes and
  a Secret Key change take the same `change_id` (ADR-0079); recovery codes are never sent twice.
  The password-reset mail (`/auth/request-reset`) and the recover-account notice
  (`/auth/recover-account`) are spawned (`spawn_email`, labelled with the recipient), never
  awaited.
- **Other degraded-network rules (backend).** Break-glass keeps one pending request per
  grant by locking the grant row (`FOR UPDATE` in `app/services/breakglass.py`
  `create_request`), and the unique index `uq_break_glass_requests_pending_grant` holds the
  same rule. The assistant stream (`chat_stream`, `app/api/assistant.py`) creates a new thread
  only just before it persists an answer, so a stopped or failed stream leaves no empty
  "New conversation".

## Architecture: email verification

- **`app/models/email_challenge.py` + `app/services/email_verification.py`**: one unconsumed signup challenge per email, or one change/verify per user; new issuance re-arms the live row when purpose, address and login all match, else deletes it, serialized per scope by a Postgres transaction advisory lock.
- **Secrets/lifetime**: 6-digit codes stored as JWT-secret-derived HMACs, links as SHA-256; 30-minute expiry, 5th wrong code expires (never consumes), resend rotates both within 24 hours; the replaced code and link stay valid as `previous_*` until the relay accepts the new mail (`retiring_previous`), never past their own expiry, with one shared attempt count (always compare through `code_matches` / `link_matches`); consumption clears the signup payload (password as Argon2 hash only). Daily pruning removes consumed/stale rows. Challenges are excluded from family backups/archives.
- **`app/api/auth_email.py` + `auth.py`**: verify-first signup creates no user/family/session before confirmation; `register` and `change-email` return uniform 202s for free/taken targets. Taken change targets still get a pending challenge, but never its code, including on resend; `/me.pending_email` must not become an oracle.
- **Confirmation**: code or `/verify-email` confirm click (never page load); signup confirmation by code or link needs the signup password (400 `password_required` / `password_mismatch`; only mismatches count on the code-attempt counter). Signup/address-claim races return 400 `signup_unavailable` / `email_unavailable`, never 500. A confirmed change bumps `token_version`, audits and notifies both addresses; current-address verification does not sign out.
- **Address binding**: invitation proof binds the invitation's normalized address, current offer and ceremony credentials; unrelated invitation/signup challenges are refused without mutation. New invitation accounts are verified by this proof, and existing accounts require a fresh matching inbox challenge even when verification is switched off. Other verify codes apply only to their issued address; immediate off-switch changes discard pending challenges. Every completed address change clears pending elevations through `clear_pending_elevations`, locking memberships in `(family_id, id)` order, auditing ids and publishing after commit. Reset links carry a mailed-address hash and verify only the current address; in prepare an old-address link still resets the password but verifies nothing. In enforce (`app/services/password_reset.py`) each link has a single-use `password_reset_authorities` row holding only the token's SHA-256 and bindings: an old-address or otherwise changed link answers 400 `reset_invalid` with nothing changed, and a successful reset issues no session and, in one locked transaction, cuts every session/refresh credential, revokes PATs and removes passkeys.
- **`trusted_email()`** gates superuser promotion and digests, plus future breach/step-up mail; security tripwires and password reset still go to the current address. Invitation acceptance uses independent invite-bound proof rather than this helper's verification-off shortcut. Token-only old clients receive 409 `email_unverified` / `inbox_proof_required` with reload instructions; successful proof establishes real `email_verified_at`. An earlier migration grandfathers existing accounts (`email_verified_at = created_at`).
- **Signup consent**: `register` validates `acceptance` first and carries it in the signup payload; completion re-validates it against the live policy (terminal 400 `account_policy_changed` if the policy moved) and records it at the payload's `submitted_at`, when the boxes were ticked.
- **Switch**: `DM_EMAIL_VERIFICATION` defaults on; off restores instant signup/change and the existence oracle, trusts all addresses, and makes the new verification endpoints 404 `verification_disabled`. Production/staging refuse to start with it on unless `DM_EMAIL_BACKEND=smtp` + non-empty `DM_SMTP_HOST`.
- **Never 401/403 on these endpoints for verification refusals** — DossierMD JSON 401/403 ends the mobile session and wipes the vault. Use 400/404/409; existing authentication, demo-deny and wrong-password 401/403 behaviour remains.
- **State/surfaces**: `/me.email_status` is `verified` / `unverified` / `unchecked`, with `pending_email`; web `EmailCard` + shared `EmailCodeStep` + `VerifyEmailPage`, Android/iOS email row + `ChangeEmailDialog`, admin `PatientUsersPage` unverified tag. Account challenges have no offline-viewer surface.
- **Tests**: `tests/conftest.py` defaults verification OFF; dedicated suites opt in with `verification_on`. Shared `mail` captures sends across auth/auth_email, verification service and worker (`mail.sent`, `mail.last_code(to)`).
- **Twins**: web `lib/emailVerification.ts` ↔ Android `ui/EmailVerification.kt` ↔ iOS `UI/EmailVerification.swift` (+ server `normalize_code`): `CODE_LENGTH`, `normalizeCode` (ONLY ASCII 0-9), `isCompleteCode`, `emailBadge`/`canVerify`, byte-identical copy including `changeCodeSentCopy(email)`, and `codeErrorMessage(err)` (preserves terminal 400 server messages). Pinned by `emailVerification.test.ts` ↔ `TwinLogicTest.kt` ↔ `TwinLogicTests.swift` (iOS execution gap tracked as an issue).

## Architecture: documents

**Background malware scan.** Uploads are not scanned in the request. A stored document, collection
slice or member photo gets `scan_status` (`Document.scan_status`, `FamilyMember.photo_scan_status`;
`pending` | `clean` | `not_scanned` | `blocked`) — `pending` when `DM_CLAMAV_HOST` is set, else
`not_scanned`. `app/services/file_scan.py` holds the pipeline: the worker's `scan_file_job` decrypts
through the boundary and streams the plaintext to clamd; a hit tombstones the row (bytes, text and
chunks gone, filename kept), audits and sends a `file_blocked` notification; an unreachable
scanner leaves the row `pending`. The `scan_sweep` cron (every 2 min) re-enqueues rows pending
longer than `scan_sweep_stale_seconds` and logs ERROR past `scan_stuck_alarm_seconds` (6 h).
`parse_document` runs after a clean verdict, not at upload. `app/services/scan_gate.py` is the one
egress gate: `require_servable` (409 `file_scan_pending` / 410 `file_blocked`) on authenticated
paths, `servable_or_404` on public ones. **A new egress path must call `require_servable`, be added
to `EGRESS_ROUTES` in `tests/test_scan_gate.py`, and appear in the call-site allowlist in
`tests/test_scan_gate_callsites.py`.** `python -m app.cli rescan --family <id> | --all` moves
`not_scanned` rows back to `pending`. Parse-on-the-spot imports use `scan_if_warm`.

`app/models/document.py` + `app/services/documents.py` + `app/api/documents.py`.
Raw files (PDFs, reports) are **encrypted at rest under the family DEK** via the
crypto boundary — only Tier-0 metadata (filename, type, date, size, MIME, user
**folder tags**) is plaintext, so lists/filters (member, type,
year, linked-record, tag) never unwrap a key. **Custom names:** `Document.display_name`
(Tier-0 like the filename, `PATCH …/documents/{id}` `{display_name}`, null
clears; validated without separators, quotes or control characters; the upload form takes an optional `display_name` too, applied only when the upload stores ONE document — a .zip that unpacks to several files ignores it) is a friendly label beside
the ORIGINAL `filename`, which still decides format, downloads, archive paths and DICOM slice
order (collections sort by filename, which is why a rename does not rewrite it). It rides
search, the report, share-link metadata (only after the password is checked on a protected
link), both backup formats, the portable archive and the viewer. The Documents page has a **List /
Folders toggle**: folders group by tag + linked condition (+ Unfiled); tags are
edited per-row (`DocumentRow` TagsDialog) and normalised server-side. `content_ciphertext` is `deferred` so metadata/list/search queries never
detoast the bytes — readers that need them use `documents.load_document_blob`
(backend-aware). **Blob storage is pluggable (`app/services/blobstore.py`, opt-in):**
`DM_BLOB_BACKEND=db` (default) keeps ciphertext in the DB column; `=fs` (+ `DM_BLOB_FS_ROOT`)
offloads document/photo/route ciphertext to files to keep tens of GB out of Postgres
(the store only ever sees ciphertext; per-row `storage_backend` so legacy rows still read).
Cap via `DM_MAX_UPLOAD_MB`. Documents, photos, and routes all ride the cold-egress paths
(backup/portable/share) backend-aware, and deletes clean up fs files. `RecordDocumentLink` ties
conditions↔documents into a traceable web (`/documents/{id}/links`,
`/records/{id}/documents`). `parse_status` + `parse_document_job` (dispatcher
seam) drive async parsing: `parse_document` (`app/services/documents.py`) decrypts via
the boundary, runs the local text extractor (`app/services/extract.py` — pdfminer / text /
.eml + **local OCR** for scans, no network — RapidOCR (PP-OCR on ONNX Runtime, weights
bundled in the wheel) with tesseract as fallback; `_ocr_rows` regroups RapidOCR's per-run
detection boxes back into physical LINES, which the analyte↔value matching and the
reviewer's `context` line both depend on) **in a sandboxed child process**
(`app/services/sandbox.py` → `extract_text_isolated`, the ONE entry point — never call
`extract_text` directly from app code). Those parsers eat attacker-supplied bytes while the
API/worker holds the master key, a DB session and service tokens, so the child is spawned
(never forked — a fork copies the key), gets a scrubbed env, resource limits and no core
dumps, and `sandbox_worker` must not import `app.config`/`app.db`/`app.security`/`app.models`
(there's a static test). It stores the extracted text encrypted
(`text_ciphertext`, Tier-1) and records `documents.extracted_count` (Tier-0). Tier-2
(`exclude_from_processing`) is never read.

**Two optional tiers ride on top of the parse job** (both off unless an AI service is
configured, both strictly additive, both in-deployment — a failure always leaves the plain
regex+OCR result):
- **Vision OCR** — the sandbox child can also return page **rasters it re-encoded itself**
  (`rasterize_pages` → `ParsedDocument.pages`, `want_pages=True`), and `vision_read` sends
  those to the sidecar's `POST /ocr`, which is a **router** to an OpenAI-compatible vision
  endpoint. The VLM therefore never parses the uploaded bytes — only PNGs we produced inside
  the sandbox. Extra capacity can come from an **on-demand burst worker** supplied by an extension (the
  `ocr_burst` extension point; none loaded means local reads only). It never blocks — the first
  document of a burst is read locally while the burst worker starts.
- **The LLM second reader** (`app/services/extract_llm.py`, `POST /extract-entities`) — a
  schema-constrained model reads the same text and its candidates are MERGED with the regexes,
  stamping `source` (`regex`/`llm`/`both`) + `confidence` + `conflict`. **It can never drop or
  demote a regex candidate** (unit-tested invariant); for labs it also never supplies a range or
  flag: one it saw differently becomes a `conflict` note plus `range_unread`, and a range that would then
  call the value normal is left out; every field is re-validated locally
  against `MetricType`/`lab_catalog`, and `context` is located in the document rather than
  taken from the model. Stored encrypted (`llm_candidates_ciphertext`,
  rotation-registered, rides backup) because the pass is far too slow for the interactive
  review. Review UIs badge it and order *disagreements → AI-only → the rest*
  (web `byNeedsAttention` ↔ Android `sortedBy` — twins). **Supervised review:** clients show "review N
readings" → `POST /documents/{id}/extract`, which **reuses the stored text** (so opening the
review never re-OCRs — it only re-decrypts; falls back to extracting for an older doc with no
stored text). Each candidate carries its **`context`** (the surrounding line) so the
reviewer sees *where* each value came from, plus a **per-reading `measured_at`** parsed from
that line (`_find_datetime`; the `/extract?date_format=` param — the caller's date-format
preference, dmy/mdy/ymd — disambiguates slash dates like 05/06, defaulting day-first) so a
document logging many
readings at different times keeps each one's own timestamp (the dedup key includes the
timestamp, so identical values at different times are both kept). The review UI (web
`ParseDocumentPage`, Android `ParseDocumentScreen`) auto-runs on arrival and lets the user
**edit (metric/value/unit/datetime), approve, or dismiss** each reading + expand the full
document text, before any `measurements/batch` import — nothing is saved until they confirm.
**Finishing a review is explicit:** `PATCH …/documents/{id}` requires
`{"extraction_reviewed": true, "review_version": V}`, where V is the `content_version`
opened for review. Metadata and both preview responses expose `extraction_review_version`;
previews capture it with the stored text/LLM snapshot. Under the family lock, only a current
parsed/skipped generation can be acknowledged. Missing versions receive `review_upgrade_required`;
stale or unsettled generations receive `document_review_changed` (409, before any mutation).
Completion stamps `extraction_reviewed_at` + `extraction_review_method=explicit`; repeating it
preserves the timestamp. False reopens; reparse/parser replacement clears both. Parsers refresh
the document after acquiring the family lock and before replacing suggestions, so overlapping
parsers advance the current version and clear intervening review stamps. Saving a panel
or measurement never acknowledges the source. Historical timestamps are kept as `legacy_unknown`; readers conservatively apply the same label to a
timestamp without a method, without mutating it. The parse-review page (web
`ParseDocumentPage`, Android/iOS `ParseDocumentScreen`) has the one explicit control
(canonical `DocumentReviewSection` on each client, logic in the `documentReview` twin): no client
marks a document reviewed after an import or a panel save any more; "Mark review complete" sends
the version pinned from a LIVE metadata read when the review opened (never replaced by saves,
refetches or live updates; a preview stamped with another version retires it until "Refresh
suggestions" re-reads the document and both previews), and "Reopen review" sends only
`{"extraction_reviewed": false}`. Neither is queued offline or retried. The document page's
review controls follow in a later change; installed implicit native callers must upgrade before explicit
semantics are announced. Backup retains operational review state; the portable archive/viewer omits it.
A scan with no recoverable text → `skipped` (re-runnable via the document `reparse` action).
Uploading a **.zip** unpacks into one document per file (`unpack_zip`, guarded
against zip-bombs/Zip-Slip and capped by `DM_MAX_ZIP_FILES`/`DM_MAX_UNPACKED_MB`);
only explicit `.zip` uploads unpack, so zip-format office docs (.docx) are stored
whole. The upload endpoint returns a **list** of documents (one, or N for a zip).
**Password-protected uploads** (`app/services/decrypt.py`): detected by content
(PDF `/Encrypt`, OLE-encrypted Office, encrypted-zip flag). If protected with no
password, the endpoint returns `422 "password_required"`; wrong password →
`422 "password_incorrect"`; correct → the file is decrypted (pikepdf / msoffcrypto
/ pyzipper) and the **plaintext** stored (re-encrypted under the DEK). The
*document* password is used transiently and **never stored** — so future views
need no password. The client (`UploadDocumentDialog`) prompts and re-submits.
Documents ride the **backup archive** as ciphertext and appear (metadata only) in
**export**. Download decrypts through the boundary and is audited.
`GET /families/{id}/records` lists decrypted records (audited) — used by the UI
to render records and the condition-linking picker.

Niche upload formats (e.g. `.ket`, `.cdax`) are accepted and stored as-is
(download only).

**Collections (scan studies / uploaded folders).** A `DocumentCollection`
(`app/models/document.py`) groups files that belong together — e.g. a folder or
zip of DICOM slices from one scan. Tier-0 metadata only (name/type/date), like
documents. `Document.collection_id` is a nullable FK with **`ondelete=SET NULL`**
so removing a collection never destroys files. `POST …/collections` (multipart,
`require_family_member`) accepts **many files** (a `webkitdirectory` folder
picker sends each) *or* a single `.zip` (unpacked into the same collection),
creates the collection, and stores all files through the crypto boundary tied by
`collection_id`. `GET …/collections` (with per-collection file **count + total
size**, summed in one grouped query) + `GET …/collections/{id}`
(slices, ordered by filename) + `DELETE …/collections/{id}?delete_documents=`
(default deletes the files; `false` just ungroups). `GET …/documents?ungrouped=true`
returns only loose files, so the UI shows collections as cards and loose docs as
rows separately. Frontend: `UploadCollectionDialog` (folder/zip picker) and two
viewers — the lightweight `DicomSeriesViewer` series stack and the advanced
Cornerstone3D `CornerstoneViewer` (see `web/CLAUDE.md` → "DICOM viewers").

Note: collections **round-trip through the portable archive** (`app/export/portable.py`
exports `data/collections.json` + each document's `collection_id`; import recreates the
collections and re-groups the files via id remapping). The older JSON `export`/`backup`
still carry the files only, not the grouping.

**Temporary share links** (`app/models/document.py` `DocumentShareLink`,
`app/services/share_link.py`, public `app/api/public.py`): a time-boxed,
**unauthenticated** capability to view one document — e.g. for a physician.
`POST …/documents/{id}/share-links {expires_in_days}` (default 14, ≤365) mints an
unguessable `secrets.token_urlsafe(32)` token; **`POST /capabilities/document/content`** (no auth,
a handle from `POST /capabilities/open`) serves the decrypted file
inline (`cache-control: no-store`) via the `share-link` worker principal. The link
is inert once `expires_at` passes or `revoked_at` is set; creation/access/revoke
are all audited and access bumps `access_count`/`last_accessed_at`. Listable +
revocable per document. **Tokens are hashed at rest** (`share_link.hash_token`);
the raw token is returned once at creation. **Password (default-on) + optional
email (built):** every link gets a generated one-time **password** by default
(`generate_share_password`, stored as an Argon2id `password_hash`,
on both `document_share_links` and `profile_share_links`) — a second factor beyond
the token. `ShareLinkCreate` adds `password_protect` (default true) +
`recipient_email`; `ShareLinkOut` returns the raw `password` once + `emailed`. The
**URL now points at the SPA viewer** `{web}/s/{token}` (not the API): a new public
`SharedDocumentPage` (`/s/:token`) reads `POST /capabilities/document/meta`
(kind/filename/requires_password, no PHI), shows a **password gate**, then fetches
`POST /capabilities/document/content` with an `X-Share-Password` header and previews inline / downloads.
`public.py` `_enforce_password` rate-limits guesses per token (12/min, fail-open) and
returns 401 `password_required`/`password_incorrect`. If `recipient_email` is set the
link is emailed via `send_link_email(password_protected=...)` (best-effort, reuses the
`EmailSender`); the password never enters the mail service. Clients show it once and ask
the sender to pass it by a text or a call. The send is called after the commit with
`wait_s=EMAIL_WAIT_S` (3 s): the send runs as a spawned task, and `emailed` is true only
if the relay accepted it within that wait — a send still in flight reads false (the client
says to copy the link) and carries on in the background. Frontend: `ShareLinkDialog` (email field +
"Password protect" switch + shows the link & password once). Collections share the
same path. **Photos leave without metadata:** the stored document is the exact upload, but
the link's bytes (single file in `document_content_action`, collection ZIP via
`share_link.clean_collection_images`) and the PAT download (`app/api/v1/documents.py`) go through
`image_sanitize.clean_image_for_egress` AFTER the reading commit: parser-runner operation
`image_strip` (`image_worker._strip`) re-encodes JPEG/PNG/WebP/GIF/BMP/TIFF in the same format and
size with orientation applied and no EXIF/GPS/XMP/IPTC/comments, and the parent re-walks the output
(`parser_runner.file_previews.metadata_free`). HEIC is not decoded (the HEVC codec wheels are GPL):
`parser_runner/heif.py` copies the primary picture's coded data into a new, bare container, and the
parent accepts only its canonical bytes. Fail closed: an uncleanable image (AVIF, HEIC with alpha,
animated, over 20 MiB/52 MP, undecodable) is never served — link 404 (503 when the runner is busy),
whole ZIP refused, PAT 409 `image_metadata_unremovable` (parser 503 when busy/unavailable).
Non-images pass byte for byte; own downloads, archive and backups keep the original. Any NEW
third-party egress of document bytes must call `clean_image_for_egress` (route policy: cost
`parser` + `parser.admission`/`parser.image_strip`, regression nodes in `tests/test_share_exif.py`).

**Physician profile reports** (`app/models/report.py` `ProfileShareLink`,
`app/services/report_share.py`, public viewer in `app/api/public.py`): the same
capability shape, but the payload is an *assembled, decrypted, read-only report*
of **one person's selected profile sections** rather than a file — "share with my
doctor, pick what they see." `POST …/members/{id}/report-links {sections[],
expires_in_days}` (sections ⊂ `REPORT_SECTIONS` = profile/records/measurements/
labs/hereditary/supplements/documents; empty = all) mints a `token_urlsafe(32)`
token; **`POST /capabilities/report/content`** (no auth) returns the report JSON, built
through the boundary as a `report-link` principal (one unwrap), audited
(`report_link_create`/`_access`/`_revoke`). **Same password (default-on) + email**
as document links: `ReportShareCreate` adds `password_protect`/`recipient_email`,
the response returns `password`/`emailed`, the public endpoint enforces the password
(header, rate-limited) with a `POST /capabilities/report/meta` probe, and
`ReportPage` shows a password gate before rendering. The link `url` points at the
**web SPA** route `/report/:token` (built from `web_base_url()`), a public page that
fetches the JSON and renders it; Android only mints + shares the link (no native viewer).
Documents ride the report as **Tier-0 metadata only** (no file bytes — hand out a
document share link for the file itself). List/revoke per member. Hereditary risk in
the report reuses `compute_hereditary_risk` (`app/services/hereditary.py`), the same
helper behind `GET …/members/{id}/hereditary-risk` (conditions in a person's blood
relatives, degree ≥ 1, named via `classify_relations`/`relation_label`) — surfaced
on the person page (web `HereditaryConditions`, Android "Hereditary risk" card).
The token is stored hashed (`hash_token`, ADR-0009); the raw token is returned once at creation.
**Review before sharing (`app/services/report_review.py`).** New sharing and
schedule authority need a review: `POST …/members/{id}/report-preview` assembles exactly what the
doctor will see (same egress assembler, scope checks and creator timezone as the public read) and
returns `ReportPreviewOut {report, review_token, review_expires_at}`. The receipt is a
purpose-separated HMAC (HKDF of the JWT secret, `dossiermd:report-review:doctor-v1`) over typed
claims bound to the validated server-side session (`ReviewIdentity`: sid, tv, device/browser epochs,
issuer, audience, deployment epoch); TTL 600 s, `now == expiry` refused; no content, label,
recipient or password inside; never stored or put in a URL. A link mint (ordinary AND hub) or a
template review repeats the scope and `require_review` reassembles it at the receipt's issued
instant against current rows/authority: missing/expired/foreign session → 409
`report_review_required`, any changed scope/policy/data/format → 409 `report_changed`, both before
any password, token, row or mail. Reviewed links store `selection_policy_version="doctor-v1"`, an
optional `label` (management lists only) and the reviewed `format_preferences`. Prepare-mode
sessions carry no sid, so reviews (and thus new sharing) need `DM_SESSION_MODE=enforce`. Templates:
only a receipt for exactly person/sections/window (no condition, no hub) makes one `doctor-v1`;
every actual scope change pauses all its active schedules; manual create/resume need `doctor-v1`;
the worker also sends an already-active `legacy-safe-v1` schedule while its list stays safe and
re-checks the frozen definition before dispatch. All of it is admitted by the closed per-family
`report.work.family` budget (`cost_admission.admit_report_work`, 30/min). Test fixtures obtain
real receipts through `tests/report_review_cases.py` under `enforced_mode`.
**Review consumers.** One review state + panel per client — web
`lib/reportReview.ts` (pure reducer, `REPORT_REVIEW_COPY`, `reviewRefusalOf`) +
`components/ReportReview.tsx` (`useReportReview`, `ReportReview`) ↔ Android `ui/ReportReview.kt` ↔ iOS
`UI/ReportReview.swift`, copy and 409 vectors pinned by `tests/fixtures/report_review_v1.json`. The person
share dialog (`ReportShareDialog`, incl. hub mode), the Reports builder (reviewed template save; Schedule on
a non-`doctor-v1` template routes to a review + PATCH) and the native link/hub/builder entry points go
selection → "Review what your doctor will see" (POST preview) → Continue → one explicit final action
carrying the receipt; any scope/owner/format change or a 409 `report_review_required`/`report_changed`
drops it (never an auto-retry). Web's `ReportView` draws every section, documents metadata
included, so web and the offline viewer have no renderer hold; native `NATIVE_RENDERER_COMPLETE =
false` holds every final native action until row 3. Native `mintHubShare`/`shareHub` take a REQUIRED
`reviewToken`, map 409 codes to `ReviewRequired`/`ReportChanged`/`Blocked`. `/reports/print` never
auto-prints.
**Reports builder (web `/reports`, Data nav, flag `reports`).** The same report is also
available WITHOUT minting a link: `GET .../members/{id}/report` (authenticated, audited
`report_view`) feeds a builder page — pick person + sections + a diary window, live
preview, print via the chrome-free `/reports/print` route (browser print-to-PDF; the
condition hub's "Print report" button lands there too). Sections now include
`nutrition`/`exercise`/`sleep`/`assessments` (windowed, `window_days`); ONE assembler
(`report_share.assemble_report`) serves the share link, the authenticated view, and
schedules — and ONE renderer (web `components/ReportView.tsx`) serves the public
viewer, the builder preview, and print. **Saved reports + email schedules:**
`ReportTemplate` (Tier-0 template, like MealPreset) saves a definition for one-click
reprint; `ReportSchedule` re-sends it weekly/fortnightly/monthly via the
`send_report_schedules` worker cron — each run mints a fresh password-protected report
LINK under the schedule's stored Argon2id `password_hash` and emails only the link (the
report itself never rides the email; minted links stay listed/revocable per member).
Clients opt in with `ReportScheduleCreate.shows_password=true` only when they show the
generated password. Otherwise creation starts paused without a hash, with a null
`ReportScheduleCreated.password`, including on older released mobile builds.
Opted-in creation returns one password; `POST .../report-schedules/
{id}/password` replaces it for future links and returns the new password once, under the
same member permission as schedule creation. Legacy schedules without a hash send nothing,
advance `next_run_at`, and show “Set a password to resume sending this schedule.”
Web, Android and iOS show/copy the password once after opted-in create/replace and show the
server's run status. `shows_password` defaults false: older clients create a hashless paused
schedule and receive `password=null`. An `Idempotency-Key` (`report_schedule`) returns the same
schedule on replay; a password is reissued only if it already has one, and a paused retry stays
paused. PostgreSQL reservation collisions use a savepoint so the dependency's family lock
survives; SQLite keeps its rollback path to avoid a premature receipt commit.
New dynamic 400/422 validations must follow `reserve`; a DossierMD JSON refusal of the frozen
unknown-outcome request can unlock its draft, while a proxy page cannot.
Departures and demotion to viewer pause the creator's schedules. Every send requires an active,
non-pending confirmed member-or-higher creator and a person not awaiting erasure. Active
schedules appear in Sharing & access in the additive `report_schedules` field (`items` retains
its existing kinds) and can be paused there. Existing links remain active until revoked.
Mutations and sends take the family crypto advisory lock FIRST, then schedule
`FOR UPDATE SKIP LOCKED`, member `FOR KEY SHARE` and Family `FOR SHARE` locks. The cron refreshes
and checks template/family/person/creator scope and state. Demo families are a no-op; pending
family erasure suppresses sending, while person erasure deactivates the schedule. This shared
advisory lock fences the earlier capability deletion window in self-service family erase and
sole-family closure. Only PostgreSQL 40P01/55P03 lock errors roll back that schedule and continue.
The link and cadence commit before SMTP with "Link created; email delivery unconfirmed.".
SMTP runs without locks; outcome writes reacquire the family lock and preserve later
replacement/access-loss/erasure status. Delivered mail remains counted if outcome persistence
fails. There is no durable mail outbox: a crash can lose a send or its recorded outcome.
A definite failure revokes its link and retries the same run on the next sweep. Only the relay's
permanent refusals (`MailReservation.refused`, 5xx; never an outage or a 4xx) count in
`delivery_failures`; at `MAX_DELIVERY_ATTEMPTS` (3) the schedule moves to its next date. Any edit
of the schedule starts the count again.
Password hashing runs off the event loop before the schedule row lock. Recipient changes clear
the hash and require a new password. Access-loss and person-erasure explanations take precedence
over the missing-password prompt; clients render server `last_status` verbatim. Native
`password_set` stays nullable for old-server compatibility (only explicit false means a password
pause). Web defaults Monthly, matching native. Shown-once secrets live in scoped memory; native
creation/replacement attempts survive supported navigation/rotation and clear at session end.
Replacement asks for confirmation. Frozen unknown-outcome requests retain a separate editable
draft and their original key. Shared password copy, `comparableRecipient` and retry guidance are
twins: web `web/src/lib/sharePasswords.ts` ↔ Android `ui/SharePasswords.kt` ↔ iOS
`UI/SharePasswords.swift`, pinned by their corresponding tests.
Realtime `report-templates`/`report-schedules`.

## Architecture: admin console & feature flags

**The operator console is a SEPARATE app with a SEPARATE auth realm.** Site
administration does NOT live in the patient web SPA or the Android app — it is a
standalone frontend (`admin/`, a lean Vite/React/TS/Tailwind app, dev port **7402**)
that talks only to the API and authenticates against its own credential store. This
is deliberate defence-in-depth: a patient credential and an operator credential
share no table, no token, and no code path.

- **`app/models/admin_user.py`** — `AdminUser` (separate from patient `User`):
  email, password_hash (Argon2id), `display_name`, `role` (`AdminRole`:
  `super_admin > admin > support`, stored `native_enum=False`), `is_active`,
  `token_version`, `last_login_at`. `ADMIN_ROLE_RANK` orders the roles.
- **Token realm** (`app/security/tokens.py`): every JWT now carries a `realm` claim
  (`"user"` default, or `"admin"`). `decode_token(expected_realm=…)` rejects a
  mismatch, so an admin token can never authenticate a patient request and vice
  versa — on top of the separate tables. Patient `get_current_user` expects
  `"user"`; admin `get_current_admin` expects `"admin"`.
- **`app/api/admin_auth.py`** — `/admin/auth/login` · `/refresh` · `/me` (admin
  realm, rate-limited, audited as `ActorType.admin`).
- **`app/deps.py`** — `get_current_admin` / `require_admin` (any active operator,
  for reads) / `require_admin_role(AdminRole.admin|super_admin)` (factory, for
  writes / operator management). `CurrentAdmin` carries the `AdminUser`.
- **`app/api/admin.py`** — re-gated to the admin realm: instance stats, the
  **patient**-user directory (activate/deactivate only; site-admin is no longer
  granted here), the **operator** directory (`/admin/admins` CRUD, super_admin
  only, can't remove the last super_admin or lock yourself out), the **feature-flag
  registry** (`/admin/feature-flags` CRUD), and the food/code ingestion controls +
  global audit log (now resolves `ActorType.admin` actor names too).
- **Bootstrap**: `python -m app.cli create-admin --email … --enrollment-file …`
  (`app/operator_cli.py`; prompt or private `--password-file`) creates the FIRST operator once
  and writes a one-use passkey enrollment code to a new 0600 file; later operators need
  `--offline-recovery --reason-code operator_recovery --role ROLE`. The same flags on an
  existing email reset the password only: the stored role, name and active state stay unless
  `--role` / `--name` / `--activate` are passed. `issue-admin-enrollment` and
  `reset-admin-factor` mint codes for a factorless / lost-passkey operator. There is no env
  bootstrap. Sign-in is password -> UV passkey (`POST /admin/auth/factor/complete`, the only
  issuer, `admin_factors.complete_operator_signin`); admin access is always session-bound
  with `AdminSessionAssurance`.
- **An operator's own credentials** (`app/services/admin_account.py`, `POST /admin/auth/password`,
  `/admin/auth/passkeys…`, console page Your account): each change spends its own step-up purpose
  (`own_password`, `own_passkey_add`, `own_passkey_remove`; any role, own account only), writes an
  `admin_account_update` audit row and a security notice, and is emailed. A password change and a
  removal revoke every session; a removal is confirmed with a different passkey and never takes the
  last one. `PATCH /admin/admins/{id}` refuses a password for the caller's own row.
- **Instance settings (operator-tunable config)**: `InstanceSetting` (`app/models/
  instance_setting.py`) is a tiny `key→JSON` KV for config that shouldn't
  need an env change + restart, read via `app/services/instance_settings.py` (resilient: missing
  table/row → defaults). First use: the **assistant chat provider** — `GET/PUT /admin/ai-settings`
  (any operator reads; only `super_admin` writes; `extractive`|`openai` + base_url + model)
  is forwarded by `app/api/assistant.py`
  into each `ai/` `/chat` call as per-request overrides, so an operator switches provider/model
  live (the LLM **API key stays in the `ai/` service env — never stored in the DB or sent from the
  API**). The admin console surfaces it on **Data sources → AI assistant** (live health + provider
  toggle). Patients see read-only status via `GET /families/{id}/assistant/status` (web/Android
  show a "grounded excerpts / AI answers / service offline" line). Secrets never go in
  `instance_settings`.
  Chat checks the sidecar and any console-saved forwarding host with the shared fail-closed
  `app/services/ai_egress.py` classifier. External hosts require `DM_AI_EXTERNAL_ENABLED`
  and a host-only `rag_query` disclosure audit committed before sending context. Without
  a saved URL, chat preserves the sidecar's trusted deployment env defaults; its
  `DM_AI_CHAT_BASE_URL` must be internal unless external AI is enabled. PUT and the
  synthetic admin-role connection test validate http/https URLs with a valid IDNA hostname
  and no userinfo. PUT rejects external hosts with external AI disabled and audits the
  host; the console disables edits for
  non-super-admin operators and shows plain 422 explanations.

**Feature flags gate a feature across the whole stack — "all its arms".**
`app/models/feature_flag.py` (`FeatureFlag`: `key`, `description`, `default_enabled`,
`rules` JSON, `updated_by`) + `app/services/feature_flags.py` (the one evaluator).
A flag's resolution for a subject `(user_id, family_ids, country)`:

0. on a billing-enabled instance, a key in the family's **plan** `features_disabled`
   list → **off**, always (`plan_disabled_features` — forced into the resolved map even
   with no flag row; demo accounts exempt; see "Architecture: hosted-only features");
1. a **deny** match (by user id / family id / country) → **off**, always;
2. else if the **allow** side has any target → on **iff** the subject matches
   (allowlist mode);
3. else → `default_enabled`.

This maps to the product ask: **all users** (default on, no targets) / **a subset**
(allow users+families) / **a geolocated set** (allow countries). Country comes from
the user's **self-declared `User.country`** (ISO-3166 alpha-2, set in patient
Settings → Profile; PATCH `/me`) — no IP geolocation. (Profile also carries
`User.timezone`; the timezone + date/time-format-on-INPUT rendering rules live in
the root CLAUDE.md → "Binding client conventions".) `KNOWN_FLAGS` is the curated
registry of gateable features (exercise, nutrition, supplements, sleep, labs,
measurements, documents, connections, family_history, reports); the admin flag list
ensures these rows exist. **A feature with no flag row is treated as enabled** by
the clients (a flag only gates once a row exists), so a feature is never hidden by
accident.

**Six features are held back from launch and DO ship switched off**: `year_review`,
`genetics`, `insurance`, `screening`, `travel`, `treatments`. Their `KNOWN_FLAGS`
default is `False` **and** the migration baseline seeds the rows that make
that real — both halves are required, because the default alone is inert (nothing seeds
rows at startup; `ensure_known_flags` runs only when an operator opens the admin flags
page, which would otherwise flip them off retroactively for everyone). An operator
re-enables any of them from the admin console, globally or per user/family/country. If
you change one of those defaults, change the migration in the same unit of work.

- **Patient surface**: `GET /feature-flags` (`app/api/users.py`) returns the
  resolved `{key: bool}` map for the caller. `require_flag("key")` (`app/deps.py`)
  can 404 a feature's backend endpoint when off. Clients fetch the map once and gate
  the **nav + routes**: web `web/src/lib/featureFlags.tsx` (`useFeatureFlags` +
  `RequireFlag` route guard; nav filtered in `AppShell`); Android `Session.flag(key)`
  (loaded in `loadSession`, `Dest.flag` filters `navGroups` in `AppRoot`).
  These two are cross-platform twins — change both together. **Nav is grouped into labelled
  sections** (Track / Records / Schedule / Sharing / **Data** / System — Data = Integrations +
  Import data + Your data), plus a per-user **Favourites** group under the top block —
  starred condition hubs (`me.favorite_hubs`, synced like `hidden_features`; star via
  `FavoriteHubButton` on the hub page / hubs index) — web `NAV_GROUPS` in `AppShell.tsx`
  ↔ Android `navGroups` in `AppRoot.kt`; a section with all items flagged-off is hidden. Keep the
  two group lists in lockstep when adding a feature.
  - **User-hidden features (personal declutter, composed with operator flags).** On top of the
    operator gate, a patient can hide optional pages from their **own** nav (Settings → **Menu
    features**). `User.hidden_features` (JSON list, on `MeResponse`/`ProfileUpdate`,
    PATCHed via `/me`, synced across devices via the `profile` realtime event) holds the hidden keys;
    the clients show a feature **iff its operator flag resolves on AND its key isn't hidden**
    (`useFeatureFlags` composes `useOperatorFlag()` × `hidden_features`; Android `Session.flag`
    does `(featureFlags[key] ?: true) && key !in me.hidden_features`). Hiding is UI-only — it never
    gates the backend (`require_flag` ignores it), so the data/endpoints stay reachable. The
    hideable-feature registry (key→label→group) is a twin: `web/src/lib/features.ts` `HIDEABLE_FEATURES`
    ↔ Android `HIDEABLE_FEATURES` in `ui/AppRoot.kt` — keys must match the nav `flag` keys; keep them
    in sync when adding a gateable page.
- **Admin surface**: the `admin/` app's Feature flags page (CRUD + a targeting
  editor for allow/deny users/families/countries). Its server types
  (`Schemas[...]`) are the web app's generated file, `web/src/lib/api.gen.ts`.

When you add a new gateable feature: add its key to `KNOWN_FLAGS`, gate the nav +
route on **both** clients, and (optionally) `require_flag` the backend endpoint.

**Integrations reuse the flag engine — one admin page per registry.** External health
integrations (Withings/Oura/Fitbit/Dexcom OAuth, LibreView CGM, Health Connect, **Samsung Health**
(via the Health Connect bridge — `com.sec.android.app.shealth` is a HC writer, so its data rides
the same on-device HC sync + is `source_app`-attributed "Samsung Health"; Android `SamsungHealthCard`),
file import; WHOOP/Garmin/Apple Health registered as *planned*) are enabled/disabled — for all users, a
subset, or by country — through a **feature flag keyed `integration_<key>`**, reusing the
whole targeting engine (no new model/migration). `app/services/integration_registry.py` is the
ONE registry (`INTEGRATIONS` + `flag_key` + `ensure_integration_flags` + `integration_enabled_for`);
the admin console's **Integrations page** (`admin/src/pages/IntegrationsPage.tsx`, nav `/integrations`,
served by `GET /admin/integrations` + `PUT /admin/integrations/{key}` → the underlying flag) manages
it, and the **Feature flags page filters `integration_*` out** so there's one home. The patient
clients hide a disabled integration's card (web `IntegrationsPage` + Android `IntegrationsScreen`
gate each card on `integration_<key>`; prefix twin: `web/src/lib/integrations.ts` ↔
`admin/src/lib/integrations.ts` ↔ registry `FLAG_PREFIX`), and the **connect endpoints enforce it**
(`app/api/integrations.py` OAuth authorize/complete + LibreView connect → 404 when off, via
`integration_enabled_for`). The `configured` flag on `IntegrationAdminOut` surfaces whether the
operator's server-side prerequisites (OAuth client id/secret, `DM_LIBREVIEW_ENABLED`) are present —
distinct from the on/off flag. An available but unconfigured server-side OAuth integration
resolves off in `GET /feature-flags` via `integration_configured`, whatever its flag row says;
phone-only LibreView, platform sync, file import and planned integrations keep their existing
flag resolution. OAuth and LibreView configuration refusals
answer 404, never a session-ending 401/403. `beta` on `IntegrationAdminOut` (and on the patient `IntegrationOut`) is the registry's validation status, `IntegrationDef.beta`: derived on every read, never stored, never operator-editable; the console shows it as a generic Beta badge, and validating a provider flips the registry plus the web/Android/iOS `BETA_INTEGRATIONS` twins and its marketing-site card in one change. **Disabling hides the card + blocks NEW connects; already-connected
syncs keep flowing** (the generic batch/import paths aren't gated). Audited `integration_set`.

**Connection-status twin (patient clients).** `web/src/lib/integrations.ts`
`integrationStatus`/`integrationCallbackMessage`/`integrationSyncMessage`/`connectActionLabel`
↔ Android `ui/IntegrationsScreen.kt` ↔ iOS `Screens/IntegrationsScreen.swift` (same four names).
Every cloud connector is a direct pull, so the rules are shared: the status label is the row's
`status`, except that a vendor-retired row (`DISCONTINUED_STATUS`, the first branch, from the
Fitbit stop-gap) reads "Not syncing" with `canSync` false; nothing polls the Integrations
list (the generic settled poll stays for exports and break-glass), a manual sync reports its synchronous result ("Sync
failed." on `error`), and Connect/Reconnect is scoped to the selected member AND provider. The
wording differs by platform and is pinned per platform (web says "Synced" and an unnamed
"Reconnect"; Android/iOS say "Synced — N readings." and "Reconnect Polar") by
`web/src/lib/integrations.test.ts` ↔ `IntegrationStatusTest.kt` ↔ `IntegrationStatusTests.swift`.
Change all three together.
Beside it, `FITBIT_RETIRED_NOTE`/`retiredConnectNote` (same three files, from the Fitbit
stop-gap) replace the Fitbit connect action with a note; keep the string byte-identical.

## Architecture: security operations

Design: ADR-0053. Called **secops** in code so it is never confused with the patient-facing
`app/services/security_alerts.py` or `auth_security_notices`. Security model: `SECURITY.md`
→ "Security operations". Console: `admin/CLAUDE.md`. Operator-only,
so web/Android/iOS parity and the archive-viewer rule do not apply. **`DM_SECOPS_ENABLED`
defaults to false**: off, `emit()` is a no-op. `.env.dev.example` sets it true for development,
never `docker-compose.yml`, which is also the self-hoster's file.

```
hook sites --emit()--> per-process collector --every 15 s--> secops_events (coalesced upsert)
audit_logs ----------- rediscovery (3 h lookback, no cursor) ------^
audit_logs(key_unwrap) rollup --> secops_unwrap_hourly             |  secops_tick (minute,
Postgres catalogs ---- DB sensors ---------------------------------+  single flight)
                                                                   v
                             secops_alerts --> secops_notify (own job) --> mail + signed webhook
tick --> off-host heartbeat        API _snapshot_loop --> dead-man if the tick stops
kms GET /tripwires --> tick --> exfil.key_canary (an extension may add exfil.key_sweep)
kms GET /tripwires --> worker kms_alarm --> webhook (no store, ignores the switch)
audit_logs --> secops_audit_rules (own job, ignores the switch) --> owner mail, webhook, listed mailboxes
```

**Layout** (`app/services/secops/`, one service layer under the console and the CLI):

- Models: `app/models/secops.py` (`SecopsEvent`, `SecopsAlert`, `SecopsMute`, `SecopsBlock`,
  `SecopsUnwrapHourly`; the decoy table is a model of the extension). No `family_id`
  column, no foreign keys, no free-text column. Tick state, feed payloads and the DB baseline are
  `instance_settings` rows, one key per writer, read through `state.py` and never `get_setting`,
  which turns a failure into "no tick ever".
- Collection: `signals.py` (`SignalKind`, `SIGNALS`, `RouteClass`), `route_class.py`,
  `pseudonym.py`, `collector.py` (`emit`, `note_active`), `flusher.py`, `threat_ranges.py`,
  `feeds.py`, `db_sensors.py`, `kms_tripwires.py`, `rediscovery.py`, `sensors.py`.
- Detection: `rules.py` (`RULES`, the core's 17: 9 threshold, 8 custom, all live; an extension adds
  more through `Extension.secops_rules`/`secops_detectors`),
  `detectors/` (`threshold.py`, and `ato`, `exfil`, `database`, `insider`, `platform`),
  `engine.py`, `alerts.py`, `mutes.py`.
- Delivery: `notify.py`, `deadman.py`, `kms_alarm.py`. Response: `blocks.py` (`NetworkBlockMiddleware`),
  `response.py`, `entities.py`, `actors.py`. Always on: `audit_rules.py`. Reads: `queries.py`, `posture.py`, `views.py`.
  Upkeep: `prune.py`, `erasure.py` (`scrub_login`, called from the login sweep), `jobs.py`.
  Numbers: `constants.py`.
- Surfaces: `app/api/admin_secops.py` (`/admin/secops`, gates `secops_health_gate`,
  `secops_read_gate`, `secops_respond_gate`, `secops_transition_gate`, `secops_mute_gate`; closed
  limiters `admin.secops.read.user` and `admin.secops.respond.user`), `app/schemas/secops.py`,
  `app/secops_cli.py` (`python -m app.cli secops status | test-alert | block | unblock |
  secure-account | revoke-token | subject-report | after-restore`).

**Jobs** (`jobs.py`, registered unconditionally in `app/worker/main.py`, so each stops at the flag):
`secops_tick` and `secops_notify` every minute (`timeout=55`, `max_tries=1`), `secops_feeds` every
6 hours, `secops_prune` nightly at 04:05. Two are exceptions and run with the switch off:
`secops_audit_rules` (every minute, see Detection under account-takeover defences), and
`secops_prune`, which first runs `alerts.auto_resolve`, because the tick that normally does is stopped. The
flusher loop runs per process (API lifespan, worker `on_startup`, a synchronous flush at CLI exit).
The API's loop also refreshes blocks every 15 s, and every loop reloads feeds every 300 s.

**Tick order** (`engine.py`): flush, audit rediscovery, unwrap rollup, erased sweep, DB sensors
(with decoy seeding), key service, sensor readings, rules, settle DB and key service deltas,
close-out (mute expiry, promotion, auto-resolve), heartbeat, state. Each rule has its own session, `statement_timeout` and try/except.
Only the flush stage is guarded: any other stage failing aborts the tick loudly, so every rule
waits and the dead-man reports it, rather than stamping a healthy tick over a dead stage. Windows
end 30 s before now. A one-shot rule (threshold 1) widens back to the last evaluated window, up to
the 3-hour lookback, so evidence from a worker outage still fires; a counted rule keeps its fixed
window.

**Key service tripwires** (ADR-0053, `SECURITY.md` → "Keeping key service alarms visible").
`kms_tripwires.py` reads `GET /tripwires` with `read_report()`, which never raises and opens no
session, and `apply_report` turns it into `KmsDeltas` against `secops_kms_baseline`, the one
writer's row. The key rules fire from `context.kms`, never from a `secops_events` row, because
database write is the attacker this exists for; those rows serve Activity and the alert drawer. A
process starts from a known zero, unlike `pg_stat`, so a missing or malformed baseline re-alerts and
never rebaselines. `kms_alarm.py` is a second reader in the worker, started from
`on_startup`, never `_periodic`, so it ignores `DM_SECOPS_ENABLED`. Keep it off both stores at run
time, directly or through a helper: its point is that an attacker holding them cannot rewrite it,
though it still dies with the worker, which exits when Redis goes. Its cursor
stays in memory, advances only on a delivered post, and resets on a new `boot_id`. No identifier
goes in a kms or exec signal. `exec.unexpected` carries the closed `exec_guard.BinaryClass`, never a
path or argument; `runtime.unexpected` (the wider tripwire) carries the closed `exec_guard.Sign` and
`exec_guard.Detail`, never a host, path or module.

**`emit` rules (binding).**

- `emit()` does no I/O, never raises and takes only a short `threading.RLock`, because envelope code
  runs in worker threads. It is reentrant because the exec audit hook can emit on a thread already
  inside the lock, and a plain `Lock` would hang that launch. Keep it that way; a hook adds nothing
  else to the request path.
- Emit **after the commit**, so a rollback never counts. Skip demo accounts. A database or socket
  fault must not read as an attack: an outage is sensor state, not a signal.
- Pass `user_id` when the account exists, else `subject`; `_capture` keeps them apart, so they never
  share a row. `threat_match=False` is for `_emit_first_session` alone.
- Attrs are small closed values declared in `SIGNALS`; `_clean_attrs` drops anything else. Never add
  a free-text field, a route template, a path, an email, a raw IP or a family id in the clear.
- Hooks without a `Request` read the network from the `ContextVar` `AccessLogMiddleware` binds
  (`collector.bind_scope`). An `emit` in an endpoint body joins that route's `direct_calls`, so
  regenerate `tests/snapshots/route-policy.json` after moving one.
- Tor never produces a per-event tag. `user_id` and `subject_hash` never share a row. `/shared/*`
  never reaches `target_hash`. The detector never calls `open_family_cipher`.

**Add a signal kind.** Add it to `SignalKind` and `SIGNALS` (category, priority, retention, attrs),
call `emit(SignalKind.X, …)` at a real hook, and have a rule or `queries.BOARD_KINDS` read it. Add
it to `ActivityTab`'s Kind list. `tests/test_secops_drift.py` fails on a kind with no producer, one
nobody consumes, or a list that drifted. For an audit-sourced kind, name `audit.<action>` in a
rule's `kinds` (or `BOARD_AUDIT_KINDS`): `rediscovery_actions()` derives from those, so nothing else
registers it; put non-operator ones in `AUDIT_CATEGORIES`. A new `route_class` value also changes
`ck_secops_events_route_class`, which needs a migration.

**Add a rule.** Add a `Rule` to `RULES`: id, title, category, severity, ATT&CK id (in `ATTACK_IDS`),
entity type, shape, `description`, a `runbook` paragraph an operator can follow, and **mode**.
Anything that could be noisy starts `shadow`: it records and counts but never notifies. Promotion and
threshold changes are PRs. A threshold rule needs nothing more. A `custom` rule adds its id to its
category's `DETECTORS` map in `detectors/`, a function of `(session, rule, window, context)`
returning `Fire`s; read events through `detectors/common.py`, which honours the current `key_id`.
Set `unmutable` for anything an attacker would want silenced. In the category's rule test file add
`test_<suffix>_fires` and `test_<suffix>_near_miss`: `tests/test_secops_drift.py` requires both, and a
firing test must drive the real hook with `emit` banned. An audit-sourced rule uses `record_audit`
with the real writer's action and actor, then real rediscovery. Sequence logic orders on
`first_seen_at`, and events within 120 s cannot raise a critical. A network is known once a
`login.success` or `session.network_change` was seen on it, one definition for every account rule.

**Alert lifecycle.** One active row per `(rule_id, entity_type, entity_key)`; a re-fire adds to
`occurrences`. 25 new alerts per rule per tick and 500 active rows per rule, past which fires fold
into the rule's summary row. Only an operator's closure starts a cooldown or swallows a fire, and a
fire reopens only on evidence newer than `resolved_at`. Low and medium auto-resolve after 14 quiet
days; a suppressed high or critical does too, but open or acknowledged ones never do. Closing a
high or critical needs step-up; closing a critical data or database alert needs a
`breach_assessment`. Reopening an alert on a panel entity takes a step-up receipt, because those
alerts earn entity access. With the switch off the one mutation left is a `resolve`. `notify_state`
stays `pending` on a closed alert, so a closure cannot cancel off-host delivery.

**Touchpoints when secops changes.** `tests/conftest.py` `_TABLES`; `RETENTION_RULES`; the backup and
archive exclusions; `_SECURITY_ACTIONS`, `_FIXED_REASON_TEMPLATES` and
`tests/snapshots/audit-writers.json` per new action; the route policy review file, limiters and
`cost_admission` for a new route; `tests/pg_races.py` for a new Postgres node, because
`test_every_secops_pg_test_is_required_by_the_strict_lane` fails otherwise. Postgres tests declare
`secops_pg_clean`, never run under `-n`, and a `SKIPPED` line naming a secops file counts as a
failure. `app/services/secops/**` is under a cipher gate: never name a variable `boundary` there.
Corners cut are tracked as issues.

## Architecture: hosted-only features (billing, support, the signup market gate)

Billing and growth, the support desk with its guest contact form, and the signup market policy
are hosted-only: they live in the hosted extension, and the core alone has none of their routes,
tables or flags (see "Architecture: extension points"). The core reaches them only through
extension points:

- **`entitlements()`** (an `EntitlementProvider`: plan refresh, plan-disabled features, AI-queue
  priority, the `UsageOut` plan summary, quota re-stamping). With none loaded every feature is
  allowed, nothing is limited and `UsageOut.billing_enabled` is false. Clients gate every plan,
  referral and gift entry point on `UsageOut.billing_enabled`; with it false, every billing route
  answers 404 (absent in the core alone). Quota (`app/services/quota.py`, the seat and storage
  columns) stays in the core, and quota gates new creates only: a downgrade never deletes.
  `notify_authenticated` is the extension's sign-in hook.
- **`signup_country_refusal`** (`app/extensions.py`): sign-up and the public
  `GET /auth/country-availability?country=` ask it, and it answers None (open) or the sentence to
  show; with no extension every country may sign up. It answers "do we operate in this market at
  all", which is **not** the question a feature flag answers; they are kept apart on purpose, and
  per-feature country gating stays `FeatureFlag.rules.allow/deny.countries` (validated on write
  through the strict `FlagTargetsIn`/`FeatureFlagRulesIn`; **keep the read shapes lenient**, since
  `app/api/admin.py` rebuilds stored rules through `FeatureFlagRules.model_validate`). Country is
  REQUIRED on all three account-creation paths (`RegisterRequest`, `RegisterAndAcceptRequest`,
  `RegisterAndGraduateRequest`) but the gate refuses only `POST /auth/register`. **The refusal is
  451, deliberately not 403** (the mobile clients treat 401/403 as "the server ended this
  session"), and **the check runs BEFORE the duplicate-email lookup**, or a blocked country becomes
  an account-existence oracle. It is a signpost, not a fence: the country is self-declared and the
  product does no IP geolocation. Web pre-fills the picker via `web/src/lib/countryGuess.ts` (never
  `Intl.Locale.maximize()`, which defaults an unknown region to `US`); the one picker is
  `web/src/components/CountryField.tsx`. Core tests: `tests/test_country_availability.py`
  (through a stand-in hook).

## Architecture: voice assistant (hands-free logging)

The lowest-friction data-entry path: **speak a log, confirm a card, save.** Feature flag `voice`.
Binding decisions —
**D1** Android speech is strictly ON-DEVICE (never a network recogniser), **D2** web has BOTH an
in-browser Whisper tier and a server tier, **D3** every daily domain is voice-loggable, **D4** no
voice offline, **D5** confirm ALWAYS (no auto-apply, not even behind a setting).

**Grammar** (`app/services/voice_intent.py` + `voice_time.py`, pure, no I/O) — `parse_actions`
returns EVERY proposed action in spoken order (`parse_intent` = the first). Pipeline: `normalise`
(speech-engine noise: "12,500", "5,6", "120/80", "82kg", "5'10", fillers) → spoken cardinals
("one hundred and twenty", colloquial "one twenty", "an hour and a half"; **a number is only
ever a WHOLE token**, so "spo2"/"b12"/"d3" are names) → clause split on and/,/then/but — only
where both sides NAME something, and a merged piece keeps its conjunction → per clause: BP →
water → sleep → dose → vitals → the person's own series → exercise → symptom → journal/mood →
regimen intake → food. Each metric binds the number beside ITS keyword. Units: explicit word,
then magnitude (glucose ≥ 40 → mg/dL, temperature ≥ 45 → °F), then the account preference.
`voice_time.resolve_when` turns "yesterday", "last night", "this morning", "at 8", "7:30 pm",
"2 hours ago", "on Saturday" into an aware time in the CALLER's zone (never the future; a
part-of-day word is a time only in a time phrase — "evening primrose oil" stays a name);
`find_member` resolves "Emma's temperature" / "gave dad…" / "my son's…" (names are Tier-0; a
name counts only in a person position). **Safety rules — the corpus SAFETY set, must stay 100%:**
a negated / skipped / forgotten / merely intended action ("I didn't take my metformin",
"remember to take…", "didn't eat breakfast") and a question ("did I take…") are never proposed:
they come back `unknown` + `reason` (`negated`/`question`) + a `summary` the card SHOWS; a NEW
regimen item needs positive evidence (lexicon, drug suffix, `classify_supplement`, a product
word, or "took MY …"); a generic "took my meds" is `reason=generic` ("which one?"); a bare "had X"
is only a WEAK food, kept only if the catalogue knows every item. Journal prose ("journal: …") is
one diary entry and is never parsed for actions. Pinned by `tests/voice_corpus.py` (single +
multi-action + SAFETY, each replayed through 5 speech-noise variants by
`tests/test_voice_corpus.py`) — add a corpus line before changing the grammar, and probe fresh
held-out phrasings too (the corpus alone was overfitted once). `scripts/voice_eval.py` scores the
whole pipe (TTS → sidecar Whisper → grammar) manually/nightly.

**Endpoints** (`app/api/voice.py`):
- **`POST /families/{id}/voice-intent`** (`require_family_member`; viewer 403, demo denied) —
  writes NOTHING. Resolves the named person (else `member_id`, else self), decrypts THAT person's
  regimen (vocabulary) + reads their custom series names (Tier-0 `custom_metric_names`), parses
  `text` AND the recogniser's `alternatives` (n-best) and keeps the most useful parse — but a
  refusal in the first hypothesis is never overridden by an alternative that dropped the
  "didn't" (and an alternative that heard a negation caps the chosen parse's confidence at 0.5).
  `tz` (account zone, else device) is where "this morning" happens. Per-kind **feature flags**
  gate each action (`_KIND_FLAGS`: a switched-off domain becomes `reason=unavailable`), and a
  journal action passes `require_journal_access(write=True)` (self / never-claimed caregiver
  only — sealed and other people's journals are refused). Food descriptions are split + matched
  by the typed estimate's own `split_food_description`/`resolve_fragments` (no AI, Tier-0).
  Response: `VoiceIntentOut` = `actions[0]` at the top level (older clients) + `actions[]` +
  the `transcript` actually used.
- **`POST /families/{id}/voice-intent/apply-batch`** — the confirmed (possibly edited) actions
  in ONE transaction (all or nothing) through the SAME service functions the UI uses
  (`log_intake`, `create_measurement`, `create_dose`, `create_sleep_entry`,
  `upsert_journal_entry` (**merged** into the day's entry — the upsert replaces, so voice reads
  the day first; not undoable), `create_episode`, `create_food_entries_bulk`
  (`source=text_estimate`), `create_workout_session` (`source="voice"`; distance rides a
  `distance_duration` set — there is no session-level distance)). `Idempotency-Key` makes a
  retried tap a no-op. `occurred_at` is bounded (not future, ≤ 30 days back); day-keyed rows
  (food, journal, workout) use the calendar day in `tz`. `VoiceApplyOut.created_ids` lets the
  client offer **Undo** through each resource's own DELETE. `/voice-intent/apply` = one action.
- **`POST /voice/transcribe`** (user-scoped; `_SELF_SCOPED_WRITES` demo entry) — proxies a clip
  to the sidecar's faster-whisper (`ai/main.py`, warmed at startup — `DM_AI_WHISPER_WARM`).
  Optional `hints` accept only exact names from the caller's active, non-private regimens,
  filtered before decryption. External or unresolved services receive no prompt; audio
  requires `DM_AI_EXTERNAL_ENABLED` there (fail-closed meal-photo host classifier).
  Own timeout `ai_transcribe_timeout`. **`GET /voice/status`** (flag `voice`) answers whether this
  tier can work right now — no URL, an external host without opt-in, an unreachable sidecar, or its
  `/health` saying `transcription: false` (a failed Whisper load; it retries after a 60 s backoff)
  all read false, and a sidecar from before that field reads true — so the web dialog shows the mic
  only when some tier can transcribe and otherwise says "Voice entry isn't available right now".
  A refused transcribe logs `reason=` (category only, never audio or hints). The hosted sidecar runs `large-v3-turbo`
  (the old `small` rested on the false belief that browsers were already on-device).
- **LLM tier (optional, privacy-gated)** — consulted only when the grammar found nothing
  confident (all unknown, or best confidence < 0.6) AND nothing was deliberately refused, and
  only when the AI service is in-deployment or `DM_AI_EXTERNAL_ENABLED` (`app/services/ai_egress.py`).
  Own timeout `ai_voice_timeout`. Every field it returns is re-validated; **the decrypted
  regimen never goes to the LLM** — names are re-matched locally.

**Clients.** Entry points: web header microphone; Android centre + → Just say it and a person's Speak an entry action; iOS toolbar microphone. Holding + on Android/iOS opens the same flow already listening (`autoStart`), subject to the strict on-device and connection gates. Speech-to-text: **web** tiers in-browser Whisper (`web/src/lib/speech.ts` +
`workers/whisper.worker.ts`, WebGPU; weights from the URL in the build arg
`VITE_WHISPER_MODEL_URL`, probed before the one-time download is offered) → `/voice/transcribe` → type-instead,
with a silence auto-stop; the Web Speech API is REJECTED (ships audio to Google). **Android**
uses `SpeechRecognizer.createOnDeviceSpeechRecognizer` only (API 31+, offline-pack download on
33+; older/unsupported → type-instead), partial results, n-best `alternatives`, regimen biasing
(`EXTRA_BIASING_STRINGS`). **iOS** `SFSpeechRecognizer` with `requiresOnDeviceRecognition`,
n-best + `contextualStrings`. The **confirm card** is the same on all three (web
`VoiceReviewCard` in `VoiceAssistantDialog` ↔ Android `ui/VoiceAssistant.kt` ↔ iOS
`Screens/VoiceAssistant.swift`). Its pure logic is a TWIN — change all three together: labels,
headlines, `savedMessage` and the per-row edit model = web `lib/voice.ts` + `lib/voiceDraft.ts` ↔
Android `ui/VoiceCard.kt` ↔ iOS `UI/VoiceCard.swift` (pinned on the same "Alex" vectors by
`voice.test.ts`/`voiceDraft.test.ts` ↔ `VoiceCardTest.kt` ↔ `VoiceCardTests.swift`); capture
helpers (1.6 s silence stop, n-best split, biasing words) = web `lib/voiceCapture.ts` ↔
`ui/VoiceCapture.kt` (+ `recognizerPlan`, error copy) ↔ `UI/VoiceCapture.swift`. The card: one
row per action with a checkbox, per-kind fields, a Type switcher + metric picker, date/time,
person (locked for a regimen-bound supplement), the measurement soft-confirms ("Save anyway"),
an editable transcript with Re-read, refusal summaries shown verbatim, and Undo after save (not
for a journal merge, and it removes only the intake of a voice-created regimen item). Offline → "Voice logging
needs a connection". Android supplement-reminder notifications keep the non-voice
**"✓ Taken" action** (`notify/SupplementActionReceiver`). Deferred: smart speakers (Google
Home/Alexa — PHI egress + OAuth2; the parse/apply endpoints are the seam) — tracked
as an issue.

## Architecture: onboarding (first-run wizard + per-page setup)

Onboarding progress is a **synced per-user** map: `User.onboarding` (JSON `{key:
"done"|"skipped"}`, on `MeResponse`/`ProfileUpdate`, **merge**-PATCHed via
`/me` — marking one key never wipes another — synced across devices by the `profile` realtime
event, exactly like `hidden_features`). Absent key = not started; "skipped" is deliberately
distinguishable from not-started, which is why it's server-synced, not device-local (it
replaced the old per-device localStorage/DataStore dismissal). The **key registry is a twin**:
`web/src/lib/onboarding.ts` `ONBOARDING_KEYS` ↔ Android `onboarding` keys — keep them
byte-for-byte identical: `welcome` (the app-level wizard) + one per setup page (`nutrition`,
`medications`, `supplements`, `measurements`, `people`, `records`), plus `hubs` and `mfa_prompt`
(the "Protect your health records" card, `MfaPromptCard` on web Home, Android and iOS Today).

- **App-level welcome wizard** — a stepped, re-launchable flow over the 5 essentials
  (`buildStarterSteps`): web `components/GettingStartedWizard.tsx` (a stepped Dialog) ↔ Android
  `GettingStartedCard` in `ui/Screens.kt` (a stepped ModalBottomSheet) ↔ iOS `Screens/Onboarding.swift`.
  Auto-opens **once** for a fresh, editable, empty account when `onboarding.welcome` is unset (+ the
  `hasRealActivity` gate); marks `welcome` `done`/`skipped`; re-launchable from Settings → "Getting
  started → Replay setup". Viewers excluded. **The trigger is app-level, NOT tied to one page (binding).**
  The landing screen is **Me**, not the Dashboard, so a Dashboard-only auto-open silently never fires on
  first login. Web mounts the wizard once in a `OnboardingProvider` in `AppShell` (outside the
  pathname-keyed boundary so it survives navigation) — `useOnboardingState` is the shared fresh-account
  gate, and `useLaunchGettingStarted()` reopens it from the dashboard card; Android/iOS instead land a
  fresh editable account on the **Dashboard** (`Dest.Home`) via a conditional NavHost start /
  `MainShell` init. **It chains off the "not a medical device" disclaimer** (`DisclaimerGate`,
  `User.disclaimer_acknowledged_at`): the auto-open is **gated on the disclaimer being acknowledged**, so
  accepting the tickbox flows straight into onboarding and the two modals never stack (web
  `disclaimerAcked` gate; Android/iOS `if (session.me.disclaimer_acknowledged_at == null) return` in the
  card). When you move the landing screen again, keep the wizard trigger landing-independent. **Blocking + self-contained flow (binding):** the wizard has an
  **opaque backdrop** (web `DialogContent overlayClassName="bg-background"`; Android `ModalBottomSheet
  scrimColor = colorScheme.background`) so the empty app never shows behind it, and each step renders
  a **minimal quick-add form INLINE inside the wizard itself** (never a second modal, never a
  navigate) — profile/member/record/measurement/document, saving via the same API the full editors
  use, then auto-advancing. The full page editors stay canonical for detailed edits; these are
  intentionally-minimal onboarding inputs (curated field/option subsets, no logic to drift). "Skip
  step" skips only the current step (never the whole setup); the ✕ / scrim-dismiss is the single
  exit-the-wizard control. Never reintroduce a per-step navigate, a nested modal, or a "skip whole
  setup" button. The record step uses the app's catalogue pickers (condition/allergy: the coded
  `ConditionCodingField` on web / `ConditionCatalogSelection` on mobile, stored with
  `code_system`/`code`/`code_display`). Its Medication type saves a REAL medication (`POST
  …/supplements`, never a `medication` record) through the `MedicationStep` the goals use, over the
  name already typed; a medication counts towards the step's done check and the `hasRealActivity`
  gate on all three clients, and the type is not offered while the `medications` flag is off. The
  document step's button reads "Upload and continue" on web (Android/iOS use the form's own Save) —
  it uploads the chosen file and moves on only on success; with nothing chosen it is "Skip step".
- **Goal gate + follow-up steps**. After the five base steps the
  wizard asks which goals the user has (`User.goals`, a closed set `condition`/`family`/`documents`/
  `everyday`, deduped and fixed-order on write, merge-PATCHed via `/me`, `MeResponse.goals`; NOT in the
  `onboarding` map, which only accepts done/skipped) and then runs the follow-up steps for each
  ticked goal: condition → medication (a REAL `Supplement kind=medication` with a schedule preset) and
  one lab result; family → close relatives (person + relationship in one request) and an invite;
  documents → more uploads and the Email-in address; everyday → connect a device and targets
  (calories, body weight, workouts, steps, sleep). Visibility is the pure registry `onboardingGoals`
  (`web/src/lib/onboardingGoals.ts` ↔ Android `ui/OnboardingGoals.kt` ↔ iOS `UI/OnboardingGoals.swift`,
  vectors `tests/fixtures/onboarding_goals_v1.json`): manager-only steps (device, invite, Email-in),
  invite needs a free login seat, "family" hides on a 1-seat unit. Follow-up steps write to the user's
  OWN profile only (no person picker). One discard guard (`Discard what you've typed?`) covers Skip,
  Back, ✕ and sheet dismiss; the unconfirmed-save prompt wins. The run ends on a recap of what was
  saved. Web "Connect a device" leaves for the provider's sign-in, so it saves a resume marker
  (`lib/onboardingResume.ts`, sessionStorage `dm_onboarding_resume`, step keys + recap items only,
  1 hour, same user) and `/integrations/callback` returns to `/` where the wizard reopens on that step.
- **Targets**: steps target = `MetricRange.target` for `steps` (no new storage); sleep target =
  `FamilyMember.sleep_target_min` (nullable, 240-840, `0` clears, written through the existing member
  PATCH, rides the archive/export/viewer; readers `sleepTargetMin` in web `lib/sleep.ts` ↔ Android
  `ui/SleepScreen.kt` ↔ iOS `Screens/SleepScreen.swift`, default `SLEEP_TARGET_MIN` 480).
- **Per-page first-run setup** — ONE shared component built on `BlurredPreview` (one concept,
  one component): web `components/PageSetup.tsx` ↔ Android `ui/PageSetup.kt`. Shows on a page
  only when it's empty AND `onboarding[pageKey]` is unset AND the caller can edit; offers a
  focused primary CTA (the page's **existing** add/goal dialog — reused, never duplicated) +
  "Skip for now" (marks `skipped`); marks `done` when the first item is created. Wired on
  Nutrition (goals), Medications + Supplements, Measurements, People, and Medical history. (This
  is also why Medical-history gained a header add-button and Nutrition goals are reachable for a
  brand-new user — both were parity gaps.) `TokenStore.gettingStartedDismissed` is now dead
  (onboarding state moved to the synced field); left in place for a later cleanup.

## Architecture: health-history intake questionnaire

A curated, body-system-grouped intake questionnaire that captures a person's health history,
reached three ways over ONE shared wizard + ONE question set:
- **Local** — the account holder fills it for a person (authenticated); applies immediately.
- **Intake link** — send a no-account relative a capability link; they fill the same wizard on
  a public page; answers land in a **pending submission the owner reviews and approves** —
  never a blind write.
- **Invitation** — a relative who'll co-manage accepts the existing invite (becomes a login
  member) and is routed into the wizard for their own person.

- **`app/services/intake_catalog.py`** — the ONE Tier-0 question set (grouped: demographics,
  conditions as a common-issues checklist **by body system** reusing `condition_catalog`,
  medications, allergies, procedures, family history, immunizations, lifestyle + AUDIT-C
  (and FINDRISC where the catalog has it) screeners **by key** from `questionnaire_catalog`). Served at `GET .../intake-catalog` and,
  identically, to the public filler (reference content — never PHI). Clients render it
  **generically** — never hardcode questions. Twin wizard: web `components/IntakeWizard.tsx` ↔
  Android `ui/IntakeWizard.kt` (same groups, same one-shot `IntakeAnswers` payload).
- **`app/models/intake.py`** — `IntakeSubmission` (Tier-0 `status`/`source` + Tier-1
  `answers_ciphertext`, AAD `intake_submission:<id>`, tiering mirrors `Assessment`) and
  `IntakeLink` (capability: **token stored hashed** like share-links, Argon2id password
  default-on, expiry/revoke, binds `family_id`+`member_id`).
- **`app/services/intake.py`** — `apply_intake` is the ONE mapping from answers → the canonical
  creators (demographics→`FamilyMember`, conditions/procedures/immunizations/family-history→
  `records.create_record` incl. `is_hereditary`, meds→`Supplement kind=medication`, allergies→
  `create_record`, screener→assessment), idempotent via a status guard. Plus the link
  mint/resolve/consume helpers (hash-at-rest, password, expiry — mirrors `share_link.py`).
- **`app/api/intake.py`** — authenticated: `GET intake-catalog`; `POST members/{id}/
  intake-submissions` (local = apply-now, `require_family_member`); review `GET intake-submissions
  ?status=` requires current member+ under the family lock (viewers, including self,
  receive generic 404). Live list/apply/replay and archive intake use the shared dataset
  policy before answers are opened; pending person erasure is filtered before decrypt.
  `POST .../{id}/apply|reject` remains admin-only; link `POST/GET members/{id}/
  intake-links` + `DELETE intake-links/{id}` (`require_family_admin`).
  **Admission:** a link carries `max_uses` (mint 1..100,
  default 10; legacy links kept `greatest(10, use_count)`); an exhausted link
  (`use_count >= max_uses`) is the ordinary unavailable 404 on meta/form/submit and is replaced
  by minting a NEW link (no reset). A family holds at most `INTAKE_PENDING_CAP` = 100 pending
  submissions: `submit_intake_link` takes the family lock, then the link row `FOR UPDATE`,
  rechecks current authority/expiry/limit/password hash, probes ≤ 100 pending ids, charges the
  use and stores in ONE transaction (409 `intake_pending_limit`, nothing charged). Every pending
  producer and apply/reject serialize on that family lock (`load_reviewable_submission`). The
  review list `GET intake-submissions` is a D2 keyset page of `IntakeSubmissionSummaryOut`
  METADATA only (`member_id`/`status` filters, no answers, no decrypt); answers come only from
  `GET intake-submissions/{id}` (member+, 404 otherwise, 8 MiB preflight). New answers take
  `TaxonomySystem` for `code_system`; legacy answers normalise in memory at apply
  (`normalise_intake_answers_for_application`, 422 `intake_answers_unprocessable` rather than
  slicing), stored records through `records.normalise_record_code_system` (also in v2 restore
  validation and portable import). Apply/reject answer 404 to a non-admin.
- **The unauthenticated inbound WRITE** lives in `app/api/public.py` (`/capabilities/intake/*`
  meta+form+submit). **This is the only inbound-write public path** — treat it as essential
  security: the token is resolved by hash and binds `family_id`+`member_id` server-side (the
  caller supplies neither — no IDOR); password-gated + rate-limited + size-capped + `no-store` +
  PHI-blind errors; the submit encrypts through the boundary under `Principal.worker("intake-link")`
  and creates **only a PENDING submission** (it never applies to the live chart and never reads
  back existing PHI). `IntakeSubmission` rides the backup; `IntakeLink` is backup-excluded (a
  capability token); both are registered in the DEK-rotation registry (answers re-encrypt).
  Android has all surfaces EXCEPT the public fill page (browser-only — Android mints + shares
  the link).

## Architecture: email in (forwarded mail → Inbox)

Forward-to-ingest: each login gets a private address; forwarded mail waits in an encrypted
**Inbox** until that login **files** it. Operator guide: `devdocs/docs/how-to/self-hosting/enable-email-in.md`.

- **Operator health** (`GET /admin/observability/email-in`, `health.py`): the console's Email in
  page. Counts, times and fixed codes only (`InboundHealthOut`), instance-wide: never an address,
  a family or content. Drops leave no row, so `note_drops` counts them best-effort in Redis (one
  hash per UTC hour, a week kept); a new drop reason must join `InboundDropReason` and the page's
  labels, or it is ignored. Attachments of private mail are never counted.
- **Processor policy and consent**: `policy.py` resolves explicit deployment residency
  and nonsecret processor/route/retention/wording metadata; `gate.py` is the single metadata
  admission service for setup, address display, receive, enqueue and worker re-entry/finalization.
  Missing/inconsistent policy is unavailable. Enable/rotate submit explicit acceptance of both
  version and fingerprint; the user-serialized transaction binds the nullable receipt to its
  exact address/owner/route. A mismatched digest (even with a reused version) redacts old addresses before unwrap
  and stops work. Late denial persists non-running `policy_paused`; recovery does not auto-resume
  it. Owned Inbox reads, normal filing/discard and sender revoke survive receiving-off.
  Addresses/receipts/staging remain excluded from family backup/archive/viewer; filed records
  still travel. Hosted settings render attested metadata; self-hosts provide their own policy.
  Provider-side retirement remains separate owner evidence: a local drop is not proof that the
  inbound mail provider stopped receiving. Keep the existing bounded audit writer and the
  prepare → lock → revalidate protocol on encrypted writes.
- **Models** (`app/models/inbound_mail.py`):
  - **`InboundAddress`** (per login; one enabled row per user). Holds the SHA-256 `token_hash` for
    lookup and `token_wrapped`, a KMS-wrapped display copy with AAD `inbound_address:<id>` (a NUL-padded 32-byte ASCII frame, validated on unwrap; the TOTP
    precedent; `rewrap-master` → `rewrap_all_inbound_tokens`).
  - **`TrustedSender`** (per login). `origin` is `own`, which needs a hashed single-use 24 h
    confirmation link, or `accepted`, from the Inbox's "Always accept from this sender". The
    login's own email with `email_verified_at` set is `own` but confirmed at once, no link
    (not `trusted_email`, which vouches for every address when verification is off).
  - **`InboundMessage`** (per family, owned by one login).
    - Tier-0: status, trust, counts, `expires_at`, `dedup_hash`.
    - Tier-1: the raw email (`raw_ciphertext`, or `raw_storage_backend`/`raw_storage_ref` — the
      `MealPhoto` pattern, because the `db` blob backend can't `put`) and `summary_ciphertext`.
      Both use AAD `inbound:<id>` and are registered in `ENCRYPTED_MODELS`, so `rotate-dek`
      covers them.
    - Excluded from backup and the portable archive: it is transient staging, and filed items
      ride the archive as documents.
  - `CalendarEvent` gains `document_id` and `external_uid_hash`, and `DocumentType` gains `email`.
- **Receiving**: one core, `app/services/inbound_mail/receive.py` `receive_message(raw, recipients,
  via)`, which does the size cap → token hash lookup → dedup → rate limits → encrypt → AI-queue
  job. Three thin entry points feed it:
  - the inbound mail provider's webhook (`app/api/inbound_webhook.py`, basic auth + an optional IP allowlist, its own body
    cap outside `PublicBodyCapMiddleware`'s 512 KiB);
  - the IMAP poller (`adapters/imap.py`, worker cron every minute);
  - `python -m app.cli ingest-mail`.

  The webhook, IMAP recipient reader and `parse_recipient` share one bounded parser.
  Malformed or empty recipient entries are skipped; the webhook returns the same 200 drop
  response when none are usable. An IMAP recipient-header parse failure is a permanent
  per-message drop, handled by the configured cleanup mode; a completed successful poll
  resets the backoff failure counter. A drop never bounces and never reveals whether an
  address exists.
  Settings reports an address as off when its owner can no longer write the bound family,
  without mutating on GET. "Turn on" retires that binding and mints a fresh address in a
  writable family, selected by earliest membership, using the same `owner_accepts` eligibility
  predicate as receive.
- **Processing** (`process.py`, AI-queue kind `inbound_mail`, `Principal.worker("inbound-mail")`):
  1. A sandboxed structural walk runs first (`include_data=False`): headers and part metadata
     only, no body decoding/conversion or forward-block inspection. The complete decoded subject
     is checked for `#private` before display truncation. An undecodable subject is private by
     default, even if no `#private` marker could be recovered; the split frame requires a boolean
     `subject_undecodable` field. `trust.py` then verifies full-body DKIM
     with `d=` equal to, parent of, or child of the `From` domain, plus a confirmed sender.
     Sibling subdomains and signatures with `l=` cannot grant trust; at most five signatures
     and 15 DNS lookups are considered. No provider verdict is used. Unknown/unverified mail
     becomes `held`; private mail becomes ready after trust/acceptance. Both stop before extraction/OCR/AI.
  2. `mime_split.py` runs in its own sandbox child (`app/services/mail_split_worker.py`, listed in
     `_WORKERS` of `tests/test_security_hardening.py`). It unwraps forwards and drops logos,
     pixels, S/MIME signatures and vCards. The stdlib-only `type_policy.py` runs FIRST in
     `_classify`, in both structural/full modes: active extensions/types, executable magic,
     effective sanitised/download/Windows filenames and ZIP directory names incl. `vbaProject.bin`
     → `blocked_type`. The shared canonical filename helper lives in `type_policy.py` and remains
     re-exported by `mime_split.py`: display/storage/policy decode RFC 2047 only with ≤10 `=?`
     openers, otherwise treating the name literally. Policy computes canonical C once,
     judges S, download(S), decode2047(S) and decode2047(download(S)) at each step, with
     Windows trailing dot/space variants. The stdlib-only `_download_filename` copy of
     documents.py's `safe_header_filename` is pinned by its shared-vector drift test.
     Follow cleaned decodings to a fixpoint within 200 characters and 201 steps for
     idempotent rechecks; failure to reach a fixpoint fails closed.
     C with >10 remaining openers → `blocked_type` without decoding. Each decoded member's
     effective names are computed once; filename processing stays bounded.
     The ZIP checks share stdlib-only `resolve_zip`,
     a signature sweep over every `PK\x01\x02` central and `PK\x03\x04` local header
     anywhere in the bytes, advancing one byte per hit. Incomplete fixed headers
     are skipped; a complete fixed header whose name overruns yields `blocked_container`.
     Overrunning extra areas are inspected on their available bytes. Judge raw names
     as both UTF-8 and cp437 regardless of flags;
     judge every Unicode Path extra (`0x7075`) as UTF-8 regardless of CRC.
     Executable effective names/`vbaProject.bin` → `blocked_type`. Embedded web documents
     (`html`, `htm`, `xhtml`, `shtml`, `mht`, `mhtml`, `svg`, `svgz`) are allowed in archives,
     including Office SVG images; HTA remains executable. Loose files and unpacked members
     retain the full active-type policy before storage. Otherwise >131,070 hits
     or >16 MiB of fixed/name/extra bytes → `blocked_container` before further decoding.
     There is no end-record, count, offset, reader-selection or directory-consistency
     gate. Corrupt/ambiguous archives with clean names stay kept within these bounds. Prefixed/polyglot
     files and stored-inner ZIP headers are swept too; no member opening, decompression
     or recursive archive parsing. Clinical/Office/ZIP64 archives with clean names stay
     kept. Every unwalked `.eml`/`message/rfc822` container,
     opaque subtree and whole-raw fallback gets a names/types walk (≤10 levels, ≤100 parts, ≤4 KiB
     decoded per early attachment magic probe). Every nested leaf gets the WHOLE
     `attachment_drop_reason` policy on complete bytes within `SCAN_MAX_FILE_BYTES`, including
     PE targets beyond the prefix and a complete ZIP header sweep; oversized/undecodable/over-cap
     leaves fail validation. Raw headers are bounded BEFORE structured parsing (64 KiB per message
     block, 32 KiB per folded field, 128 semicolons on Content-Type/Content-Disposition only as a
     conservative MIME-parameter count). This admits 100 References IDs, 40 Received hops,
     multiple DKIM signatures and RFC 2231 filename continuations.
     A blocked nested part, parse failure or exceeded bound → `blocked_container`;
     validated clean deep forwards remain kept.
  3. Non-private kept attachments pass `get_email_in_scanner()` (`scanner.scan` directly —
     `scan_uploads` is HTTP-shaped). Private attachments are scanned at preview and filing.
     With ClamAV configured, Email in always fails closed regardless of the global upload policy.
     `ScannerUnavailable` retries the job; `ScanInconclusive` drops only that part as `unscanned`
     (no extraction/ICS parsing/preview/filing, `infected=false`). Both return the existing
     scanner-unavailable 503 at preview/filing; private inconclusive parts prevent filing.
     A clamd reply must be exactly one complete `stream: OK` or `stream: <signature> FOUND`;
     malformed/multiple/trailing/over-buffer replies and `Heuristics.Limits.Exceeded*` signatures
     are inconclusive, never malware detections. `EmailInScanner` verifies daemon limits
     off-loop before vouching: a gzip of
     `SCAN_MAX_FILE_BYTES + 1 MiB` zeros must get a complete `Heuristics.Limits.Exceeded.* FOUND`.
     Construct the gzip once per process under a thread lock, off-loop. Coordination locks
     are per running loop/daemon address; the verdict cache remains process-wide.
     Per-daemon process cache: verified 3600 s, unverified/unavailable retries no more often
     than 60 s; an unverified daemon makes all scans `ScanInconclusive` with an ERROR naming
     the shipped-override/recreate fix. Canary connect/timeout → `ScannerUnavailable`, never
     verified. Direct uploads have no canary. It consumes central-hit uncompressed sizes
     only when a local-header hit with a byte-identical name exists in the same bytes.
     The name hash set and central-size list stay inside the sweep's existing caps;
     all names are still judged on uncorroborated hits. The guard runs off-loop:
     any corroborated size >`SCAN_MAX_FILE_BYTES` (50 MiB)
     or sum >`SCAN_MAX_TOTAL_BYTES` (100 MiB) is inconclusive. Resolve uncompressed-size
     sentinels from ZIP64 extras; missing values count as over. Local headers supply
     names only. No readable archive/end record is needed for this guard.
     The size constants are pinned to both clamd overrides by a deployment test.
     Filing scans outer ZIPs before unpacking. All `_prepare` ZIP parse/decrypt/decompress
     work runs via `asyncio.to_thread` with unchanged byte/count caps; DB work stays on-loop.
     Split, preparation/rechecks and outer/prepared-file scans run unlocked under one
     aggregate 120 s deadline; expiry → 503 `malware_scanner_unavailable` with nothing stored.
     Per-scan timeout is unchanged. Filing rechecks all prepared/decrypted files and unpacked
     members via `asyncio.to_thread`
     before storage. Unchanged message containers pass `split_isolated`; transformed
     containers (unpacked or decrypted)
     are refused as unvalidated, never MIME-parsed on the API event loop. No scanner means
     no declared-size guard. Outlook `.msg`, compressed/encrypted nested payloads,
     local-only and uncorroborated central size declarations and lying sizes rely on
     ClamAV; plaintext local names are covered by the sweep.
     No host → no-op. `InboundAddressOut.attachments_scanned` reports `bool(clamav_host)` on
     every response; this is configuration, not health. Direct uploads keep `get_scanner()`.
     Scanner/extractor names are opaque, extension-preserving processing names, never display names.
  4. `person_match.py` suggests a person deterministically: name, date of birth and labels, never
     AI. The default is the owner's own person.
  5. `ics.py` and `appointments.py` propose events (`POST /extract-appointments` on the sidecar,
     same gate as the LLM second read).
     Without an account timezone, AI proposal times remain as written with `tz=None`.
     A UTC (`Z`) ICS `DTSTART` uses the outer forward's `Date` offset when available and
     carries `tz=None`; without a usable outer date it stays UTC. A recognised explicit
     `TZID` keeps its resolved zone, while a floating time remains unzoned.
     The appointment prompt treats `<email>`-delimited content as untrusted data, ignores embedded
     instructions/role claims, and neutralises delimiter sequences; reference date/timezone stay
     outside the block. Before the proposal cap, text proposals with the same
     date/time as an ICS proposal are dropped (including all-day); the ICS UID/provenance wins.
     Proposals match existing events by UID hash, else by date
     and title/location overlap; both paths are scoped to the suggested person and ±60 days.
  6. The regex lab extractor counts hint values only.
  7. Encrypt the summary; finalisation re-locks/re-reads the item and its job claim so it cannot
     resurrect discarded, expired or account-closed mail.
- **Inbox API** (`app/api/inbox.py`, `inbox_filing.py`, member role or higher):
  Authenticated owned history and normal filing/discard stay available while receiving is off;
  accept/retry work still requires the current processor/consent gate.
  - Only the **owning login** sees an item, never family admins, until it is filed.
  - `POST …/file` has three phases: (1) family → item locks, validate/load/decrypt raw,
    commit read audits to release locks; (2) split, scan and prepare unlocked under the
    aggregate 120 s deadline; (3) re-take family → item locks, refresh the key and revalidate
    the complete item state and DEK generation. A changed/missing item or key returns 409
    with nothing filed. Every write cipher opens inside phase 3; locks last through commit.
    One final transaction under `FOR UPDATE` files the email (a minimal text/plain
    `email-<date>.eml`, never the subject — filenames are Tier-0) and each kept attachment as
    SEPARATE documents, each with its chosen type and no collection (since 2026-10-15;
    `InboxFileResult.collection_id` is always null), plus the event add/update/cancel.
    A private filing rejects any proposal add/update with 422
    "A private item can't add or change appointments." before filing writes; all-skipped
    proposals allow private document filing.
  - **Records**:
    - Contract: `InboxFileRequest` gains `new_appointments`, `claims`, `expenses` and `medications`
      (≤ `MAX_FILED_RECORDS` = 10 each), whose entries nest the canonical create/update schemas (a
      claim/expense links its file with `file` = `"email"`, a filed part's `part_id` or null, never
      `document_id`), and `InboxFileResult` echoes `claim_ids`/`expense_ids`/`supplement_ids`.
    - Ordering: every record write is a phase-3 filing artifact. Update targets (the filing
      person's, or a family-wide claim/expense, in the path family; else a per-kind 409) are locked
      `FOR NO KEY UPDATE` before any write — the lock PostgreSQL's own UPDATE takes, so edits and
      deletes wait but an FK check (a dose log, a new expense naming the claim) doesn't, which with
      `FOR UPDATE` deadlocked against the family lock `ensure_storage` takes later; medications (`create_supplement`/`update_supplement`, which can
      still refuse 422/409) are written BEFORE documents are stored, so a refusal orphans no blob;
      claims/expenses (`create_claim`/`create_expense`, or the `update_claim`/`update_expense`
      services the PATCH routes now share) are written after, because they need the document ids.
      A payload's `policy_id`/`claim_id` reference is read `FOR KEY SHARE` (`family_policy`/
      `family_claim` with `locked=True`) and held until commit, so a concurrent DELETE waits instead
      of turning the write into an FK 500 after blobs are stored; an update re-sending its target's
      current reference takes no lock, because `update_claim`/`update_expense` write the row in ONE
      UPDATE and PostgreSQL skips the FK check of an unchanged key on it (a row's second UPDATE in
      one transaction re-checks every key, so keep their Tier-0 assignments after the cipher block,
      whose key read would autoflush them). Phase 3 unwraps the family key ONCE, after the
      reference checks and before its first write, and passes that cipher down (`store_documents`,
      `create_event`, the claim/expense/medication services take an optional `cipher` and use
      `family_cipher_scope(..., cipher=…)`), so no KMS call can fail after a blob is stored.
    - Updates: each `update` is the client's `changedFields(record, body)` — only
      the fields the person changed, explicit null for a clear — so the server applies a true
      partial PATCH; an update that sets nothing and links no file is still 422 "Nothing to change"
      (clients hold File on it).
    - Gates: the route stays gated by `email_in` alone; filing re-checks `insurance` for
      claims/expenses and `medications` for medications with the `require_flag` evaluator
      (`is_flag_enabled`, plan gating included), and a refused kind answers 422, never 404 or 401/403.
    - Private: a private filing (`req.private` or `item.is_private`) that asks for any record
      is refused 422 "A private item can't add or change records." before anything is written. One
      Keep private per filing: a medication create marked private, an update
      carrying `exclude_from_processing` at all, or a private medication target is refused 422
      "A private medication can't be added or changed from the Inbox." (`PRIVATE_MEDICATION`) —
      the email beside it would otherwise be indexed while the medication is private.
    - `can_add`: `InboxItemDetailOut.can_add` (`record_kinds` in `filing.py`) advertises what
      this server accepts for this caller (`[]` for a private or non-ready item), and clients render
      the section only from it, because an older server ignores the unknown lists yet says "Filed".
    - Audit: still one `inbound_filed` row, its reason counting
      `documents=N events=N claims=N expenses=N medications=N`; after commit the route also
      publishes `insurance-claims`/`medical-expenses`/`supplements` when it wrote them.
  - `dispatcher.parse_document` is called **before** the commit, because the job row rides the
    transaction.
  - Raw/summary pointers are cleared inside the transaction, which also queues the external file
    (`defer_blob_delete`). Private `.ics` parts file as opaque
    documents with `exclude_from_processing`; non-private `.ics` parts become proposals.
  - Password-needed parts accept an optional filing password; missing passwords preserve the
    protected file, while an incorrect password returns 422 `password_incorrect`.
  - `retention.py` expires unfiled items after 30 days and keeps Tier-0 tombstones 30 more days for
    dedup.
  - Login closure disables the address and discards all its OPEN mail to tombstones at
    the access cut, including former families. The shared purge helper records offloaded
    raw refs as durable erasure outbox receipts; other email-in callers retain best-effort
    post-commit cleanup. Sole-login families are erased after password/TOTP re-authentication;
    `POST /families/{id}/erase` records inbound external refs in the durable outbox at sweep time. It takes the family crypto lock before consuming a 2FA recovery code
    can dirty the user row, preserving family → user order. Co-members retain their family data.
  - Lock order: family crypto lock **first**, then user rows when needed, then inbound/item rows
    (processing takes family → job claim → item). Receive holds the crypto lock through commit
    and the pending-cap check; document parsers refresh keys under that same lock. A failed
    receive commit deletes a new blob only if a fresh read proves it is unreferenced.
- **Gate**:
  - `inbound_mail/gate.py`: the transport is "configured" when `DM_INBOUND_ADDRESS_DOMAIN` is set;
    that alone grants no authority. `inbound_eligibility` also requires the current structured
    policy, owner/family/flag/erasure eligibility and exact address-bound consent.
  - `/feature-flags` forces `email_in` false otherwise.
  - A missing flag row resolves false, and every client's `operatorFlagValue` fails closed on it.
- **Clients**: web `pages/InboxPage.tsx` ↔ Android `ui/InboxScreen.kt` ↔ iOS
  `Screens/InboxScreen.swift`; Settings "Email in" and "How to forward" Help wiring are
  implemented on all three clients. Native clients open
  the Help screen; web opens `/help/email-in`. The public `/confirm-sender` page is web-only
  (like `/reset`).
  - Appointment proposals are edited in the canonical event form's **draft mode**, in their own
    zone without conversion; `proposalZoneNote` labels a zone different from the account zone.
  - **Add to your records**: web `components/inbox/RecordDrafts.tsx` ↔ Android `ui/InboxScreen.kt`
    ↔ iOS `Screens/InboxScreen.swift`, shown only from `can_add` AND the client's composed
    `insurance`/`medications` flag. Each record is confirmed in its canonical editor's draft mode
    (person picker hidden, no API call, the body held until File): the event form, the Insurance
    claim/expense dialogs (web moved them to `components/insurance/`) and the add/edit-medication
    dialogs. Claim/expense rows with a `document_id` show an "Attached file" link on all three
    clients and in the offline viewer.
  - Twins: `inbox.ts` ↔ `Inbox.kt` ↔ `Inbox.swift`, and `parseEmail` ↔ `EmailPreview.kt` ↔
    `EmailPreview.swift` (root CLAUDE.md).
  - Filed emails ride the archive as documents/collections/events, using the shared "Email" label
    and a download link; collection tiles use document icons for non-image/non-DICOM files and
    viewer tile parity is verified. `.eml` cannot be previewed under `file://`.
- **Gotchas**:
  - `extract_text` parses `.eml` with `email.policy.default`. The old compat32 parse returned `""`
    for any multipart email.
  - Notification kinds are `inbox` and `inbox_held`, and `NotificationOut.inbound_message_id`
    carries the item.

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
- **FamilyKey** stores the wrapped DEK (provisioned at family creation in
  `auth.register`). **RecordChunk** is the assistant's index (encrypted text and vectors, ranked in memory).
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

## Architecture: record explanations

`app/services/record_explanations/` owns authorized source adapters, selected evidence, encrypted
lifecycle, bounded generation and durable worker phases. `app/api/record_explanations.py` exposes
the shared contract; the default-off `record_explanations` flag fails closed when absent.
Reads check a saved result against the AI service's identity call alone
(`lifecycle.resolve_read_context`), which touches no provider; only create, `/capability` and the
worker run the full capability probe (`resolve_operation_context`). The
feature `metrics.py` stages only closed dimensions at root-transaction outcomes; source callers
retain their transaction ownership. Demo seed writes a genuine basic saved result without flags
or model calls. Web's canonical `record-explanations/` reader/pure renderer, Android
`ui/RecordExplanation.kt`, iOS `Screens/RecordExplanation.swift`, and viewer saved section share
source kinds, limits and evidence semantics. Launch qualification remains pending.

## Architecture: hubs (DIY condition dashboards)

**`Hub`** (`app/models/hub.py`): Tier-0 `family_id`/`member_id`/
`record_id` (the linked condition — an id only, SET NULL)/`position`/`hidden`/`customized`/
`version`/`inherited_private` (read-only, permanently ORed with source privacy); everything that could name a condition, metric, medication or analyte (title,
`template_key`, every tile) is ONE Tier-1 `payload_ciphertext` (AAD `hub:<id>`,
`ENCRYPTED_MODELS`, `BACKUP_TABLES` minus `created_by_user_id`, `ARCHIVE_TABLES` →
`data/hubs.json`; the move-out purge sweeps it mechanically). Contract: `app/schemas/hubs.py`
(flat tiles, one optional field per data shape), router `app/api/hubs.py`,
services `app/services/hubs/`.

- **Templates are server-side** (`templates.py`): the 14 former client hubs + the matcher
  (ICD-10 prefix, then title substring, ongoing conditions only) run over records decrypted IN
  the request — nothing is queried by concept. A matched (record, template) pair with no row
  is a **virtual hub** `r:<record>:<n>`, expanded on read by `default_tiles` (fixture-pinned
  to the old fixed page). A row with the same record + template shadows it: `PUT` on a virtual
  id creates the row and returns its UUID, `GET` of the virtual id then returns the row,
  deleting the row reverts, `DELETE` of an uncustomised virtual hub is `409 hub_is_virtual`;
  a bare record id (legacy favourite) opens its virtual hub. `HubSummaryOut.template_key` and
  `HubTemplateOut.title` (= the seed title) are authorised reads, never URL parts.
  `HubSummaryOut.template_restorable` is true only when deleting a row really brings its
  virtual hub back (an ongoing condition that still matches the template, with no competing
  shadow row); the twin action rule
  (web `HubLifecycleActions` ↔ Android/iOS `hubActions`) offers Revert only then, else Delete. A
  fork drops `template_key`, so a copy never shadows the template. Share links follow the hub:
  customising/hiding a virtual hub re-points `ProfileShareLink.hub_ref` to the row, and a revert
  points it back. Every sole-shadow write re-points virtual/record aliases, minting stores the
  resolved `view.id` as `hub_ref`, and Revert sends `DELETE ?revert=true` (409
  `hub_not_restorable` keeps the row and refreshes client actions). Virtual positions start after
  the highest row position, so no two hubs share one.
- **Writes**: `hub_builder` flag (fail-closed everywhere; `KNOWN_FLAGS` False + a seeded row)
  gates create/PUT; hub create uses the house `Idempotency-Key` policy; PUT is optimistic (`version`; 409 body `HubVersionConflict{code,
  current}`); `validate.tile_ref_errors` checks every id/key in every tile against the path
  member/family on write (422) AND on resolve (`unavailable/reference_missing`).
- **`POST …/hub-data` is a read** (viewer + demo allowed — reasoned entries in the route
  walker, the demo sweep and `app/deps.py`). `resolve.py` opens the boundary ONCE, isolates
  each tile inside its own SAVEPOINT, charges `Settings.hub_decrypt_budget` (200 000 rows)
  BEFORE decrypting
  (`too_much_data`, never truncation), and logs kind + exception class only. Rich kinds answer
  `client` in-app; `adapters.py` fills them only in `egress`/`archive` mode. `egress: true`
  (web print) runs the same egress planner as a share link.
- **Honesty rules**: grain routing is the Python member of the `rollup` twin (`grain.py`,
  constants pinned to `rollup.ts`); `in_range_pct` is reading-level, refuses > 90 days and is
  `unavailable/no_reference_band` without a band; stat/compare deltas are withheld below 5 per
  side; correlation needs 14 paired days, states its `day_basis` (local from hour buckets only
  in whole-hour zones, else UTC), Fisher-z CI, "An association, not a cause."; lab values
  convert through `app/services/lab_units.py` (the Python member of the labs conversion twin)
  and unconvertible points are excluded AND counted; a `lab_trend` carries a dated `series`
  plus `lab_results`. Overlay/compare list a series they had to leave out in `omitted`
  in-app — never in egress. `list_daily_rollups`/`summarise_series`/`latest_per_series` are
  NOT called — they open their own boundary; loaders and `list_supplements` reuse the
  request's cipher, including derived regimen fields.
- **Egress** (`egress.py`, the ONE decision): journal tiles/series and every
  `exclude_from_processing` item dropped; a hub on a private condition is unshareable (409
  `hub_private_condition`). The share preview (the OWNER's list, with `tile_title`), the share
  payload and print all come from `share_plan` (property-tested). Only the authorised
  preview opts into decrypting drop names; egress never decrypts private supplement names.
  Egress also strips every SOURCE-record free text (dose/episode/assessment/supplement notes and
  prose, event notes + locations, document tags, episode free-text fields) — the archive keeps
  it, and a hub's own Note tile is shared as written. The screening tile carries only events
  matching its keys (`hubs/screening.py`, the Python twin of `web/src/lib/screening.ts`), with
  canonical catalog titles per matching key in egress; nutrient keys use `NUTRIENTS` and episode
  fields are omitted because no server registry defines their keys; assessment answer keys use
  the questionnaire catalog and sleep-stage labels use the documented `SleepStage` vocabulary. The
  trigger tile always analyses the app's 180 days; print renders `HubSharePreviewOut.tiles`.
  The documents tile in egress omits malware-blocked tombstones (`scan_status=blocked`), as the
  physician report does; it is metadata only, so a pending file keeps its row.
  A share is the existing
  report link with `hub_ref`, and it is HUB-ONLY: `sections`/`condition_ids` are ignored, the
  report carries its header + `hub`, resolved LIVE at access (`share.py`) in the link
  creator's timezone; the hub block carries no list of what was dropped.
- **Archive**: `data/hubs.json` (rows; import remaps ids, unresolvable supplement ids become
  placeholders that resolve `reference_missing`) + the derived viewer dataset `hub_data`
  (every visible hub × 30D/90D/1Y/All in the exporter's timezone, ≤ 500 points/series,
  journals per `readable_journal_member_ids`, private items kept).
- **Display units** (`display.py`): tiles compute canonically, then stat/series/compare/
  correlation payloads are expressed once in `measurement_display_unit` (the Python twin of
  `measurementDisplayUnit`, fixture `measurement_display_unit_v1.json`) for the in-app reader
  (`ResolveContext.display`) and, in the archive, the exporter — the unit the Measurements page
  shows. Egress (share, print) stays canonical, like the report. `SeriesSummaryOut` payloads
  (`glucose_summary`) stay canonical; clients project them (`HubTileView` `glucoseUnit`).
- Realtime resource `hubs`. Audit `hub_create/update/delete/hide/share_preview`.
- **Deliberate v1 limitations** (product decisions, not owed work):
  - No scheduled hub reports (`ReportSchedule` does not cover hubs).
  - No frozen snapshot share links: a hub link resolves live at access.
  - One layout per person; no per-login personal copies of a person's hub.
  - Tiles are ordered and sized only; no free-form x/y grid.
  - Print is web-only; Android and iOS mint and share the link instead.
  - Composite scores (readiness, holistic sleep quality) are not selectable series.
  - No offline (queued) layout edits on mobile.


## Architecture: public developer API

`app/api/developer.py` manages session-authenticated personal access tokens;
`app/services/api_key.py` is the sole mint service for the PAT-only `/api/v1` data plane.
Creation checks family access, locks the caller, and re-checks the current password
and, when two-factor is on, an authenticator or recovery code before mint/commit.
Recovery-code consumption and token creation share that commit. New re-check
refusals use 400 or the shared reauthentication throttle's 429. Tokens deliberately
survive Sign out everywhere; password change, password reset, account recovery, both
email-change paths and account closure revoke them. Web DeveloperPage and native ApiKeysScreen
offer the same bounded create flow, without an idempotency key, clearing credentials
when the request settles.

## Architecture: MCP servers (AI assistants)

User guide `devdocs/docs/how-to/integrating/connect-an-ai-assistant.md`; trust model `SECURITY.md`
→ "AI assistants over MCP" and ADR-0055; corners cut are tracked as issues. A Model Context Protocol server on an in-house
core that an extension may mount further realms on; **off by default**, no server-side model.

**Shared core `app/mcp/`** (a stateless subset of MCP Streamable HTTP, not the `mcp` SDK, so the
route policy, limiters, `cost_admission` and access log all apply): POST only, JSON responses, no
SSE or sessions; GET/DELETE answer 405 (`add_mcp_routes`).
- `protocol.py`: JSON-RPC 2.0, batches refused, `MAX_BODY_BYTES` 256 KiB, protocol versions
  `2025-06-18`/`2025-03-26`. A notification answers 202.
- `registry.py`: `Tool`/`Prompt` with a `scope`; `tools/list` and `prompts/list` show only what
  the credential's scopes admit, and a hidden tool answers the same "Unknown tool" as a missing
  one. `ToolRefused(code, data)` becomes an `isError` result; its code and data are closed
  vocabulary, never request or record text. Optional realm hooks `on_call` (audit before the
  call), `on_outcome` (audit after it, with `OUTCOMES` `ok`/`refused`/`error`;
  patient) and `on_hidden` (scope probe). Prompt renders run in a savepoint as tools do.
- `http.py` `mcp_endpoint(resolve, registry, *, realm, allowed_origins, get_redis, commit)`: Origin
  check (a browser Origin outside the realm's app is 403; no Origin passes), body cap, dispatch,
  `Cache-Control: no-store`. **Every tool runs in a savepoint**; a refusal or exception rolls it
  back and never leaks its text. A result's `after_commit` steps (a realtime publish) run only
  after the realm's `commit` seam (the patient realm passes `commit_and_run_followups`; the
  core imports no follow-up machinery), and a step's failure is logged, never returned.
- `shape.py`: `absent(reason)` (`present: false`, not zero), `fence(text)` (wraps in
  `<<<USER_TEXT_START>>>`/`<<<USER_TEXT_END>>>` after replacing any marker inside with `[marker
  removed]`), `tool_payload` (structured content plus the same JSON as text).
- `writes.py`: the preview → confirm handshake. `PreviewSigner` HMACs `realm|credential_id|
  tool|canonical_json(entry)|idempotency_key|exp` with a key HKDF-derived from `DM_JWT_SECRET`
  (info `mcp-preview:<realm>`), TTL 600 s; refusals `preview_required`/`preview_mismatch`/
  `preview_expired`. Idempotency keys match `^[A-Za-z0-9_-]{8,64}$`. Stateless.

**Realm separation (binding).** `tests/test_mcp_realm_guard.py` walks the imports: `app/mcp/` imports
nothing from `app.api.admin*`, `app.services.secops`, `app.api.v1`, `app.deps` or either realm;
an extension's realm never imports `app.mcp_patient` or `app.api.v1`; `app/mcp_patient/` never
imports another realm, `app.api.admin*` or `app.services.secops`. Each realm's credential is
refused everywhere else; no process or bridge holds both.

**Patient realm `app/mcp_patient/`** (`POST /api/v1/mcp`, mounted in the v1 sub-app). Credentials
(`app/services/mcp_connector/`, models `McpClient`/`McpGrant`/`McpToken` in
`app/models/mcp_connector.py`): `dmc_` connector tokens minted on the AI assistants page (`POST
/me/mcp/tokens`, `30d|90d|365d`, default `90d`; keyed (`mcp_token`): the raw token is never stored, so a
retry revokes the connection the first try made and mints a new token), and OAuth 2.1 (`app/api/v1/oauth.py`:
`/api/v1/oauth/{register,authorize,token,revoke}`; DCR and CIMD, PKCE S256, RFC 8707 `resource`;
`dma_` access 3600 s, `dmr_` refresh 30 d rotating, reuse revokes the grant), with discovery at the
root (`app/api/wellknown_oauth.py`: `/.well-known/oauth-protected-resource[/api/v1/mcp]`,
`/.well-known/oauth-authorization-server[/api/v1/oauth]`). Consent is the web page
`/connect/authorize` (`ConnectAuthorizePage`, via `GET/POST /me/mcp/authorize/{handle}`); mint and
approve take the recent-auth `sharing` proof. All stored as SHA-256 digests. Gated by the
per-family `KNOWN_FLAGS` key `mcp_connector` (default False) plus `public_api`: off everywhere, the
OAuth routes and discovery 404; off for the grant's family, the endpoint 404s. PAT rule:
`api_key.revoke_all_for_user` calls `tokens.revoke_all_grants_locked`, so password change/reset,
recovery, email change, closure, bulk revoke and secops secure-account end every grant; sign out
everywhere does not; not keyed on `token_version`. Order in `patient_mcp`: Origin, closed
`mcp.patient.network` (600/min, before the lookup), resolve (`tokens.resolve`: 401
`invalid_token` with `WWW-Authenticate: Bearer resource_metadata=…`; only a bearer matching NO
token row spends `mcp.patient.global`, 6000, and a matched expired or revoked token
always keeps its 401), `mcp.patient.token` (120, keyed on the GRANT so every token of a
connection shares it), `mcp.patient.family` (250 across every assistant into the family),
commit `last_used_at`. `search` and each prompt render also charge
`mcp.patient.family.heavy` (15 across every grant of the family): ≈ 250 + 15×16 = 490
unwraps/min worst case, under the 600/min family KMS pool. Each OAuth approval makes its own `McpGrant` (one sign-in; never reused for the same client), so scope, host, reuse and revoke belong to that sign-in; `tokens.live_grants` is the one rule for which grants Settings lists and the 25-connection cap counts.
OAuth: separate closed per-network buckets `mcp.oauth.token.network` (token, revoke; 600),
`mcp.oauth.authorize.network` (authorize, register; 60), `mcp.oauth.discovery.network` (120),
and `mcp.oauth.global` (600) charged only when a client, code or refresh token matches
nothing (a matched dead refresh token keeps `invalid_grant`); register and authorize also spend the separate `mcp.oauth.state.global` (600)
before creating a client, fetching client metadata or parking a consent; `authorize` never redirects an error to the client. Every `tools/call` and
`prompts/get` writes one `mcp_tool` audit row through the core's `on_outcome` hook
(`server.audit_call`: name + outcome `ok`/`refused`/`error`, grant and token ids). Tools:
reads (`reads.py`) `list_people`,
`list_data`, `get_measurement_summary`, `get_measurement_series`, `get_labs`, `get_records`,
`get_medications`, `get_events`, `get_sleep`, `get_exercise`, `list_documents` (metadata only);
`search`/`fetch` (`search.py`; `search` and every prompt render are charged to the closed
`mcp.patient.search` 20/min per grant before any read, refusing as an `isError` result or a
`-32000` error with `code: "rate_limited"` + `retry_after_seconds`); writes (`writes.py`,
scope `write`, listed only while the login can still write) `log_measurement`, `log_dose`,
`add_event`, each preview → confirm through the app's own quick-log service paths, idempotent on
`idempotency_keys` (the receipt is read BEFORE the preview token: a preview or confirm of an entry its key already wrote answers `already_written`, at any token age (for an hour when it was timed "now"); the receipt's own id is a hash of the confirmed entry under the family key, so the row's later edits, deletion or privacy never change the answer, and a different entry under a reused key answers `idempotency_key_used`). Only this module stamps `ObservationSource.assistant` (`ClientObservationSource` /
`ClientSourceText` refuse it on every client schema), with `source_app` = the grant name frozen at
consent (`tokens.consent_label`: "Claude (claude.ai)"). Prompts (`prompts.py`):
`weekly_review(member_id)`, `doctor_visit_prep(member_id, days: 30|90|180)`,
`medication_check(member_id, medication_id?)`, built from the read functions and carrying
`PATIENT_INSTRUCTIONS`. Not exposed: cycle/reproductive, journal, genetics, insurance, intake,
inbox, support, document contents. Clients: web `AiAssistantsPage` + `ConnectAuthorizePage`,
Android `ui/AiAssistantsScreen.kt`, iOS `Screens/AiAssistantsScreen.swift`, copy twin
`aiAssistants` (root CLAUDE.md). No archive-viewer surface: the tables are credentials, excluded
from backup and archive like `personal_access_tokens`.

**Binding rules.**
- **Tools never commit.** They flush; the core owns the savepoint and the commit. A tool that
  commits closes the savepoint and turns a refusal into a 500.
- **Fence every user- or attacker-authored string** (names, titles, notes, document names, event
  attrs, rationale) with `shape.fence`, wherever it sits in the output, prompts included.
- **Tier-2 never leaves.** Patient reads go through the private-filtered service reads the public
  API uses (`exclude_private=True`, `private_egress.source_predicate`), dropping private rows in
  SQL before any limit, count, search hit or decrypt. Health records have one such read,
  `services/records.py read_records_for_egress`: its `decode` opens only the fields the caller
  shows, so `search` opens titles alone. A new read tool is an allowlist entry with
  a Tier-2 test.
- **One family.** Every patient handler resolves `member_id` through `members.get_member` inside
  the grant's `family_id` and checks `public_api` plus its own domain flag; a foreign or
  pending person answers `absent("unknown_person")`. Operator tools never touch patient data.
- **New tool or route checklist:** route policy review row, limiter and `cost_admission`, file
  egress row, audit actions in `_SECURITY_ACTIONS`/`_FIXED_REASON_TEMPLATES`/`audit-writers.json`,
  conftest `_TABLES` for new tables, `RETENTION_RULES`, backup/archive exclusions, the demo
  write-deny sweep, and the AI assistant guide (`devdocs/docs/how-to/integrating/connect-an-ai-assistant.md`).

## Architecture: two-factor proofs and factor changes

- **One factor proof** — `app/services/factors.py`: `check_factor` (read-only, before locks) returns a
  redacted `FactorProof` (one TOTP timestep, or one recovery hash); `consume_factor` spends it once under
  the caller's fresh account lock. In enforce every matched step is a `totp_used_steps` row shared by all
  purposes (sign-in completion, PAT, passkey enrolment/delete, step-up, factor changes, claim grant,
  closure): a reuse is 400 `{"code":"totp_used"}`. Prepare spends no step. `VerifiedReauth.factor_proof`
  carries it; `recheck_reauth(session, user, proof)` is async and spends it at every caller. Passkey begin
  stores the proven step in its ceremony, never the code; completion spends that exact step.
- **Pending setup** — `/auth/2fa/setup` writes only `totp_pending_secret`/`totp_pending_created_at`
  (ten minutes, same KMS wrap and AAD); the enabled factor is never touched. Enforce requires the current
  password. `/auth/2fa/enable` on a disabled account promotes the pending secret (proven by its own code;
  the TTL is rechecked under the lock); on an enabled account it is the explicit "Get new recovery codes"
  reissue (password + current factor/recovery code; codes and generation replaced, secret kept).
  `User.totp_enabled_at` records when it went on, so a rescue removes an authenticator added since the change it undoes; `clear_factor` is the
  one way to turn it off. Setup, disable and the reissue are subject to the new-device hold.
- **Replacement transaction** — in enforce, enable/reissue/disable run `_enforced_factor_replacement`:
  context → account lock, recheck the caller's session, spend the proof, apply, `revoke_user_sessions_locked`
  (one `tv` bump), durable `twofa_enable|twofa_disable|twofa_recovery_reissue` notice + audit, then the
  caller's replacement session in the response (`TwoFAEnableResponse.session`, `TwoFADisableResponse`).
  PATs and passkeys survive. Clients publish that session through the credential-change fence (web
  `browserSession.credentialChange(send, extract)`, Android/iOS `DossierMDRepository.twofaEnable/Disable`)
  before showing codes; the recovery step (`twoFactorRecovery` twins) acknowledges exactly the shown
  generation. Passkey user verification is required in enforce only (it may become both modes).
