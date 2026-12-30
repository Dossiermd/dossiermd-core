---
title: "Backup, archive and export formats"
sidebar_label: "File formats"
sidebar_position: 5
description: "The structure of DossierMD's encrypted backups, portable archives and readable JSON and FHIR exports."
---

# Backup, archive and export formats

DossierMD writes several kinds of file for a family's data. This page describes the structure of each one: the encrypted backup, the portable archive with its offline viewer, the optional passphrase wrapper for an archive, and the readable JSON and FHIR exports. It is for self-hosters who keep these files, people checking what a file exposes if it leaks, and developers who read or write them. For the steps to make and use them, see [Back up and restore](../how-to/self-hosting/back-up-and-restore.md) and [Export data in readable formats](../how-to/self-hosting/export-your-data.md). For why backup and export are separate, see [ADR-0013](/adr/0013-backup-and-export-are-first-class).

## Summary

| File | Format marker | Container | Contents are | Restores or imports with |
| --- | --- | --- | --- | --- |
| Encrypted backup | `dossiermd.backup.v4` | ZIP | Encrypted fields and files as ciphertext; operational fields in plain text | `python -m app.cli restore` and the family's recovery phrase |
| Portable archive | `dossiermd.archive.v2`, schema version 6 | ZIP | Decrypted data, original files and the offline viewer | `python -m app.cli import-archive`, or the in-app import when enabled |
| Passphrase-wrapped archive | header `DMARC1` | Framed binary | A portable archive, encrypted under a passphrase | The [unlock page](../how-to/self-hosting/open-a-protected-archive.md) or the in-app archive import, with the same passphrase |
| Readable export | `dossiermd.export.v1` | One JSON document | Decrypted people, relationships, records and document metadata | `POST /families/{id}/import` |
| FHIR export | none (a FHIR `Bundle`) | One JSON document | Decrypted people and mapped records | Other health tools |

The encrypted backup is for disaster recovery on a DossierMD installation of the same or a later version. The portable archive is the copy of record that stays readable without DossierMD. For how each relates to the key hierarchy, see [The encryption model](../explanation/security/encryption-model.md).

For diagrams of every entry in a backup and an archive, with its tier, its state and the key that protects it, see [Inside a backup and an archive](file-anatomy.mdx).

## Encrypted backup, version 4

Built by [`create_backup_archive`](gh:app/backup/archive.py#create_backup_archive) and written by `python -m app.cli backup` or `GET /families/{family_id}/backup` (owners and admins only). The file name is `dossiermd-backup-<family id>-<YYYY-MM-DD>.zip`. The decision to use a ZIP is recorded in [ADR-0022](/adr/0022-zip-backup-format-v2), and this layout in [ADR-0092](/adr/0092-backup-rows-and-files-in-members).

The key block holds a fixed `custody_mode` marker and the key epoch, carries the family's public vault keys, and its recovery wrap holds both the standard and the private key ([the key block](gh:app/backup/archive.py#preflight_backup:"custody_mode")).

The builder never opens the crypto boundary. It copies every column as it is stored: encrypted columns stay ciphertext, and plain (Tier 0) columns stay plain. It reads all tables from one `REPEATABLE READ` snapshot on PostgreSQL, so a concurrent writer cannot tear the backup across tables. Each row goes through the check that a restore makes, as it is written. Before it returns the file, it reads the finished ZIP back through the same bounded reader that restore uses.

### Layout

```text
dossiermd-backup-<family id>-<date>.zip
├── manifest.json            the family, its recovery-wrapped keys and the row counts
├── tables/
│   └── <table name>.jsonl   one table's rows, one JSON object on each line
├── documents/
│   └── <document id>.bin    one file's ciphertext, exactly as stored
├── family_members/
│   └── <person id>.bin      a profile photo
├── meal_photos/
│   └── <photo id>.bin       a meal photo
└── workout_sessions/
    └── <workout id>.bin     a workout's GPS route
```

### `manifest.json`

| Field | Type | Meaning |
| --- | --- | --- |
| `format` | string | `"dossiermd.backup.v4"` |
| `encrypted` | boolean | Always `true` |
| `created_at` | string | ISO 8601 UTC timestamp with microseconds |
| `family` | object | `id` (UUID) and `name` of the family |
| `key` | object | `recovery_salt` and `recovery_wrapped_dek`, both base64, the family's public vault keys and the key epoch |
| `counts` | object | Row count for every covered table, `0` included |

### Table rows and files

A table with rows has one `tables/<table name>.jsonl` member; an empty table has none. Each row object is one line and has one key per mapped column, with these encodings: bytes (ciphertext) as base64, UUIDs as strings, enum values as their string value, dates and times as ISO 8601, other values as JSON. Row ids are kept. The ciphertext of a document, profile photo, meal photo or GPS route is never in its row. The row's `content_path` names the `.bin` member that holds it, and a row with no stored file has no `content_path`.

### Coverage

The `BACKUP_TABLES` list in [`app/backup/archive.py`](gh:app/backup/archive.py#BACKUP_TABLES) names every table the backup carries, in parent-before-child order. It covers nearly every family-scoped health domain: people, relationships, records, documents and collections, measurements and packed measurement chunks, ranges, labs, calendar events, medications and supplements with their intake and stock history, sleep, nutrition, workouts, journals, assessments, care team, insurance, pregnancy, immunisations, hubs, integration metadata and the list of deleted connector nights and workouts.

`BACKUP_EXCLUDED_TABLES` names every table it leaves out, each with a reason. The main exclusions are:

- login accounts, memberships, invitations, sessions and devices (login links are also removed from rows that carry them, such as `family_members.user_id`)
- capability tokens: share links, intake links, API tokens, MCP credentials and connection codes
- derived data: notifications, the assistant's retrieval chunks, measurement rollups
- operational state: the audit log, job queues, operator accounts and security telemetry
- integration credentials (`integrations.credentials_ciphertext`)
- assistant conversations
- sharing settings and outward channels: sharing policies, report templates and schedules,
  break-glass grants, and Email in addresses and their held mail

A coverage test in [`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py) walks the model registry and fails when a family-scoped table is in neither list.

### What a backup file exposes

Anyone holding the file can read the plain columns: the family name, people's display names and other Tier 0 fields, dates, measurement types and units, and row counts. Medical content, values and document files are ciphertext under the family's data key. The file holds that key only in its recovery-wrapped form, so without the recovery phrase it cannot be decrypted. For which fields are in which tier, see [Data tier reference](./data-tiers.md).

### The recovery phrase and the wrapped key

Each family has a 24-word BIP39 recovery phrase (256 bits of entropy). The server keeps the family's keys wrapped under a key derived from the phrase, and the backup carries that copy:

- `recovery_salt` is a random 16-byte salt.
- The wrapping key is Argon2id over the normalised phrase (lowercase words, single spaces) with time cost 2, 19 MiB memory, parallelism 1 and a 32-byte output.
- `recovery_wrapped_dek` is `0x04 || salt (16 bytes) || nonce (12 bytes) || AES-256-GCM ciphertext`, over the standard key, the private key and their vault seeds. The associated data is `dm-recovery-v4:<family id>`, so a wrapped key moved to another family's backup does not decrypt.

The phrase itself is never stored. The code is in [`app/security/recovery.py`](gh:app/security/recovery.py) and [`wrap_recovery_v4`](gh:app/security/opaque.py#wrap_recovery_v4). See [ADR-0010](/adr/0010-recovery-phrase-for-backups).

### Restore

`python -m app.cli restore --in <file> --recovery-code '<phrase>'` reads this version and refuses anything else ([ADR-0081](/adr/0081-restore-reads-current-formats-only)). The file is admitted in a separate restore-runner container (built from [`restore_runner/`](gh:restore_runner/)), with no in-process fallback, so the command needs that image and access to a container engine; [Back up and restore](../how-to/self-hosting/back-up-and-restore.md) has the set-up. Restore:

1. admits the file through fixed limits: at most 100,000 ZIP members including the manifest, a 1 MiB manifest, 64 MiB for one row, 5,000,000 rows, 256 MiB per file, 10 GiB decoded in total, JSON depth 64, stored or deflate compression only (see [`app/backup/limits.py`](gh:app/backup/limits.py))
2. validates every row against a per-table, per-column policy, and refuses unknown fields, foreign keys that point outside the family and ids that already exist on the target. The runner reads one row at a time, so memory use does not grow with the family
3. refuses a family that the target's erasure ledger records as erased
4. derives the key from the phrase and opens the family's keys, and stores only the phrase-wrapped copy
5. writes every row in one transaction with its original id, because each ciphertext's associated data names its row id

A review time with no method restores as `legacy_unknown`, never as an explicit review, a method with no review time restores as no review, and an unknown method is refused. A document with no recorded scan state restores as `not_scanned`; `python -m app.cli rescan` queues it for a scan.

The family must not already exist on the target. A restored family has no logins. Integrations come back disconnected with no credentials, and must be reconnected. Files restore into database storage. Restored rollups are marked stale and rebuilt. A backup that would pass these limits is never written: the download answers `413` with the code `backup_too_large`, a background export fails with the same code, and the command says so.

For the safeguards around restore and erasure, see [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md).

## Portable archive

Built by `build_portable_archive` in [`app/export/portable.py`](gh:app/export/portable.py) and written by `python -m app.cli archive`, `GET /families/{family_id}/archive` or the asynchronous "Prepare archive" job. The file name is `dossiermd-archive-<family name slug>-<YYYY-MM-DD>.zip`.

The archive is decrypted. It goes through the audited crypto boundary and includes Tier 2 records, because it is the family taking its own data. Its contents follow what the requester may read: health-history questionnaire answers need the member role or higher, and when they are left out the manifest's `dataset_omissions` says so (`{"intake_submissions": "not_authorized"}`). Private journals follow the requester's journal permissions. The CLI builds the archive as the operator.

A journal entry that its author's device sealed has an empty `text` and the sealed `encrypted_text`, because the server cannot read it. After a download, the web, Android and iOS apps open the signed-in person's own entries and write the words into `data/journal_entries.json` and the viewer's `journal_entries` shards on the device. The server stores those files uncompressed, so an app can replace them without repacking the rest of the ZIP. Entries of other people, and archives made with the CLI or the API, keep the sealed form. Before an import, the apps take the words out again on the device; the server keeps `encrypted_text` and ignores any `text` beside it. An app cannot change a ZIP that another tool packed again, so it refuses such a file when your journal is sealed.

### Layout

```text
dossiermd-archive-<slug>-<date>.zip
├── index.html                   the offline viewer page
├── README.md                    a plain-language guide to the archive
├── manifest.json                format, schema version, counts and layout
├── data/
│   ├── family.json
│   └── <dataset>.json           one file per dataset (the canonical copy)
├── documents/<person id>/<document id>.<suffix>    original uploaded files
├── photos/<person id>.<suffix>                 profile photos
├── meal-photos/<person id>/<photo id>.jpg      meal photographs
├── fhir/bundle.json             an HL7 FHIR R4 Bundle of people and records
└── viewer/
    ├── app.js, app.css          the committed viewer bundle
    ├── viewer-manifest.json     the bundle's version and boot protocol
    ├── THIRD-PARTY-LICENSES.txt
    ├── previews/<document id>.png   pre-rendered DICOM slices
    └── data/
        ├── <dataset>-NNN.js     data shards
        └── boot.js              written last
```

File names under `documents/` and `photos/` are the file's UUID with a suffix chosen by the file-type classifier, never the uploaded name. The uploaded name stays in `data/documents.json`.

### `manifest.json`

| Field | Meaning |
| --- | --- |
| `format` | `"dossiermd.archive.v2"` |
| `schema_version` | `6`. An import refuses any other version |
| `application` | `"dossiermd"` |
| `created_at` | ISO 8601 timestamp |
| `family` | The family's `id` and `name` |
| `counts` | Rows per dataset, plus `photos` and `meal_photos` |
| `dataset_omissions` | Datasets left out for this requester, each with a fixed reason |
| `unreadable_days` | The journal and cycle days that are not in the archive, because the stored entry can't be opened: `dataset`, `member_id`, `person`, `date`, `reason` and `private`. The README lists them, and the viewer shows each one as damaged or locked |
| `measurement_units` | The measurement unit registry the archive was written with |
| `measurement_policy_version`, `resolved_measurement_ranges` | Each measurement series' resolved range policy at export time, without suggested ranges, so the viewer never resolves one itself |
| `nutrient_reference` | The nutrient upper-limit reference table, with its version |
| `event_source_privacy` | Version of the event privacy marker (`1`) |
| `file_policy_version` | Version of the file-safety policy the files were classified under (`1`) |
| `viewer` | `version` of the bundled viewer and the `boot_protocol` it speaks |
| `viewer_context` | The requester's feature switches and preferences at export time, or `null` (show everything) |
| `display_format` | Only when `viewer_context` is `null` (a command-line or operator archive): the family owner's `country`, `timezone`, `date_style` and `time_style`, so the viewer shows dates the way the account does |
| `layout` | A short description of each top-level entry |
| `explanation_notices` | Counts of saved record explanations whose generation could not be verified |

### Datasets in `data/`

`data/family.json` holds the family's id and name. Each of these datasets has its own `data/<name>.json` array, in this order (`_DATA_KEYS` in [`portable.py`](gh:app/export/portable.py)):

`record_explanations`, `members`, `relationships`, `records`, `measurements`, `metric_ranges`, `cycle_preferences`, `doses`, `episodes`, `care_providers`, `insurance_policies`, `insurance_claims`, `medical_expenses`, `newborn_logs`, `genetic_variants`, `treatment_cycles`, `annotations`, `assessments`, `daily_checkins`, `stand_tests`, `events`, `documents`, `collections`, `lab_panels`, `supplements`, `supplement_intakes`, `cycle_logs`, `workouts`, `workout_routines`, `workout_plans`, `sleep_entries`, `food_entries`, `nutrition_goals`, `meal_presets`, `pregnancies`, `pregnancy_logs`, `immunizations`, `journal_entries`, `social_histories`, `intake_submissions`, `weight_goals`, `workout_goals`, `hubs`.

Packed measurement chunks are expanded into ordinary readings in `measurements.json`, so the file is complete without DossierMD. `ARCHIVE_TABLES` maps each database table to the dataset its rows land in, and `ARCHIVE_EXCLUDED_TABLES` lists every table the archive leaves out with a reason. Integration credentials are never exported. The drift test in [`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py) keeps both lists complete. A reading saved from document review carries the `document_id` it was read from; an import points it at the imported copy, or at nothing when the archive has no copy to import.

### The offline viewer and its data shards

`index.html` opens in a browser from the file system, with no server and no network. It loads the viewer bundle from `viewer/` and this archive's data from `viewer/data/`. The protocol is in [`app/export/viewer.py`](gh:app/export/viewer.py), versioned by `BOOT_PROTOCOL` (currently `1`).

A browser cannot `fetch` a sibling file over `file://`, so every data file is a classic script containing one statement:

```js
window.__DMD_DELIVER__=window.__DMD_DELIVER__||[];window.__DMD_DELIVER__.push(["<key>",<part>,<payload>]);
```

- `<payload>` is compact, ASCII-only JSON, with `</` and `<!--` escaped so no value can end the script tag.
- A data shard is `viewer/data/<key>-NNN.js` (part number zero-padded to three digits) with the payload `{"rows": [...]}`. A dataset is split when a shard passes 4 MiB.
- `measurements` rows are sorted by person, metric and time, and the boot index records each shard's first and last `measured_at`, so a chart reads only the shards its window covers. A derived `measurements_daily` dataset holds one row per series per UTC day. A derived `hub_data` dataset holds the condition hubs resolved at export time.
- `viewer/data/boot.js` (key `"boot"`) carries the manifest, the viewer context, the dataset index (`key`, `rows`, `files` and, for time series, `spans`), and the DICOM previews. It is written last, so an archive cut short has no boot file and the viewer reports it as broken.

Shard rows are copies shaped like the API's response models, so the viewer can reuse the web app's components. `data/*.json` stays the canonical record; deleting `viewer/` loses nothing. A browser cannot decode a DICOM scan offline, so each exported slice is rendered to `viewer/previews/<document id>.png` in a separate process that holds no keys, up to `DM_ARCHIVE_DICOM_PREVIEWS_MAX` slices.

For the viewer's design, see [The offline archive viewer](../explanation/architecture/offline-viewer.md) and [ADR-0033](/adr/0033-offline-viewer-in-every-archive).

### Import

[`import_portable_archive`](gh:app/export/portable.py) reads an archive into an existing family:

- It requires `manifest.json` with `format` `dossiermd.archive.v2`, `schema_version` 6 and `event_source_privacy` 1, and refuses any other archive before it writes anything ([ADR-0081](/adr/0081-restore-reads-current-formats-only)).
- It reads `data/*.json` and the original files, and ignores `viewer/`, `fhir/`, `README.md` and any file it does not know.
- It is additive and remaps ids: every imported person and row gets a new id in the target family, so importing never overwrites existing data.
- It encrypts everything again under the target family's key.
- It leaves out dates that can't be right (a future birth or death, a death before birth) and relationships that contradict the rest of the family tree, such as a parent loop. The person is still imported. `counts` reports how many were left out, as `life_dates_skipped` and `relationships_skipped`. The readable import does the same.
- It keeps a medication or supplement schedule whose time zone the server doesn't know, without the zone. If it reminds, its reminders use the importing account's zone. A schedule it can't read at all becomes what the item's `frequency` says, or "as needed" when that says nothing. `counts` reports these as `schedule_zones_dropped` and `schedules_unreadable`.
- It turns reminders off on an imported medication or supplement when the same person in the family already gets the same reminder at the same times, so nobody is reminded twice. The same person means the same id, or the same name and exact birth date. `counts` reports these as `duplicate_reminders_off`. A move-out copy keeps every reminder.
- Each file must be at most `DM_MAX_ARCHIVE_MB` decompressed, and the whole archive at most 12 times that. `data/measurements.json` may pass the limit for one file, because a long device history does. It may hold at most 10,000 readings for each MB of `DM_MAX_ARCHIVE_MB`: about 10 million with the default.
- It reads `data/measurements.json` a piece at a time, so memory does not grow with the number of readings.
- It writes everything in one transaction. An import that fails or is interrupted leaves nothing behind and starts again from the beginning.
- An archive the app imports or prepares in the background is stored as one encrypted file until it is used, so it must also be under 2 GiB, or 512 MiB less 1 MiB when files are kept in the database (`DM_BLOB_BACKEND=db`), because `pg_dump` can't read a larger value. A larger upload gets a `413`. A larger export fails with `export_too_large`; the direct download and `python -m app.cli archive` store no copy on the server, so this limit doesn't apply to them. Keeping files outside the database (`DM_BLOB_BACKEND=fs` or `s3`) raises it to 2 GiB.

Integrations do not come back, because their credentials are not exported. The CLI attributes created people to the login named by `--actor-email`. The in-app import is off unless `DM_ARCHIVE_IMPORT_ENABLED=true`; when on, it refuses an archive the family has already imported (`409 archive_already_imported`) unless the request passes `force=true`.

## Passphrase-wrapped archive

When a person downloads an archive from the app and supplies a passphrase, the app wraps the ZIP on the device, and the file name gets an `.enc` suffix. The passphrase is not sent, and the app also unwraps the file itself before an import. A direct API request can instead send it in the `X-Archive-Passphrase` header, as percent-encoded UTF-8, and the server then wraps the ZIP in the same format. The wrapper is independent of the family key and the master key: the passphrase alone opens it, and a forgotten passphrase cannot be recovered. The [unlock page](../how-to/self-hosting/open-a-protected-archive.md) turns the file back into the ZIP without a server. The CLI does not write or read this wrapper.

The container, from [`app/export/archive_crypto.py`](gh:app/export/archive_crypto.py):

```text
MAGIC "DMARC1\0\0" (8 bytes) || salt (16) || nonce prefix (4) || frame*
frame = length (4 bytes, big-endian) || AES-256-GCM ciphertext of up to 1 MiB of the ZIP
```

- The passphrase is normalized first: Unicode NFKC, then curly quotes and guillemets become `'` or `"`, and an en or em dash becomes `--`, because phones make those changes while someone types. Nothing is trimmed, and capital letters count.
- The key is Argon2id over the UTF-8 of that text with time cost 3, 64 MiB memory, parallelism 4 and a 32-byte output.
- Frame *n* uses the nonce `prefix || n` (8-byte big-endian counter) and the associated data `n (8 bytes) || final (1 byte)`, where `final` is 1 only on the last frame. A truncated, reordered or extended file fails to decrypt.

## Readable JSON export

Built by [`export_family`](gh:app/export/exporter.py) and written by `python -m app.cli export --format json` or `GET /families/{family_id}/export?fmt=json`. Every export is audited and includes Tier 2 records.

| Field | Contents |
| --- | --- |
| `format` | `"dossiermd.export.v1"` |
| `family` | `id`, `name` |
| `members` | `id`, `display_name`, `relationship_label`, `sex`, `birth_year`, `birth_date`, `is_deceased`, `deceased_on`, `deceased_on_approximate`, `blood_type`, `sleep_target_min`, `is_self` |
| `relationships` | `from_member_id`, `to_member_id`, `relation_type`, `note`, `half`, `biological` |
| `records` | `id`, `member_id`, `record_type`, `date_precision`, `occurred_on`, `occurred_year`, `occurred_on_approximate`, `ended_on`, `code_system`, `code`, `code_display`, `details`, the onset-age fields, `title`, `body`, `excluded_from_processing`, `is_hereditary`, `inheritance_pattern` |
| `documents` | `id`, `member_id`, `filename`, `display_name`, `content_type`, `size_bytes`, `document_type`, `document_date`, `linked_record_ids` |

The export carries no file bytes and no measurements, medications, nutrition, workouts or journals. Use the portable archive for those. `POST /families/{family_id}/import` (owners and admins) reads the people, relationships and, optionally, records of this format back into a family, additively and with new ids. It does not import documents. See [`app/export/importer.py`](gh:app/export/importer.py).

## FHIR export

Written by `python -m app.cli export --format fhir` or `GET /families/{family_id}/export?fmt=fhir`, and included in every portable archive as `fhir/bundle.json`. The mapping in [`app/export/fhir.py`](gh:app/export/fhir.py) is a minimal HL7 FHIR R4 mapping, not a conformant implementation.

The result is a `Bundle` of `type: "collection"`. It holds one `Patient` per person (with `name[0].text` set to the display name) and one resource per medical record:

| `record_type` | FHIR resource | Date element |
| --- | --- | --- |
| `condition` | `Condition` | `onsetDateTime` |
| `medication` | `MedicationStatement` | `effectiveDateTime` |
| `allergy`, `intolerance` | `AllergyIntolerance` | `onsetDateTime` |
| `procedure` | `Procedure` | `performedDateTime` |
| `visit` | `Encounter` | `period` |
| `lab_result` | `Observation` | `effectiveDateTime` |
| `immunization` | `Immunization` | `occurrenceDateTime` |
| `family_history` | `FamilyMemberHistory` | `date` |
| `note` | `DocumentReference` | `context.period` |
| anything else (`incident`) | `Basic` | `created` |

Each resource has `subject` pointing at `Patient/<member id>`, the title as narrative text, and the record body as a `note`. A coded record carries its code with the system URI `http://hl7.org/fhir/sid/icd-10-cm`, `http://snomed.info/sct` or `http://loinc.org`, or a local DossierMD code-system URI. A year-only date is written as four digits, and an unknown date is left out. An approximate date and an age at onset use DossierMD extensions, which are not yet published as profiles. The bundle has no relationships, document metadata or file bytes.

## Related pages

- [Operator command line](./cli.md): `backup`, `restore`, `archive`, `import-archive` and `export`
- [Data tier reference](./data-tiers.md): which fields are plain, encrypted or private
- [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md)
