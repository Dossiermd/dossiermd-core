---
title: "Backups, restore and erasure"
sidebar_label: "Backups and erasure"
sidebar_position: 4
description: "How DossierMD backups stay encrypted, what the recovery phrase can restore, how restore avoids bringing back erased data, and how erasure, retention and leaving a family work."
---

# Backups, restore and erasure

Backup and erasure pull in opposite directions. A backup exists so data survives; erasure exists so data stops existing. This page explains how DossierMD keeps backups encrypted and portable, what the recovery phrase can and cannot do, how a restore avoids bringing erased data back, and how erasure, retention and leaving a family work. The procedures are in [Back up and restore](../../how-to/self-hosting/back-up-and-restore.md); the file layouts are in [Backup, archive and export formats](../../reference/file-formats.md).

## Four kinds of copy

| Copy | Encrypted? | Opens with | Restores into | Main use |
| --- | --- | --- | --- | --- |
| Encrypted family backup | medical content yes, as stored; operational fields no | the family's recovery phrase | any DossierMD server | moving or recovering one family |
| Portable archive | no, unless a passphrase is set | nothing, or the archive passphrase | merged into a family by import | reading your data offline, leaving |
| Readable export (JSON or FHIR) | no | nothing | not restorable | handing records to another system |
| Installation backup | yes, sealed to an offline key | the custody private key | an empty database | disaster recovery of a whole server |

[ADR-0013](/adr/0013-backup-and-export-are-first-class) records why every change must keep backup and export working.

## The encrypted family backup

A family backup is a ZIP (format version 2, [ADR-0022](/adr/0022-zip-backup-format-v2)) with a `manifest.json` holding the family's rows and one member per stored file. The code is [`app/backup/archive.py`](gh:app/backup/archive.py).

**Its medical content is ciphertext.** Every encrypted field and every stored file is copied out exactly as stored: AES-256-GCM under the family DEK. The plaintext Tier 0 columns are copied too (see below). Building a backup never opens the crypto boundary, so it decrypts nothing and writes no `key_unwrap` row. A legacy family's backup made as a background job is the exception once it is built: the finished file waits for download encrypted under the family key, so storing it and downloading it each open that key and write a row.

**The DEK travels recovery-wrapped.** The manifest includes the family's recovery salt and the DEK as wrapped by the recovery key ([manifest key block](gh:app/backup/archive.py#preflight_backup:ARCHIVE_FORMAT_V2)). It does not include the master-key wrap. A family in the zero-standing-key custody mode (created under `DM_TNO_MODE=enforce`) writes format version 3 instead: the recovery wrap holds both its standard and private keys, and the manifest adds the family's public vault keys ([the v3 key block](gh:app/backup/archive.py#preflight_backup:ARCHIVE_FORMAT_V3)). A backup therefore does not depend on the server it came from: any DossierMD server can restore it, given the phrase. Without the phrase, the backup's encrypted content is inert.

**Tier 0 is plaintext inside it.** Rows are dumped column by column, so plaintext columns (people's names, record types and dates, file names) are readable in the manifest. Treat a backup file as sensitive even though its medical content is encrypted.

**Some tables are deliberately left out** ([`BACKUP_EXCLUDED_TABLES`](gh:app/backup/archive.py#BACKUP_EXCLUDED_TABLES)): logins, memberships, sessions and other authentication state; personal access tokens and assistant-connector grants; capability links, invitations and emergency-access grants; sharing policies; report templates and schedules; audit logs; notifications; search chunks and measurement rollups, which are rebuilt; assistant threads; export and AI jobs; Email-in staging. An extension adds its own tables to the list. A coverage test ([`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py)) fails when a new table with a `family_id` column is neither backed up nor excluded with a reason.

In the apps, the backup download needs the owner or admin role and a recent re-authentication. On the server, `python -m app.cli backup --family <id> --out <file>` writes one. There is no restore in the apps: restore is an operator CLI command, and it runs the untrusted file in a separate restore-runner container (see [Back up and restore](../../how-to/self-hosting/back-up-and-restore.md)).

## The recovery phrase

When a family is created, a 24-word phrase is generated, a key is derived from it with Argon2id, the family key is wrapped with that key and the phrase is shown once. A zero-standing-key family's phrase is made on the device at sign-up from a 64-word list (144 bits of entropy), and the wrap covers both the standard and the private key (Argon2id time cost 2, 19 MiB, parallelism 1). A legacy family's phrase, and any reissued phrase, is a BIP39 mnemonic (256 bits) that the server makes. Only the salt and the wrapped DEK are stored. The phrase itself is never stored in any reversible form, but the server does see it when it makes one, when someone checks a legacy family's phrase in the app, and when someone restores a backup with it. **Check your recovery phrase** opens a zero-standing-key family's recovery wrap on the device, so that phrase is never sent ([`app/security/recovery.py`](gh:app/security/recovery.py), [ADR-0010](/adr/0010-recovery-phrase-for-backups)).

What the phrase can do:

- **Restore that family's backups** on any server, including one with a different master key. For a legacy family the restore unwraps the DEK with the phrase and wraps it again under the new server's master key ([`rewrap_from_recovery`](gh:app/security/boundary.py#rewrap_from_recovery)). A version 3 backup is restored as a zero-standing-key family with no master-key wrap: only the recovery wrap and the public keys are written.
- **Recover an account.** For a legacy family, an owner who has lost both their password and access to their email can reset the password with the phrase; it must unwrap a family DEK, and the server must record that this login holds the current phrase as an owner. Under `DM_TNO_MODE=enforce` that route is refused; the phrase instead supplies the family keys to a reset started from the mailed link. Details are in [Authentication, sessions and account recovery](authentication-and-sessions.md).

What it cannot do:

- It belongs to one family. It opens nothing else.
- It does not survive a DEK rotation for live data. `rotate-dek` issues a new phrase and the old one no longer opens the family's current key. A zero-standing-key family cannot be rotated, so its phrase keeps opening its data.
- Reissuing it does not reach into backups already taken. Each backup carries the recovery wrap that was current when it was made, so an older backup still opens with the phrase of its time.

A master-key rotation does not touch the recovery wraps, so phrases keep working across it.

:::danger
Anyone who has a family backup and its recovery phrase can read everything in that backup. Store them apart. If a phrase may have been seen by someone who should not have it, reissue it in Settings, and if they could also have had a backup or a copy of the database, rotate the family's DEK. A zero-standing-key family has no rotation yet, so reissuing the phrase is the only step available, and it does not protect a backup or database copy already taken.
:::

## Restore safeguards

A restore writes a whole family's rows from a file that came from outside the server, so it is checked at several points. The restore path ([`apply_validated_backup`](gh:app/backup/archive.py#apply_validated_backup)) applies these checks.

1. **The file is validated before any key work.** The backup is inventoried with size limits before anything is inflated ([`app/backup/inventory.py`](gh:app/backup/inventory.py)), and the row graph is admitted against an explicit column and foreign-key policy ([`app/backup/validation.py`](gh:app/backup/validation.py)). The policy rejects tables it does not admit (logins, operator rows), fields that would claim installation authority, rows owned by another family, duplicate ids and fields it does not classify. Before writing, the restore also refuses ids, a family or a family key that already exist on the destination.
2. **An erased family is refused.** Before writing, the restore checks the server's erasure records and the off-database erasure ledger, and refuses a family that was erased, with no override ([`assert_not_erased`](gh:app/services/erasure/guard.py#assert_not_erased)). If the ledger cannot be verified, the restore fails closed.
3. **Ids are preserved.** Field ciphertext is bound to its row id through the associated data, so the restore keeps every id. Most ciphertext is written back as stored and decrypts under the recovered DEK. The restore then opens the family's crypto boundary once (an audited `key_unwrap`) to validate and re-encrypt measurement values and neutralise private reminder titles.
4. **The key is re-wrapped and audited.** For a legacy family, the recovered DEK is wrapped under the destination's master key and a `key_rewrap_recovery` audit row is written ([`rewrap_from_recovery`](gh:app/security/boundary.py#rewrap_from_recovery)). The restored family gets the destination's default seat and storage limits, not limits from the file. A restored key has no recorded recovery holder, so phrase-based account recovery stays off until an owner reissues the phrase.
5. **Integration credentials are not restored.** New backups omit them; legacy ones are discarded without decryption. Restored cloud connections are disabled, with an empty credential bundle, until someone reconnects them.
6. **Erasures are replayed before the server serves again.** A restore records a pending replay in the same transaction as the restored rows. Until the erasure engine has replayed the current ledger and verification passes, ordinary requests answer `503 restore_replay_pending`. At startup the worker first tries to finish pending replays itself, and refuses to start if any remain incomplete ([`app/services/erasure/restore.py`](gh:app/services/erasure/restore.py)). This fence needs PostgreSQL.

After restoring a **raw database** (a `pg_dump`, a point-in-time recovery or a disk snapshot) rather than a family backup, run `python -m app.cli reapply-erasures --restored-database` with traffic stopped. A marker inside the restored database cannot prove the snapshot was replayed, so this command fences and replays every restored family.

:::warning
Do not restore the erasure-ledger volume, or the `erasure-ledger/` and `erasure-ledger-index/` prefixes in the file store, together with the database. The ledger is what tells an older database what it must erase again.
:::

## The portable archive and the readable export

The **portable archive** ([`app/export/portable.py`](gh:app/export/portable.py)) is decrypted on purpose. It is a browsable ZIP with the family's data, raw files and an offline viewer ([ADR-0033](/adr/0033-offline-viewer-in-every-archive)), meant to outlive DossierMD itself. It is a copy of record, so private items are included and keep their flag. Journals are limited to those the person exporting may read. Building one goes through the audited boundary.

An archive can be wrapped in a passphrase container: Argon2id with the same profile as the recovery phrase, then AES-256-GCM in 1 MiB frames, each frame authenticated with its index and a final-frame flag so truncation or reordering is detected ([`app/export/archive_crypto.py`](gh:app/export/archive_crypto.py)). The passphrase is separate from the recovery phrase and cannot be recovered.

Importing an archive is an additive merge into an existing family, re-encrypting everything under that family's key. The HTTP import endpoints are off by default (`DM_ARCHIVE_IMPORT_ENABLED=false`); the CLI `import-archive` command is always available to the operator. When an import runs as a background job, the server removes any passphrase layer first and stores the uploaded archive encrypted under the family's key, in the database or the file store, until the import finishes ([`request_import`](gh:app/api/data.py#request_import)).

The **readable export** ([`app/export/exporter.py`](gh:app/export/exporter.py)) produces JSON or a FHIR bundle of the family's records, people, relationships and document metadata. It includes private records: the JSON export marks them `excluded_from_processing: true`, and the FHIR bundle carries them with no marker.

Any member of the family, including a `viewer`, can download the readable export and the portable archive directly, after a recent re-authentication. A larger archive can be built as a background job instead (member role or above). The finished archive then waits on the server, in the database or the file store, for 24 hours unless an owner or admin deletes it sooner. It is stored encrypted under the family's key, like an uploaded document, and decrypted only when it is downloaded ([`app/services/export_jobs.py`](gh:app/services/export_jobs.py)); the download itself is readable. Only the person who requested it can download it. A daily job prunes expired ones, and a person erasure expires the family's open archive jobs at once. Erasing the family destroys the key a waiting file needs. Rotating the family's key makes the file unavailable at once, and the daily job then deletes it.

Both are plaintext once downloaded. DossierMD cannot protect, track or erase a copy after it leaves the server.

## The installation backup

An operator can turn on a nightly backup of the whole installation: a database dump and every stored file, written to an S3-compatible bucket (settings `DM_REGIONAL_BACKUP_*`, see [Configuration settings](../../reference/configuration.md)). Each object is encrypted under its own random key, and each of those keys is sealed with RSA-OAEP-SHA256 to a custody public key of at least 3072 bits whose private half is kept offline ([`app/backup/regional_crypto.py`](gh:app/backup/regional_crypto.py)). The worker that writes the backup cannot read it. The dump contains the family keys only in their wrapped forms, so a restored installation still needs its master key. The same job deletes sets older than `DM_BACKUP_MAX_DAYS` (35 days by default), but never the newest verified set ([`expire`](gh:app/backup/regional.py#expire)). `python -m app.cli regional-restore` restores a set into an empty database and replays the erasure ledger as part of the restore.

## Erasure

Family, person and login erasure share one engine in [`app/services/erasure/`](gh:app/services/erasure/) ([ADR-0039](/adr/0039-asynchronous-erasure-engine)). An erasure request answers **202: accepted, not finished.** It has two halves.

### The synchronous cut

The request commits a cut that removes access at once ([`app/services/erasure/cut.py`](gh:app/services/erasure/cut.py)):

- **A family erasure** deletes the family's `family_keys` row, which destroys both wrapped copies of the DEK. From that commit on, the family's remaining ciphertext in the live database cannot be decrypted through the server. In a zero-standing-key family the keys were never on the server; a member's device that still holds them could open what is left, given a copy of it, until the sweep deletes it. Its plaintext Tier 0 columns, such as names and dates, stay readable to the operator until the sweep deletes them. The cut also removes memberships and every capability link, deletes the family's cloud connections and their stored credentials, and marks the family pending. An active member left with no other family gets a fresh personal one so they are never locked out ([`cut_family`](gh:app/services/erasure/cut.py#cut_family)).
- **A person erasure** inside a shared family does **not** destroy the family's key, because the rest of the family still uses it. At once, the person disappears from member lists, requests addressed to them answer 404, their cloud connections are deleted, new report releases about them are refused, and share links to their reports and documents are revoked ([`cut_person`](gh:app/services/erasure/cut.py#cut_person)). Family-wide lists and detail reads of their rows are not filtered while the request waits; their rows are deleted when the sweep reaches them.
- **A login erasure** (closing an account) deactivates the login, increments its token version, revokes its personal access tokens and devices, erases families only that login used, and applies the person's choices for shared families. The login row itself is deleted after its child requests finish.

Side effects that leave the database (deleting stored files, cancelling a subscription, sending a notice, writing the ledger mirror) are queued as durable rows in the same transaction as the change that causes them, so a crash cannot lose them. Stored-file deletions are queued by the sweep, in the transaction that deletes the file's row, so a file uploaded during the cut is not missed.

### The worker sweep

A worker job runs every minute, claims due requests and deletes the remaining rows and files table by table, committing its progress after each one. A request whose worker has stopped for ten minutes is given to another worker (a worker that still runs but finishes no table gets an hour more), and the first one can then no longer write to it. The life cycle of a request is shown below ([`run_due_erasures`](gh:app/services/erasure/engine.py#run_due_erasures)).

```mermaid
stateDiagram-v2
  [*] --> accepted: cut committed
  accepted --> running: worker claims it
  running --> completed: sweep finished
  running --> accepted: waiting for child requests
  running --> retrying: a step failed
  retrying --> running: backoff elapsed
  running --> stuck: twelfth failure
  stuck --> retrying: operator retries
  running --> running: stale claim reclaimed
  completed --> [*]
```

In words: a failed attempt waits with exponential backoff, starting at one minute and doubling to a cap of 60 minutes ([`backoff`](gh:app/services/erasure/outbox.py#backoff)). After 12 failures in a row that deleted nothing, the request is `stuck` and visible to operators, who can retry it from the operator console after a step-up check. A claim whose heartbeat is more than 10 minutes old is taken over by another worker. Queued side effects follow the same backoff and stop after 12 failures. Errors are stored as the exception class and a fixed message, at most 200 characters, never with names, emails or health content.

### The permanent record and the ledger

`erasure_requests` is both the work queue and the permanent record. It holds ids, timestamps, the person's choice and row counts, and nothing that identifies a person by name or email ([`app/models/erasure.py`](gh:app/models/erasure.py)). It is never pruned and it is excluded from family backups and archives.

Each accepted request is also written to an **off-database ledger**: one JSON object per request under `erasure-ledger/` in the file store or ledger volume, plus an append-only index whose pages are chained by SHA-256 ([`app/services/erasure/ledger.py`](gh:app/services/erasure/ledger.py), [`ledger_index.py`](gh:app/services/erasure/ledger_index.py)). The ledger exists for one reason: a database restored from before an erasure must learn what to erase again. Restore checks it, and `reapply-erasures` replays it.

### What erasure cannot reach

- **Copies outside the server.** Downloaded archives and exports, emails already sent, report pages someone saved, and records another family already received.
- **Phones that are offline.** The Android and iOS apps wipe a family's offline data when a successful check of the account's memberships shows the family is gone; a phone that stays offline learns of the erasure only when it reconnects.
- **Backups taken before the erasure.** An encrypted family backup made earlier still opens with the phrase of its time; restore refuses the erased family, but the file exists until it is deleted. The installation backup job expires its own sets after `DM_BACKUP_MAX_DAYS` (35 days), except the newest verified set, which it always keeps. Family backups that people downloaded, and any other copies the operator makes, are outside the application, so whoever holds them must expire them.
- **The ledger write window.** The ledger mirror is written after the cut commits and retried until it succeeds. A database backup taken in that window, restored before the mirror lands, would not know about the erasure.
- **The audit trail.** Audit rows name actors by id and record the IP address and client of the request. These outlive a deleted login until the audit retention window expires.

## Retention

Two daily jobs bound how long personal data outside the family scope is kept.

- **[`app/services/retention.py`](gh:app/services/retention.py)** is the registry of rules for personal data that does not belong to a family. Its daily job, at 04:50, deletes or scrubs data such as revoked devices (after 30 days), and expired password-reset links; other scheduled jobs prune sessions and one-use links under the same registry. A drift test fails if a new table holding personal data has no rule.
- **[`app/services/audit_retention.py`](gh:app/services/audit_retention.py)** prunes the audit log by class: routine read-path rows (including `key_unwrap`) after 90 days, standard rows after 365 days and security rows after 730 days by default. Self-hosters can change the windows with `DM_AUDIT_RETENTION_DAYS_ROUTINE`, `DM_AUDIT_RETENTION_DAYS` and `DM_AUDIT_RETENTION_DAYS_SECURITY`, or with the `audit_retention` instance setting, which takes precedence over them; a window of zero keeps rows indefinitely. When the off-database copy below is on, a row it has not yet taken can outlive its window by up to 90 days.

An optional off-database copy of the audit log writes batches to object storage with S3 Object Lock in compliance mode, so rows that have left cannot be rewritten by someone who later gains database access ([`app/services/audit_sink.py`](gh:app/services/audit_sink.py)).

## Leaving a family

A person in a shared family can leave, or close their account, without the owner's agreement, and choose what stays behind. The four choices are stored as `stays` on the person's erasure request ([`STAYS_VALUES`](gh:app/models/erasure.py#STAYS_VALUES)):

| Value | In the app | What the family keeps |
| --- | --- | --- |
| `everything` | Everything stays with the family | all of the person's records |
| `placeholder_hereditary` | My name and hereditary conditions stay | the basic profile and records marked hereditary, without their documents, so family history keeps working |
| `placeholder` | Only my name stays | the person's basic profile: name, photo, relationship label, sex, birth year, whether they have died, and relationships; the exact birth date, date of death and blood type are cleared |
| `nothing` | Nothing stays — remove me completely | nothing |

**Move-out** ([`app/services/moveout.py`](gh:app/services/moveout.py), [ADR-0024](/adr/0024-leaving-a-family-with-a-copy)) is the other way to leave, for a person who wants to take their records with them. It builds a portable archive of only that person's data, creates a new personal family for their login, imports the archive there re-encrypted under the new family's key, and detaches the login from the old family last. It can also propose a connection back to the old family, which that family must accept before it takes effect. All of it runs in one transaction, so a failure never leaves the person in two families or in none. Move-out carries the person's own journal. The old family then keeps one of three things: a full copy of everything, a basic profile only (name, photo and relationships), or the basic profile and conditions marked hereditary. **Graduation** uses the same path for a person who never had a login, such as a child who grows up and is invited to take over their own record.

Leaving does not rotate the old family's DEK. In a legacy family a person who left never held the DEK itself (it does not leave the server), but if they held the recovery phrase and could have had a backup, the remaining owner should reissue the phrase or rotate the DEK. In a zero-standing-key family the person's devices held the family keys, and there is no rotation yet, so whatever ciphertext they can still obtain stays readable to them. See [Rotate a family's data key](../../how-to/self-hosting/rotate-a-family-key.md).

## Where it lives

- [`app/backup/`](gh:app/backup/): the encrypted family backup, its validation and the installation backup
- [`app/export/`](gh:app/export/): the portable archive, its passphrase container and the readable export
- [`app/services/erasure/`](gh:app/services/erasure/): cuts, sweep, outbox, ledger and the restore fence
- [`app/services/retention.py`](gh:app/services/retention.py), [`app/services/audit_retention.py`](gh:app/services/audit_retention.py): retention
- [`app/services/moveout.py`](gh:app/services/moveout.py): move-out and graduation
- Tests: [`tests/test_backup_restore.py`](gh:tests/test_backup_restore.py), [`tests/test_backup_validation.py`](gh:tests/test_backup_validation.py), [`tests/test_erasure_engine.py`](gh:tests/test_erasure_engine.py), [`tests/test_erasure_ledger.py`](gh:tests/test_erasure_ledger.py)
