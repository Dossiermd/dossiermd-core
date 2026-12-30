---
title: "ADR-0092: A backup's rows and files are members of the zip"
sidebar_label: "0092: Backup rows and files as members"
sidebar_position: 92
sidebar_custom_props:
  area: "Backup, export and erasure"
description: "Why the encrypted family backup keeps each table's rows in a file of its own and photos and routes beside the documents, so that building and restoring it needs little memory for a family of any size."
---

# ADR-0092: A backup's rows and files are members of the zip

- **Status:** Accepted
- **Date:** 2026-12-30
- **Deciders:** Project maintainers

## Context

[ADR-0022](/adr/0022-zip-backup-format-v2) put documents in the backup zip as files of their own
and left everything else in one JSON document, `manifest.json`: every table's rows, with profile
photos, meal photos and GPS routes as base64 inside them. The builder, the restore runner and the
restore each held that document whole, so it had a limit of 64 MiB.

About 110,000 readings, or 250 meal photos, reach that limit. From then on every backup of the
family failed, and the message did not say why. ADR-0022 expected this and named per-table members
as the next step.

## Options considered

### Raise the limit

One number changes. But the document is decoded whole, and the decoded rows need many times its
size in memory. The restore runner has a fixed memory limit, and a larger family would reach the
new number too.

### Split the manifest into numbered parts

Each part stays under the limit. But a part has no meaning of its own, photos stay base64 inside
rows, and every reader needs rules for where one part ends and the next begins.

### One file of rows per table, and every stored file as a member (chosen)

A row is the largest thing anybody holds in memory. Photos and routes use the path that documents
already had.

## Decision

The format is `dossiermd.backup.v4`, and restore reads only that
([ADR-0081](/adr/0081-restore-reads-current-formats-only)).

- `manifest.json` holds the family, its recovery-wrapped keys and the row count of every table. It
  may be 1 MiB.
- `tables/<table name>.jsonl` holds a table's rows, one JSON object on each line. A row may be
  64 MiB, and a backup 5,000,000 rows.
- `<table name>/<row id>.bin` holds the ciphertext of a document, profile photo, meal photo or GPS
  route. The row names it in `content_path`.
- The builder puts every row through the check that a restore makes, as it writes it.
- The restore runner reads the zip and checks the form of each row. It does not check how rows
  refer to each other: that needs an index of the whole family. The restore command does that,
  with the ids in a temporary file instead of in memory. This replaces the statement in
  [ADR-0072](/adr/0072-compose-restore-runner) that the runner checks that the records form a
  consistent graph.
- A backup over a limit is refused before a file is written, and the apps and the command line say
  that the family has too much data.

## Consequences

- Memory no longer grows with the family, for a backup, the runner or a restore. The 10 GiB limit
  on the decoded total is now the one that a family meets first.
- A restore reads its input twice from the disk: once to check it and once to write it. Nothing is
  written to the database before the whole file has passed.
- The restore runner may work for 30 minutes instead of 10, because it reads more.
- Backups in the earlier format can't be restored. ADR-0081 asked for this choice to be recorded:
  before version 1.0 nobody keeps real records in one, and a second reader would be more code that
  handles untrusted files. After an upgrade, make a new backup.
- A table added later needs no new format. A backup made before it counts as having no rows of it.
- A hostile file can make the restore command check more cross-row facts than before, but only
  after the runner has accepted the form of every row, and within the limits above.

## Where it lives

- [`app/backup/archive.py`](gh:app/backup/archive.py#preflight_backup): what the builder writes
- [`app/backup/limits.py`](gh:app/backup/limits.py): the format name and the limits
- [`app/backup/inventory.py`](gh:app/backup/inventory.py): the zip and row readers that the runner
  uses
- [`app/backup/validation.py`](gh:app/backup/validation.py#BackupAdmission): the check across rows
- [`tests/test_backup_large_family.py`](gh:tests/test_backup_large_family.py): a family over the
  old limit, and one with 300 meal photos
- [Backup, archive and export formats](../reference/file-formats.md)
