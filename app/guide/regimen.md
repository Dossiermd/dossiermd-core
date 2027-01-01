# Architecture: supplements (regimen + intake log)

**Medications reuse this whole subsystem via `Supplement.kind` (`supplement`|`medication`).** The
regimen/intake/adherence/reminder/history machinery is kind-agnostic; the Medications page is the
Supplements UI parametrized by `kind` (web `<SupplementsPage kind="medication"/>` at `/medications`;
Android `SupplementsScreen(kind=…)` + `Dest.Medications`). List/catalog endpoints take a `kind` filter;
medications add encrypted `route`/`prescriber` payload fields. Reactivating (`active=true`) clears
`ended_on`, unless the request sends a new one: "Start taking again" on a **course** asks how long this
time (its last length filled in) and sends that end, so the new period ends too. When you change supplement behaviour, it applies to medications too — keep them in lockstep.
**Course vs ongoing (`Supplement.is_course`):** a med/supplement is either a
finite **course** (e.g. a 7-day antibiotic — `ended_on` is the planned last day, set at creation,
and its reminders carry `recurrence_until=ended_on` so they stop then via `set_reminders(..., until=)`)
or an **ongoing** regimen (no end). `SupplementOut` derives `course_complete` (past its end) +
`days_remaining` (days left; 0 = today; null for ongoing). Clients show an Ongoing/Course toggle +
"length (days)" input (computing `ended_on` = start + length − 1 inclusive), label "Course · Nd left/
complete", and drop completed courses out of the active stack (`active && !course_complete`).
An end before the start is a 422 (`RegimenDatesReversed`) when an item is added, edited or filed from the
Inbox. An edit is checked on the merged dates and only when it changes them, so a row stored reversed
before the check stays editable. Stopping is never refused: an end before the start then says the item never began.
Restarted ahead of its planned start, an item still begins on that day.
`is_course` rides the portable archive. Twin UI: web `AddSupplementDialog` (`RegimenState.isCourse/
courseDays`) ↔ Android `SupplementsScreen` (`courseEnd`/`courseDaysBetween`).

`app/models/supplement.py` (`Supplement`, `SupplementIntake`, `SupplementCatalogItem`,
`FREQUENCIES`), `app/services/supplement.py`, `app/services/dose_schedule.py`,
`app/api/supplement.py`. A
supplement-stack tracker: a **regimen** of what you take regularly + a **log** of
doses + adherence review. Tiering mirrors nutrition/medications: a `Supplement`'s
**schedule** (`active`, the `schedule` JSON, the derived `frequency`, `started_on`/`ended_on`)
is Tier-0 so "due today" and adherence compute without a key, while the **name + dose** ride a Tier-1
`payload_ciphertext` (JSON `{name, brand, dose, dose_unit, form, timing, intake_timing,
source_url, notes}`, AAD-bound to `supplement:<id>`, decrypted through the audited
boundary) — revealing, like a medication.
**`SupplementSpan` (Tier-0) is the period HISTORY those two date columns
cannot hold.** Reactivating a supplement clears `ended_on` by design
(`app/services/supplement.py`), so a drug taken Jan–Mar, stopped and restarted in August used
to read as one unbroken band from January — which overstates exposure exactly where a
before/after read of a chart depends on it. The new table records each contiguous period and
is exposed as `SupplementOut.spans` (oldest first, batched via `spans_by_supplement` — never
per row). It was added **additively**: `started_on`/`ended_on` keep meaning "first start" and
"end of the current period", so `course_complete` and `days_remaining` are
untouched; adherence scores only days inside a period (`scored_days`). Maintained from four write paths (create / deactivate / reactivate / date-edit),
rides the portable archive **nested** under its supplement (like `lab_results` under a panel,
so import re-parents it with no separate data file) and `BACKUP_TABLES`. It backs the
measurement-chart **regimen overlay** (twin `web/src/lib/regimenOverlay.ts` ↔ Android
`ui/RegimenOverlay.kt` ↔ iOS `UI/RegimenOverlay.swift`; the offline viewer renders it too).
**`Supplement.exclude_from_processing` ("Keep
private", Tier-0) mirrors `MedicalRecord`'s flag**: a private med (birth
control/HRT/PrEP) is filtered from EVERY supplement egress — the physician report
(`report_share.py`), the caregiver digest + derived adherence signals (`caregiver.py`), and
the assistant's structured context (`rag/structured.py`); rides the portable archive; web
defaults it from `Family.default_private`. When you add a new path that reads supplements,
filter `exclude_from_processing` (the Tier-2-holds-on-every-egress invariant). See
`tests/test_reproductive_privacy.py`. `timing` is the
legacy *when* time-of-day label (morning/noon/afternoon/evening/night/bedtime) — per-dose slot
labels in the schedule replaced its dropdown, and a stored value is shown only where no slot
carries a time or label; **`intake_timing`**
is the food relationship (`INTAKE_TIMINGS` in `app/schemas`: `no_preference`/`with_food`/
`empty_stomach`/`before_food`/`after_food`/`with_water`) — a dropdown that replaced the old
boolean `with_food` (back-compat: a legacy `with_food=true` row reads as `intake_timing=with_food`);
medications carry the same `intake_timing` key in their `details`. `source_url` is an optional
product/source link. Labels live in one helper per client (`web/src/lib/supplements.ts`;
a Kotlin `intakeTimingLabel` in `SupplementsScreen.kt`). A `SupplementIntake` is one logged dose (Tier-0: `supplement_id`
+ `taken_on` + `source` + `status`; the sensitive name lives on the supplement). `status` is `taken` or
`skipped` (`INTAKE_STATUSES`): a skipped dose answers its reminder and carries no amount, but uses no
supply and counts as not taken in adherence, the caregiver figures and the hubs (whose payloads leave
it out). The history keeps it as "Skipped". One dose answers one reminder (`log_intake`): a dose
logged as taken replaces the skip it makes wrong (without a named reminder: unless another is due
within an hour or before), and a skip of a dose that is already answered adds
nothing and returns that answer. The skip's own row becomes the taken dose. The assistant and a
token without the `supplements:read` scope only add (`add_only`): both cases refuse them (409 `dose_answered`). The
`SupplementCatalogItem` is Tier-0 reference data (NULL `family_id` = a seeded common
supplement; ~34 are seeded) for quick-add.

**Structured identity (built — class + FDA UNII + DSLD catalog).** A supplement is no
longer just a free-text name. Two axes, both optional (free text always works — the
`condition_catalog` philosophy): **(1) ingredient class** — a Tier-0 `Supplement.supplement_class`
(`SUPPLEMENT_CLASSES` in `app/schemas`: vitamin/mineral/botanical/enzyme/probiotic/amino_acid/
fatty_acid/protein/other; a class reveals nothing so it's Tier-0), **auto-derived server-side**
from the name via `classify_supplement` (`app/services/supplement.py`) when not supplied, user-
overridable, and always populated in `SupplementOut` (derived from the decrypted name for legacy
rows with a NULL column). Nattokinase → `enzyme`. The name→class rules are a **three-way twin**
(backend `classify_supplement` ↔ `web/src/lib/supplements.ts classifySupplement` ↔ Android
`ui/SupplementsScreen.kt classifySupplement`). **(2) FDA UNII coded substance** — stored exactly
like `MedicalRecord`'s coded concept: Tier-0 `Supplement.code_system` (`'unii'` when coded, reveals
nothing alone), while `unii_code`/`unii_display` ride the Tier-1 `payload_ciphertext` (as revealing
as the name). Both ride the portable archive. The **catalog** mirrors `FoodCatalogItem`: extended
with `source` (`seed`/`custom`/`dsld`) + `external_id` + `unii` + a pg_trgm GIN on `lower(name)`
(curated seeds carry verified UNIIs — Nattokinase `H81695M5OP`, CoQ10, etc.).
Quick-add from the catalog now carries the row's class + UNII onto the regimen. **DSLD bulk import**
(`app/services/supplement_import.py`, mirroring `food_import.py`/`code_import.py`): the operator
loads the NIH ODS Dietary Supplement Label Database (125k+ labels → ingredients + UNIIs) into the
catalog — streamed server-side, searched locally with **no per-lookup external call**. DSLD is
**operator-provided (no default URL, licence-gated like SNOMED)**: CLI `dossiermd import-dsld
--file <dump>`, worker `bulk_supplement_import_job`, admin `GET /admin/supplement-sources` +
`POST /admin/supplement-sources/dsld/import` (`SupplementSourceStatus`). The
ingestion UI lives ONLY in the operator console (`admin/src/pages/DataSourcesPage.tsx`), never the
patient clients. **Medications share the model**, so the class/UNII columns apply to `kind='medication'`
too (a med-specific RxNorm coding path is deferred — tracked as an issue).

**The dose schedule is the source of truth.** `Supplement.schedule`
is a Tier-0 JSON `DoseSchedule` (`app/schemas`): `pattern` (daily | weekdays | interval | monthly |
cycle | as_needed), `every`, `weekdays` (Mon=0), `month_day` (1–28 — the recurrence engine clamps
29–31), `cycle_on`/`cycle_off`, `anchor_date` (the phase reference; the server always fills it),
`slots` (1–12 of `{time "HH:MM" | null, label}` — labels like `with_breakfast`/`bedtime` are Tier-0,
they say no more than the clock time), `remind`, and `tz` (the IANA zone the times are in; null = a
legacy, day-granular schedule). The pure logic is a **five-way twin** — `app/services/dose_schedule.py`
↔ `web/src/lib/doseSchedule.ts` (the offline viewer imports it) ↔ Android `ui/DoseSchedule.kt` ↔
iOS `UI/DoseSchedule.swift` — pinned by one shared fixture table; validation, `effective_schedule`,
`reminder_event_specs` and `local_today`/`due_at` are server-only. **`frequency` is DERIVED**
(`derived_frequency`: daily / twice_daily / thrice_daily / weekly / as_needed, else `custom`) and
rewritten on every schedule write, so old apps and `/api/v1` keep a coarse summary; nothing
computes from it. A row without a schedule or an archive/snapshot
without `schedule` is read through `effective_schedule` → `legacy_schedule` (more distinct reminder
times than the frequency implies add slots, so no stored time is dropped). Every surface renders
`describeSchedule` ("Mon, Wed, Fri · 08:00") — stack cards, Me page, physician report, emergency
card, the assistant snapshot, record-explanation evidence and the offline viewer — and the one
editor is `DoseScheduleEditor` (web ↔ Android `ui/DoseScheduleEditor.kt` ↔ iOS
`UI/DoseScheduleEditor.swift`), in the add AND edit dialogs for both kinds. **Legacy-write
protection** (`apply_schedule_write` — old apps re-send `frequency` + `reminder_times` on
every save): (1) a `schedule` in the request wins and the legacy fields are ignored; (2) else a
`frequency` that differs from the derived one rebuilds the legacy schedule it means in the current
`tz` — never from `custom` (that would erase a rich schedule), and a frequency alone never switches
reminders back on; (3) else `reminder_times` that differ from the current timed slots replace the
slot times (`[]` = reminders off with the slots kept; a label survives where its index and time
still match; untimed slots pad the given times back up to the current dose count — the request's
frequency is by now the current one or absent, so it names no other count; a paused item's echoed
`[]` is ignored, and so are the `reminder_times` of a request whose `frequency` is `custom` — an
older app build shows no reminder picker for a frequency it doesn't know and always sends `[]`,
which would otherwise switch a rich schedule's reminders off); (4) else the schedule is untouched
and **no reminder is rebuilt** — nor is one when a new client re-sends an unchanged `schedule`.
`frequency: "custom"` without a `schedule` is a 422 on CREATE only (`SupplementCreate`); an edit
(`SupplementUpdate`) accepts it as the no-op it is, since old clients echo the derived value back.
**Edits keep the schedule's timezone:** every client's edit dialog sends the stored
`schedule.tz`, and only a tz-less (legacy) schedule takes the editor's zone (account timezone,
else device) — so a family member in London correcting the dose on a Sydney user's item never
moves their 18:00 reminder. The editor's helper line names the zone the schedule will use ("Uses
your time zone: X" when it is the viewer's own, otherwise "Times are in X"), and beside another
zone a "Use London time" button (`setZone`) moves the times to the viewer's own, the only way a
stored zone changes. Doses keep their dates in that move, except that none may be dated after the new
zone's today (`_pull_back_future_doses`), or it would hide tomorrow's reminder (a dose stays when today
is no dose day, and so does the last one of a course or of a run of dose days); the hint asks the person
to check today's doses. Legacy rule (2) keeps
the current `tz` for the same reason. **An emptied optional field clears it:** in a PATCH an
explicit `null` clears an optional payload field (`update_supplement`'s `cleared` list) while an
omitted key is unchanged; web (`x.trim() || null`), Android (`toBody(clear =
EDIT_OPTIONAL_FIELDS)`) and iOS all send `null` for exactly the fields the user emptied on the
form — never for a field the form doesn't show, and never for a non-empty value that fails to
parse (a decimal-comma dose "2,5" is parsed, not nulled).

**One day basis — the schedule's own day.** Every "today" an item is judged or dated on is its
schedule's day: for a schedule with a `tz` that is `local_today(tz, now)` (`schedule_today`), the
same date its timed reminders are keyed on; a tz-less (legacy) row is on the CALLER's account day
(`account_day(User.timezone, now)` — the viewer's day every client counts it on), and on the UTC
date when the account has no zone, as `count_day_zone` reads it (the clients then use the device day,
which the server cannot know). Server-side jobs with no caller (reminders, the caregiver digest, the adherence-drop cron)
keep the server date for a tz-less row.
An item added, resumed or stopped with no date of its own is dated on the same day, so its first dose never precedes its period.
Reminder times sent without a zone, when an item is added or its schedule changes, are stored in the item's own zone, else the account's, so the reminder worker is on that day too.
`list_supplements` computes `doses_today`, `taken_today`, `due_today`, a course's end and the adherence
window per row on it, the bell and the refill-alert scan judge a course's end on it too, the caregiver overview / digest trigger / adherence-drop cron judge each item's window
on it, and every "log now" path — `POST …/supplements/{id}/log`, the public API's
`POST /api/v1/supplements/{id}/log` and voice apply — stamps it when no `taken_on` is sent (the
date of `taken_at` in `tz` when one is sent). Both log routes and the patient MCP share `intake_day`, which
also files a zoneless legacy schedule's `taken_at` (which always carries a zone itself: one without is a 422) under its account-day date and clamps to today — the
offline-replay rule in "login security & offline vault" — so a "Taken" tapped at 21:05 in Los Angeles counts
for the day its 21:00 reminder belongs to, not the server's UTC tomorrow, and the reminder clears. A
client that sends `taken_on` (the quick dose form and "Earlier…") works it out the same way with the
`quickDoseDay` twin, also for a date the person picked. The
clients never trust the server's `due_today` for this (it stays in the API for other consumers):
the `isDueToday` twin decides from the schedule on the schedule's local day —
`isDoseDay(scheduleOf(s), todayIn(schedule.tz))`, a zoneless legacy schedule on the viewer's own
day — so an offline snapshot from yesterday still answers correctly.
`SupplementOut` carries the effective `schedule` (always present), the derived `frequency`,
`due_today` (`is_dose_day(schedule, day)` on that day), `doses_today` (taken) and `skipped_today` + `target_per_day` (doses per
dose DAY = the slot count, so weekly is 1; null only for as-needed) + `taken_today` (`doses_today >=
(target_per_day or 1)`) + **schedule-aware** `adherence_30d` (`compute_adherence`: `min(1, doses
taken / Σ expected_doses(schedule, day))` over the days the item was active in the 30 ending on
that day — twice-daily needs 2 doses/day, Mon/Wed/Fri expects nothing on the other days, a new item
isn't penalised for days before it started, a pause between two `SupplementSpan`s expects nothing,
days before `schedule_from` — the day after the last edit that changed the doses — are left out
because an older schedule set them (an edit on the item's first day, or within a day of creating it
in the app, is a correction and leaves nothing out), and a dose still due today is not missed yet; null for as-needed, and — the minimum-history floors
`_MIN_ACTIVE_DAYS`/`_MIN_EXPECTED_DOSES` (3 and 3) — for a scheduled item active fewer than 3
days or with fewer than 3 doses expected, so a medication added today never reads 100% or 0%; ONE
definition, shared with the adherence-drop cron and the caregiver overview/digest, which score 14
days and widen to 28 for an item with too few doses in 14 (weekly;
`supplement_adherence_window_days` names the window used); their "tracked" count
uses `has_measurable_schedule` so an unscored monthly item still counts) + `reminder_times` (the distinct clock times
of its reminder events — except a paused `remind` item, which has none: it reports its schedule's
timed slot times, the ones reactivation re-arms, so an old client echoing them isn't read as
"reminders off") + `reminder_times_by_day` (yesterday to six days ahead, only the days whose reminders are
at other times: a cycle has one event per on-day, so one can be moved alone; the phones' `reminderTimesOn`
reads it) + `reminder_event_id`. A non-dose day reads "Not due today", never a 0/1.
**"As needed" means pattern `as_needed`, nothing else:** a scheduled item with
`adherence_30d == null` (too little history, or nothing expected yet — created on a non-dose day,
or between an every-N-weeks item's doses) shows the `ADHERENCE_NO_HISTORY` copy ("Not enough
history") on web, Android, iOS and the viewer, never "As needed"/"PRN".
**The "Today" control is additive (one concept on both clients):** a single "Log
dose" button records one intake per tap (stamped with the time), an `n/target`
indicator shows progress *without ever capping logging*, today's doses are listed as
chips each with its own ✕ to undo, and "Earlier…" backdates a forgotten dose
(`SupplementsPage` web, `TodayControl`/`DoseChip` Android). It never overloads a
second tap as "delete" — removal is always the explicit per-dose ✕. **Logging is
fully decoupled from reminders** (`log_intake` no longer advances/completes any
event — that entanglement caused phantom wrong-day intakes and double counts).
**Reminders reuse the calendar but are a *living schedule*, never "consumed":** when
`schedule.remind`, `set_reminders` creates **one recurring `CalendarEvent` per TIMED slot**
(`event_type=supplement`, via `reminder_event_specs`): `daily` → every day; `weekdays` → every
`every` weeks on those weekdays; `interval` → every `every` days; `monthly` → every `every` months.
**A cycle needs no calendar-schema change: it is N events** — `cycle_on` events per slot, event *i*
starting on the first day ≥ today in phase *i* and repeating every `cycle_on + cycle_off` days, so
every client's existing recurrence expansion draws it (capped at `cycle_on × timed slots ≤ 400`).
Each event carries `timezone = schedule.tz` (clock-time delivery — see "calendar & reminders"),
starts on the first dose day ≥ today in that zone and never before `started_on`, stops at
`recurrence_until = ended_on` for a course (a cycle phase starting after the course ends is never
armed), and is titled `Take {name}` for non-private items, or `Medication reminder` /
`Supplement reminder` for private items. A rename or privacy flip retitles existing events,
including history. Direct calendar edits and recurring-event writes also use the current
regimen's canonical title under the family crypto lock. Backup restore retitles private items'
events inside the restore transaction.
PAT events and search filter linked private reminders before decryption, and cached search
events must still exist in the caller's family and be permissible. Reminders are
rebuilt only when the schedule changes, the item is reactivated, or a course's end moves. A
supplement reminder's per-day doneness is **computed from intakes**: `list_notifications`
suppresses it once logged doses cover it (`covered_dose_reminders`: each dose uses up the day's
earliest reminder, after any slots without a time, or the one it answered; all are covered at the target
`max(1, expected_doses(schedule, day))`) or once its day is past, and `advance_due_reminders` rolls
the single row forward to the next occurrence (in place, no spawned rows — `roll_reminder_forward`)
from the `tick_reminders` cron, so daily nudges keep coming without a dose-log having to roll them.
Completing a supplement reminder from the calendar (`_resolve`) just logs an intake for the day the
request names (once per reminder and day) and rolls the row forward (it does **not** spawn a "completed" occurrence the way non-supplement
recurring events do). **Deactivating (`active=false`) clears its reminders** (`clear_reminders`) so
it stops nudging, and **reactivating re-arms them from the stored schedule** (they used to be lost
for good); deletion cascades them via FK. As defence-in-depth, `list_notifications` also suppresses
any supplement reminder whose supplement isn't `active`, so a deactivated supplement never produces
a "no longer available" notification.
Endpoints: `GET/POST/PATCH/DELETE .../supplements`, `POST .../supplements/{id}/log`,
`GET/DELETE .../supplement-intakes`, `GET .../supplement-catalog`. "Save to my medications/supplements" is
`save_to_catalog` on the create: the family's own catalogue row is stored in the item's transaction, so a
corrected or confirmed entry never leaves a second or an outdated one. The catalogue is the whole family's and
not encrypted, so a private item is never saved there, the box is hidden while Keep private is on, and turning an item
private takes the family's own entries of its name out. Realtime
resource: `supplements` (+ `events` when a reminder changes). Frontend: web
`SupplementsPage` + `AddSupplementDialog` (catalog search / custom + the `DoseScheduleEditor` + a
"Food" `intake_timing` dropdown), Android `SupplementsScreen`, iOS `SupplementsScreen` — each: a "My
stack" with the additive today control (Log dose + `n/target` progress + removable per-dose chips +
backdate), per-item adherence, and history; an empty page shows the first-run `PageSetup` and, once
skipped (or for a read-only viewer), the canonical `EmptyState` — never a second blurred overlay.
**Quick add → "Log a dose"** (web `QuickDoseDialog` ↔ Android `ui/QuickDoseSheet.kt` ↔ iOS
`Screens/QuickDoseSheet.swift`) logs a dose of an item the header's active person already tracks
(`POST …/supplements/{id}/log`); its "Add a new medication/supplement" links navigate to
`/medications|supplements/<person>?do=add-supplement`. The free-text `LogDoseDialog` (the ad-hoc
`DoseLog`) stays only on the person page / condition hub `DosesCard`.
**Intake history is a GitHub-style calendar heatmap**
(weeks × 7 days) with a **30D/90D/1Y window**, coloured per day **none / partial / full**
from that day's `expectedDoses` (so a twice-daily's morning-but-not-night day reads as partial,
and a non-dose day with no dose is neutral, never a miss — `adherenceDayLevel`),
month labels, and a legend — on every client. **Click-to-backfill:** tap a missed day to
log a dose dated to it (`taken_on=<day>`), tap a logged day to remove the latest — so
forgetting for a few days is one tap per day to fix; web cells hover-show the date + the
day's intake **times** and recorded amounts, Android and iOS list recent days with the same; "Earlier…" still logs a
precise past time/dose. Supplements + their intake history **round-trip
through the portable archive** (`app/export/portable.py` build + import; re-encrypted
under the target key) carrying the effective `schedule` (an archive without one falls back to
`legacy_schedule`, as a live row without one does); reminder events aren't exported — the import
re-arms them from the schedule for every ACTIVE `remind` item (`days_before=0`). Import reads a
schedule through `archived_schedule`, never `effective_schedule`: an unknown `tz` is dropped alone (a reminding item takes the importer's account zone), and
`custom` never reaches `legacy_schedule`. An import always copies the whole person, so an item whose
exact reminder (same name and dose, same moments) that person already gets (`_existing_nudges`, read from the reminder events: same id, or name and exact birth
date) is stored with `remind` off; a move-out copy keeps its reminders. The counts
`schedule_zones_dropped` / `schedules_unreadable` / `duplicate_reminders_off` reach the person
through `importLeftOut` (a background import's row: `importSummary`). The offline
viewer renders `describeSchedule` and computes adherence with `expectedDoses`. The encrypted
`backup` carries the rows as they are (`BACKUP_TABLES`: supplements, intakes, spans, and the
reminder `calendar_events` with their `timezone`); the older JSON `export`/`/import` carries
records/docs only.

**Supply and refill alerts** (`app/services/supply.py`, the stock routes and `_alert_low_supply` in
`app/api/supplement.py`). An item can track how much is left, so the app says when a refill is due.
- **The ledger.** `SupplementStockEvent` (`supplement_stock_events`) has four kinds: `count` and `refill`
  (entered by the person), `dose_size` (written by the server whenever `per_dose` is set or changed) and
  `rebase` (written only by archive import). `recorded_at` is the DATABASE clock, so an app/DB
  clock skew can't hide a dose logged after a count; ledger order is `(recorded_at, id)`. The quantity and
  its unit ride a Tier-1 payload (AAD `supplement_stock_event:<id>`); the only Tier-0 data are
  `Supplement.tracks_supply`, the event kind and `recorded_at`. The item's settings (`unit`, `per_dose`,
  `pack_size`, `warn_days`, `warn_left`) are in the supplement's own Tier-1 payload under `supply`.
- **Derivation.** On-hand is never stored. It is the latest count (or rebase), plus the refills after it,
  minus the doses the server recorded after it (`created_at` after the count's `recorded_at`, and not
  dated before the count's day), each at the dose size in force when the server recorded it. Server clocks
  only: a phone's `taken_at` never moves a dose across a count. This lives once, in
  `app/services/supply.py` (`on_hand`, `project`, `supply_by_supplement`), server-side only; every client
  only formats `SupplementOut.supply`. Dose text the server can't read exactly counts as one usual dose.
  The list read COUNTS the doses with no dose text in SQL (per dose size in force) and decrypts only
  the few that carry one, so its cost never grows with doses taken as prescribed since the count.
- **Removal.** Only the latest `count`, or a `refill` recorded after it, can be removed (`removable_ids`,
  and `StockEventOut.removable` is exactly what DELETE accepts). Unit lock: a count that changed the unit,
  or whose previous count or rebase is in another unit, is never removable (`changes_unit`; 409
  `supply_event_locked`). Each entry stores its own `unit` and `StockEventOut.unit` carries it, so a
  history row prints in the unit it was recorded in. A row written before the per-entry unit existed has no stored unit and reads
  as the item's current unit (tracked as an issue).
- **Endpoints.** `GET/POST .../supplements/{id}/stock` and `DELETE .../stock/{event_id}`. Each charges the
  family's closed per-family budget `admit_supply_stock` once the caller is authorised, before any item
  lookup, lock or decrypt. The POST takes an `Idempotency-Key` (form kind `supply_stock`): a replay answers
  with the item as it now stands and writes nothing, and a key reused on another item is a 409. Writes
  take the family crypto lock; 409 `supply_not_tracked` while tracking is off. The POST's
  `expected_unit` is the unit the person was shown when the dialog opened: when the item is counted in another
  one by now it answers 409 `supply_unit_changed` with the current `unit` and stores nothing, so "30" typed as
  tablets is never kept as 30 ml. The dialogs keep the amount, show the new unit and send under the same key. Settings go through
  `PATCH`/`POST` on the supplement itself (`SupplementUpdate.supply`): a `SupplyIn` object REPLACES all
  five settings, `null` stops tracking.
  The PATCH's `supply.on_hand` is a COUNT, so `edit_supplement` takes the same optional `Idempotency-Key`
  (form kind `supplement_edit`): a replay answers `_find_out`, applies and publishes nothing, and a key
  reused on another item is the same 409.
- **Alerts** (ADR-0088). Raised inside `GET .../supplements`, with the keys that read carries: no job can open
  a family whose keys live on its devices. When the list shows a non-private item low or out that has no
  alert yet (`items_to_alert`: one Tier-0 query, and none while nothing is low), and the login may write to the family
  and is not the demo's, `_alert_low_supply` ends the read's transaction and runs `raise_supply_alerts`. That takes
  its own try-lock per family, never the family's exclusive lock (parallel reads would starve it), then
  `find_supply_alerts`, which has the last word: the list is judged on the reader's day, the alert on the item's.
  An item that check found nothing wrong with is checked again after a minute (`_recheck_at`, per process). The check waits
  at most half a second for a writer of the family. A failure is logged, never fails the read, and the next read tries again. Stock only falls through a logged dose, so nothing is missed while nobody logs. Doses logged without keys (a
  widget, "Taken" on a notification) are judged at the next read that has them. The server stores no
  run-out date: that is health data. Writes need no hook: they publish `supplements`, and open clients read the list again.
  `find_supply_alerts` works per
  family, takes the family shared read lock first, and decrypts only non-private items
  (`source_predicate`: an `exclude_from_processing` item gets in-app status only, never an alert). It
  raises `supply_low` / `supply_out` `Notification`s: family-shared, textless (`source_record_id` is the
  item), `due_at` held to 09:00–21:00 on the item's own day basis (`alert_due_at`). Dedup is existence:
  any alert of that kind for the item, read or not, blocks another, and a `supply_out` blocks a
  later `supply_low`. They are cleared (`clear_supply_alerts`) on any stock write, supply-settings change,
  flip to private, deactivation and delete, so the next low starts a fresh episode; each of those paths
  also publishes `notifications`. The audit rows name the `supply-alerts` worker
  principal, as the packing on a read names its own; it is in the secops `WORKER_NAMES`.
- **Archive.** The portable archive carries each item's settings, an export-time `supply` snapshot and the
  ledger nested under it (with units). Import writes the ledger, then one `rebase` per tracked item at the
  snapshot on-hand, stamped by the database clock after the re-created doses, so those doses are never
  subtracted again. Imported instants at or after the import move to just before it
  (`_kept_instants`), so the rebase always outranks every imported count. A malformed `supply` is refused
  before anything is written. The offline viewer shows supply as of export and the ledger.
- **Public egress.** `/api/v1`, the hubs glance, voice and the patient MCP connector (its regimen read
  `app/mcp_patient/reads.py` `regimen`, behind get_medications, search, fetch, the prompts and the
  log_dose preview) never compute or return supply (`list_supplements(include_supply=False)`). The public model is a supply-free `SupplementOut`, so
  the PAT contract and its reviewed digests are unchanged. Voice cannot record a refill or a count.
