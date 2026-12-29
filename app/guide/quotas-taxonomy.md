# Architecture: quotas & medical taxonomy

**Per-unit quotas** (`app/services/quota.py`): `Family.member_seats`,
`Family.user_seats`, and `Family.storage_quota_bytes` cap **tracked people**
(FamilyMembers), **login accounts** (Memberships), and total uploaded bytes;
`NULL` == **unlimited** (the self-hosting default). A *member* is any tracked
person; a *user* is a login — `user_seats` limits how many
logins may join. New units are stamped from `DM_DEFAULT_MEMBER_SEATS` /
`DM_DEFAULT_USER_SEATS` / `DM_DEFAULT_STORAGE_MB` in `create_unit`. `GET
/families/{id}/usage` returns member/user/storage usage + the coding preference (Settings →
"Plan & coding" shows People, **Users**, Storage rows).

**One atomic admission.** `admit_quota(session, family_id, *, members,
users, new_bytes, replaced_bytes)` is the ONLY seat/storage algorithm (`ensure_member_seat`
/ `ensure_user_seat` / `ensure_storage` delegate): non-negative ints only (a negative is an
internal error, never credit), the family crypto lock then the `families` row FOR UPDATE,
limits re-read under the lock (no cached unlimited shortcut), usage counted without
autoflush. Growth must fit; equal/shrinking replacements and removal are admitted above a
reduced quota; `replaced_bytes` comes from the freshly locked row, never a request. Storage
is LOGICAL accepted bytes, admitted at the canonical writer before any row/blob write:
`store_documents` (`len(raw)`), `set_member_photo` (accepted bytes, minus the old photo),
`apply_prepared_meal_photo` (the sanitized JPEG), and routes via `exercise.prepare_route` →
`_apply_route` (exact UTF-8 of the canonical `{"points": …}`; replacement minus the old
route; create/PUT/file import/connectors all converge). The four size columns carry `>= 0`
checks. External blobs go through `app/services/blob_mutation.py`: a
new ref is `stage_blob`-ed: a `blob_deletes` row due in an hour is committed apart before the
write and removed in the caller's transaction, so only a commit keeps the file; after a rollback,
a crash or a commit that never landed the worker deletes it (PostgreSQL only: on SQLite, in
tests, an abandoned file stays). Never call `store.put` yourself
(`tests/test_blob_commit_outcome.py` lists the exceptions). The old ref of a replaced or deleted row is `defer_blob_delete`-d: a
`blob_deletes` row in the caller's transaction, which the minute cron `blob_delete_sweep`
works off (`run_due_blob_deletes`: file first, then the row, retried up to hourly without end).
Never call `store.delete` for a committed ref yourself: a store outage would leave the file. The
table has no `family_id`, so erasing a family keeps its queued deletes; the erasure sweep queues
its own files as side effects of the request. Connector sync turns a storage refusal into the
retryable `<kind>:quota` failure (savepoint rolled back, nothing counted, cursor held).
Aggregate imports are all-or-nothing on what they WRITE: `quota_baseline` freezes the
family first and `admit_import_growth` admits the created people and stored bytes after the
last write (portable `apply_portable_import`, move-out copy, backup restore — restored
families get the TRUSTED `DM_DEFAULT_*` limits, never a manifest's); legacy `/import` and
connection preserve count their people up front. Refusals are typed
(`app/schemas/quota.py`, `quota_refusal`): 409 `member_limit_reached` / `user_limit_reached`
/ `family_already_exists`, 413 `storage_limit_reached`, 429 `person_creation_limit` (fixed
sentences; NEVER 401/403). Client twin: web `lib/quotaMessages.ts` ↔ Android
`ui/QuotaMessages.kt` ↔ iOS `UI/QuotaMessages.swift`.

**One account = one family, enforced at creation.** `create_unit(purpose=…)`
(`UnitCreationPurpose`, internal, never a request field): `initial` (default) refuses ANY
existing membership with 409 `family_already_exists` before KDF/key/person work (POST
/units pre-checks before re-auth too); `move_out` (an authorized departure's empty
destination), `survivor` (a cut's reprovisioning, no membership) and `demo_seed` (demo
logins only) are validated against current state.

**Person churn: 20 new people per login per UTC day** (`admit_person_creation`,
`PersonCreationDaily` table `person_creation_daily`): one conditional
upsert in the creator's write transaction, after the family freeze and idempotency replay,
before the first insert. Spent by POST members, named invitations, the registration
self-person, legacy import, connection preserve and person-producing portable imports (the
initiating login; CLI `import-archive --actor-email`). Connection preserve charges at most
one whole day: keeping more than 20 people needs an unused day and uses it up (seats still
bind). Deletion never refunds it; erasure,
survivor reprovisioning, move-out/graduation/leave-copy relocation and disaster restore
never call it. 429 `Retry-After` = seconds to the next UTC midnight; the shared 429
normaliser keeps the code and sentence. Old days pruned by `retention_sweep` after two
complete UTC days.

**Medical taxonomy** (`app/services/condition_catalog.py`): conditions/allergies
can carry a coded concept so they conform to a standard vocabulary for future
processing, while **free text always works**. `Family.preferred_taxonomy`
(`icd10`/`snomed`/`none`, Tier-0) is set in Settings and picks which code a chosen
concept stores. **`Family.nutrition_units`** (`metric`/`imperial`, Tier-0, set in Settings → "Food & nutrition units", returned in `UsageOut`, PATCHed
via `/units/{id}`) is the *food* measurement system — **separate from body-measurement units**.
The **body-measurement default system** is `User.unit_system` (`metric`/`imperial`, on `MeResponse`/`ProfileUpdate`, PATCHed via `/me`, set in Settings → Appearance) — a
**synced per-user** setting (twin holder: Android `UnitSystemPrefs`, set from `me.unit_system` in
`loadSession`) that picks the default unit shown when logging a measurement (`metricDefaultUnit`/
`metricUnitOptions(metric, system)` twins: `web/src/lib/schedule.ts` ↔ `ui/Metrics.kt`;
temperature still follows `temperature_unit`). The unit field allows a **custom free-text unit**
too (web `Combobox`; Android chips + a custom field). The per-metric *last-used* unit stays
device-local (a convenience) and wins over the system default. `nutrition_units` only flips how
the nutrition UI
shows/enters serving sizes (g↔oz, ml↔fl oz, display-only & bidirectional) **and the
displayed macro/nutrient masses** (protein/carbs/fat/fibre/sugar/sat-fat g↔oz via
`massToDisplay`/`formatMass`, twin `web/src/lib/nutrition.ts` ↔ Android `NutritionScreen.kt`);
calories stay kcal and sodium stays mg (no imperial small-mass unit). Water/hydration is
stored in ml and shown in ml↔fl oz (`waterToDisplay`/`formatWater`). The nutrition page can
override the serving system per-view. On `MedicalRecord`, `code_system` is Tier-0; the `{code, display}`
ride in an encrypted `concept_ciphertext` (as revealing as the title). The
catalog has two layers: a small *curated* common-conditions/allergies set (both
ICD-10 + SNOMED codes, in `condition_catalog.py`) **plus** the **full code sets**
bulk-imported into the `medical_codes` table (Tier-0 reference, like the food
catalog — `app/models/medical_code.py`, pg_trgm GIN on
`lower(display)`, upsert by `(system, code)`). `GET .../condition-catalog?q=&category=`
(`condition_catalog.search_concepts`) returns the curated set always, **plus**
matches from the imported full set for the unit's `preferred_taxonomy` when a query
is given (so the picker searches server-side, not over a bundled list). Import is
operator-driven and **searched locally — never an external call at request time**,
exactly like the food DBs: `app/services/code_import.py` parses **ICD-10-CM** (CMS
public-domain *codes* `.txt` — code + long description, dotted for display) and
**SNOMED CT** (operator's **licensed** RF2 `sct2_Description` file — active FSNs
only), via the worker job `bulk_code_import_job`, the CLI (`dossiermd
import-icd10 --file …` / `import-snomed --file …`), and the **admin panel**
(`GET /admin/code-sources`, `POST /admin/code-sources/{icd10|snomed}/import` →
`CodeSourceStatus`). The importer accepts a release **`.zip`** (URL or path): it
downloads to a temp file and extracts the right member (`_pick_zip_member` — the
ICD-10 codes file, not the addenda/order; the SNOMED `sct2_Description` Snapshot).
**ICD-10 is one-click**: with no `ref` it falls back to `DM_ICD10_CODES_URL` (default
= the current CMS release zip, ~74k codes). **A server that has never imported ICD-10
queues that one-click import itself** (`enqueue_icd10_first_import` in the worker: on
startup, and from the daily `catalog_release_check` in case startup raced the migrations).
Once only — every import path writes the `icd10` `code_source_status` row first, so any row
means it was tried (an offline server keeps its one error on the card), except a first import still
`running` with no progress for six hours (a stopped worker), which is queued again; a blank
`DM_ICD10_CODES_URL` turns it off. Without it a fresh database offers only the curated set. SNOMED requires a `ref` since it's
licensed. **New releases are watched, never auto-imported**: the daily
`catalog_release_check` cron (`app/services/catalog_releases.py`) compares the release each import
stamped (`imported_release`) with the newest the CDC lists, shows it on the admin Data sources card
and emails operators once per release; `.github/workflows/catalog-releases.yml` does the same monthly
for the `app/config.py` defaults (USDA Foundation and Open Food Facts are checked the same way). On `MedicalRecord`, `code_system` is Tier-0; the
`{code, display}` ride in an encrypted `concept_ciphertext` (as revealing as the
title). `AddRecordDialog` offers a coded **autocomplete** (`components/ui/combobox.tsx`,
a visible filtered dropdown — replaced the native `<datalist>`, which didn't reliably
surface suggestions inside the modal) for condition/allergy, debounced server search,
each suggestion tagged with the code it would apply under the `preferred_taxonomy`;
anything unlisted saves as plain free text. (Android does the equivalent debounced
server search + visible suggestion list in `WriteDialogs.kt`; both clients show the
import status/trigger in the admin screen.) The shared `Combobox` is also used for
custom-measurement names (`AddMeasurementDialog`).

**Records carry structure beyond a title.** `RecordType` includes `intolerance`
alongside `allergy`/`medication`. `MedicalRecord` has `occurred_on` (start/occurred)
+ `ended_on` (end; NULL = ongoing, e.g. a prescription course) as Tier-0, and an
encrypted `details_ciphertext` (Tier-1 JSON) for type-specific fields — medication
`{dose, dose_unit, frequency, route, prescriber}`, allergy/intolerance
`{reaction, severity}`. The JSON shape is open so new types add keys without a
migration. `AddRecordDialog` shows type-specific inputs + start/end dates. **The
record date is required** in the create form; when the exact day is unknown, the
user supplies a best guess and ticks "Approximate date" — `occurred_on_approximate`
(Tier-0) records that, and the UI shows a leading `~` wherever the date appears
(`recordDateLine`, `PersonTimeline`). The coded-concept picker surfaces its result
**live**: `AddRecordDialog` shows "Coded as ICD-10/SNOMED <code>" only when the
title exactly matches a catalog term (the autocomplete suggests but doesn't force
a selection), else "saved as free text" — so the taxonomy is visibly applied, not
silently dropped. `occurred_on_approximate` rides export/import + the portable archive.
