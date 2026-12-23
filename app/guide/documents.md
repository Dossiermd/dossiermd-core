# Architecture: documents

**Background malware scan.** Uploads are not scanned in the request. A stored document, collection
slice or member photo gets `scan_status` (`Document.scan_status`, `FamilyMember.photo_scan_status`;
`pending` | `clean` | `not_scanned` | `blocked`) — `pending` when `DM_CLAMAV_HOST` is set, else
`not_scanned`. `app/services/file_scan.py` holds the pipeline: the worker's `scan_file_job` decrypts
through the boundary and streams the plaintext to clamd; a hit tombstones the row (bytes, text and
chunks gone, filename kept), audits and sends a `file_blocked` notification; an unreachable
scanner leaves the row `pending`. The `scan_sweep` cron (every 2 min) re-enqueues rows pending
longer than `scan_sweep_stale_seconds` and logs ERROR past `scan_stuck_alarm_seconds` (6 h).
`parse_document` runs after a clean verdict, not at upload. `app/services/scan_gate.py` is the one
egress gate: `require_servable` (409 `file_scan_pending` / 410 `file_blocked`) on authenticated
paths, `servable_or_404` on public ones. **A new egress path must call `require_servable`, be added
to `EGRESS_ROUTES` in `tests/test_scan_gate.py`, and appear in the call-site allowlist in
`tests/test_scan_gate_callsites.py`.** `python -m app.cli rescan --family <id> | --all` moves
`not_scanned` rows back to `pending`. Parse-on-the-spot imports use `scan_if_warm`.

`app/models/document.py` + `app/services/documents.py` + `app/api/documents.py`.
Raw files (PDFs, reports) are **encrypted at rest under the family DEK** via the
crypto boundary — only Tier-0 metadata (filename, type, date, size, MIME, user
**folder tags**) is plaintext, so lists/filters (member, type,
year, linked-record, tag) never unwrap a key. **Custom names:** `Document.display_name`
(Tier-0 like the filename, `PATCH …/documents/{id}` `{display_name}`, null
clears; validated without separators, quotes or control characters; the upload form takes an optional `display_name` too, applied only when the upload stores ONE document — a .zip that unpacks to several files ignores it) is a friendly label beside
the ORIGINAL `filename`, which still decides format, downloads, archive paths and DICOM slice
order (collections sort by filename, which is why a rename does not rewrite it). It rides
search, the report, share-link metadata (only after the password is checked on a protected
link), both backup formats, the portable archive and the viewer. The Documents page has a **List /
Folders toggle**: folders group by tag + linked condition (+ Unfiled); tags are
edited per-row (`DocumentRow` TagsDialog) and normalised server-side. `content_ciphertext` is `deferred` so metadata/list/search queries never
detoast the bytes — readers that need them use `documents.load_document_blob`
(backend-aware). **Blob storage is pluggable (`app/services/blobstore.py`, opt-in):**
`DM_BLOB_BACKEND=db` (default) keeps ciphertext in the DB column; `=fs` (+ `DM_BLOB_FS_ROOT`)
offloads document/photo/route ciphertext to files to keep tens of GB out of Postgres
(the store only ever sees ciphertext; per-row `storage_backend` so legacy rows still read).
Cap via `DM_MAX_UPLOAD_MB`. Documents, photos, and routes all ride the cold-egress paths
(backup/portable/share) backend-aware, and deletes clean up fs files. `RecordDocumentLink` ties
conditions↔documents into a traceable web (`/documents/{id}/links`,
`/records/{id}/documents`). `parse_status` + `parse_document_job` (dispatcher
seam) drive async parsing: `parse_document` (`app/services/documents.py`) decrypts via
the boundary, runs the local text extractor (`app/services/extract.py` — pdfminer / text /
.eml + **local OCR** for scans, no network — RapidOCR (PP-OCR on ONNX Runtime, weights
bundled in the wheel) with tesseract as fallback; `_ocr_rows` regroups RapidOCR's per-run
detection boxes back into physical LINES, which the analyte↔value matching and the
reviewer's `context` line both depend on) **in a sandboxed child process**
(`app/services/sandbox.py` → `extract_text_isolated`, the ONE entry point — never call
`extract_text` directly from app code). Those parsers eat attacker-supplied bytes while the
API/worker holds the master key, a DB session and service tokens, so the child is spawned
(never forked — a fork copies the key), gets a scrubbed env, resource limits and no core
dumps, and `sandbox_worker` must not import `app.config`/`app.db`/`app.security`/`app.models`
(there's a static test). It stores the extracted text encrypted
(`text_ciphertext`, Tier-1) and records `documents.extracted_count` (Tier-0). Tier-2
(`exclude_from_processing`) is never read.

**Two optional tiers ride on top of the parse job** (both off unless an AI service is
configured, both strictly additive, both in-deployment — a failure always leaves the plain
regex+OCR result):
- **Vision OCR** — the sandbox child can also return page **rasters it re-encoded itself**
  (`rasterize_pages` → `ParsedDocument.pages`, `want_pages=True`), and `vision_read` sends
  those to the sidecar's `POST /ocr`, which is a **router** to an OpenAI-compatible vision
  endpoint. The VLM therefore never parses the uploaded bytes — only PNGs we produced inside
  the sandbox. Extra capacity can come from an **on-demand burst worker** supplied by an extension (the
  `ocr_burst` extension point; none loaded means local reads only). It never blocks — the first
  document of a burst is read locally while the burst worker starts.
- **The LLM second reader** (`app/services/extract_llm.py`, `POST /extract-entities`) — a
  schema-constrained model reads the same text and its candidates are MERGED with the regexes,
  stamping `source` (`regex`/`llm`/`both`) + `confidence` + `conflict`. **It can never drop or
  demote a regex candidate** (unit-tested invariant); for labs it also never supplies a range or
  flag: one it saw differently becomes a `conflict` note plus `range_unread`, and a range that would then
  call the value normal is left out; every field is re-validated locally
  against `MetricType`/`lab_catalog`, and `context` is located in the document rather than
  taken from the model. Stored encrypted (`llm_candidates_ciphertext`,
  rotation-registered, rides backup) because the pass is far too slow for the interactive
  review. Review UIs badge it and order *disagreements → AI-only → the rest*
  (web `byNeedsAttention` ↔ Android `sortedBy` — twins). **Supervised review:** clients show "review N
readings" → `POST /documents/{id}/extract`, which **reuses the stored text** (so opening the
review never re-OCRs — it only re-decrypts; falls back to extracting for an older doc with no
stored text). Each candidate carries its **`context`** (the surrounding line) so the
reviewer sees *where* each value came from, plus a **per-reading `measured_at`** parsed from
that line (`_find_datetime`; the `/extract?date_format=` param — the caller's date-format
preference, dmy/mdy/ymd — disambiguates slash dates like 05/06, defaulting day-first) so a
document logging many
readings at different times keeps each one's own timestamp (the dedup key includes the
timestamp, so identical values at different times are both kept). The review UI (web
`ParseDocumentPage`, Android `ParseDocumentScreen`) auto-runs on arrival and lets the user
**edit (metric/value/unit/datetime), approve, or dismiss** each reading + expand the full
document text, before any `measurements/batch` import — nothing is saved until they confirm.
**Finishing a review is explicit:** `PATCH …/documents/{id}` requires
`{"extraction_reviewed": true, "review_version": V}`, where V is the `content_version`
opened for review. Metadata and both preview responses expose `extraction_review_version`;
previews capture it with the stored text/LLM snapshot. Under the family lock, only a current
parsed/skipped generation can be acknowledged. Missing versions receive `review_upgrade_required`;
stale or unsettled generations receive `document_review_changed` (409, before any mutation).
Completion stamps `extraction_reviewed_at` + `extraction_review_method=explicit`; repeating it
preserves the timestamp. False reopens; reparse/parser replacement clears both. Parsers refresh
the document after acquiring the family lock and before replacing suggestions, so overlapping
parsers advance the current version and clear intervening review stamps. Saving a panel
or measurement never acknowledges the source. Historical timestamps are kept as `legacy_unknown`; readers conservatively apply the same label to a
timestamp without a method, without mutating it. The parse-review page (web
`ParseDocumentPage`, Android/iOS `ParseDocumentScreen`) has the one explicit control
(canonical `DocumentReviewSection` on each client, logic in the `documentReview` twin): no client
marks a document reviewed after an import or a panel save any more; "Mark review complete" sends
the version pinned from a LIVE metadata read when the review opened (never replaced by saves,
refetches or live updates; a preview stamped with another version retires it until "Refresh
suggestions" re-reads the document and both previews), and "Reopen review" sends only
`{"extraction_reviewed": false}`. Neither is queued offline or retried. The document page's
review controls follow in a later change; installed implicit native callers must upgrade before explicit
semantics are announced. Backup retains operational review state; the portable archive/viewer omits it.
A scan with no recoverable text → `skipped` (re-runnable via the document `reparse` action).
Uploading a **.zip** unpacks into one document per file (`unpack_zip`, guarded
against zip-bombs/Zip-Slip and capped by `DM_MAX_ZIP_FILES`/`DM_MAX_UNPACKED_MB`);
only explicit `.zip` uploads unpack, so zip-format office docs (.docx) are stored
whole. The upload endpoint returns a **list** of documents (one, or N for a zip).
**Password-protected uploads** (`app/services/decrypt.py`): detected by content
(PDF `/Encrypt`, OLE-encrypted Office, encrypted-zip flag). If protected with no
password, the endpoint returns `422 "password_required"`; wrong password →
`422 "password_incorrect"`; correct → the file is decrypted (pikepdf / msoffcrypto
/ pyzipper) and the **plaintext** stored (re-encrypted under the DEK). The
*document* password is used transiently and **never stored** — so future views
need no password. The client (`UploadDocumentDialog`) prompts and re-submits.
Documents ride the **backup archive** as ciphertext and appear (metadata only) in
**export**. Download decrypts through the boundary and is audited.
`GET /families/{id}/records` lists decrypted records (audited) — used by the UI
to render records and the condition-linking picker.

Niche upload formats (e.g. `.ket`, `.cdax`) are accepted and stored as-is
(download only).

**Collections (scan studies / uploaded folders).** A `DocumentCollection`
(`app/models/document.py`) groups files that belong together — e.g. a folder or
zip of DICOM slices from one scan. Tier-0 metadata only (name/type/date), like
documents. `Document.collection_id` is a nullable FK with **`ondelete=SET NULL`**
so removing a collection never destroys files. `POST …/collections` (multipart,
`require_family_member`) accepts **many files** (a `webkitdirectory` folder
picker sends each) *or* a single `.zip` (unpacked into the same collection),
creates the collection, and stores all files through the crypto boundary tied by
`collection_id`. `GET …/collections` (with per-collection file **count + total
size**, summed in one grouped query) + `GET …/collections/{id}`
(slices, ordered by filename) + `DELETE …/collections/{id}?delete_documents=`
(default deletes the files; `false` just ungroups). `GET …/documents?ungrouped=true`
returns only loose files, so the UI shows collections as cards and loose docs as
rows separately. Frontend: `UploadCollectionDialog` (folder/zip picker) and two
viewers — the lightweight `DicomSeriesViewer` series stack and the advanced
Cornerstone3D `CornerstoneViewer` (see `web/CLAUDE.md` → "DICOM viewers").

Note: collections **round-trip through the portable archive** (`app/export/portable.py`
exports `data/collections.json` + each document's `collection_id`; import recreates the
collections and re-groups the files via id remapping). The older JSON `export`/`backup`
still carry the files only, not the grouping.

**Temporary share links** (`app/models/document.py` `DocumentShareLink`,
`app/services/share_link.py`, public `app/api/public.py`): a time-boxed,
**unauthenticated** capability to view one document — e.g. for a physician.
`POST …/documents/{id}/share-links {expires_in_days}` (default 14, ≤365) mints an
unguessable `secrets.token_urlsafe(32)` token; **`POST /capabilities/document/content`** (no auth,
a handle from `POST /capabilities/open`) serves the decrypted file
inline (`cache-control: no-store`) via the `share-link` worker principal. The link
is inert once `expires_at` passes or `revoked_at` is set; creation/access/revoke
are all audited and access bumps `access_count`/`last_accessed_at`. Listable +
revocable per document. **Tokens are hashed at rest** (`share_link.hash_token`);
the raw token is returned once at creation. **Password (default-on) + optional
email (built):** every link gets a generated one-time **password** by default
(`generate_share_password`, stored as an Argon2id `password_hash`,
on both `document_share_links` and `profile_share_links`) — a second factor beyond
the token. `ShareLinkCreate` adds `password_protect` (default true) +
`recipient_email`; `ShareLinkOut` returns the raw `password` once + `emailed`. The
**URL now points at the SPA viewer** `{web}/s/{token}` (not the API): a new public
`SharedDocumentPage` (`/s/:token`) reads `POST /capabilities/document/meta`
(kind/filename/requires_password, no PHI), shows a **password gate**, then fetches
`POST /capabilities/document/content` with an `X-Share-Password` header and previews inline / downloads.
`public.py` `_enforce_password` rate-limits guesses per token (12/min, fail-open) and
returns 401 `password_required`/`password_incorrect`. If `recipient_email` is set the
link is emailed via `send_link_email(password_protected=...)` (best-effort, reuses the
`EmailSender`); the password never enters the mail service. Clients show it once and ask
the sender to pass it by a text or a call. The send is called after the commit with
`wait_s=EMAIL_WAIT_S` (3 s): the send runs as a spawned task, and `emailed` is true only
if the relay accepted it within that wait — a send still in flight reads false (the client
says to copy the link) and carries on in the background. Frontend: `ShareLinkDialog` (email field +
"Password protect" switch + shows the link & password once). Collections share the
same path. **Photos leave without metadata:** the stored document is the exact upload, but
the link's bytes (single file in `document_content_action`, collection ZIP via
`share_link.clean_collection_images`) and the PAT download (`app/api/v1/documents.py`) go through
`image_sanitize.clean_image_for_egress` AFTER the reading commit: parser-runner operation
`image_strip` (`image_worker._strip`) re-encodes JPEG/PNG/WebP/GIF/BMP/TIFF in the same format and
size with orientation applied and no EXIF/GPS/XMP/IPTC/comments, and the parent re-walks the output
(`parser_runner.file_previews.metadata_free`). HEIC is not decoded (the HEVC codec wheels are GPL):
`parser_runner/heif.py` copies the primary picture's coded data into a new, bare container, and the
parent accepts only its canonical bytes. Fail closed: an uncleanable image (AVIF, HEIC with alpha,
animated, over 20 MiB/52 MP, undecodable) is never served — link 404 (503 when the runner is busy),
whole ZIP refused, PAT 409 `image_metadata_unremovable` (parser 503 when busy/unavailable).
Non-images pass byte for byte; own downloads, archive and backups keep the original. Any NEW
third-party egress of document bytes must call `clean_image_for_egress` (route policy: cost
`parser` + `parser.admission`/`parser.image_strip`, regression nodes in `tests/test_share_exif.py`).

**Physician profile reports** (`app/models/report.py` `ProfileShareLink`,
`app/services/report_share.py`, public viewer in `app/api/public.py`): the same
capability shape, but the payload is an *assembled, decrypted, read-only report*
of **one person's selected profile sections** rather than a file — "share with my
doctor, pick what they see." `POST …/members/{id}/report-links {sections[],
expires_in_days}` (sections ⊂ `REPORT_SECTIONS` = profile/records/measurements/
labs/hereditary/supplements/documents; empty = all) mints a `token_urlsafe(32)`
token; **`POST /capabilities/report/content`** (no auth) returns the report JSON, built
through the boundary as a `report-link` principal (one unwrap), audited
(`report_link_create`/`_access`/`_revoke`). **Same password (default-on) + email**
as document links: `ReportShareCreate` adds `password_protect`/`recipient_email`,
the response returns `password`/`emailed`, the public endpoint enforces the password
(header, rate-limited) with a `POST /capabilities/report/meta` probe, and
`ReportPage` shows a password gate before rendering. The link `url` points at the
**web SPA** route `/report/:token` (built from `web_base_url()`), a public page that
fetches the JSON and renders it; Android only mints + shares the link (no native viewer).
Documents ride the report as **Tier-0 metadata only** (no file bytes — hand out a
document share link for the file itself). List/revoke per member. Hereditary risk in
the report reuses `compute_hereditary_risk` (`app/services/hereditary.py`), the same
helper behind `GET …/members/{id}/hereditary-risk` (conditions in a person's blood
relatives, degree ≥ 1, named via `classify_relations`/`relation_label`) — surfaced
on the person page (web `HereditaryConditions`, Android "Hereditary risk" card).
The token is stored hashed (`hash_token`, ADR-0009); the raw token is returned once at creation.
**Review before sharing (`app/services/report_review.py`).** New sharing and
schedule authority need a review: `POST …/members/{id}/report-preview` assembles exactly what the
doctor will see (same egress assembler, scope checks and creator timezone as the public read) and
returns `ReportPreviewOut {report, review_token, review_expires_at}`. The receipt is a
purpose-separated HMAC (HKDF of the JWT secret, `dossiermd:report-review:doctor-v1`) over typed
claims bound to the validated server-side session (`ReviewIdentity`: sid, tv, device/browser epochs,
issuer, audience, deployment epoch); TTL 600 s, `now == expiry` refused; no content, label,
recipient or password inside; never stored or put in a URL. A link mint (ordinary AND hub) or a
template review repeats the scope and `require_review` reassembles it at the receipt's issued
instant against current rows/authority: missing/expired/foreign session → 409
`report_review_required`, any changed scope/policy/data/format → 409 `report_changed`, both before
any password, token, row or mail. Reviewed links store `selection_policy_version="doctor-v1"`, an
optional `label` (management lists only) and the reviewed `format_preferences`. Prepare-mode
sessions carry no sid, so reviews (and thus new sharing) need `DM_SESSION_MODE=enforce`. Templates:
only a receipt for exactly person/sections/window (no condition, no hub) makes one `doctor-v1`;
every actual scope change pauses all its active schedules; manual create/resume need `doctor-v1`;
the worker also sends an already-active `legacy-safe-v1` schedule while its list stays safe and
re-checks the frozen definition before dispatch. All of it is admitted by the closed per-family
`report.work.family` budget (`cost_admission.admit_report_work`, 30/min). Test fixtures obtain
real receipts through `tests/report_review_cases.py` under `enforced_mode`.
**Review consumers.** One review state + panel per client — web
`lib/reportReview.ts` (pure reducer, `REPORT_REVIEW_COPY`, `reviewRefusalOf`) +
`components/ReportReview.tsx` (`useReportReview`, `ReportReview`) ↔ Android `ui/ReportReview.kt` ↔ iOS
`UI/ReportReview.swift`, copy and 409 vectors pinned by `tests/fixtures/report_review_v1.json`. The person
share dialog (`ReportShareDialog`, incl. hub mode), the Reports builder (reviewed template save; Schedule on
a non-`doctor-v1` template routes to a review + PATCH) and the native link/hub/builder entry points go
selection → "Review what your doctor will see" (POST preview) → Continue → one explicit final action
carrying the receipt; any scope/owner/format change or a 409 `report_review_required`/`report_changed`
drops it (never an auto-retry). Web's `ReportView` draws every section, documents metadata
included, so web and the offline viewer have no renderer hold; native `NATIVE_RENDERER_COMPLETE =
false` holds every final native action until row 3. Native `mintHubShare`/`shareHub` take a REQUIRED
`reviewToken`, map 409 codes to `ReviewRequired`/`ReportChanged`/`Blocked`. `/reports/print` never
auto-prints.
**Reports builder (web `/reports`, Data nav, flag `reports`).** The same report is also
available WITHOUT minting a link: `GET .../members/{id}/report` (authenticated, audited
`report_view`) feeds a builder page — pick person + sections + a diary window, live
preview, print via the chrome-free `/reports/print` route (browser print-to-PDF; the
condition hub's "Print report" button lands there too). Sections now include
`nutrition`/`exercise`/`sleep`/`assessments` (windowed, `window_days`); ONE assembler
(`report_share.assemble_report`) serves the share link, the authenticated view, and
schedules — and ONE renderer (web `components/ReportView.tsx`) serves the public
viewer, the builder preview, and print. **Saved reports + email schedules:**
`ReportTemplate` (Tier-0 template, like MealPreset) saves a definition for one-click
reprint; `ReportSchedule` re-sends it weekly/fortnightly/monthly via the
`send_report_schedules` worker cron — each run mints a fresh password-protected report
LINK under the schedule's stored Argon2id `password_hash` and emails only the link (the
report itself never rides the email; minted links stay listed/revocable per member).
Clients opt in with `ReportScheduleCreate.shows_password=true` only when they show the
generated password. Otherwise creation starts paused without a hash, with a null
`ReportScheduleCreated.password`, including on older released mobile builds.
Opted-in creation returns one password; `POST .../report-schedules/
{id}/password` replaces it for future links and returns the new password once, under the
same member permission as schedule creation. Legacy schedules without a hash send nothing,
advance `next_run_at`, and show “Set a password to resume sending this schedule.”
Web, Android and iOS show/copy the password once after opted-in create/replace and show the
server's run status. `shows_password` defaults false: older clients create a hashless paused
schedule and receive `password=null`. An `Idempotency-Key` (`report_schedule`) returns the same
schedule on replay; a password is reissued only if it already has one, and a paused retry stays
paused. PostgreSQL reservation collisions use a savepoint so the dependency's family lock
survives; SQLite keeps its rollback path to avoid a premature receipt commit.
New dynamic 400/422 validations must follow `reserve`; a DossierMD JSON refusal of the frozen
unknown-outcome request can unlock its draft, while a proxy page cannot.
Departures and demotion to viewer pause the creator's schedules. Every send requires an active,
non-pending confirmed member-or-higher creator and a person not awaiting erasure. Active
schedules appear in Sharing & access in the additive `report_schedules` field (`items` retains
its existing kinds) and can be paused there. Existing links remain active until revoked.
Mutations and sends take the family crypto advisory lock FIRST, then schedule
`FOR UPDATE SKIP LOCKED`, member `FOR KEY SHARE` and Family `FOR SHARE` locks. The cron refreshes
and checks template/family/person/creator scope and state. Demo families are a no-op; pending
family erasure suppresses sending, while person erasure deactivates the schedule. This shared
advisory lock fences the earlier capability deletion window in self-service family erase and
sole-family closure. Only PostgreSQL 40P01/55P03 lock errors roll back that schedule and continue.
The link and cadence commit before SMTP with "Link created; email delivery unconfirmed.".
SMTP runs without locks; outcome writes reacquire the family lock and preserve later
replacement/access-loss/erasure status. Delivered mail remains counted if outcome persistence
fails. There is no durable mail outbox: a crash can lose a send or its recorded outcome.
A definite failure revokes its link and retries the same run on the next sweep. Only the relay's
permanent refusals (`MailReservation.refused`, 5xx; never an outage or a 4xx) count in
`delivery_failures`; at `MAX_DELIVERY_ATTEMPTS` (3) the schedule moves to its next date. Any edit
of the schedule starts the count again.
Password hashing runs off the event loop before the schedule row lock. Recipient changes clear
the hash and require a new password. Access-loss and person-erasure explanations take precedence
over the missing-password prompt; clients render server `last_status` verbatim. Native
`password_set` stays nullable for old-server compatibility (only explicit false means a password
pause). Web defaults Monthly, matching native. Shown-once secrets live in scoped memory; native
creation/replacement attempts survive supported navigation/rotation and clear at session end.
Replacement asks for confirmation. Frozen unknown-outcome requests retain a separate editable
draft and their original key. Shared password copy, `comparableRecipient` and retry guidance are
twins: web `web/src/lib/sharePasswords.ts` ↔ Android `ui/SharePasswords.kt` ↔ iOS
`UI/SharePasswords.swift`, pinned by their corresponding tests.
Realtime `report-templates`/`report-schedules`.
