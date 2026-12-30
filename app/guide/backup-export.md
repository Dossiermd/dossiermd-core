# Architecture: backup & export (first-class)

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
  principal the archive is built under (see "Architecture: daily journal"). An
  author's sealed words are added by their own device after the download, plain or from a
  finished job (`shared/TWINS.md`, "Journal words"): so the journal's two kinds of member are
  written uncompressed (`stored`) with the entry's own `id`, and the clients wrap a protected
  archive themselves and never send its passphrase. An import sends the plain ZIP with the words
  taken out again (`archiveForImport`). The async
  **"Prepare archive"** job (`POST /families/{id}/exports`, `app/services/export_jobs.py`)
  is built under its REQUESTER's user principal, and `app/api/data.py` lists / downloads /
  deletes an archive job for its requester only (anyone else: 404 `export job not found`;
  deleting still needs owner/admin, so a non-admin gets the 403 role gate first);
  a job past `expires_at` 409s on download. Ordering an archive or an import answers
  428 until the device has sent the private key and the ingest seed, which opens entries stored
  without keys (`_require_private_keys`), so a job never starts without the keys it needs. Schema 4 adds fixed `dataset_omissions`: intake answers require current
  member+ access before query/decrypt, even for one's own person. Workers use the
  actual requester; only explicit internal operator and exact member-scoped transport
  modes bypass patient roles. Ready archive metadata binds the version-2 authorization
  snapshot to requester/family; downloads recheck it before bytes and return 409
  `export_authority_changed` if included intake is no longer readable. **Stored artifacts are ciphertext**: a finished
  archive/backup and a waiting import source are sealed under the family key with
  a one-use key bound to the job by `store_artifact` and opened only by `open_artifact`
  (`load_artifact` returns the bytes as stored). They take and return temporary files, never
  `bytes`: `app/security/artifact_stream.py` seals in 1 MiB frames, and a download starts only
  after the whole artifact was verified. File-store refs of sealed artifacts end
  `.zip.enc`, those of a backup, which is ciphertext as built, `.zip`. `rotate_tno_family_keys` retires them rather than re-encrypting
  (`_retire_export_artifacts`: db bytes cleared, file refs left to the pruner, a running import
  left to its worker, its file queued for deletion). A failed import deletes its source; an unopenable source fails with
  `SOURCE_GONE_ERROR`; one artifact is at most `max_artifact_bytes()` (2 GiB, or just under
  512 MiB on the `db` file store, because `pg_dump` fails on a larger value). A running job touches its row every minute (`_sign_of_life`);
  the `end_stale_exports_job` cron fails one that has been silent for 15 minutes, or pending
  for over 25 hours (arq drops a queued job after a day), and deletes an import's source. Cleanup retains refs on storage failure, returns 503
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
  - **Readings are staged on disk.** `_stage_readings` decrypts rows and packed days a batch at a
    time into `StagedReadings` (`app/export/staged_readings.py`), a private temporary SQLite
    database that also drops duplicates. `data["measurements"]` is that object, not a list: it
    can be read again and again, always by series and then by time. Never turn it into a list.
    An import is the same the other way round: `ImportedReadings` (same file) checks
    `data/measurements.json` a row at a time and keeps one line for each reading in a
    temporary file. That member alone may pass `DM_MAX_ARCHIVE_MB`; it has a row limit instead.
    The images set `SQLITE_TMPDIR` so that it lands on the `/tmp` scratch volume.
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
  family/member/record ids (field AAD is bound to `record:<id>|<column>`) and opens the family's
  keys with the recovery phrase for the length of the restore. Use this for same-version disaster recovery; use the
  portable archive for cross-version migration and human-readable export.
  **The format is `dossiermd.backup.v4`** (ADR-0092), the only one restore reads: a **streamed ZIP**
  of `manifest.json` (family, wrapped keys, row counts), `tables/<table>.jsonl` (one row a line) and
  `<table>/<row id>.bin` (the ciphertext of documents, profile photos, meal photos and routes, named
  by the row's `content_path`). Builder, runner and restore hold one row at a time. **Never collect
  the rows of a backup in a list or dict**; what a check needs across rows goes in `BackupIndex`, a
  temporary SQLite file. A new model with a file column needs an entry in `FILE_COLUMNS`. It **covers ~all family-scoped domains**
  (measurements/labs/events/supplements/workouts/sleep/doses/assessments/nutrition/
  relationships/genetics/photos/collections/…); a coverage test fails when a new
  family-scoped model is neither backed up nor explicitly excluded, so DR can't
  silently fall behind feature growth. `FamilyMember` rides without
  `user_id` and `journal_author_user_id` (login links aren't part of a family
  backup), so a restored journal is tied to no login and reads as a never-claimed
  person's — every journal ROW still rides.
  Restore permission is explicit in `app/backup/validation.py`: every covered
  model, column and FK has a pinned policy and drift gate. Admit every row (`BackupAdmission`)
  before KDF/unwrap; reject supplied login authority,
  foreign ownership/FKs, duplicate/destination IDs and unknown fields. Only the
  documented origin/source/global-catalog reference fixups survive. Both wrappers
  and the CLI use `apply_validated_backup`: prepare KDF outside locks, acquire
  the family lock outside an owned savepoint, recheck erasure/existence/PKs,
  flush Family/FamilyKey, then apply dependency-ordered batches with delayed
  nullable FKs, read again from the sealed spool. Failure/cancellation removes all restore writes without ending
  the caller's root transaction. Documents flush one member at a time.
  Connector credentials are omitted on dump; admitted legacy credential bytes
  and installation actor/registration/attempt/error state are discarded.
  Every restored integration keeps its ID/AAD/history but is disabled with a
  fresh encrypted `{}` bundle. Dispatcher and provider entry points refuse it;
  an explicit reconnect supplies a new grant. Stored-file refs become DB-backed,
  explanation jobs cancel, private reminder titles repair and rollups go stale.
  Bounded input uses stdlib-only `limits.py`/`inventory.py` in `restore_runner/`;
  `runner.py` reuses the parser runner's staged `parser_runner/runtime.py` isolation controls,
  reserves ciphertext spool capacity, decodes the child's rows again and alone checks
  what holds across rows, before the same atomic apply. CLI admission precedes the destination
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
  feeds an Argon2id KDF whose key seals a copy of the family's keys
  (`FamilyKey.recovery_wrapped_dek`). It powers both account recovery and a restore that needs
  nothing from the old server. A sign-up phrase is made on the device; a reissued one is a 24-word
  BIP39 mnemonic (256 bits) that the server makes and shows once. It is never stored.
  **Reissuable:** `POST /units/{id}/recovery-phrase` (owner/admin
  + current-password re-auth, rate-limited) seals the keys under a fresh phrase and
  invalidates the old one — `boundary.reissue_recovery_phrase`, surfaced in Settings →
  Security on both clients (shown-once, like registration). **A phrase the server
  showed to a non-owner can't reset the owner's password** (
  `FamilyKey.recovery_phrase_disclosed`, never serialized): set by
  a historical admin-run move-out (now refused; see Move-out below) and by an
  admin's reissue, cleared by an owner's reissue; the phrase-only `/auth/opaque/reset` refuses a flagged family (uniform 400). **Account recovery is bound to one login** (
  `FamilyKey.recovery_holder_user_id`, Tier-0 and never
  serialized): the login shown the phrase must still be a confirmed owner. Registration,
  unit creation, graduation and self move-out name that login; admin reissue,
  historical admin-run move-out and discarded reprovisioning phrases have no holder. Departure, removal,
  closure and owner demotion clear the holder under the family transaction lock and
  email remaining owners a generic Settings → Security replacement notice after commit
  when email delivery is configured (console mail is skipped).
  Admin reissue also clears an existing holder and notifies owners. Recovery and reissue
  use the same family locks, with refreshed authority and wrap reads after preliminary
  verification; negative verification never takes locks. CLI erasure/restore commands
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
  only — the phrase still opens the keys, so backup restore works; restored keys have no
  login holder until an owner reissues.
- **`app/cli.py`** (`dossiermd`) — operator surface for `gen-key` / `export` /
  `backup` / `restore` / `archive` / `import-archive`, wrapping the same core the
  API uses.
