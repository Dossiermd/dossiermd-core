---
title: "ADR-0022: Backups are a versioned zip archive (v2)"
sidebar_label: "0022: Zip backup format v2"
sidebar_position: 22
sidebar_custom_props:
  area: "Backup, export and erasure"
description: "Why encrypted backups moved from one JSON document to a streamed, versioned zip archive."
---

# ADR-0022: Backups are a versioned zip archive (v2)

- **Status:** Accepted (restoring v1 superseded by [ADR-0081](/adr/0081-restore-reads-current-formats-only), v2 by [ADR-0089](/adr/0089-members-devices-hold-every-key), and the layout by [ADR-0092](/adr/0092-backup-rows-and-files-in-members))
- **Date:** 2026-07-06
- **Deciders:** Project maintainers

## Context

The encrypted backup ([ADR-0013](/adr/0013-backup-and-export-are-first-class)) started as
**format v1**: a single JSON document with every table's rows and every field, including
document files, base64-encoded inline. It carried ciphertext only and the recovery-wrapped
data key ([ADR-0010](/adr/0010-recovery-phrase-for-backups)), which made it safe and portable.

Two problems appeared as data grew:

- **Memory.** Building or restoring a v1 backup meant holding the whole JSON document in
  memory, documents included. A family with years of scans and PDFs could not be backed up or
  restored on a modest server. Base64 also inflates binary data by a third.
- **Coverage.** v1 listed its tables by hand, and health domains added after it were missing
  from disaster recovery.

The scaling change of 2026-07-06 replaced the format.

## Options considered

### Keep v1 and stream the JSON

A streaming JSON writer would cut memory on build, but documents would still be base64 strings
inside one document, and restore would still need a streaming parser for a format that is
awkward to stream.

### A database-level dump per family

`pg_dump` cannot filter to one family's rows across every table, produces a format tied to
PostgreSQL versions, and would expose the database's internal shape as the backup contract.

### A zip with a manifest and one member per file (chosen)

A zip archive is streamable on write, supports random access on read, is readable with
standard tools, and lets large binary objects sit as their own members without base64.

## Decision

Backups are written as **format v2** (`dossiermd.backup.v2`), a zip archive:

- **`manifest.json`** holds the format marker, the family, the **recovery-wrapped DEK** and its
  salt, and every covered table's rows: Tier-0 columns as stored, small ciphertext fields as
  base64.
- **`documents/<id>.bin`** holds each document's raw ciphertext as its own member, written one
  row at a time.
- **Coverage is generic.** Covered tables are dumped column by column from the model, so new
  columns are written without extra code. Restore admits fields through an explicit
  per-column policy, so a new column or foreign key needs a policy review, which a drift test
  enforces. Every family-scoped model is either in the backup or named in
  `BACKUP_EXCLUDED_TABLES` with a reason (share links, notifications, the audit log,
  memberships and derived caches such as RAG chunks are excluded).
- **Ids are preserved.** Field ciphertext is bound to its record id through the associated
  data ([ADR-0007](/adr/0007-aes-gcm-with-context-binding)), so restore keeps every original
  id.
- **v1 still restores.** `restore` reads a v2 zip or a legacy v1 JSON file.

The archive is built to spooled temporary files rather than in memory, and on PostgreSQL the
builder reads under one `REPEATABLE READ` snapshot so a concurrent writer cannot tear it across
tables.

## Consequences

- **Size is no longer bounded by memory.** Large document collections back up and restore on
  ordinary hardware.
- **A new domain cannot silently drop out.** The coverage test in
  `tests/test_scaling_backup.py` fails when a family-scoped model is neither covered nor
  excluded. The same rule was added to the readable archive.
- **The format is a long-term contract.** Backups are kept for years, so v2 readers must keep
  accepting older v2 files as the schema evolves, and v1 support cannot be dropped casually.
  Encrypted backups are still version-fragile: a backup must be restored by a compatible
  release. The test suite carries a corpus of backup fixtures to catch compatibility breaks.
- **Restore validates before it decrypts.** Restore checks the complete row graph before it
  derives the recovery key, so a malformed or tampered archive is refused before any key work.
- **Ciphertext is copied, never opened, when building.** The builder does not open the crypto
  boundary. Restore does, once, after reconstructing the key.
- **Measurement chunks are primary data.** Once compaction packs old readings into chunks
  ([ADR-0026](/adr/0026-measurement-compaction)), those chunks are the only copy, and the
  backup carries them with their ids.
- **Revisit if** a single family's data outgrows one archive. The manifest could be split into
  per-table members in a v3 without changing the model.

## Where it lives

- [`app/backup/archive.py`](gh:app/backup/archive.py): build and restore
- [`app/backup/archive.py`](gh:app/backup/archive.py#BACKUP_EXCLUDED_TABLES): `BACKUP_EXCLUDED_TABLES`
- [`app/backup/validation.py`](gh:app/backup/validation.py): validation before restore
- [`app/cli.py`](gh:app/cli.py): `backup --out` and `restore --in … --recovery-code`
- [`tests/test_scaling_backup.py`](gh:tests/test_scaling_backup.py#test_backup_zip_round_trip): the round
  trip and the coverage test
- [`tests/test_backup_compatibility.py`](gh:tests/test_backup_compatibility.py): compatibility
  across format versions
- [Backup, archive and export formats](../reference/file-formats.md)
