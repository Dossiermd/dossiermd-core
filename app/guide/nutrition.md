# Architecture: nutrition / diet diary

`app/models/nutrition.py` (`FoodCatalogItem`, `FoodEntry`, `NutritionGoal`,
`MealPreset`, `Meal`, `NUTRIENTS`), `app/services/nutrition.py`, `app/api/nutrition.py`. A
MyFitnessPal-style food diary. The **diary** is health data: `FoodEntry` keeps
*when/which meal* (member, `logged_on`, `meal`, `position`) as Tier-0 so a day can
be assembled/ordered without a key, and the **food name + nutrients** (already
scaled to the eaten amount) as Tier-1 JSON in `payload_ciphertext` (AAD-bound to
`food_entry:<id>`, decrypted through the audited boundary so the client totals a
day and charts trends). The **catalog** (`FoodCatalogItem`) is Tier-0 reference
data: `family_id IS NULL` = a seeded global/common food, set = that unit's custom
food; search hits both (`GET .../food-catalog?q=`). `NUTRIENTS` is the one tuple of
nutrient columns/keys the catalog columns and the diary payload both agree on (add
a nutrient there + a column). `meal` is `native_enum=False` (varchar). Endpoints:
`GET/POST/DELETE .../food-entries`, `GET/POST .../food-catalog`, `GET/PUT
.../nutrition-goal?member_id=` (one goal per member, lazily created). The baseline seeds ~44 common foods (only when no global rows exist). Realtime resource: `nutrition` (web keys the diary
query `["nutrition", familyId, …]` so SSE invalidation lands). Frontend:
`NutritionPage` (day nav, calorie ring + macro bars vs goal, meals grouped with
per-meal totals, 14-day calorie trend), `AddFoodDialog` (catalog search → scale by
servings, or a custom-food tab that can save to "my foods"), `NutritionGoalDialog`;
shared nutrient/meal helpers in `web/src/lib/nutrition.ts`.

**Meal presets (reusable meals with set macros).** `MealPreset` (Tier-0 like a custom catalog food — a *template*, not a diary record) lets a user save
a meal they eat often (name + default `meal` slot + defined macros JSON keyed by
`NUTRIENTS` + optional `items` memory-text) and re-log it in **one tap**. Family-scoped
(`member_id` notes the creator; any member can log it). Endpoints `GET/POST/DELETE
.../meal-presets` + `POST .../meal-presets/{id}/log {member_id, logged_on, meal?}` —
*log* builds a normal **encrypted `FoodEntry`** from the preset (`log_preset` →
`create_food_entry`; `meal` defaults to the preset's). Realtime resource: `nutrition`.
Frontend: web `AddFoodDialog` "Saved" tab (list + one-tap log + delete + a create-meal
mini-form), Android `NutritionScreen` "Saved meals" card + `CreateMealPresetDialog`.

**External food databases (self-hosted, no per-lookup egress).** The catalog scales
beyond the seeded ~44 by **bulk-importing Open Food Facts + USDA FoodData Central
into `food_catalog_items`** (`app/services/food_import.py`): `source` (`off`/`usda`/
`seed`/`custom`) + `external_id` (dedup/upsert key) + `barcode` columns, plus a
`pg_trgm` GIN index on name so search stays fast at millions of rows. The operator runs `dossiermd import-off/--usda <dump>` (OFF = streamed
JSONL.gz; USDA = streamed native JSON via `ijson`); rows normalise to a per-100 g
serving. **The OFF default is the CSV export** (`iter_off_csv`, reshaped into the JSONL
record so `parse_off` reads both): 1.3 GB gzipped vs the JSONL's 13 GB, and it streams+parses
all 4.5M products in ~2 minutes. **USDA loads from the admin page too**: an empty ref imports
`DM_USDA_DUMP_URLS` (Foundation + SR Legacy release zips), and any USDA `.zip` URL is streamed
straight out of the zip (`iter_usda_zip`, never extracted). **Search ranks by popularity**:
`FoodCatalogItem.popularity` (OFF `unique_scans_n`) orders imported matches
after family-custom and curated foods. Every importer refuses redirects (SSRF guard), so a
default URL must be the final one — OFF's published links 302 to S3. Clients credit Open Food
Facts (ODbL) when an OFF product is on screen, via `FoodCatalogItemOut.source`.
**Lookups never call an external API** — `GET …/food-barcode/{code}`
(`lookup_barcode`) and the existing `food-catalog?q=` search both read the local DB.
The **only** outbound food traffic is the operator's bulk download + an optional OFF
**daily-delta cron** (`off_delta_sync`, gated by `DM_OFF_SYNC_ENABLED`, default off;
tracks a `off:last_delta` marker in Redis). Ingestion is observable in the **admin
panel**: `FoodSourceStatus` (one row per source — status, live
`running_progress`, last import/delta results, schedule, errors) surfaced at
`GET /admin/food-sources` (+ live counts). The admin panel can also **trigger bulk
imports**: `POST /admin/food-sources/{source}/import` ({ref?, max_items?,
require_nutrition?}) enqueues `bulk_food_import_job` (worker, 12h `job_timeout`) which
streams the dump server-side from a URL (OFF defaults to `off_dump_url`; USDA
uses its configured zips) and updates the status row live; `POST …/off/sync` triggers a delta now.
Web `AdminPage` + Android `AdminScreen` "Food databases" card show status + the
import/sync controls. Barcode scanning: Android (ML Kit/CameraX) → `food-barcode` → prefill; web =
search + manual/`BarcodeDetector` barcode entry.

**Estimating a meal (photo or description) + the "approx" data-quality label.** A row now
records HOW its numbers were arrived at: `FoodEntry.source` (`FoodEntrySource`:
manual|catalog|barcode|preset|text_estimate|photo_estimate, varchar so new values need no
migration) + `confidence` (rule-based, NULL unless it is an estimate) + `meal_photo_id`. All
Tier-0, so a day's data quality is summarisable without a key; existing rows read as `manual`.
`MealPhoto` is the plate itself — Tier-1, AES-GCM under the family DEK,
AAD `meal-photo:<id>`, `image_`-prefixed blob columns so the DEK-rotation drift guards see it;
one photo, N entries (`SET NULL`, so deleting a photo never deletes the diary, and deleting the
last entry reclaims the photo). Service: `app/services/food_estimate.py` — tier 1 is
`split_food_description` (pure grammar) + `resolve_fragments` (one bounded catalog query per
fragment, capped at 20); tier 2 asks the sidecar's `POST /food-estimate` for the food NAMES and
re-matches them locally, so our catalog always decides the nutrients. Images are sanitised in a
spawned secret-free child (`app/services/image_sanitize.py` + `image_worker.py`): EXIF/GPS
stripped, ≤1024px, JPEG, **fails closed**. Endpoints (`app/api/nutrition_estimate.py`):
`GET/POST/DELETE …/food-estimate/status|consent`, `POST/GET/DELETE …/meal-photos`,
`POST …/food-estimate` (proposes, writes nothing; an external photo estimate also needs the
photo UPLOADER's consent, `meal_photos.uploaded_by_user_id`, else 409
`ai_photo_uploader_consent_required`) — and the confirm saves through
`POST …/food-entries/batch` in `app/api/nutrition.py` (one boundary open for the whole plate).
Flags: `food_estimate` (tier 1, never plan-disabled — it costs nothing per request) and
`food_estimate_photo` (tier 2, free-tier disabled like `lab_extraction`). Realtime resource:
`nutrition`. Twins: `isApprox`/`FOOD_SOURCE_LABELS`/`foodSourceLabel`/`estimatedShare`/
`estimatedShareLine` in `web/src/lib/nutrition.ts` ↔ Android `ui/Nutrients.kt` ↔ iOS
`UI/Nutrients.swift`. Clients: web `AddFoodDialog` Estimate tab + canonical
`components/FoodEntryRow.tsx`; Android `ui/FoodEstimate.kt` + `NutritionScreen.kt`; iOS
`Screens/FoodEstimateDialog.swift`. Egress + consent posture: `SECURITY.md`.

**Nutrient status/gap math + trends sub-page + "Where to find it".** The single-day Nutrients
section (web `NutrientGrid.tsx` ↔ Android `NutrientsCard.kt`) shows each tracked macro/micro
against its DRI target with a card/list toggle and an explicit `"untracked"` state — a zero
that means "no food in the catalog carries this nutrient yet" (micronutrients ride the USDA
import above, not the seeded/OFF catalog) must never render as a failed target.
`GET /families/{family_id}/food-catalog/sources` (`nutrient_source_foods` in
`app/api/nutrition.py`, service `nutrient_sources` in
`app/services/nutrition.py`) answers "foods commonly high in X" — Tier-0, USDA-sourced rows only
(Open Food Facts branded-product data would surface powders/supplements), capped at 10, returns
`[]` when no USDA data is loaded so the client hides the section; reference information, not a
recommendation. Web `NutrientSources.tsx` renders it as a
"Where to find it" subsection of the Nutrients card. `/nutrition/trends` (web
`NutritionTrendsPage.tsx`, Android `NutritionTrendsScreen.kt`, iOS `NutritionTrendsScreen.swift`) is a
nav-hub sibling of the daily view. One period rules the page. A row per nutrient (calories, protein,
carbs, fat, and one picked from "Other nutrients") shows its target, a small bar per day and its mean
over LOGGED days, and opens its chart; then days logged and days within the calorie target, as two
figures; then water per day. Charts are day bars (`MeasurementChart` `dayBars`): an unlogged day is a
gap, a day off target is muted. With no food in the period one card offers "Log food" in place of
rows of dashes. A tracked nutrient no logged food names says "Not listed", never zero. The offline
viewer draws the same rows (`web/src/components/NutrientTrends.tsx`). Twins (pure, so the offline viewer
imports the web module directly — `viewer/src/sections/Nutrition.tsx`):
`nutrientStatus`/`nutrientGap`/`lowNutrients`/`SECONDARY_MACRO_KEYS`/`TRACKED_NUTRIENT_KEYS`/
`LIMIT_KEYS`/`dailyTotals`/`dayWithinTarget`/`consistency`, and the constants
`GOAL_MET_FRACTION`/`GOAL_PARTIAL_FRACTION`/`LIMIT_TOLERANCE`/`CALORIE_BAND`, in
`web/src/lib/nutrition.ts` ↔ Android `ui/Nutrients.kt` ↔ iOS `UI/Nutrients.swift`.
`nutritionChartData` is a further twin of the same web file, but on the phones it lives in the trends
screen's file (chart-plumbing dependent, not domain math) — stamp it at LOCAL noon everywhere, never
UTC, or the trends chart lands a day off at UTC+12 and beyond.
