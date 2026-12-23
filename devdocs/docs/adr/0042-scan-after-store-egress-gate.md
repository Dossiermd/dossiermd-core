---
title: "ADR-0042: Files are scanned after they are stored, and every egress checks the result"
sidebar_label: "0042: Scan after store, egress gate"
sidebar_position: 42
sidebar_custom_props:
  area: "Operations and hardening"
description: Why uploaded files are stored first and scanned for malware afterwards, and why every path that serves a file checks the scan result.
---

# ADR-0042: Files are scanned after they are stored, and every egress checks the result

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Project maintainers

## Context

DossierMD accepts uploaded documents, imaging studies, and profile photos, and can check them
with ClamAV (`DM_CLAMAV_HOST`). Until October 2026 the scan ran inside the upload request: the
API streamed the file to clamd and only stored it if the verdict was clean.

That coupled every upload to the scanner:

- clamd had to be awake whenever anyone might upload. A cold clamd needs tens of seconds to
  load its signature set, while the mobile clients give a form write 20 seconds and the web
  client 30.
- A scanner outage either failed uploads or let them through unscanned.
- Large uploads, such as a DICOM study, paid the whole scan before the request returned.

Moving the scan out of the request is only safe if nothing can hand the file to anyone before
the verdict. A file leaves the server by many routes: download, preview, share links, report
links, portable archives, AI extraction, OCR and the RAG index.

## Options considered

### Keep scanning inside the request

Simple and already built. It keeps the coupling above, and rules out a scanner that sleeps when
idle.

### Scan after storing, and trust each route to check

Each egress route checks the scan state itself. Easy to start, and easy to break: one new route
that forgets the check serves an unscanned file.

### Scan after storing, with one gate that every egress must call

A file is stored with a scan state. One predicate decides whether it may leave, and tests fail
the build if a route reads stored bytes without it.

## Decision

We store first, scan in the background, and gate every egress on the stored verdict.

- An upload is encrypted and stored at once with `scan_status = pending` when a scanner is
  configured, and a worker job (`scan_file_job`) scans it. A self-hosted install with no
  scanner stores `not_scanned`, which is servable there, so it behaves as before.
- The states are `pending`, `clean`, `not_scanned` and `blocked`. A file is blocked when
  clamd finds a signature, and also when the scan hits a scanner limit or is interrupted too
  many times: the scan fails closed. A blocked file's bytes are deleted; the row stays as a tombstone, the family gets a
  notification, and the event is audited.
- [`require_servable`](gh:app/services/scan_gate.py#require_servable) is the one egress predicate. A
  signed-in caller gets `409 file_scan_pending` while a scan is pending and `410 file_blocked`
  once the file is blocked. Once a scanner is configured, a `not_scanned` file counts as
  pending: only a self-hosted install with no scanner serves it. A public share-link holder gets the route's ordinary `404`, so a link never
  reveals scan state.
- A collection (a zip of slices) never leaves while any slice is pending, so nobody receives a
  partial archive that silently dropped files. Blocked slices are left out.
- The uploading device keeps its own copy in memory and shows it labelled "Checking file…".
  The server serves no one in the meantime, including the uploader on another device.
- Files that are parsed during the request and not stored follow their own rule
  ([files read during the request](../explanation/security/files-and-scanning.md#files-read-during-the-request)).

## Consequences

- Uploads no longer wait on clamd, and a scanner outage delays availability instead of failing
  or skipping a scan. A pending file is retried until it gets a verdict.
- Every client must handle a file that exists but can't be opened yet, and the canonical scan
  copy is shared across web, Android and iOS.
- Two tests guard the gate. `EGRESS_ROUTES` in `tests/test_scan_gate.py` runs every listed
  egress route against a pending and a blocked file. `tests/test_scan_gate_callsites.py` walks
  the code for every call that reads stored bytes and requires the set to match a reviewed
  list exactly, so a new route can't skip the gate unnoticed.
- Existing files from before this change are `not_scanned`. After a scanner is configured they
  are not served until `python -m app.cli rescan --all` (or `--family <id>`) has queued and
  scanned them.
- Encrypted backups still copy pending files, because a backup must be complete.

Related: [ADR-0008](/adr/0008-one-audited-plaintext-boundary) (the worker decrypts through the
audited boundary to scan), [ADR-0047](/adr/0047-restricted-parser-runner) (parsing runs apart
from the API).

## Where it lives

- [`app/services/scan_gate.py`](gh:app/services/scan_gate.py): `is_servable`, `require_servable`, collection rules
- [`app/services/scan_state.py`](gh:app/services/scan_state.py): the initial state for a new upload
- [`app/services/file_scan.py`](gh:app/services/file_scan.py): the scan job, verdicts and tombstones
- [`app/services/malware.py`](gh:app/services/malware.py): the clamd client
- [`tests/test_scan_gate.py`](gh:tests/test_scan_gate.py), [`tests/test_scan_gate_callsites.py`](gh:tests/test_scan_gate_callsites.py)
- Client state: [`web/src/lib/fileScan.ts`](gh:web/src/lib/fileScan.ts) and its Android and iOS twins
