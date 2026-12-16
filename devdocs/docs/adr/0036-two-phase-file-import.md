---
title: "ADR-0036: File imports are previewed, then committed"
sidebar_label: "0036: Two-phase file import"
sidebar_position: 36
sidebar_custom_props:
  area: "Health data"
description: Why file imports are parsed into a preview first and only written to the record when the person commits them.
---

# ADR-0036: File imports are previewed, then committed

- **Status:** Accepted
- **Date:** 2026-09-08
- **Deciders:** Project maintainers

## Context

People bring years of readings from elsewhere: a generic CSV, an Apple Health or Google Fit
export, LibreView or Dexcom Clarity downloads, Fitbit or Garmin Connect files. Seven parsers
turn those files into measurements.

Originally an import was one irreversible request. The person chose a file and a format,
and the first thing they learned about the outcome was the outcome. A wrong format, a file
from the wrong person, or a unit misread by a parser went straight into the record. The
counts the old endpoint returned were also misleading: it reported skipped messages rather
than skipped rows, applied its row cap before deduplication, and could not see readings that
had been packed into compacted chunks, so re-importing a file could double a compacted
series ([ADR-0026](/adr/0026-measurement-compaction)).

A change on 2026-09-08 rebuilt the Import data page around a preview and a commit,
with a stored history of runs.

## Options considered

### Keep one-shot import, and add an undo

The person still learns the result after the fact, and undoing a bulk write across raw rows,
chunks and rollups is harder than not writing it.

### Parse in the browser and show a preview there

No staged data on the server. Each parser would need a client copy on web, Android and iOS,
and the deduplication check needs the server's view of existing readings anyway.

### Parse and stage on the server, then commit on confirmation

The server parses, deduplicates against what is already stored, and keeps the staged
readings encrypted until the person confirms.

## Decision

We split file import into two phases, recorded on an `ImportRun` row.

- **Preview.** `POST …/measurements/import/preview` parses the file, deduplicates against the
  person's existing readings (raw rows and compacted chunks), and stages the result on a run
  with status `pending`. It writes no measurements. The response shows what a commit would
  do: new readings, duplicates, unreadable rows, readings over the per-commit cap, rejected
  implausible values, and per-series value ranges.
- **Commit.** `POST …/measurements/import/{run_id}/commit` writes the staged readings, marks
  the run `completed` and records the provenance source. A run that fails during the commit
  write is marked `failed`, and the copy says the save didn't finish, not that the file
  couldn't be read.
- **No discard endpoint.** Closing the page is the discard. A pending run expires after 24
  hours and a daily job deletes it.
- **Encryption.** The staged samples and the error list are Tier-1, encrypted under the
  family key and bound to `import_run:<id>`. Error messages count as health data because
  parsers quote raw cell values in them. The staged payload is cleared on commit so the
  readings aren't kept twice. Only metadata (person, parser, filename, status, counts) is
  plaintext, so the history list can be shown without opening the crypto boundary. No
  aggregate of the values is ever stored in the clear.
- **One count vocabulary.** `rows`, `staged` (on a preview) or `created` (on a completed run),
  `duplicates`, `skipped`, `truncated` and `rejected_count` mean the same thing in the API,
  the database and every client. A completed run satisfies
  `rows == created + duplicates + rejected_count`.

The one-shot `POST …/measurements/import` stays published for older app versions. No
current client calls it.

## Consequences

- People see what an import will do before anything changes, and the history shows what
  each past import wrote.
- Imports are idempotent across raw and compacted data. The cost is that deduplication reads
  and decrypts every existing reading in the import's time window, which is more work than
  the old query.
- Staged data sits on the server, encrypted, for up to a day.
- The count names are shared copy on three clients and the server. Changing one is a twin
  change ([ADR-0017](/adr/0017-shared-logic-twins)).
- File import sits behind its own integration flag, and a disabled gate answers 404.
- Large exports are still bounded by the upload size limit and a parse cap. Large Apple
  Health exports are better synced from the phone than uploaded.
- **Revisit if** imports grow beyond what one staged payload can hold. Streaming parse and
  commit would then be needed.

## Where it lives

- [app/models/import_run.py](gh:app/models/import_run.py): `ImportRun` and its tiering
- [app/services/measurement_import.py](gh:app/services/measurement_import.py): staging,
  deduplication, commit and the reaper
- [app/api/measurement.py](gh:app/api/measurement.py): the preview, commit and `import-runs`
  routes
- [web/src/components/ImportPreviewCard.tsx](gh:web/src/components/ImportPreviewCard.tsx):
  the web preview, twinned in `ui/ImportRuns.kt` and `UI/ImportRuns.swift`
- [tests/test_import_runs.py](gh:tests/test_import_runs.py) and
  [tests/test_health_import.py](gh:tests/test_health_import.py)
