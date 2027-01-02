package com.dossiermd.ui

import com.dossiermd.data.FoodCatalogCreate
import com.dossiermd.data.FoodEntryOut
import com.dossiermd.data.NutritionGoalOut
import com.dossiermd.data.Nutrients
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.offline.intakeEvidenceDay

/**
 * Nutrient metadata + Daily Reference Intake presets — the Android twin of
 * `web/src/lib/nutrition.ts` (labels/units) and `web/src/lib/dri.ts` (presets + target
 * resolution). Keep values in sync with the web files.
 */

val MACRO_KEYS = listOf(
    "calories", "protein_g", "carbs_g", "fat_g", "saturated_fat_g",
    "fiber_g", "sugar_g", "sodium_mg", "cholesterol_mg", "potassium_mg",
)

val MICRO_KEYS = listOf(
    "vitamin_a_ug", "vitamin_c_mg", "vitamin_d_iu", "vitamin_b12_ug", "folate_ug",
    "iron_mg", "calcium_mg", "magnesium_mg", "zinc_mg",
)

val NUTRIENT_LABELS = mapOf(
    "calories" to "Calories", "protein_g" to "Protein", "carbs_g" to "Carbs", "fat_g" to "Fat",
    "saturated_fat_g" to "Saturated fat", "fiber_g" to "Fiber", "sugar_g" to "Sugar",
    "sodium_mg" to "Sodium", "cholesterol_mg" to "Cholesterol", "potassium_mg" to "Potassium",
    "vitamin_a_ug" to "Vitamin A", "vitamin_c_mg" to "Vitamin C", "vitamin_d_iu" to "Vitamin D",
    "vitamin_b12_ug" to "Vitamin B12", "folate_ug" to "Folate", "iron_mg" to "Iron",
    "calcium_mg" to "Calcium", "magnesium_mg" to "Magnesium", "zinc_mg" to "Zinc",
)

val NUTRIENT_UNITS = mapOf(
    "calories" to "kcal", "protein_g" to "g", "carbs_g" to "g", "fat_g" to "g",
    "saturated_fat_g" to "g", "fiber_g" to "g", "sugar_g" to "g", "sodium_mg" to "mg",
    "cholesterol_mg" to "mg", "potassium_mg" to "mg", "vitamin_a_ug" to "µg",
    "vitamin_c_mg" to "mg", "vitamin_d_iu" to "IU", "vitamin_b12_ug" to "µg",
    "folate_ug" to "µg", "iron_mg" to "mg", "calcium_mg" to "mg", "magnesium_mg" to "mg",
    "zinc_mg" to "mg",
)

/** Entry validation only; twin: iOS UI/Nutrients.swift. Domain bounds remain with each form. */
fun nutritionNumberError(raw: String): String? =
    if (raw.isNotBlank() && parseNumber(raw) == null) "Enter a number using a dot or comma." else null

/** Build nutrients from a validated input map. Blank entries → 0; callers refuse malformed
 *  nonblank entries first. Twins: iOS UI/Nutrients.swift ↔ web AddFoodDialog `perServing`. */
fun nutrientsFromMap(v: Map<String, String>): Nutrients {
    fun d(k: String): Double {
        val raw = v[k]
        return if (raw.isNullOrBlank()) 0.0 else requireNotNull(parseNumber(raw))
    }
    return Nutrients(
        calories = d("calories"), protein_g = d("protein_g"), carbs_g = d("carbs_g"),
        fat_g = d("fat_g"), saturated_fat_g = d("saturated_fat_g"), fiber_g = d("fiber_g"),
        sugar_g = d("sugar_g"), sodium_mg = d("sodium_mg"), cholesterol_mg = d("cholesterol_mg"),
        potassium_mg = d("potassium_mg"), vitamin_a_ug = d("vitamin_a_ug"),
        vitamin_c_mg = d("vitamin_c_mg"), vitamin_d_iu = d("vitamin_d_iu"),
        vitamin_b12_ug = d("vitamin_b12_ug"), folate_ug = d("folate_ug"), iron_mg = d("iron_mg"),
        calcium_mg = d("calcium_mg"), magnesium_mg = d("magnesium_mg"), zinc_mg = d("zinc_mg"),
    )
}

/** A FoodCatalogCreate carrying a full nutrient profile (custom food saved to "my foods"). */
fun catalogCreateFrom(name: String, servingUnit: String, n: Nutrients) = FoodCatalogCreate(
    name = name, serving_unit = servingUnit,
    calories = n.calories, protein_g = n.protein_g, carbs_g = n.carbs_g, fat_g = n.fat_g,
    saturated_fat_g = n.saturated_fat_g, fiber_g = n.fiber_g, sugar_g = n.sugar_g,
    sodium_mg = n.sodium_mg, cholesterol_mg = n.cholesterol_mg, potassium_mg = n.potassium_mg,
    vitamin_a_ug = n.vitamin_a_ug, vitamin_c_mg = n.vitamin_c_mg, vitamin_d_iu = n.vitamin_d_iu,
    vitamin_b12_ug = n.vitamin_b12_ug, folate_ug = n.folate_ug, iron_mg = n.iron_mg,
    calcium_mg = n.calcium_mg, magnesium_mg = n.magnesium_mg, zinc_mg = n.zinc_mg,
)

/** Nutrients value by key (the data class has fixed fields). */
fun Nutrients.byKey(): Map<String, Double> = mapOf(
    "calories" to calories, "protein_g" to protein_g, "carbs_g" to carbs_g, "fat_g" to fat_g,
    "saturated_fat_g" to saturated_fat_g, "fiber_g" to fiber_g, "sugar_g" to sugar_g,
    "sodium_mg" to sodium_mg, "cholesterol_mg" to cholesterol_mg, "potassium_mg" to potassium_mg,
    "vitamin_a_ug" to vitamin_a_ug, "vitamin_c_mg" to vitamin_c_mg, "vitamin_d_iu" to vitamin_d_iu,
    "vitamin_b12_ug" to vitamin_b12_ug, "folate_ug" to folate_ug, "iron_mg" to iron_mg,
    "calcium_mg" to calcium_mg, "magnesium_mg" to magnesium_mg, "zinc_mg" to zinc_mg,
)

// --- Daily Reference Intake presets (adult; mirror web dri.ts) -------------

data class DriPresetInfo(val value: String, val label: String)

val DRI_PRESETS = listOf(
    DriPresetInfo("us", "US (FDA Daily Values)"),
    DriPresetInfo("eu", "EU (NRVs)"),
    DriPresetInfo("who", "WHO / FAO"),
)

private val US = mapOf(
    "calories" to 2000.0, "protein_g" to 50.0, "carbs_g" to 275.0, "fat_g" to 78.0,
    "saturated_fat_g" to 20.0, "fiber_g" to 28.0, "sugar_g" to 50.0, "sodium_mg" to 2300.0,
    "cholesterol_mg" to 300.0, "potassium_mg" to 4700.0, "vitamin_a_ug" to 900.0,
    "vitamin_c_mg" to 90.0, "vitamin_d_iu" to 800.0, "vitamin_b12_ug" to 2.4, "folate_ug" to 400.0,
    "iron_mg" to 18.0, "calcium_mg" to 1300.0, "magnesium_mg" to 420.0, "zinc_mg" to 11.0,
)
private val EU = mapOf(
    "calories" to 2000.0, "protein_g" to 50.0, "carbs_g" to 260.0, "fat_g" to 70.0,
    "saturated_fat_g" to 20.0, "fiber_g" to 25.0, "sugar_g" to 90.0, "sodium_mg" to 2400.0,
    "cholesterol_mg" to 300.0, "potassium_mg" to 2000.0, "vitamin_a_ug" to 800.0,
    "vitamin_c_mg" to 80.0, "vitamin_d_iu" to 200.0, "vitamin_b12_ug" to 2.5, "folate_ug" to 200.0,
    "iron_mg" to 14.0, "calcium_mg" to 800.0, "magnesium_mg" to 375.0, "zinc_mg" to 10.0,
)
private val WHO = mapOf(
    "calories" to 2000.0, "protein_g" to 50.0, "carbs_g" to 260.0, "fat_g" to 70.0,
    "saturated_fat_g" to 22.0, "fiber_g" to 25.0, "sugar_g" to 50.0, "sodium_mg" to 2000.0,
    "cholesterol_mg" to 300.0, "potassium_mg" to 3510.0, "vitamin_a_ug" to 600.0,
    "vitamin_c_mg" to 45.0, "vitamin_d_iu" to 600.0, "vitamin_b12_ug" to 2.4, "folate_ug" to 400.0,
    "iron_mg" to 14.0, "calcium_mg" to 1000.0, "magnesium_mg" to 260.0, "zinc_mg" to 10.0,
)
private val PRESETS = mapOf("us" to US, "eu" to EU, "who" to WHO)

private val EU_COUNTRIES = setOf(
    "GB", "IE", "FR", "DE", "ES", "IT", "PT", "NL", "BE", "LU", "AT", "DK", "SE", "FI",
    "NO", "PL", "CZ", "SK", "HU", "RO", "BG", "GR", "HR", "SI", "EE", "LV", "LT", "CY", "MT",
)

fun presetForCountry(country: String?): String {
    val c = (country ?: "").uppercase()
    return when {
        c == "US" || c == "CA" -> "us"
        c in EU_COUNTRIES -> "eu"
        else -> "who"
    }
}

fun resolvePreset(goal: NutritionGoalOut?, country: String?): String {
    val p = goal?.dri_preset
    return if (p == "us" || p == "eu" || p == "who") p else presetForCountry(country)
}

/** Effective per-nutrient daily targets: preset, with the goal's macro columns + any
 *  per-nutrient overrides applied on top. */
fun effectiveTargets(goal: NutritionGoalOut?, country: String?): Map<String, Double> {
    val base = (PRESETS[resolvePreset(goal, country)] ?: US).toMutableMap()
    if (goal != null) {
        base["calories"] = goal.calorie_target.toDouble()
        base["protein_g"] = goal.protein_g.toDouble()
        base["carbs_g"] = goal.carbs_g.toDouble()
        base["fat_g"] = goal.fat_g.toDouble()
        goal.nutrient_targets.orEmpty().forEach { (k, v) -> base[k] = v }
    }
    return base
}

fun presetValue(preset: String, key: String): Double? = PRESETS[preset]?.get(key)

/** Default meal slots when a person hasn't customised them. Twin: web `nutrition.ts` MEALS. */
val DEFAULT_MEALS = listOf("breakfast", "lunch", "dinner", "snack")

private val DEFAULT_MEAL_LABELS = mapOf(
    "breakfast" to "Breakfast", "lunch" to "Lunch", "dinner" to "Dinner", "snack" to "Snacks",
)

/** Display label for a meal slot — the known default, else the name title-cased.
 *  Twin: web `nutrition.ts` `mealLabel`. */
fun mealLabel(m: String): String =
    DEFAULT_MEAL_LABELS[m] ?: m.replaceFirstChar { it.uppercase() }

/** The meal slots to show for a person: their custom NutritionGoal.meals, else the defaults.
 *  Twin: web `nutrition.ts` `mealsFor`. */
fun mealsFor(goal: NutritionGoalOut?): List<String> =
    goal?.meals?.takeIf { it.isNotEmpty() } ?: DEFAULT_MEALS

/** Compact nutrient number: whole number at ≥100, else one decimal. Twin: web `formatNutrientValue`
 *  in `lib/nutrition.ts` — the single formatter shared by NutrientGrid, NutrientSources and the
 *  offline viewer's gap chip, so the same gap reads the same number on every surface. */
fun fmtNutrient(v: Double): String =
    if (v >= 100) Math.round(v).toString() else (Math.round(v * 10) / 10.0).toString()

/** Source toggle options for the Nutrients breakdown (value → label). Combined is the default.
 *  Twin: web `web/src/lib/nutrition.ts` `NutritionSource`. */
val NUTRITION_SOURCES = listOf("combined" to "Combined", "food" to "Food", "supplements" to "Supplements")

/* -----------------------------------------------------------------------------------------
 * Data quality: how a diary row's numbers were arrived at.
 * Twin: web `web/src/lib/nutrition.ts` ↔ iOS `UI/Nutrients.swift` — same names, same wording,
 * same thresholds.
 * --------------------------------------------------------------------------------------- */

/** True when the numbers were ESTIMATED rather than looked up or typed.
 *  Twin: web `nutrition.ts` `isApprox`. */
fun isApprox(source: String?): Boolean =
    source == "text_estimate" || source == "photo_estimate"

/** Short label per provenance. Twin: web `nutrition.ts` `FOOD_SOURCE_LABELS`. */
val FOOD_SOURCE_LABELS = mapOf(
    "manual" to "Typed in",
    "catalog" to "From the food catalog",
    "barcode" to "Barcode scan",
    "preset" to "Saved meal",
    "text_estimate" to "Estimated from a description",
    "photo_estimate" to "Estimated from a photo",
)

/** The chip's full accessible name (contentDescription). Named `foodSourceLabel`, not
 *  `sourceLabel`: that name is already a top-level function in this package for MEASUREMENT
 *  provenance (`ui/Metrics.kt`). `hasPhoto` degrades the wording for a Recents re-log, which
 *  inherits `photo_estimate` but not the photo.
 *  Twin: web `nutrition.ts` `foodSourceLabel`. */
fun foodSourceLabel(source: String?, hasPhoto: Boolean = true): String = when {
    source == "photo_estimate" && !hasPhoto -> "Approximate — estimated, re-logged"
    source == "photo_estimate" -> "Approximate — estimated from a photo"
    source == "text_estimate" -> "Approximate — estimated from a description"
    else -> FOOD_SOURCE_LABELS[source ?: "manual"] ?: "Typed in"
}

/** Open Food Facts publishes under the ODbL, which asks for credit wherever its data is used:
 *  shown under food search and on a picked product, only when an OFF product is on screen.
 *  Twin: web `nutrition.ts` ↔ iOS `UI/Nutrients.swift` (same names, same copy). */
const val OFF_ATTRIBUTION = "Product data from Open Food Facts (ODbL)"
const val OFF_URL = "https://world.openfoodfacts.org"
const val ODBL_URL = "https://opendatacommons.org/licenses/odbl/1-0/"

fun showsOffAttribution(sources: List<String?>): Boolean = sources.any { it == "off" }

/** The share of a day's calories that came from an estimate, 0..1 (0 when the day has none).
 *  Twin: web `nutrition.ts` `estimatedShare`. */
fun estimatedShare(entries: List<FoodEntryOut>): Double {
    var total = 0.0
    var approx = 0.0
    for (e in entries) {
        val calories = e.nutrients.calories
        total += calories
        if (isApprox(e.source)) approx += calories
    }
    return if (total > 0) approx / total else 0.0
}

/** Below this the day-level line is noise. Twin: web `ESTIMATED_SHARE_FLOOR`. */
const val ESTIMATED_SHARE_FLOOR = 0.05

/** "~40% of these calories are estimated", or "" when there is nothing worth saying.
 *  Twin: web `nutrition.ts` `estimatedShareLine`. */
fun estimatedShareLine(share: Double): String =
    if (share < ESTIMATED_SHARE_FLOOR) "" else "~${Math.round(share * 100)}% of these calories are estimated"

/** The unit one nutrient is shown in: protein, carbs and fat follow the family's food units.
 *  TWIN: web `nutrientDisplayUnit`, iOS. */
internal fun nutrientDisplayUnit(key: String, imperial: Boolean): String =
    if (key in WEIGHED_MACROS) massUnit(imperial) else NUTRIENT_UNITS[key].orEmpty()

/** An amount in [nutrientDisplayUnit], unrounded, for plotting. TWIN: web, iOS. */
internal fun nutrientToDisplay(key: String, value: Double, imperial: Boolean): Double =
    if (imperial && key in WEIGHED_MACROS) value / G_PER_OZ else value

/** One nutrient's amount as text: "2,008 kcal", "92 g", "18.3 mg". TWIN: web, iOS. */
internal fun nutrientAmount(key: String, value: Double, imperial: Boolean): String = when (key) {
    "calories" -> formatKcal(value)
    in WEIGHED_MACROS -> formatMass(value, imperial)
    else -> fmtReadingValue(if (value >= 100) Math.round(value).toDouble() else value) + " ${NUTRIENT_UNITS[key].orEmpty()}"
}

private val WEIGHED_MACROS = setOf("protein_g", "carbs_g", "fat_g")

/* -----------------------------------------------------------------------------------------
 * Nutrient status vs a daily reference intake.
 * Twin: web `web/src/lib/nutrition.ts` — same names, same thresholds. Keep in lockstep.
 * --------------------------------------------------------------------------------------- */

/** Nutrients where staying UNDER target is the goal — going over is the failure. */
val LIMIT_KEYS = setOf("saturated_fat_g", "sugar_g", "sodium_mg", "cholesterol_mg")

/** The macros the Nutrients section shows — everything in the tracked set except calories,
 *  protein, carbs and fat, which already have their own bars at the top of the screen.
 *  Twin: web `SECONDARY_MACRO_KEYS`. */
val SECONDARY_MACRO_KEYS = listOf(
    "saturated_fat_g", "fiber_g", "sugar_g", "sodium_mg", "cholesterol_mg", "potassium_mg",
)

/** The 15 keys the Nutrients section renders: secondary macros, then vitamins + minerals.
 *  Twin: web `TRACKED_NUTRIENT_KEYS`. */
val TRACKED_NUTRIENT_KEYS = SECONDARY_MACRO_KEYS + MICRO_KEYS

/** The macros the nutrition trend chart can switch between (fast at-a-glance chips); the
 *  rest of TRACKED_NUTRIENT_KEYS sits behind a "more nutrients" picker. Labels/units come
 *  from NUTRIENT_LABELS/NUTRIENT_UNITS above. Twin: web `TREND_MACROS`. */
val TREND_MACRO_KEYS = listOf("calories", "protein_g", "carbs_g", "fat_g")

/** At or above this fraction of target, a goal nutrient counts as met. */
const val GOAL_MET_FRACTION = 0.9

/** At or above this fraction of target, a goal nutrient is partially met rather than low. */
const val GOAL_PARTIAL_FRACTION = 0.5

/** Preserves the pre-existing `total > target * 1.001` limit comparison. */
const val LIMIT_TOLERANCE = 1.001

/** Calories count as on-target within this fraction either side (matches nutritionVerdict). */
const val CALORIE_BAND = 0.1

/** "over" | "met" | "partial" | "low" | "untracked". A plain String (matching the
 *  MACRO_KEYS/MICRO_KEYS convention of using String nutrient keys, not a typed union).
 *  Twin: web `NutrientStatus`. */
typealias NutrientStatus = String

/**
 * How one nutrient is doing against its target.
 *
 * `declared` means at least one contributing source (a food entry or a supplement) reported
 * a non-zero amount for this key. It exists because the food catalog carries NO micronutrient
 * data until an operator runs `import-usda` — so a zero is almost always "nothing we logged
 * knows about this nutrient", not "you consumed none of it". Limit keys are NOT exempt from
 * this: "zero sodium is a genuine pass" only holds if the diary is actually complete, and on
 * a catalog with no cholesterol data (Open Food Facts carries essentially none) a confident
 * "On target" at 0/300mg is a claim the data can't support — so an undeclared limit key reads
 * `untracked` too, same as an undeclared goal key.
 * Twins: web `nutrientStatus` ↔ iOS `UI/Nutrients.swift`.
 */
fun nutrientStatus(key: String, value: Double, target: Double?, declared: Boolean): NutrientStatus {
    if (key in LIMIT_KEYS) {
        if (!declared) return "untracked"
        if (target == null || target <= 0.0) return "met"
        return if (value > target * LIMIT_TOLERANCE) "over" else "met"
    }
    if (!declared) return "untracked"
    if (target == null || target <= 0.0) return "met"
    if (value >= target * GOAL_MET_FRACTION) return "met"
    if (value >= target * GOAL_PARTIAL_FRACTION) return "partial"
    return "low"
}

/**
 * The distance still to close: how much of a goal nutrient remains, or how far a limit
 * nutrient has overshot. Always >= 0 — a satisfied nutrient has no gap.
 * Twins: web `nutrientGap` ↔ iOS `UI/Nutrients.swift`.
 */
fun nutrientGap(key: String, value: Double, target: Double?): Double {
    if (target == null || target <= 0.0) return 0.0
    return if (key in LIMIT_KEYS) maxOf(0.0, value - target) else maxOf(0.0, target - value)
}

/**
 * Tracked goal nutrients that fell short, worst first as a fraction of target — so 25% of
 * calcium ranks above 80% of magnesium. Limit keys and untracked keys are never "low",
 * which is what keeps a fresh install (no micro data) from reporting nine shortfalls.
 * Twins: web `lowNutrients` ↔ iOS `UI/Nutrients.swift`.
 */
fun lowNutrients(
    values: Map<String, Double>,
    targets: Map<String, Double?>,
    declared: (String) -> Boolean,
): List<String> = TRACKED_NUTRIENT_KEYS
    .filter { it !in LIMIT_KEYS }
    .filter {
        val s = nutrientStatus(it, values[it] ?: 0.0, targets[it], declared(it))
        s == "low" || s == "partial"
    }
    .sortedBy { (values[it] ?: 0.0) / (targets[it]?.takeIf { t -> t != 0.0 } ?: 1.0) }

/** One calendar day's totals. `logged` distinguishes "ate nothing we know about" from
 *  "logged nothing at all" — the two must never be averaged together. Twins: web `DayTotal` ↔ iOS `UI/Nutrients.swift`. */
data class DayTotal(val day: String, val nutrients: Map<String, Double>, val logged: Boolean)

/**
 * Group diary entries into one row per calendar day across the inclusive range,
 * zero-filling days with nothing logged. Emitted oldest-first. Sums ALL nutrients (not just
 * calories), keyed the same way `Nutrients.byKey()` keys them. Twins: web `dailyTotals` ↔ iOS `UI/Nutrients.swift`.
 */
fun dailyTotals(
    entries: List<FoodEntryOut>,
    start: String,
    end: String,
): List<DayTotal> {
    val byDay = HashMap<String, MutableMap<String, Double>>()
    for (e in entries) {
        val acc = byDay.getOrPut(e.logged_on) { HashMap() }
        for ((k, v) in e.nutrients.byKey()) acc[k] = (acc[k] ?: 0.0) + v
    }
    val out = ArrayList<DayTotal>()
    var d = java.time.LocalDate.parse(start)
    val last = java.time.LocalDate.parse(end)
    while (!d.isAfter(last)) {
        val key = d.toString()
        val rows = byDay[key]
        val nutrients = rows?.mapValues { (_, v) -> Math.round(v * 10) / 10.0 } ?: Nutrients().byKey()
        out.add(DayTotal(key, nutrients, rows != null))
        d = d.plusDays(1)
    }
    return out
}

/**
 * Did this day land on target for one nutrient? Direction is per-nutrient: calories sit in
 * a band either side, limit keys pass at or under, goal keys pass at or above 90%.
 * Twins: web `dayWithinTarget` ↔ iOS `UI/Nutrients.swift`.
 */
fun dayWithinTarget(
    nutrients: Map<String, Double>,
    targets: Map<String, Double?>,
    key: String,
): Boolean {
    val target = targets[key] ?: return false
    if (target <= 0.0) return false
    val value = nutrients[key] ?: 0.0
    if (key == "calories") return kotlin.math.abs(value - target) <= target * CALORIE_BAND
    if (key in LIMIT_KEYS) return value <= target * LIMIT_TOLERANCE
    return value >= target * GOAL_MET_FRACTION
}

/** Twins: web `consistency` ↔ iOS `UI/Nutrients.swift` return shape. */
data class Consistency(val totalDays: Int, val loggedDays: Int, val withinTarget: Int)

/**
 * Consistency over a window, as TWO figures. Days with nothing logged count toward
 * `totalDays` but never toward `withinTarget`, so "logged 6 of 7 · 4 on target" stays honest
 * in both directions — it neither punishes a missed log nor lets one logged day read 1/1.
 * Twins: web `consistency` ↔ iOS `UI/Nutrients.swift`.
 */
fun consistency(
    days: List<DayTotal>,
    targets: Map<String, Double?>,
    key: String,
): Consistency {
    var loggedDays = 0
    var withinTarget = 0
    for (d in days) {
        if (!d.logged) continue
        loggedDays += 1
        if (dayWithinTarget(d.nutrients, targets, key)) withinTarget += 1
    }
    return Consistency(days.size, loggedDays, withinTarget)
}

// Pure NIH/FNB references, independent of DRI/personal goals.
// Twins: web/src/lib/nutrition.ts, app/services/nutrient_interpretation.py, iOS UI/Nutrients.swift.
// Adult NIH/FNB Tolerable Upper Intake Level literals; no clock, patient read or URL fetch.
const val UPPER_LIMIT_VERSION = "nih-fnb-adult-ul-2026-10-16-v1"

data class NutrientUpperLimitReference(
    val key: String,
    val amount: Double?,
    val unit: String,
    val source_url: String,
    val min_age: Int = 19,
    val max_age: Int? = null,
    val population: String = "general_adult",
    val source: String = "NIH/FNB",
    val scope: String = "all_sources",
    val form: String? = null,
    val availability: String = "established",
    val version: String = UPPER_LIMIT_VERSION,
)

private fun upperReference(
    key: String, amount: Double?, unit: String, sourceSuffix: String,
    minAge: Int = 19, maxAge: Int? = null, scope: String = "all_sources",
    form: String? = null, availability: String = "established",
) = NutrientUpperLimitReference(
    key, amount, unit, "https://ods.od.nih.gov/factsheets/$sourceSuffix-HealthProfessional/",
    min_age = minAge, max_age = maxAge, scope = scope, form = form, availability = availability,
)

val NUTRIENT_UPPER_LIMITS = listOf(
    upperReference("vitamin_c_mg", 2000.0, "mg", "VitaminC"),
    upperReference("vitamin_d_iu", 4000.0, "IU", "VitaminD"),
    upperReference("iron_mg", 45.0, "mg", "Iron"),
    upperReference("calcium_mg", 2500.0, "mg", "Calcium", maxAge = 50),
    upperReference("calcium_mg", 2000.0, "mg", "Calcium", minAge = 51),
    upperReference("zinc_mg", 40.0, "mg", "Zinc"),
    upperReference("magnesium_mg", 350.0, "mg", "Magnesium", scope = "supplements"),
    upperReference("vitamin_a_ug", null, "µg", "VitaminA", scope = "preformed",
        form = "preformed vitamin A", availability = "form_required"),
    upperReference("folate_ug", null, "µg", "Folate", scope = "synthetic",
        form = "synthetic folic acid", availability = "form_required"),
    upperReference("vitamin_b12_ug", null, "µg", "VitaminB12", availability = "not_established"),
)

typealias UpperLimitStatus = String
typealias NutrientAmounts = Map<String, Double>

data class ReferenceContext(
    val as_of: String,
    val birth_date: String? = null,
    val birth_year: Int? = null,
    val population: String = "unknown",
)

data class IntakeEvidence(
    val food: NutrientAmounts = emptyMap(),
    val recorded_supplements: NutrientAmounts = emptyMap(),
    val planned_supplements: NutrientAmounts = emptyMap(),
    val unquantified_doses: Int = 0,
    val complete: Boolean = false,
    val planned_complete: Boolean = false,
)

data class UpperLimitAssessment(
    val status: UpperLimitStatus,
    val amount: Double?,
    val reference: NutrientUpperLimitReference?,
    val basis: String,
    val reason: String,
)

private fun nutrientReferenceDate(value: String?): java.time.LocalDate? {
    if (value == null || !Regex("[0-9]{4}-[0-9]{2}-[0-9]{2}").matches(value) || value.startsWith("0000")) return null
    return try { java.time.LocalDate.parse(value) } catch (_: java.time.format.DateTimeParseException) { null }
}

/** Age only; adult age enables a choice, never establishes population applicability. */
fun ageBand(context: ReferenceContext): String? {
    val asOf = nutrientReferenceDate(context.as_of) ?: return null
    val lower: Int
    val upper: Int
    if (context.birth_date != null) {
        val born = nutrientReferenceDate(context.birth_date) ?: return null
        if (born > asOf) return null
        val birthdayPending = asOf.monthValue < born.monthValue ||
            (asOf.monthValue == born.monthValue && asOf.dayOfMonth < born.dayOfMonth)
        upper = asOf.year - born.year - if (birthdayPending) 1 else 0
        lower = upper
    } else {
        val year = context.birth_year ?: return null
        if (year < 1 || year > asOf.year) return null
        upper = asOf.year - year
        lower = upper - 1
    }
    if (lower >= 19 && upper <= 50) return "19_50"
    return if (lower >= 51) "51_plus" else null
}

/** No goal parameter: a goal edit cannot raise a reference ceiling. */
fun nutrientUpperLimit(
    key: String, context: ReferenceContext, evidence: IntakeEvidence, basis: String,
    references: List<NutrientUpperLimitReference> = NUTRIENT_UPPER_LIMITS,
): UpperLimitAssessment {
    val band = ageBand(context)
    val reference = references.firstOrNull { r ->
        r.key == key && r.population == "general_adult" && band != null &&
            r.min_age <= (if (band == "19_50") 19 else 51) &&
            (r.max_age == null || (band == "19_50" && r.max_age >= 50))
    }
    val supplemental = reference?.scope == "supplements"
    val sources = if (supplemental) mutableListOf() else mutableListOf(evidence.food)
    if (basis != "food_only") sources.add(if (basis == "planned") evidence.planned_supplements else evidence.recorded_supplements)
    val values = sources.map { it[key] ?: 0.0 }
    val valid = { v: Double -> v.isFinite() && v >= 0.0 }
    val total = values.filter { valid(it) && it > 0.0 }.sum()
    val amount = total.takeIf { it > 0.0 && it.isFinite() }
    fun result(status: String, reason: String) = UpperLimitAssessment(status, amount, reference, basis, reason)
    if (band == null || context.population != "general_adult") return result("not_assessable", "person_unknown")
    if (reference == null || reference.availability == "not_established") return result("not_established", "no_reference")
    if (reference.availability == "form_required") return result("not_assessable", "form_unknown")
    if (supplemental && basis == "food_only") return result("not_assessable", "source_scope_missing")
    if (amount != null && reference.amount != null && amount > reference.amount) return result("above", "above")
    val complete = if (basis == "planned") evidence.planned_complete else evidence.complete
    if (amount == null || !values.all(valid) || !complete || (basis == "recorded" && evidence.unquantified_doses > 0)) {
        return result("not_assessable", "intake_incomplete")
    }
    return result("within", "within")
}

/* Recorded doses, planned doses and food, kept apart at full precision.
 * Twins: web/src/lib/nutrition.ts `nutrientIntake`/`nutrientDoseRatio`, iOS UI/Nutrients.swift.
 * Day projection: data/offline/IntakeCoverage.kt `intakeEvidenceDay`. Vectors: dose_cases /
 * day_cases in tests/fixtures/nutrient_interpretation.json. Planned counts come only from
 * `plannedDoses` (ui/DoseSchedule.kt). The supplement evidence is the SupplementOut DTO itself. */
data class FoodEvidence(val member_id: String, val logged_on: String, val nutrients: Map<String, Double?>)

/** An acknowledged server/vault intake row. [status] is optional: missing means taken. */
data class IntakeEvidenceRow(
    val id: String,
    val supplement_id: String,
    val member_id: String,
    val taken_on: String,
    val taken_at: String? = null,
    val dose: String? = null,
    val status: String? = null,
)

private const val DOSE_WS = "\\t\\n\\x0B\\f\\r "
private val DOSE_OVERRIDE = Regex("[$DOSE_WS]*([0-9]+(?:[.,][0-9]+)?)[$DOSE_WS]+([^$DOSE_WS]+)[$DOSE_WS]*")
private val MASS_TO_UG = mapOf(
    "g" to 1_000_000.0, "mg" to 1_000.0, "ug" to 1.0, "µg" to 1.0, "μg" to 1.0, "mcg" to 1.0,
)

/** How many usual doses a recorded override is: 1 without an override; null unless the whole
 *  string is a positive plain decimal and one unit that matches the usual unit exactly or on the
 *  mass ladder. No IU↔mass, mL↔mg, fraction, range, word or plural inference. */
fun nutrientDoseRatio(override: String?, dose: Double?, doseUnit: String?): Double? {
    if (override == null) return 1.0
    val match = DOSE_OVERRIDE.matchEntire(override) ?: return null
    val value = parseNumber(match.groupValues[1]) ?: return null
    if (!(value > 0.0) || dose == null || !dose.isFinite() || !(dose > 0.0) || doseUnit == null) return null
    val unit = match.groupValues[2].lowercase(java.util.Locale.ROOT)
    val usual = doseUnit.trim().lowercase(java.util.Locale.ROOT)
    val ratio = when {
        unit == usual -> value / dose
        unit in MASS_TO_UG && usual in MASS_TO_UG ->
            (value * MASS_TO_UG.getValue(unit)) / (dose * MASS_TO_UG.getValue(usual))
        else -> null
    }
    return ratio?.takeIf { it.isFinite() && it > 0.0 }
}

/** Declared label amounts: known keys with a finite positive amount. */
private fun labelAmounts(nutrients: Map<String, Double>?): Map<String, Double> =
    (MACRO_KEYS + MICRO_KEYS).mapNotNull { key ->
        nutrients?.get(key)?.takeIf { it.isFinite() && it > 0.0 }?.let { key to it }
    }.toMap()

/** One person's selected day: food, recorded doses and planned doses, never added together.
 *  Unrounded. A skipped row counts nothing; an unknown status, invalid day or failed read leaves
 *  the evidence incomplete; a taken row that can't be quantified counts once. */
fun nutrientIntake(
    day: String, zone: String, foods: List<FoodEvidence>, supplements: List<SupplementOut>,
    intakes: List<IntakeEvidenceRow>, complete: Boolean,
): IntakeEvidence {
    val zoneOk = runCatching { java.time.ZoneId.of(zone) }.isSuccess
    var recordedComplete = complete && zoneOk
    var plannedComplete = complete && zoneOk
    var unquantified = 0
    val food = LinkedHashMap<String, Double>()
    val recorded = LinkedHashMap<String, Double>()
    val planned = LinkedHashMap<String, Double>()
    for (entry in foods) {
        if (entry.logged_on != day) continue
        for (key in MACRO_KEYS + MICRO_KEYS) {
            val value = entry.nutrients[key] ?: continue
            if (value == 0.0) continue
            if (!value.isFinite() || value < 0.0) {
                recordedComplete = false
                plannedComplete = false
                continue
            }
            food[key] = (food[key] ?: 0.0) + value
        }
    }
    for (row in intakes) {
        val status = row.status ?: "taken"
        if (status == "skipped") continue
        val rowDay = if (status == "taken") intakeEvidenceDay(row.taken_on, row.taken_at, zone) else null
        if (rowDay == null) {
            recordedComplete = false
            continue
        }
        if (rowDay != day) continue
        val supplement = supplements.firstOrNull { it.id == row.supplement_id }
        val label = if (supplement != null && supplement.member_id == row.member_id) {
            labelAmounts(supplement.nutrients)
        } else {
            emptyMap()
        }
        val ratio = supplement?.let { nutrientDoseRatio(row.dose, it.dose, it.dose_unit) }
        if (ratio == null || label.isEmpty()) {
            unquantified += 1
            continue
        }
        for ((key, value) in label) recorded[key] = (recorded[key] ?: 0.0) + value * ratio
    }
    if (zoneOk) {
        for (supplement in supplements) {
            if (scheduleOf(supplement, day).pattern == "as_needed") continue
            val count = plannedDoses(supplement, day, zone)
            if (count == null) {
                plannedComplete = false
                continue
            }
            if (count == 0) continue
            val label = labelAmounts(supplement.nutrients)
            if (label.isEmpty()) {
                plannedComplete = false
            } else {
                // One label dose per planned occurrence, added (not multiplied) identically on every twin.
                repeat(count) { for ((key, value) in label) planned[key] = (planned[key] ?: 0.0) + value }
            }
        }
    }
    return IntakeEvidence(food, recorded, planned, unquantified, recordedComplete, plannedComplete)
}

/* The shared copy and the per-key assessment map behind every nutrient card.
 * Twins: web/src/lib/nutrition.ts `NUTRIENT_COPY`/`upperLimitAssessments`/`upperLimitMessage`,
 * iOS UI/Nutrients.swift. */
object NUTRIENT_COPY {
    const val recorded = "Recorded intake"
    const val planned = "Planned supplements — not recorded as taken"
    const val recordedEstimate = "Estimated from recorded doses and current label"
    const val incompleteDoses = "Some recorded doses could not be quantified."
    const val incompleteRead = "Some of this day's records could not be loaded, so no upper limit is shown as met."
    const val above = "Above the reference upper limit — check the amount and discuss it with your clinician. " +
        "This does not establish toxicity."
    const val plannedAbove = "The planned amount exceeds the reference upper limit; it has not been recorded as taken."
    const val formRequired = "Upper limit needs the nutrient form from the label"
    const val b12 = "No upper limit established; a higher percentage is not a benefit score."
    const val noReference = "No upper limit in this reference dataset"
    const val supplementsOnly = "This upper limit covers supplement intake only; food is not compared with it."
    const val personUnknown = "Upper limit not assessed for this person"
    const val microMet = "Reference intake reached"
    const val within = "Recorded amount at or below this reference upper limit"
    const val unlinked = "Unlinked dose logs do not include nutrient composition."
    const val referenceTitle = "Upper-limit reference"
    const val notAssessedChoice = "Not assessed for this person"
    const val adultChoice = "Compare with general adult (19+) reference"
    const val adultCompared = "Compared with the general adult (19+) reference."
    const val adultUnavailable = "An adult comparison needs a known adult age."
    // Report, hub and viewer outputs are recorded FOOD only.
    const val foodOnlyScope = "Recorded intake · Food only"
    const val supplementsExcluded = "Supplement intake is not included in this view."
    const val plannedRegimen = "Planned regimen — not recorded as taken"
    // The offline viewer's archive-frozen reference (web viewer only; kept for parity).
    const val referenceUnavailable = "Upper-limit reference unavailable in this archive"
    const val chooseOnePerson = "Choose one person to compare reference intakes."
}

/** One assessment per micronutrient on [basis], for one person's evidence. No goal input. */
fun upperLimitAssessments(
    context: ReferenceContext, evidence: IntakeEvidence, basis: String,
    references: List<NutrientUpperLimitReference> = NUTRIENT_UPPER_LIMITS,
): Map<String, UpperLimitAssessment> =
    MICRO_KEYS.associateWith { nutrientUpperLimit(it, context, evidence, basis, references) }

/** The per-nutrient line an assessment shows, or null when it adds nothing to the card's one
 *  population line (person_unknown and intake_incomplete are stated once, not per nutrient). */
fun upperLimitMessage(assessment: UpperLimitAssessment?): String? {
    assessment ?: return null
    return when (assessment.reason) {
        "above" -> if (assessment.basis == "planned") NUTRIENT_COPY.plannedAbove else NUTRIENT_COPY.above
        "within" -> {
            val r = assessment.reference!!
            val band = if (r.max_age == null) "${r.min_age}+" else "${r.min_age}–${r.max_age}"
            val scope = if (r.scope == "supplements") "supplements only" else "all sources"
            "${NUTRIENT_COPY.within} (general adult $band, ${r.source}, $scope)."
        }
        "form_unknown" -> NUTRIENT_COPY.formRequired
        "no_reference" -> if (assessment.reference != null) NUTRIENT_COPY.b12 else NUTRIENT_COPY.noReference
        "source_scope_missing" -> NUTRIENT_COPY.supplementsOnly
        else -> null
    }
}
