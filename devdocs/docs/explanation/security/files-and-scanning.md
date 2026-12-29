---
title: "Uploaded files, parsing and malware scanning"
sidebar_label: "Files and scanning"
sidebar_position: 9
description: "How DossierMD limits, identifies, stores, scans, parses and serves uploaded files, and which isolation each step relies on."
verified: "2026-11-21"
---

# Uploaded files, parsing and malware scanning

People upload lab reports, scans, discharge letters, DICOM studies and exports from other apps.
Every one of those files is untrusted input, and some will later be shown to a physician who
opens a share link. This page follows a file from the upload request to the moment it is served,
for readers assessing how a hostile file is contained.

## Limits on the way in

The API counts the bytes of a request body before any parser sees them
([`app/main.py`](gh:app/main.py), `PublicBodyCapMiddleware`). A declared `Content-Length` over the
cap is refused before the body is read; a missing, invalid or understated length does not get
around the counter, which stops reading at the cap.

| Request | Cap |
| --- | --- |
| Ordinary JSON writes | 8 MiB |
| Sign-in and other authentication bodies | 64 KiB, read within 5 seconds (operator console sign-in: 32 KiB) |
| Public link and webhook bodies | 512 KiB (the forwarded-mail webhook streams under its own cap, `DM_INBOUND_WEBHOOK_MAX_MB`, default 50 MB) |
| A registered upload route | The handler's own cap plus 1 MiB for the multipart envelope |
| One stored document | `DM_MAX_UPLOAD_MB`, default 25 MB |
| A `.zip` upload | `DM_MAX_ZIP_FILES` (200) entries and `DM_MAX_UNPACKED_MB` (100 MB) unpacked |
| A portable archive for import | `DM_MAX_ARCHIVE_MB` (default 1024 MB) per file inside it, except the list of readings, which has a limit of 10,000 readings for each MB instead; the upload and its unpacked total may be up to 12 times that. An import the app runs in the background must also fit in one stored file: 2 GiB, or 512 MiB less 1 MiB when `DM_BLOB_BACKEND=db`. The larger cap applies only while `DM_ARCHIVE_IMPORT_ENABLED` is on and only to a request with a valid access token: any other request to the import path gets the ordinary JSON cap, since the body would otherwise be written to disk before sign-in is checked |

An over-limit request gets a JSON `413` with `no-store`. A test fails if a new upload route is
added without its cap. The settings are listed in the
[configuration reference](../../reference/configuration.md).

## Identifying a file

The server never trusts the type a browser or phone claims for a file. It reads the first 65,536
bytes and requires the suffix, the claimed MIME type and the byte signature to agree with one
entry in a closed list
([`app/services/file_safety.py`](gh:app/services/file_safety.py)). The result decides two things:
how the file may be previewed (image, PDF, text, Word, RTF, email, CDA, DICOM, or not at all) and
whether it is ever sent inline or always as an attachment. Anything unrecognised is stored with its
original bytes but served as `application/octet-stream` with a `.bin` suffix, always as an
attachment. Only images, PDFs and plain text may be sent inline. HEIC photos, the iPhone default,
are the exception among images: they keep their type and a `.heic` name but are always an
attachment, because most browsers cannot draw them.

Identification is deliberately separate from approval. Knowing a file is a PDF says nothing about
whether it is safe; only the scan verdict below decides whether it may leave the server. The same
classifier is mirrored in the web, Android and iOS clients, so a file is treated the same way
wherever it is opened.

## Storage

A file is encrypted under its family's data key before it is stored, with associated data that
binds the ciphertext to its own row (see [the encryption model](encryption-model.md)). Large blobs
are compressed before encryption, since ciphertext does not compress. Where the ciphertext lives is
a setting, `DM_BLOB_BACKEND`:

- `db` (the default): in PostgreSQL, beside the row;
- `fs`: in files under `DM_BLOB_FS_ROOT`;
- `s3`: in an S3-compatible bucket.

In every case the store only ever holds ciphertext. For `fs` and `s3` the database row keeps a
storage reference in place of the file's ciphertext; its other fields, such as the file name
(plaintext) and the extracted text (encrypted), stay in the database
([`app/services/blobstore.py`](gh:app/services/blobstore.py)).

## Scan after store

Uploads are not scanned inside the request, so nobody waits on the scanner. The order is: store,
answer, then scan
([ADR-0042](/adr/0042-scan-after-store-egress-gate)).

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as Database
    participant W as Worker
    participant S as ClamAV (clamd)
    C->>A: Upload file
    A->>D: Encrypt and store, scan_status = pending
    A-->>C: 201 stored (pending)
    W->>D: Load pending row
    W->>W: Decrypt through the audited boundary (principal malware-scan)
    W->>S: Stream plaintext over INSTREAM
    S-->>W: Verdict
    alt Clean
        W->>D: scan_status = clean, hand to the parser
    else Signature found, or the scan could not finish
        W->>D: Delete bytes, text and search chunks, keep a tombstone
        W->>D: Audit and notify the family
    else Scanner unreachable
        W->>D: Leave pending, retry later
    end
```

The details matter for what the window means:

- The scanner is local. It is a ClamAV daemon reached over its INSTREAM protocol, run by the
  same operator ([`app/services/malware.py`](gh:app/services/malware.py)). No file leaves the
  deployment to be scanned. Docker Compose ships it behind the `scan` profile; scanning is on when
  `DM_CLAMAV_HOST` is set. See [Turn on malware scanning](../../how-to/self-hosting/enable-malware-scanning.md).
- A pending file exists but is never served. It sits encrypted on the server and every reader
  refuses it until a verdict arrives.
- An outage changes nothing. If clamd is down, files stay `pending`, the job retries and a
  sweep re-queues anything left behind. The pending row is itself the queue, so a lost job cannot
  lose a scan.
- A file the scanner cannot finish is blocked. When clamd reports a scan limit (a file too large
  or too deeply nested), or its reply cannot be read, the file is treated like a signature hit. A
  scan that clamd drops part-way is retried, and after five interruptions it counts as a limit.
- A blocked file becomes a tombstone. Its bytes, extracted text and search entries are deleted;
  the row keeps its name and type so the family can see what happened. The event is audited and the
  family is notified ([`app/services/file_scan.py`](gh:app/services/file_scan.py)).
- Private files are scanned too. A document marked "Keep private" is decrypted by the
  `malware-scan` worker principal, which writes a `key_unwrap` audit row. clamd returns a verdict and
  keeps nothing; nothing from a private document is parsed or indexed on that path.
- The worker has no key of its own. The upload request leaves it
  a ticket that holds the key of that one file, never the family's standard or private key, valid
  for 15 minutes ([`app/security/worker_ticket.py`](gh:app/security/worker_ticket.py)). If no
  verdict arrives in that time, the file stays `pending` until a signed-in member's read leaves a
  new ticket. Parsing afterwards runs with its own ticket, valid for at most 30 minutes
  ([the encryption model](encryption-model.md#how-a-key-reaches-the-server)).
- Without a scanner, new files are marked `not_scanned`. On a self-hosted server with no
  `DM_CLAMAV_HOST`, `not_scanned` files are served as before. A hosted deployment refuses to start
  without a scanner.
- Turning scanning on later withholds the old files. Once `DM_CLAMAV_HOST` is set, a
  `not_scanned` file is refused like a pending one until `python -m app.cli rescan --all` (or
  `--family <id>`) has queued it and the scan has passed.

### Files read during the request

Some files are read as soon as they arrive and are never kept as downloadable uploads: measurement
and health-data imports, route files, meal photos, and the zip of a portable-archive import. These
get a quick scan only ([`scan_uploads_if_warm`](gh:app/api/uploads.py#scan_uploads_if_warm)). If the scanner
accepts a connection within `DM_MALWARE_WARM_CONNECT_TIMEOUT` and finds a signature, the file is
refused and the event is audited. If the scanner is slow or unreachable, or the scan hits a limit
or does not finish, the file goes through unscanned.

This is a deliberate trade-off. None of these originals is stored for download. Measurement,
health-data and route files are parsed in the restricted runner and only the readings or the
route are kept. A meal photo is kept only as the new JPEG the runner writes. An archive's zip is kept
only as the worker's input, and every file inside it is stored `pending` and scanned on its own. On these paths the runner is the
protection, and waiting for the scanner would let an outage block an import the person is waiting
for.

## One gate on every way out

Scanning is useful only if nothing can read around it. Every path that returns stored file bytes,
or anything derived from them, goes through one predicate,
[`app/services/scan_gate.py`](gh:app/services/scan_gate.py). Only `clean` files, and `not_scanned`
files on a self-hosted server with no scanner configured, pass.

The gate covers downloads, previews, share links, text extraction and OCR, record explanations
and the portable archive. Search entries and the assistant's document sources are built only from
text extracted after the gate, so a pending or blocked file reaches neither (with one legacy
exception, listed under Limits below). A signed-in member is told the state (`409`
while pending, `410` once blocked). A public link holder gets the link's ordinary `404`, so a link
never reveals that a file is being scanned. Two tests hold the line: one lists every route that
returns file content (`EGRESS_ROUTES` in
[`tests/test_scan_gate.py`](gh:tests/test_scan_gate.py)), and one checks the call sites
([`tests/test_scan_gate_callsites.py`](gh:tests/test_scan_gate_callsites.py)). A new reader that
skips the gate fails the test suite.

Encrypted backups still carry pending ciphertext. They never decrypt, so they cannot serve it.

## Parsing in a restricted runner

Turning a PDF or a scan into text means running complex parsers on hostile input. DossierMD never
does that inside the API or worker. Document preparation (including unpacking `.zip` uploads),
text extraction and OCR, image sanitising, health-file imports and voice parsing all run in a
separate parser runner, reached over an authenticated private connection
([ADR-0047](/adr/0047-restricted-parser-runner), [`parser_runner/`](gh:parser_runner/),
[`app/services/parser_client.py`](gh:app/services/parser_client.py)).

```mermaid
flowchart LR
    API["API / worker"] -->|"authenticated request"| B["Runner broker"]
    B --> J1["Fresh container<br/>per job"]
    J1 -->|"bounded result"| B
    B -->|"framed result"| API
```

The runner broker is configured with only its image digest and an access token: no database,
key service or cloud credentials. Each job is a fresh container from a digest-verified image, with
no mount except its private `/tmp`
([`parser_runner/runtime.py`](gh:parser_runner/runtime.py)):

- no network (`--network=none`), no Linux capabilities, no privilege gain, a read-only root;
- a fixed non-root user, on an engine that must run with user-namespace remapping;
- 2 GiB of memory, 32 processes, one CPU, one 256 MiB writable `/tmp`;
- at most 120 seconds of wall time.

The conversation with the runner is a versioned binary framing with every length checked before it
is read. Extracted text is capped at 4 MiB and the whole result at 16 MiB, and only a complete,
successful result is accepted. Errors come back as fixed codes, so parser output cannot inject text
into an error message. After the job, the API rechecks the caller's session and membership before
it writes anything, because the job may have taken long enough for access to change.

Text extraction uses RapidOCR and Tesseract inside the runner, with no network
([`app/services/extract.py`](gh:app/services/extract.py)). Optional vision OCR and a language-model
second reader are AI features; [AI features and where data goes](ai-and-data-egress.md) covers
where they run.

:::warning
Document uploads and text extraction need a parser runner. `compose.selfhost.yml` starts one as
a sidecar. `DM_PARSER_RUNNER_URL` is empty by default and the development file,
`docker-compose.yml`, does not start one, so on that stack those requests are refused with a
retryable `503`. There is no in-process fallback for them: turning
`DM_PARSER_SANDBOX` off disables every runner operation. The one exception is Email in: its
message splitting and calendar-invite parsing normally run in a limited child process beside the
API and worker, and with `DM_PARSER_SANDBOX=false` they run inside that process instead.
:::

## Previews and downloads

A file's bytes are never altered, but how they are served is narrow.

- Every file response carries `Content-Security-Policy: default-src 'none'; sandbox;
  frame-ancestors 'none'`, `X-Content-Type-Options: nosniff` and `Cache-Control: no-store`. A file
  opened directly in a browser tab cannot run script or load anything.
- In the web app, PDFs are painted page by page with pdf.js, in a worker served from the app's own
  origin. Scripts, links and attachments inside the PDF do nothing.
- In the offline viewer, PDFs render in a frame with an empty `sandbox` attribute and no referrer. A
  download link is always shown below the frame, because browsers may refuse to show a PDF in a
  sandboxed frame.
- On Android and iOS, PDFs are painted page by page with the platform renderer (PdfRenderer,
  Core Graphics), so links and actions inside the PDF do nothing.
- Word and CDA documents are reduced to text and a small set of safe tags. Images and DICOM files
  are checked byte by byte before they are decoded.
- Downloads are named with the file's random UUID and an approved suffix. The original name is
  kept as a label and is not put in the `Content-Disposition` header
  ([`file_response_headers`](gh:app/services/file_safety.py#file_response_headers),
  [`app/services/output_encoding.py`](gh:app/services/output_encoding.py)).
- The measurement CSV prefixes an apostrophe to any text cell that starts with `=`, `+`, `-` or
  `@`, so a spreadsheet does not run it as a formula
  ([`output_encoding.py`](gh:app/services/output_encoding.py#csv_cell)).

Meal photos are the one upload whose bytes are rewritten: they are decoded in the runner, stripped
of EXIF (and with it any location), scaled to at most 1024 pixels and stored as a new JPEG. If the
runner is unavailable, the photo is refused rather than stored as sent. A photo uploaded as a
document is stored as sent; its metadata is removed in the runner when it leaves through a link or
the public API (see
[shared photos carry no location or device metadata](sharing-and-links.md#shared-photos-carry-no-location-or-device-metadata)).

## Forwarded email

Email forwarded into DossierMD is the widest inbound path, since anyone can send mail. It is treated
as hostile from the first byte: attachments go through the same scanner and runner, and with a
scanner configured, mail fails closed if it cannot be scanned
([ADR-0037](/adr/0037-email-in)). Setup is in
[Accept forwarded email](../../how-to/self-hosting/enable-email-in.md).

## Limits

- Scanning finds known malware. A signature scanner does not catch a new exploit for a PDF
  reader. The sandboxed previews and the restricted runner are the defence for that case.
- A downloaded file is opened by the recipient's own software. The safe file name and type do
  not remove scripts or actions from a PDF opened in an external reader.
- Without a scanner, nothing vouches for a file. On a self-hosted server with no
  `DM_CLAMAV_HOST`, files are served unscanned.
- Member photos are stored as uploaded, not re-encoded like meal photos.
- A legacy file put back into `pending` by `python -m app.cli rescan` keeps its earlier
  extracted text and search entries live until its verdict, because it was parsed before scanning
  existed. Its bytes are refused like any pending file.
