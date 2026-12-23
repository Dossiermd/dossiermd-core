---
title: "ADR-0013: Backup and export are first-class"
sidebar_label: "0013: Backup and export"
sidebar_position: 13
sidebar_custom_props:
  area: "Backup, export and erasure"
description: "Why a readable export and an encrypted backup are two separate guarantees that every change must keep working."
---

# ADR-0013: Backup and export are first-class

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

A medical record is kept for decades. Over that time the software, the server and possibly the
provider will change, and the data has to survive all of it. Encryption makes this harder:
data encrypted under a deployment's master key ([ADR-0004](/adr/0004-per-family-envelope-encryption))
is lost if that key is lost, and data a user cannot get out in a readable form is data they
do not own.

In many products, backup and export are added late, cover some of the data, and break when the
schema changes. The first commit made them a binding design principle: "The user owns their data — backup and export are first-class. Not
afterthoughts, not premium features." It shipped with `app/export/` (JSON and FHIR export, and
a portable archive), `app/backup/` (an encrypted, restorable archive), CLI commands for both
and a design note that opens: "Two distinct, first-class guarantees. Don't
conflate them."

## Options considered

### Rely on database backups

Operators already back up PostgreSQL. A database dump restores a whole installation, but not
one family. It is useless without the same master key, and it gives the user nothing they can
read.

### Export only

A readable export (JSON, FHIR) serves portability. It is decrypted, so it is not safe to leave
on a cloud drive, and restoring it means re-importing rather than recovering exactly.

### Two separate guarantees, both kept working (chosen)

A readable **export** for leaving and printing, and an encrypted **backup** for disaster
recovery and migration, each owned by its own module and each kept complete as the schema
grows.

## Decision

We provide two guarantees and treat breaking either as a release blocker:

- **Export** gives the user a readable, decrypted copy on demand: JSON, FHIR, and the portable
  archive (a zip with the data as JSON and a self-contained offline viewer,
  [ADR-0033](/adr/0033-offline-viewer-in-every-archive)). It is built through the crypto
  boundary, every export is audited, and it includes the user's private (Tier-2) items, because
  it is the user taking their own data.
- **Backup** is a still-encrypted archive. It copies ciphertext as stored, never opens the
  crypto boundary to build it, and carries the family's recovery-wrapped key, so it restores on
  a fresh instance with a different master key using the recovery phrase
  ([ADR-0010](/adr/0010-recovery-phrase-for-backups)).

The design principles state the rule: "Every release must keep both working end-to-end. A
migration that can't be backed up and restored is not done."

## Consequences

- **Coverage is enforced by tests, not memory.** Two drift tests walk every SQLAlchemy model
  with a `family_id` column. Each one must either be in the backup's table list or in
  `BACKUP_EXCLUDED_TABLES` with a reason, and either in the archive's `ARCHIVE_TABLES` or in
  `ARCHIVE_EXCLUDED_TABLES` with a reason. A new domain cannot silently fall out of disaster
  recovery or out of the user's copy. The archive test was added on 2026-07-30.
- **Every feature costs backup and export work.** A new patient-facing domain must ride the
  backup and the archive, and be rendered by the offline viewer or excluded with a written
  reason, in the same change.
- **The formats are versioned and old ones still restore.** Backups moved to a streamed zip
  format on 2026-07-06; the original JSON format is still accepted for restore
  ([ADR-0022](/adr/0022-zip-backup-format-v2)).
- **Leaving is a supported path.** The archive is also the transport when a person moves out
  of a family and keeps a copy ([ADR-0024](/adr/0024-leaving-a-family-with-a-copy)), so a domain
  missing from it would be data loss, not an incomplete download.
- **Downloads ask for recent proof.** Interactive bulk downloads from the apps require a fresh
  re-authentication receipt, valid for 300 seconds. The operator CLI uses the core paths
  directly.
- **Restoring is an operator task.** Users can download both kinds of file, but restoring an
  encrypted backup needs an instance operator and the matching recovery phrase.
- **Revisit if** a domain grows too large to include in a single archive. The answer would be a
  new streamed member or shard in the same format, not dropping the domain.

## Where it lives

- [`app/export/`](gh:app/export/): JSON and FHIR export (`exporter.py`, `fhir.py`) and the
  portable archive (`portable.py`, with `ARCHIVE_TABLES`)
- [`app/backup/archive.py`](gh:app/backup/archive.py#BACKUP_EXCLUDED_TABLES): `BACKUP_EXCLUDED_TABLES`, backup
  build and restore
- [`app/api/data.py`](gh:app/api/data.py#export_data): the export, backup and archive
  endpoints
- [`app/cli.py`](gh:app/cli.py): `export`, `backup`, `restore`, `archive` and
  `import-archive`
- [`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py#test_every_family_scoped_model_is_backed_up_or_explicitly_excluded): the two
  coverage drift tests
- [Backup, archive and export formats](../reference/file-formats.md)
