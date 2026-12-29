---
title: "Background jobs and the worker"
sidebar_label: "Background jobs"
sidebar_position: 3
description: "What the arq worker runs, how work gets to it safely, and how jobs avoid stepping on each other."
---

# Background jobs and the worker

Some work cannot happen inside a request: parsing a document, scanning a file, building an
export, syncing a wearable, rolling reminders forward. DossierMD runs that work in a separate
process, the **worker**. This page explains how work reaches the worker, what it runs, and the
rules that keep jobs correct when they fail, repeat or run at the same time.

## One code base, two processes

The worker is the same image as the API, started with a different command:

```bash
arq app.worker.main.WorkerSettings
```

[`WorkerSettings`](gh:app/worker/main.py#WorkerSettings) in `app/worker/main.py` lists two kinds of
function: **queued jobs**, which the API enqueues on demand, and **cron jobs**, which the worker
runs on a schedule. Both come from one Redis-backed arq queue.

Three things about the worker process matter:

- **Its own database pool.** The compose file sets `DM_DB_ROLE=worker` and a smaller pool
  (`DM_DB_POOL_SIZE=5`, `DM_DB_MAX_OVERFLOW=5`), so a heavy sweep cannot take the connections the
  API needs.
- **Its own key-service token.** The compose file gives the worker the value of
  `DM_KMS_WORKER_TOKEN` as its key-service token, different from the API's, so the key service
  can tell the API and the worker apart ([sidecars](sidecars.md#kms-the-key-service)).
  The key service gives the keys that open job tickets to that token only,
  so background work on encrypted content needs it
  ([below](#jobs-and-family-keys)).
- **The same start-up checks.** `on_startup` runs the production settings check and installs the
  process-launch guard, as the API does. Before it takes any ordinary job, it finishes any
  erasure replay that a restore left unfinished, and it refuses to start if it cannot. So no job
  runs against data that should already be gone
  ([backups, restore and erasure](../security/backup-and-erasure-safeguards.md)).

## How work reaches the worker

Work that follows from a write goes through the dispatch seam in
[`app/tasks.py`](gh:app/tasks.py), which ties the job to a committed transaction. A few routes
enqueue directly: an operator's catalogue import in the console and wake-ups for durable rows
that are already committed.

```mermaid
sequenceDiagram
  participant H as Request handler
  participant D as Dispatcher
  participant P as PostgreSQL
  participant R as Redis
  participant W as worker
  H->>D: parse_document, scan_file, run_export...
  D->>P: Stage the intent, or insert a durable job row
  H->>P: commit_and_run_followups commits
  D->>R: Enqueue the arq job after the commit
  R-->>W: Job delivered
  W->>P: Claim the work and run it in a fresh session
```

1. The handler calls a `TaskDispatcher` method such as `parse_document`, `scan_file`,
   `propagate` or `run_export`.
2. The dispatcher stages that intent on the session. For work that must not be lost, it also
   inserts a durable row in the same transaction.
3. `commit_and_run_followups` commits. Only then are the staged intents handed on. A rollback
   discards them, so a job never runs for a write that did not happen.
4. `ArqDispatcher` enqueues the arq job. If Redis is unreachable in development,
   `InlineDispatcher` runs the same work in a fresh session in the API process instead.

## Jobs and family keys

The server stores no family key, so the worker cannot open a family on its own
([the encryption model](../security/encryption-model.md#how-a-key-reaches-the-server)). Three
rules follow.

- **A job queued by a request carries a ticket.** The request that queues a reindex, a parse, a
  record explanation, a share refresh, a hereditary propagation or an export seals the family
  keys the job needs to a key only the worker can open. A ticket lasts at most 30 minutes and
  opens at most three times. It holds the standard key only; an export ticket may also hold the
  key for private items. A change of a family's keys uses two tickets, one for the keys in use
  and one for the new ones. Both hold every key and open once. A malware scan gets a narrower
  ticket: the key of the one file, for 15 minutes
  ([`app/security/worker_ticket.py`](gh:app/security/worker_ticket.py)).
  A finished job marks its ticket as used in Redis. If Redis does not answer at that moment, the
  job still counts as finished and does not run again: the worker process that ran it refuses the
  ticket, and any other is held to the same open count and expiry.
- **A job without a usable ticket does not read the family.** It ends without a result. For a
  reindex, a share refresh, a propagation, a parse or a record explanation the worker logs a line
  containing `job skipped: family keys unavailable`, with the job kind and the family id. A
  retry cannot help, because the same ticket will not open later; a later request from a member
  leaves a new one. No scheduled job reads content, because none has a ticket. A question to the
  assistant therefore
  [indexes the records added or edited since the last one](gh:app/rag/indexer.py#refresh_records)
  itself, with the keys it carries, before it is answered. It takes the newest first, for at most 64
  records or 4 seconds, and queues a reindex with a ticket for the rest. Old device
  readings are packed and chart buckets rebuilt by chart reads, with
  [the keys of that read](../design/measurements.md#compaction-packing-old-device-history).
- **Jobs that only add data need no key.** A connector sync and the Email in pipeline encrypt
  what they bring in to the family's public key. The worker cannot read it back. The next request
  that carries a key folds those batches into ordinary rows.

## Durable rows, not durable messages

For the work that matters most, the arq job is only a **wake-up call**. The truth is a row in
PostgreSQL, written in the same transaction as the change that caused it. If Redis loses the job,
a sweep finds the row and enqueues it again. Export jobs are the exception: their sweep
enqueues nothing. It ends a job whose process has stopped or that the queue lost, and the person starts it again. A key change works the same way, because the new recovery phrase is
on the owner's screen and a second run could not show it again.

| Work | Durable record | Wake-up job | Backstop sweep |
| --- | --- | --- | --- |
| Document parsing, OCR and record explanations | `ai_jobs` row | `ai_queue_wake` | `ai_queue_sweep`, every 5 minutes |
| Malware scanning | the file's `scan_status = pending` | `scan_file_job` | `scan_sweep`, every 2 minutes |
| Exports, backups and archive imports | `export_jobs` row | `build_export_job` | `end_stale_exports_job`, every 5 minutes: a running job that has given no sign of life for 15 minutes fails, as does one still waiting after 25 hours, when no queue can hold it, and an import's uploaded file is deleted |
| A change of a family's keys | `family_key_changes` row | `change_family_keys` | `sweep_key_changes_job`, every minute: an attempt nobody is working on fails and the family keeps its old keys, and recovery holds that carry the old keys are purged if that did not work at once |
| Erasure | `erasure_requests` row | `erasure_wake` | `erasure_sweep`, every minute |
| Deleting the stored file of a deleted or replaced row, or of an upload that was never saved | `blob_deletes` row | none | `blob_delete_sweep`, every minute |
| Security emails to account holders | `email_outbox` row: a kind and an address, never a code, a link or a text | none | `send_queued_emails`, every 15 seconds |

The AI queue in [`app/services/ai_queue.py`](gh:app/services/ai_queue.py) claims rows with
`FOR UPDATE SKIP LOCKED`, ordered by priority and age, so several workers can drain it without
taking the same job twice. One row exists per document content version, so two uploads of the
same change never queue duplicate parses.

The scan flow in [`app/services/file_scan.py`](gh:app/services/file_scan.py) shows how a durable
status drives a life cycle. An upload is stored and answered at once; the scan happens after.

```mermaid
stateDiagram-v2
  [*] --> pending: file stored
  pending --> clean: no signature found
  pending --> blocked: signature or scan limit
  pending --> not_scanned: no scanner configured
  pending --> pending: scanner unreachable, retry
  clean --> [*]
  blocked --> [*]
  not_scanned --> pending: rescan after a scanner is added
```

A blocked file becomes a tombstone: its bytes, extracted text and search chunks are deleted, and
the family gets a notification. Every route that serves file bytes checks this status first
([files and scanning](../security/files-and-scanning.md),
[ADR-0042](/adr/0042-scan-after-store-egress-gate)).

## What runs in the background

### Queued jobs

| Job | What it does |
| --- | --- |
| `reindex_family_job` | Rebuilds one family's encrypted search chunks for the assistant |
| `propagate_record_job` | Shares a new hereditary record with connected relatives' families |
| `refresh_record_shares_job` | Re-encrypts the existing shares of a record after it is edited |
| `ai_queue_wake` | Drains the durable AI queue: document text extraction, OCR and record explanations |
| `scan_file_job` | Scans one stored file with ClamAV |
| `build_export_job` | Builds a backup or portable archive, or imports one |
| `change_family_keys` | Re-encrypts one family under new keys that an owner's device made. While it runs, requests for that family get `503` with a `Retry-After` header |
| `sync_one_integration` | Pulls new data from one wearable or CGM connection |
| `erasure_wake` | Runs due erasure requests and their side effects |
| `bulk_food_import_job`, `bulk_code_import_job`, `bulk_supplement_import_job` | Load reference catalogues |

### Scheduled jobs

The cron list is long; these are the groups. Times are UTC.

- **Every 15 seconds:** the queued security emails.
- **Every minute:** erasure sweeps, key-change sweeps, security notices, release of password-reset holds, the audit
  sink flush (when configured), the account-takeover rules, expiry of live-update tickets,
  Email in IMAP polling (when configured), worker metrics, and the security-operations tick
  (when `DM_SECOPS_ENABLED` is on).
- **Every few minutes:** `tick_reminders` (every 5 minutes) rolls recurring events forward and
  creates due notifications; `integrations_sync` (every 15 minutes) fans out one
  `sync_one_integration` per connection that is due; the AI queue and scan sweeps.
- **Hourly:** `prune_sessions_job` (at :27) deletes sign-in sessions 30 days after they end, and spent authenticator codes.
- **Nightly, 02:00 to 05:45:** an optional encrypted backup to object storage (only when it is
  configured) at 02:00, `purge_search_index` at 03:00, which drops search chunks of items that
  have become private, catalogue updates, weather (when enabled), the prune jobs that
  expire old audit rows, finished exports, idempotency keys, unfiled mail and abandoned meal
  photos, and `retention_sweep` (04:50), which applies the table of retention rules to the rest,
  such as email codes, unsaved import previews and revoked devices.
- **Daily nudges:** teen record-handover reminders and caregiver adherence-drop alerts, at 05:10
  and 05:20. Refill alerts have no job: they are raised when a member opens the list of
  medications or supplements ([ADR-0088](/adr/0088-refill-alerts-raised-on-a-read)).
- **Digests and reports:** scheduled report emails at 06:30 (and an hourly pass that finishes a
  send that a stopped worker left without an outcome), the caregiver digest on Mondays and
  the weekly "what changed" digest on Sundays, each opt-in per family.

Each scheduled job checks its own switch and does nothing when its feature is off, so the list
is safe to run on any install. The full schedule is the `cron_jobs` list in
[`app/worker/main.py`](gh:app/worker/main.py).

## Rules that keep jobs correct

### Every job may run twice

arq retries failed jobs, Redis can redeliver, and a sweep can re-enqueue a row whose job is
still running. So every job checks the current state before it acts, and finishing twice has the
same result as finishing once. A scan of a file that is no longer `pending` does nothing. A
parse checks that the document's content version is still the one it was queued for.

### Coalescing by job ID

Jobs that should never run twice at once are enqueued with a fixed arq job ID, such as
`reindex:<family>`, `scan:<kind>:<id>` and `intsync:<id>`. A second enqueue while the first is
pending joins it instead of adding another. Those jobs set `keep_result=0`, so a finished run
does not block the next enqueue.

### One family at a time where ciphertext is rewritten

Jobs that rewrite a family's ciphertext must not interleave. A chunk packed under a key that
a key change is retiring, with its source rows already deleted, could not be read again. So a
change of a family's keys, measurement compaction and chunk rewrites all take the same per-family PostgreSQL
advisory lock ([`app/security/locks.py`](gh:app/security/locks.py)), in exclusive mode. Ordinary
reads take it in shared mode. Compaction uses the non-blocking form and skips a family that is
busy. A key change can take minutes, so other work on that family is refused at once
meanwhile instead of waiting.

A few whole-instance jobs hold a session-level advisory lock for their whole run. For example,
the nightly backup capture and a key change exclude each other, because a key change moves stored
files to new references.

### One family's failure is not everyone's

The nightly sweeps loop over families and open a fresh session for each one. A failure in one
family (a decryption error, the AI sidecar being down, a busy key service) is logged and the
sweep moves on. The next run tries that family again.

### Locks are never held across slow work

A job takes the crypto lock for the shortest write it can. Recovery-key derivation, malware
scanning, parsing and embedding run outside the lock, and the job re-checks state in a fresh
transaction before it writes the result.

### Long jobs have room

The worker's job timeout is 12 hours, because a bulk food catalogue import can stream a
multi-gigabyte dump. Export builds have a bounded number of tries (`EXPORT_BUILD_TRIES`), and the
scan job allows many tries with back-off because a scanner outage is usually temporary.

## Observability

Every job is wrapped by `instrument`, which counts runs, failures and duration per job name. The
worker writes these to the database every minute (`capture_worker_metrics`), and the operator
console's observability page charts them beside the API's own metrics
([the operator console](operator-console.md)). With `DM_METRICS_TOKEN` set, the worker also serves
the main figures of every process to
[Prometheus](../../how-to/self-hosting/monitor-your-install.md#prometheus-metrics) on a port of its
own.
