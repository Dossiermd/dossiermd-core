# Architecture: email in (forwarded mail → Inbox)

Forward-to-ingest: each login gets a private address; forwarded mail waits in an encrypted
**Inbox** until that login **files** it. Operator guide: `devdocs/docs/how-to/self-hosting/enable-email-in.md`.

- **Operator health** (`GET /admin/observability/email-in`, `health.py`): the console's Email in
  page. Counts, times and fixed codes only (`InboundHealthOut`), instance-wide: never an address,
  a family or content. Drops leave no row, so `note_drops` counts them best-effort in Redis (one
  hash per UTC hour, a week kept); a new drop reason must join `InboundDropReason` and the page's
  labels, or it is ignored. Attachments of private mail are never counted.
- **Processor policy and consent**: `policy.py` resolves explicit deployment residency
  and nonsecret processor/route/retention/wording metadata; `gate.py` is the single metadata
  admission service for setup, address display, receive, enqueue and worker re-entry/finalization.
  Missing/inconsistent policy is unavailable. Enable/rotate submit explicit acceptance of both
  version and fingerprint; the user-serialized transaction binds the nullable receipt to its
  exact address/owner/route. A mismatched digest (even with a reused version) redacts old addresses before unwrap
  and stops work. Late denial persists non-running `policy_paused`; recovery does not auto-resume
  it. Owned Inbox reads, normal filing/discard and sender revoke survive receiving-off.
  Addresses/receipts/staging remain excluded from family backup/archive/viewer; filed records
  still travel. Hosted settings render attested metadata; self-hosts provide their own policy.
  Provider-side retirement remains separate owner evidence: a local drop is not proof that the
  inbound mail provider stopped receiving. Keep the existing bounded audit writer and the
  prepare → lock → revalidate protocol on encrypted writes.
- **Models** (`app/models/inbound_mail.py`):
  - **`InboundAddress`** (per login; one enabled row per user). Holds the SHA-256 `token_hash` for
    lookup and `token_wrapped`, a KMS-wrapped display copy with AAD `inbound_address:<id>` (a NUL-padded 32-byte ASCII frame, validated on unwrap; the TOTP
    precedent; `rewrap-master` → `rewrap_all_inbound_tokens`).
  - **`TrustedSender`** (per login). `origin` is `own`, which needs a hashed single-use 24 h
    confirmation link, or `accepted`, from the Inbox's "Always accept from this sender". The
    login's own email with `email_verified_at` set is `own` but confirmed at once, no link
    (not `trusted_email`, which vouches for every address when verification is off).
  - **`InboundMessage`** (per family, owned by one login).
    - Tier-0: status, trust, counts, `expires_at`, `dedup_hash`.
    - Tier-1: the raw email (`raw_ciphertext`, or `raw_storage_backend`/`raw_storage_ref` — the
      `MealPhoto` pattern, because the `db` blob backend can't `put`) and `summary_ciphertext`.
      Both use AAD `inbound:<id>` and are registered in `ENCRYPTED_MODELS`, so a key change
      covers them.
    - Excluded from backup and the portable archive: it is transient staging, and filed items
      ride the archive as documents.
  - `CalendarEvent` gains `document_id` and `external_uid_hash`, and `DocumentType` gains `email`.
- **Receiving**: one core, `app/services/inbound_mail/receive.py` `receive_message(raw, recipients,
  via)`, which does the size cap → token hash lookup → dedup → rate limits → encrypt → AI-queue
  job. Three thin entry points feed it:
  - the inbound mail provider's webhook (`app/api/inbound_webhook.py`, basic auth + an optional IP allowlist, its own body
    cap outside `PublicBodyCapMiddleware`'s 512 KiB);
  - the IMAP poller (`adapters/imap.py`, worker cron every minute);
  - `python -m app.cli ingest-mail`.

  The webhook, IMAP recipient reader and `parse_recipient` share one bounded parser.
  Malformed or empty recipient entries are skipped; the webhook returns the same 200 drop
  response when none are usable. An IMAP recipient-header parse failure is a permanent
  per-message drop, handled by the configured cleanup mode; a completed successful poll
  resets the backoff failure counter. A drop never bounces and never reveals whether an
  address exists.
  Settings reports an address as off when its owner can no longer write the bound family,
  without mutating on GET. "Turn on" retires that binding and mints a fresh address in a
  writable family, selected by earliest membership, using the same `owner_accepts` eligibility
  predicate as receive.
- **Processing** (`process.py`, AI-queue kind `inbound_mail`, `Principal.worker("inbound-mail")`):
  1. A sandboxed structural walk runs first (`include_data=False`): headers and part metadata
     only, no body decoding/conversion or forward-block inspection. The complete decoded subject
     is checked for `#private` before display truncation. An undecodable subject is private by
     default, even if no `#private` marker could be recovered; the split frame requires a boolean
     `subject_undecodable` field. `trust.py` then verifies full-body DKIM
     with `d=` equal to, parent of, or child of the `From` domain, plus a confirmed sender.
     Sibling subdomains and signatures with `l=` cannot grant trust; at most five signatures
     and 15 DNS lookups are considered. No provider verdict is used. Unknown/unverified mail
     becomes `held`; private mail becomes ready after trust/acceptance. Both stop before extraction/OCR/AI.
  2. `mime_split.py` runs in its own sandbox child (`app/services/mail_split_worker.py`, listed in
     `_WORKERS` of `tests/test_security_hardening.py`). It unwraps forwards and drops logos,
     pixels, S/MIME signatures and vCards. The stdlib-only `type_policy.py` runs FIRST in
     `_classify`, in both structural/full modes: active extensions/types, executable magic,
     effective sanitised/download/Windows filenames and ZIP directory names incl. `vbaProject.bin`
     → `blocked_type`. The shared canonical filename helper lives in `type_policy.py` and remains
     re-exported by `mime_split.py`: display/storage/policy decode RFC 2047 only with ≤10 `=?`
     openers, otherwise treating the name literally. Policy computes canonical C once,
     judges S, download(S), decode2047(S) and decode2047(download(S)) at each step, with
     Windows trailing dot/space variants. The stdlib-only `_download_filename` copy of
     documents.py's `safe_header_filename` is pinned by its shared-vector drift test.
     Follow cleaned decodings to a fixpoint within 200 characters and 201 steps for
     idempotent rechecks; failure to reach a fixpoint fails closed.
     C with >10 remaining openers → `blocked_type` without decoding. Each decoded member's
     effective names are computed once; filename processing stays bounded.
     The ZIP checks share stdlib-only `resolve_zip`,
     a signature sweep over every `PK\x01\x02` central and `PK\x03\x04` local header
     anywhere in the bytes, advancing one byte per hit. Incomplete fixed headers
     are skipped; a complete fixed header whose name overruns yields `blocked_container`.
     Overrunning extra areas are inspected on their available bytes. Judge raw names
     as both UTF-8 and cp437 regardless of flags;
     judge every Unicode Path extra (`0x7075`) as UTF-8 regardless of CRC.
     Executable effective names/`vbaProject.bin` → `blocked_type`. Embedded web documents
     (`html`, `htm`, `xhtml`, `shtml`, `mht`, `mhtml`, `svg`, `svgz`) are allowed in archives,
     including Office SVG images; HTA remains executable. Loose files and unpacked members
     retain the full active-type policy before storage. Otherwise >131,070 hits
     or >16 MiB of fixed/name/extra bytes → `blocked_container` before further decoding.
     There is no end-record, count, offset, reader-selection or directory-consistency
     gate. Corrupt/ambiguous archives with clean names stay kept within these bounds. Prefixed/polyglot
     files and stored-inner ZIP headers are swept too; no member opening, decompression
     or recursive archive parsing. Clinical/Office/ZIP64 archives with clean names stay
     kept. Every unwalked `.eml`/`message/rfc822` container,
     opaque subtree and whole-raw fallback gets a names/types walk (≤10 levels, ≤100 parts, ≤4 KiB
     decoded per early attachment magic probe). Every nested leaf gets the WHOLE
     `attachment_drop_reason` policy on complete bytes within `SCAN_MAX_FILE_BYTES`, including
     PE targets beyond the prefix and a complete ZIP header sweep; oversized/undecodable/over-cap
     leaves fail validation. Raw headers are bounded BEFORE structured parsing (64 KiB per message
     block, 32 KiB per folded field, 128 semicolons on Content-Type/Content-Disposition only as a
     conservative MIME-parameter count). This admits 100 References IDs, 40 Received hops,
     multiple DKIM signatures and RFC 2231 filename continuations.
     A blocked nested part, parse failure or exceeded bound → `blocked_container`;
     validated clean deep forwards remain kept.
  3. Non-private kept attachments pass `get_email_in_scanner()` (`scanner.scan` directly —
     `scan_uploads` is HTTP-shaped). Private attachments are scanned at preview and filing.
     With ClamAV configured, Email in always fails closed regardless of the global upload policy.
     `ScannerUnavailable` retries the job; `ScanInconclusive` drops only that part as `unscanned`
     (no extraction/ICS parsing/preview/filing, `infected=false`). Both return the existing
     scanner-unavailable 503 at preview/filing; private inconclusive parts prevent filing.
     A clamd reply must be exactly one complete `stream: OK` or `stream: <signature> FOUND`;
     malformed/multiple/trailing/over-buffer replies and `Heuristics.Limits.Exceeded*` signatures
     are inconclusive, never malware detections. `EmailInScanner` verifies daemon limits
     off-loop before vouching: a gzip of
     `SCAN_MAX_FILE_BYTES + 1 MiB` zeros must get a complete `Heuristics.Limits.Exceeded.* FOUND`.
     Construct the gzip once per process under a thread lock, off-loop. Coordination locks
     are per running loop/daemon address; the verdict cache remains process-wide.
     Per-daemon process cache: verified 3600 s, unverified/unavailable retries no more often
     than 60 s; an unverified daemon makes all scans `ScanInconclusive` with an ERROR naming
     the shipped-override/recreate fix. Canary connect/timeout → `ScannerUnavailable`, never
     verified. Direct uploads have no canary. It consumes central-hit uncompressed sizes
     only when a local-header hit with a byte-identical name exists in the same bytes.
     The name hash set and central-size list stay inside the sweep's existing caps;
     all names are still judged on uncorroborated hits. The guard runs off-loop:
     any corroborated size >`SCAN_MAX_FILE_BYTES` (50 MiB)
     or sum >`SCAN_MAX_TOTAL_BYTES` (100 MiB) is inconclusive. Resolve uncompressed-size
     sentinels from ZIP64 extras; missing values count as over. Local headers supply
     names only. No readable archive/end record is needed for this guard.
     The size constants are pinned to both clamd overrides by a deployment test.
     Filing scans outer ZIPs before unpacking. All `_prepare` ZIP parse/decrypt/decompress
     work runs via `asyncio.to_thread` with unchanged byte/count caps; DB work stays on-loop.
     Split, preparation/rechecks and outer/prepared-file scans run unlocked under one
     aggregate 120 s deadline; expiry → 503 `malware_scanner_unavailable` with nothing stored.
     Per-scan timeout is unchanged. Filing rechecks all prepared/decrypted files and unpacked
     members via `asyncio.to_thread`
     before storage. Unchanged message containers pass `split_isolated`; transformed
     containers (unpacked or decrypted)
     are refused as unvalidated, never MIME-parsed on the API event loop. No scanner means
     no declared-size guard. Outlook `.msg`, compressed/encrypted nested payloads,
     local-only and uncorroborated central size declarations and lying sizes rely on
     ClamAV; plaintext local names are covered by the sweep.
     No host → no-op. `InboundAddressOut.attachments_scanned` reports `bool(clamav_host)` on
     every response; this is configuration, not health. Direct uploads keep `get_scanner()`.
     Scanner/extractor names are opaque, extension-preserving processing names, never display names.
  4. `person_match.py` suggests a person deterministically: name, date of birth and labels, never
     AI. The default is the owner's own person. The worker can't read the names of a family that
     holds its own keys, so there only a date of birth suggests someone else.
  5. `ics.py` and `appointments.py` propose events (`POST /extract-appointments` on the sidecar,
     same gate as the LLM second read).
     Without an account timezone, AI proposal times remain as written with `tz=None`.
     A UTC (`Z`) ICS `DTSTART` uses the outer forward's `Date` offset when available and
     carries `tz=None`; without a usable outer date it stays UTC. A recognised explicit
     `TZID` keeps its resolved zone, while a floating time remains unzoned.
     The appointment prompt treats `<email>`-delimited content as untrusted data, ignores embedded
     instructions/role claims, and neutralises delimiter sequences; reference date/timezone stay
     outside the block. Before the proposal cap, text proposals with the same
     date/time as an ICS proposal are dropped (including all-day); the ICS UID/provenance wins.
     Proposals match existing events by UID hash, else by date
     and title/location overlap; both paths are scoped to the suggested person and ±60 days.
     An invite with an `RRULE` and no `RECURRENCE-ID` cancels the whole series (`cancel_series`).
     Its date is the first visit's, so it matches the open visit by UID on any date and shows
     that visit's date. When no visit is left to cancel, nothing is matched. A series
     typed in by hand has no UID: it matches on the email's date only when a word agrees too.
     `RECURRENCE-ID` names one visit of a series (`visit_on`, kept like the UID hash and never
     sent to a client). When that visit was cancelled, its new date is a rebooked visit: it is
     proposed as new, and the open visit is offered as the one to update.
     An invite that is in the email twice (inline and as a file) is one proposal.
     Matching reads appointments, so it happens when the owner opens the item, never in the
     worker (`load_matched_summary`); filing changes only the `event_id` the request names.
  6. The regex lab extractor counts hint values only.
  7. Encrypt the summary; finalisation re-locks/re-reads the item and its job claim so it cannot
     resurrect discarded, expired or account-closed mail.
- **Inbox API** (`app/api/inbox.py`, `inbox_filing.py`, member role or higher):
  Authenticated owned history and normal filing/discard stay available while receiving is off;
  accept/retry work still requires the current processor/consent gate. Both seal a fresh copy of
  the email to the worker, which reads it as it reads a new delivery and never gets a family key.
  - Only the **owning login** sees an item, never family admins, until it is filed.
  - `POST …/file` has three phases: (1) family → item locks, validate/load/decrypt raw,
    commit read audits to release locks; (2) split, scan and prepare unlocked under the
    aggregate 120 s deadline; (3) re-take family → item locks, refresh the key and revalidate
    the complete item state and DEK generation. A changed/missing item or key returns 409
    with nothing filed. Every write cipher opens inside phase 3; locks last through commit.
    One final transaction under `FOR UPDATE` files the email (a minimal text/plain
    `email-<date>.eml`, never the subject — filenames are Tier-0) and each kept attachment as
    SEPARATE documents, each with its chosen type and no collection (since 2026-10-15;
    `InboxFileResult.collection_id` is always null), plus the event add/update/cancel.
    A private filing rejects any proposal add/update with 422
    "A private item can't add or change appointments." before filing writes; all-skipped
    proposals allow private document filing.
    A cancel goes through `resolve_event`, as in the calendar, so a repeating appointment goes on
    with its next visit. It applies only to the visit on the email's date: `match_events` proposes
    no other visit of a series, and filing one is a 409 (`OTHER_VISIT`) with nothing filed.
    When the email cancels the series, `cancel_series` cancels the open visit, books no next one
    and cancels the coming visits with the same UID that were added one by one, except on
    a day the same email names by itself. An open visit
    whose day has passed may have taken place, so it only stops repeating and stays to be marked.
    `cancel` still cancels only the visit shown.
    A filing with two different changes for the same event is a 422 (`TWO_CHANGES`), and
    cancelling one that is no longer scheduled is a 409 (`ALREADY_MARKED`).
  - **Records**:
    - Contract: `InboxFileRequest` gains `new_appointments`, `claims`, `expenses` and `medications`
      (≤ `MAX_FILED_RECORDS` = 10 each), whose entries nest the canonical create/update schemas (a
      claim/expense links its file with `file` = `"email"`, a filed part's `part_id` or null, never
      `document_id`), and `InboxFileResult` echoes `claim_ids`/`expense_ids`/`supplement_ids`.
    - Ordering: every record write is a phase-3 filing artifact. Update targets (the filing
      person's, or a family-wide claim/expense, in the path family; else a per-kind 409) are locked
      `FOR NO KEY UPDATE` before any write — the lock PostgreSQL's own UPDATE takes, so edits and
      deletes wait but an FK check (a dose log, a new expense naming the claim) doesn't, which with
      `FOR UPDATE` deadlocked against the family lock `ensure_storage` takes later; medications (`create_supplement`/`update_supplement`, which can
      still refuse 422/409) are written BEFORE documents are stored, so a refusal orphans no blob;
      claims/expenses (`create_claim`/`create_expense`, or the `update_claim`/`update_expense`
      services the PATCH routes now share) are written after, because they need the document ids.
      A payload's `policy_id`/`claim_id` reference is read `FOR KEY SHARE` (`family_policy`/
      `family_claim` with `locked=True`) and held until commit, so a concurrent DELETE waits instead
      of turning the write into an FK 500 after blobs are stored; an update re-sending its target's
      current reference takes no lock, because `update_claim`/`update_expense` write the row in ONE
      UPDATE and PostgreSQL skips the FK check of an unchanged key on it (a row's second UPDATE in
      one transaction re-checks every key, so keep their Tier-0 assignments after the cipher block,
      whose key read would autoflush them). Phase 3 unwraps the family key ONCE, after the
      reference checks and before its first write, and passes that cipher down (`store_documents`,
      `create_event`, the claim/expense/medication services take an optional `cipher` and use
      `family_cipher_scope(..., cipher=…)`), so no KMS call can fail after a blob is stored.
    - Updates: each `update` is the client's `changedFields(record, body)` — only
      the fields the person changed, explicit null for a clear — so the server applies a true
      partial PATCH; an update that sets nothing and links no file is still 422 "Nothing to change"
      (clients hold File on it).
    - Gates: the route stays gated by `email_in` alone; filing re-checks `insurance` for
      claims/expenses and `medications` for medications with the `require_flag` evaluator
      (`is_flag_enabled`, plan gating included), and a refused kind answers 422, never 404 or 401/403.
    - Private: a private filing (`req.private` or `item.is_private`) that asks for any record
      is refused 422 "A private item can't add or change records." before anything is written. One
      Keep private per filing: a medication create marked private, an update
      carrying `exclude_from_processing` at all, or a private medication target is refused 422
      "A private medication can't be added or changed from the Inbox." (`PRIVATE_MEDICATION`) —
      the email beside it would otherwise be indexed while the medication is private.
    - Possible duplicate: a medication the person already takes is answered with the direct 409 review
      plus `medication`, its position in the request. The client confirms with `confirm_duplicate` +
      `review_version` on that entry and files the whole email again. Entries added or changed by the
      same filing are never candidates: the refusal rolls them back.
    - `can_add`: `InboxItemDetailOut.can_add` (`record_kinds` in `filing.py`) advertises what
      this server accepts for this caller (`[]` for a private or non-ready item), and clients render
      the section only from it, because an older server ignores the unknown lists yet says "Filed".
    - Audit: still one `inbound_filed` row, its reason counting
      `documents=N events=N claims=N expenses=N medications=N`; after commit the route also
      publishes `insurance-claims`/`medical-expenses`/`supplements` when it wrote them.
  - `dispatcher.parse_document` is called **before** the commit, because the job row rides the
    transaction.
  - Raw/summary pointers are cleared inside the transaction, which also queues the external file
    (`defer_blob_delete`). Private `.ics` parts file as opaque
    documents with `exclude_from_processing`; non-private `.ics` parts become proposals.
  - Password-needed parts accept an optional filing password; missing passwords preserve the
    protected file, while an incorrect password returns 422 `password_incorrect`.
  - `retention.py` expires unfiled items after 30 days and keeps Tier-0 tombstones 30 more days for
    dedup.
  - Login closure disables the address and discards all its OPEN mail to tombstones at
    the access cut, including former families. The shared purge helper records offloaded
    raw refs as durable erasure outbox receipts; other email-in callers retain best-effort
    post-commit cleanup. Sole-login families are erased after password/TOTP re-authentication;
    `POST /families/{id}/erase` records inbound external refs in the durable outbox at sweep time. It takes the family crypto lock before consuming a 2FA recovery code
    can dirty the user row, preserving family → user order. Co-members retain their family data.
  - Lock order: family crypto lock **first**, then user rows when needed, then inbound/item rows
    (processing takes family → job claim → item). Receive holds the crypto lock through commit
    and the pending-cap check; document parsers refresh keys under that same lock. A failed
    receive commit deletes a new blob only if a fresh read proves it is unreferenced.
- **Gate**:
  - `inbound_mail/gate.py`: the transport is "configured" when `DM_INBOUND_ADDRESS_DOMAIN` is set;
    that alone grants no authority. `inbound_eligibility` also requires the current structured
    policy, owner/family/flag/erasure eligibility and exact address-bound consent.
  - `/feature-flags` forces `email_in` false otherwise.
  - A missing flag row resolves false, and every client's `operatorFlagValue` fails closed on it.
- **Clients**: web `pages/InboxPage.tsx` ↔ Android `ui/InboxScreen.kt` ↔ iOS
  `Screens/InboxScreen.swift`; Settings "Email in" and "How to forward" Help wiring are
  implemented on all three clients. Native clients open
  the Help screen; web opens `/help/email-in`. The public `/confirm-sender` page is web-only
  (like `/reset`).
  - Appointment proposals are edited in the canonical event form's **draft mode**, in their own
    zone without conversion; `proposalZoneNote` labels a zone different from the account zone.
  - **Add to your records**: web `components/inbox/RecordDrafts.tsx` ↔ Android `ui/InboxScreen.kt`
    ↔ iOS `Screens/InboxScreen.swift`, shown only from `can_add` AND the client's composed
    `insurance`/`medications` flag. Each record is confirmed in its canonical editor's draft mode
    (person picker hidden, no API call, the body held until File): the event form, the Insurance
    claim/expense dialogs (web moved them to `components/insurance/`) and the add/edit-medication
    dialogs. Claim/expense rows with a `document_id` show an "Attached file" link on all three
    clients and in the offline viewer.
  - Twins: `inbox.ts` ↔ `Inbox.kt` ↔ `Inbox.swift`, and `parseEmail` ↔ `EmailPreview.kt` ↔
    `EmailPreview.swift` (`shared/TWINS.md`).
  - Filed emails ride the archive as documents/collections/events, using the shared "Email" label
    and a download link; collection tiles use document icons for non-image/non-DICOM files and
    viewer tile parity is verified. `.eml` cannot be previewed under `file://`.
- **Gotchas**:
  - `extract_text` parses `.eml` with `email.policy.default`. The old compat32 parse returned `""`
    for any multipart email.
  - Notification kinds are `inbox` and `inbox_held`, and `NotificationOut.inbound_message_id`
    carries the item.
