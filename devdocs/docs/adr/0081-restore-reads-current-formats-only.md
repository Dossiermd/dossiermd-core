---
title: "ADR-0081: Restore and import read only the current file formats"
sidebar_label: "0081: Current file formats only"
sidebar_position: 81
sidebar_custom_props:
  area: "Backup, export and erasure"
description: "Why restore and archive import refuse the formats that only builds before the first public release wrote."
---

# ADR-0081: Restore and import read only the current file formats

- **Status:** Accepted (restoring `dossiermd.backup.v2` superseded by [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

Restore read two backup containers: the ZIP it writes, and the single JSON document (format v1)
that [ADR-0022](/adr/0022-zip-backup-format-v2) replaced. Archive import read schema versions 1 to
6, while export writes 6. Every public release writes only the ZIP and schema 6. The older files
came from builds before the first public release, and nobody keeps real records in them.

Reading them had a cost. The JSON backup needed its own bounded reader, its own shape rules in the
validator, a second path through the restore runner and frozen test files. Older archives lacked
the marker that says private sources of an event were accounted for, so the import carried a second
privacy rule for them. All of this code reads untrusted files.

## Options considered

### Keep reading every older format

No file is ever refused for its age. Each new field then needs a rule for files without it, in code
where a mistake can show private data or damage a restored family.

### Convert old files with a separate tool

The server gets simpler, but the old readers still have to be maintained, for files that nobody has.

### Read only the formats a public release has written (chosen)

An older file is refused before anything is written. The readers have one shape to check.

## Decision

- `restore` accepts `dossiermd.backup.v2` and `dossiermd.backup.v3`, both ZIP files. Anything else,
  a v1 JSON backup included, is refused as an invalid backup.
- Archive import accepts `dossiermd.archive.v2` with schema version 6 and the
  `event_source_privacy` marker that every such archive carries. Anything else is refused as an
  unsupported archive.

This replaces the "v1 still restores" part of ADR-0022. The rest of that record stands.

## Consequences

- A v1 backup, or an archive from a build before the first public release, can no longer be loaded.
  The archive can still be read: it is a ZIP of plain files with its own viewer.
- Files written by version 0.2.0 already use these formats, so this record refuses none of them. It
  does not promise that a 0.2.0 encrypted backup restores: one that holds measurements carries
  columns that [ADR-0077](/adr/0077-canonical-values-are-derived-on-read) removed, and is refused.
- Optional fields stay optional: a current file that lacks a newer column still loads.
- **Files that people keep need a reader.** The next change to either format must decide, in its own
  record, how files from earlier public releases are read. Dropping one without that is no longer an
  option once people rely on their backups.

## Where it lives

- [`app/backup/archive.py`](gh:app/backup/archive.py): `ARCHIVE_FORMAT_V3`, build and
  restore
- [`app/backup/validation.py`](gh:app/backup/validation.py): validation before restore
- [`app/export/portable.py`](gh:app/export/portable.py): `SCHEMA_VERSION` and the import checks
- [`tests/test_portable.py`](gh:tests/test_portable.py): an unsupported archive is refused before
  any write
- [Backup, archive and export formats](../reference/file-formats.md)
