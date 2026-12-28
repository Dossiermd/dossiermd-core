# Architecture: exercise / workouts

**Exercise is a nav HUB** (like Regimen/Reproductive), split into per-type sub-pages: **Overview**
(`/exercise`, all types — the person-page card + `onOpenExercise` deep-links still land here),
**Strength** (`/exercise/strength`), **Cardio** (`/exercise/cardio`), **Classes**
(`/exercise/classes`, flag `exercise_classes`), **Sport & other** (`/exercise/sport`). One component
+ a `view` prop (web `ExercisePage(view=)` ↔ Android `ExerciseScreen(view=)`, mirroring
`SupplementsPage(kind=)`); each view filters sessions/routines by the `activityView` twin
(`web/src/lib/workouts.ts` ↔ `ui/ExerciseScreen.kt` — every `activity_type` maps to one view;
strength is the catch-all) and composes the shared cards, hiding irrelevant ones (no volume/muscle
on cardio; distance instead of volume; etc.). Logging is **not** fragmented — every sub-page opens
the same `AddWorkoutDialog`, pre-defaulting the activity to the view's family. **Attended classes:**
a class = a `WorkoutSession` with a classes-family `activity_type` + Tier-1 payload
`class_name`/`studio`/`instructor` (the session payload is JSON, so **no migration**) — surfaced in
the logger (shown only for class activities) + a Classes-view stats card. **Booking:** a booked
class is a `CalendarEvent(event_type="class")` — reuses the
calendar's reminders + weekly recurrence + resolve (attended/cancelled/missed); the Classes view
lists upcoming classes, "Book a class" reuses `AddEventDialog(defaultType="class")`, "Attended"
resolves the event. **Book a class for 1+ people at once:** the shared `AddEventDialog` takes
`allowMultipleMembers` (+ `defaultMemberId`) — the class-booking path shows a multi-person picker
(web checkbox list ↔ Android `MultiChipRow`) and **fans out client-side**, creating one independent
`CalendarEvent` per selected member (each its own reminder + resolvable separately; no linked
"booking group", no schema change — the events are independent by design). Web reports partial
failure ("Booked for 2 of 3"); the Android caller loops `createEvent` per id via `onSaveMembers`.
Server-side `activity_type` filtering + auto-logging a session on attend are deferred
(tracked as issues).

**Cloud connector seam:** `app/services/connector_activity.py` writes through the canonical
workout services, with identity `(member_id, source, external_id)` (`source` = provider key,
`source_app` = provider label). The partial unique index `uq_workout_sessions_member_source_external`
applies when `external_id IS NOT NULL`. The internal-only Tier-1 `vendor_sha256` makes an identical
replay "unchanged" (no write or invalidation); patient fields (`notes`, class metadata, exercises)
survive replays, and edits to vendor-owned fields survive until the vendor record changes.
The seam reuses one cipher per sync via `family_cipher_scope`; the fingerprint never reaches
API/portable/viewer output, while encrypted backup retains it.

`app/models/exercise.py` (`ExerciseCatalogItem`, `WorkoutSession` → `WorkoutExercise` →
`WorkoutSet`, `WorkoutGoal`), `app/services/exercise.py`, `app/api/exercise.py`
(5 tables + pg_trgm GIN on `lower(name)` + ~94 seeded exercises). A
workout diary mirroring nutrition, unified across **strength and cardio** by a single
`measurement_type` discriminator on the catalog item (`weight_reps` / `bodyweight_reps` /
`weighted_bodyweight` / `assisted_bodyweight` / `duration` / `distance_duration` /
`reps_only`, stored `native_enum=False`) — it decides which set fields are meaningful and
how volume/e1RM/pace compute. The **catalog** (seeded common exercises + a family's custom
ones; `family_id IS NULL` = global) is Tier-0 reference data, searched server-side with
accents folded and the best name match first (whole name → whole words → start of a word →
letters inside a word, then custom, verified, name). The **diary** is a session hierarchy:
`WorkoutSession` (Tier-0: member,
`performed_on`, `activity_type`, `status`, `source`, ordering) → `WorkoutExercise` (Tier-0:
`catalog_item_id`, `measurement_type` snapshot, `position`, `superset_group`, `rest_seconds`)
→ `WorkoutSet` (Tier-0: `position`, `set_type` warmup/working/drop/failure/amrap,
`completed`). The **performance numbers** (weight, reps, distance, duration, RPE/RIR, set
note; the exercise name; the session title/notes) are **Tier-1**, each row's
`payload_ciphertext` AAD-bound (`workout_session:<id>` / `workout_exercise:<id>` /
`workout_set:<id>`), decrypted only through the audited boundary. **Volume / estimated-1RM /
personal records / MET-calories / active-minutes are computed CLIENT-SIDE** over the
decrypted diary and never stored as authoritative columns (so the three clients can't drift)
— warm-ups and incomplete sets are excluded from stats by default. Goals are **weekly** (WHO
150 active minutes). Endpoints: `GET/POST .../exercise-catalog`, `GET/POST/PUT/DELETE
.../workout-sessions` (PUT replaces the whole session — a workout is edited as one unit),
`GET/PUT .../workout-goal`. Realtime resource: `workouts`. The shared math/labels live in ONE
place per client (`web/src/lib/workouts.ts`; Kotlin helpers in `ExerciseScreen.kt` — e1RM
Epley/Brzycki, volume, MET calories, pace, the measurement_type→set-field map; iOS twin:
`Screens/ExerciseCards.swift`). The exact-seconds core `sessionDurationSeconds` /
`sessionDurationSecondsK` uses supplied route `moving_seconds` (zero included) → Strava
`duration_min` (zero included) → positive started/ended span → positive `duration_min` →
completed duration sets. Minutes wrappers divide by 60 without rounding; pace, PRs, calories
and aggregates keep that precision until display. The report's `duration_seconds` in
`app/services/report_share.py` follows the same rule (an additive report field). Frontend: web
`ExercisePage` + `AddWorkoutDialog` (session→exercise→set editor with "previous" auto-fill
from the last session of each exercise) + `ExerciseGoalDialog` + `ExerciseCard` (person page);
Android `ExerciseScreen` + `PersonExerciseCard`. Workouts **round-trip through the portable
archive** (`app/export/portable.py` build + import + offline-viewer "Workouts" tab) and the
encrypted `backup` (`BACKUP_TABLES`; not in the older JSON export, like supplements) and have
**help articles** on both
clients (web `help/content/exercise.tsx`, Android `HelpContent.kt` "Exercise" category).
**Reusable routines** are built too — `WorkoutRoutine` (Tier-0 template):
"Save as routine" from the editor, "Start" a routine (pre-fills the editor), "Repeat last
workout"; `GET/POST/PATCH/DELETE /workout-routines`, realtime `routines`, web + Android UI, and they
round-trip through the portable archive. **Per-exercise progression + PRs** (nouta-inspired):
pick an exercise → estimated-1RM/top-set chart + a PR board (best weight/e1RM/volume/reps),
computed client-side via `exerciseProgression`/`exercisePRs`/`exerciseNames` in
`web/src/lib/workouts.ts` ↔ Android `ui/ExerciseScreen.kt` (twins). **Multi-day training plans**
— `WorkoutPlan` (Tier-0: ordered `days` JSON, each `{label, routine_id}`);
`GET/POST/DELETE /workout-plans`, realtime `plans`, web `PlansCard`/`CreatePlanDialog` + Android
`PlansCard`/`CreatePlanDialog`, an "Up next" heuristic (day after the one matching your last
session title), "Start a day" pre-fills the editor from its routine; rides the portable archive
(routine ids remapped on import). **Share + copy routines across families** — opt-in
`WorkoutRoutine.shared`: `GET /connections/{id}/shared-routines` +
`POST /connections/{id}/copy-routine` (gated by accepted connection; the required `family_id`
query names the caller's side; copies a fresh, private, owned routine into that family). Web/Android: a "Share" switch per routine + a "Copy from
family" card. A **rest timer** (per-exercise `rest_seconds`,
auto-starts a countdown on set-complete, skips drop sets) and an **interactive live session**
("Start workout" → running clock + tick-as-you-go + auto rest timer + Finish stamps
`started_at`/`ended_at`) are built on both clients. The **device-sync batch** (`/measurements/batch`)
validates each reading individually and skips/logs bad ones (e.g. a future `measured_at` from clock
skew) rather than 422-ing the whole sync. Still deferred (tracked as issues):
rich superset UI, RPE column, device import, profile mirroring, live-session in-progress
persistence, and an exploratory on-device activity classifier.

**Phone workouts (Health Connect).** `POST .../workout-sessions` with `source: "health_app"` may carry
`distance_m`, `calories` and `external_id` (Health Connect's record ID). A second copy of an ID answers
409, so a workout whose totals change or arrive in Health Connect after it was synced keeps the first
values. A route's own distance wins over `distance_m`. An edit (`WorkoutSessionUpdate`) has none of the
three, so it keeps what is stored.

**GPS routes / maps (cardio: running/cycling/walking) — built.** A `WorkoutSession` optionally
carries a **GPS track**: the coordinates are a **Tier-1** encrypted blob (`route_ciphertext`,
`deferred` so it never loads on the session list; AAD `workout_route:<id>`, distinct from the
session payload AAD), while a **Tier-0 summary** (`has_route`, `total_distance_m`,
`elevation_gain_m`/`_loss_m`, `moving_seconds`, `break_count`) is stored in the clear so the
list/filters/charts work without a key. **NEVER put lat/lng or a bounding box in Tier-0** — a
bbox alone re-identifies home/gym (the Strava-heatmap lesson); the render extent is derived
client-side from the decrypted track. The server computes the summary through the boundary on
write (`app/services/exercise.py` `_route_summary` — Haversine distance, hysteresis-thresholded
elevation gain/loss, moving-time + auto-pause "breaks"). Endpoints:
`POST .../workout-sessions` accepts an optional `route` (points); `GET .../workout-sessions/{id}/route`
lazy-loads the decrypted track (audited); **`POST .../workout-sessions/import`** (multipart)
imports a **GPX or TCX** file (`app/services/route_import.py`, namespace-agnostic XML; **no external
geo calls** — elevation from the file's own `<ele>`, no DEM/geocode; FIT deferred). Routes
**round-trip through the portable archive** (`portable.py` export decrypts + re-encrypts on import).
**Map privacy stance:** web and Android route maps load **OpenStreetMap basemap tiles**.
iOS draws routes on **Apple MapKit** basemaps (`ios/DossierMD/Screens/RouteMap.swift`).
Tile coordinates disclose the approximate route area to the tile server; this trade-off is
disclosed to users. Route coordinates remain encrypted at rest. A self-hosted
MapLibre + `.pmtiles` basemap is a future opt-in `InstanceSetting`. Twin
math: `web/src/lib/workouts.ts` `haversineM`/`routeDistanceM`/`cumulativeDistances`/`elevationStats`
↔ Android `ui/ExerciseScreen.kt`. Renderers: web `components/RouteMap.tsx`
(`RouteMap`/`ElevationProfile`/`RouteCard`) ↔ Android `ui/ExerciseScreen.kt`
(`RouteMapCanvas`/`ElevationCanvas`/`RouteSection`); both surface distance/moving-time/elevation/
breaks. Splits (`routeSplits` and split rows) are web-only; Android `RouteSection` and iOS
`RouteCard` have no split rows. **Still deferred:** the on-device Android GPS **recorder** (live start/pause/auto-
pause/stop — web can't do reliable background GPS, so web is import+viewer only), FIT import, the
MapLibre basemap opt-in, and HR-zone / training-load analytics — tracked as issues.
