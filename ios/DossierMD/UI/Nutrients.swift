import Foundation

// Port of android ui/Nutrients.kt — keep in lockstep (see ios/PORTING.md).

/// Nutrient metadata + Daily Reference Intake presets — the iOS twin of
/// `web/src/lib/nutrition.ts` (labels/units) and `web/src/lib/dri.ts` (presets + target
/// resolution). Keep values in sync with the web files.

let MACRO_KEYS = [
    "calories", "protein_g", "carbs_g", "fat_g", "saturated_fat_g",
    "fiber_g", "sugar_g", "sodium_mg", "cholesterol_mg", "potassium_mg",
]

let MICRO_KEYS = [
    "vitamin_a_ug", "vitamin_c_mg", "vitamin_d_iu", "vitamin_b12_ug", "folate_ug",
    "iron_mg", "calcium_mg", "magnesium_mg", "zinc_mg",
]

let NUTRIENT_LABELS: [String: String] = [
    "calories": "Calories", "protein_g": "Protein", "carbs_g": "Carbs", "fat_g": "Fat",
    "saturated_fat_g": "Saturated fat", "fiber_g": "Fiber", "sugar_g": "Sugar",
    "sodium_mg": "Sodium", "cholesterol_mg": "Cholesterol", "potassium_mg": "Potassium",
    "vitamin_a_ug": "Vitamin A", "vitamin_c_mg": "Vitamin C", "vitamin_d_iu": "Vitamin D",
    "vitamin_b12_ug": "Vitamin B12", "folate_ug": "Folate", "iron_mg": "Iron",
    "calcium_mg": "Calcium", "magnesium_mg": "Magnesium", "zinc_mg": "Zinc",
]

let NUTRIENT_UNITS: [String: String] = [
    "calories": "kcal", "protein_g": "g", "carbs_g": "g", "fat_g": "g",
    "saturated_fat_g": "g", "fiber_g": "g", "sugar_g": "g", "sodium_mg": "mg",
    "cholesterol_mg": "mg", "potassium_mg": "mg", "vitamin_a_ug": "µg",
    "vitamin_c_mg": "mg", "vitamin_d_iu": "IU", "vitamin_b12_ug": "µg",
    "folate_ug": "µg", "iron_mg": "mg", "calcium_mg": "mg", "magnesium_mg": "mg",
    "zinc_mg": "mg",
]

/// Entry validation only; twin: Android ui/Nutrients.kt. Domain bounds remain with each form.
func nutritionNumberError(_ raw: String) -> String? {
    !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && parseNumber(raw) == nil
        ? "Enter a number using a dot or comma." : nil
}

/// Build nutrients from a validated input map. Blank entries → 0; callers refuse malformed
/// nonblank entries first. Twins: Android ui/Nutrients.kt ↔ web AddFoodDialog `perServing`.
func nutrientsFromMap(_ v: [String: String]) -> Nutrients {
    func d(_ k: String) -> Double {
        guard let raw = v[k], !raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return 0 }
        return parseNumber(raw)!
    }
    return Nutrients(
        calories: d("calories"), protein_g: d("protein_g"), carbs_g: d("carbs_g"),
        fat_g: d("fat_g"), saturated_fat_g: d("saturated_fat_g"), fiber_g: d("fiber_g"),
        sugar_g: d("sugar_g"), sodium_mg: d("sodium_mg"), cholesterol_mg: d("cholesterol_mg"),
        potassium_mg: d("potassium_mg"), vitamin_a_ug: d("vitamin_a_ug"),
        vitamin_c_mg: d("vitamin_c_mg"), vitamin_d_iu: d("vitamin_d_iu"),
        vitamin_b12_ug: d("vitamin_b12_ug"), folate_ug: d("folate_ug"), iron_mg: d("iron_mg"),
        calcium_mg: d("calcium_mg"), magnesium_mg: d("magnesium_mg"), zinc_mg: d("zinc_mg")
    )
}

/// A FoodCatalogCreate carrying a full nutrient profile (custom food saved to "my foods").
func catalogCreateFrom(_ name: String, _ servingUnit: String, _ n: Nutrients) -> FoodCatalogCreate {
    FoodCatalogCreate(
        name: name, serving_unit: servingUnit,
        calories: n.calories, protein_g: n.protein_g, carbs_g: n.carbs_g, fat_g: n.fat_g,
        saturated_fat_g: n.saturated_fat_g, fiber_g: n.fiber_g, sugar_g: n.sugar_g,
        sodium_mg: n.sodium_mg, cholesterol_mg: n.cholesterol_mg, potassium_mg: n.potassium_mg,
        vitamin_a_ug: n.vitamin_a_ug, vitamin_c_mg: n.vitamin_c_mg, vitamin_d_iu: n.vitamin_d_iu,
        vitamin_b12_ug: n.vitamin_b12_ug, folate_ug: n.folate_ug, iron_mg: n.iron_mg,
        calcium_mg: n.calcium_mg, magnesium_mg: n.magnesium_mg, zinc_mg: n.zinc_mg
    )
}


extension Nutrients {
    /// Nutrients value by key (the struct has fixed fields).
    func byKey() -> [String: Double] {
        [
            "calories": calories, "protein_g": protein_g, "carbs_g": carbs_g, "fat_g": fat_g,
            "saturated_fat_g": saturated_fat_g, "fiber_g": fiber_g, "sugar_g": sugar_g,
            "sodium_mg": sodium_mg, "cholesterol_mg": cholesterol_mg, "potassium_mg": potassium_mg,
            "vitamin_a_ug": vitamin_a_ug, "vitamin_c_mg": vitamin_c_mg, "vitamin_d_iu": vitamin_d_iu,
            "vitamin_b12_ug": vitamin_b12_ug, "folate_ug": folate_ug, "iron_mg": iron_mg,
            "calcium_mg": calcium_mg, "magnesium_mg": magnesium_mg, "zinc_mg": zinc_mg,
        ]
    }
}

// --- Daily Reference Intake presets (adult; mirror web dri.ts) -------------

struct DriPresetInfo {
    let value: String
    let label: String

    init(_ value: String, _ label: String) {
        self.value = value
        self.label = label
    }
}

let DRI_PRESETS = [
    DriPresetInfo("us", "US (FDA Daily Values)"),
    DriPresetInfo("eu", "EU (NRVs)"),
    DriPresetInfo("who", "WHO / FAO"),
]

private let US: [String: Double] = [
    "calories": 2000.0, "protein_g": 50.0, "carbs_g": 275.0, "fat_g": 78.0,
    "saturated_fat_g": 20.0, "fiber_g": 28.0, "sugar_g": 50.0, "sodium_mg": 2300.0,
    "cholesterol_mg": 300.0, "potassium_mg": 4700.0, "vitamin_a_ug": 900.0,
    "vitamin_c_mg": 90.0, "vitamin_d_iu": 800.0, "vitamin_b12_ug": 2.4, "folate_ug": 400.0,
    "iron_mg": 18.0, "calcium_mg": 1300.0, "magnesium_mg": 420.0, "zinc_mg": 11.0,
]
private let EU: [String: Double] = [
    "calories": 2000.0, "protein_g": 50.0, "carbs_g": 260.0, "fat_g": 70.0,
    "saturated_fat_g": 20.0, "fiber_g": 25.0, "sugar_g": 90.0, "sodium_mg": 2400.0,
    "cholesterol_mg": 300.0, "potassium_mg": 2000.0, "vitamin_a_ug": 800.0,
    "vitamin_c_mg": 80.0, "vitamin_d_iu": 200.0, "vitamin_b12_ug": 2.5, "folate_ug": 200.0,
    "iron_mg": 14.0, "calcium_mg": 800.0, "magnesium_mg": 375.0, "zinc_mg": 10.0,
]
private let WHO: [String: Double] = [
    "calories": 2000.0, "protein_g": 50.0, "carbs_g": 260.0, "fat_g": 70.0,
    "saturated_fat_g": 22.0, "fiber_g": 25.0, "sugar_g": 50.0, "sodium_mg": 2000.0,
    "cholesterol_mg": 300.0, "potassium_mg": 3510.0, "vitamin_a_ug": 600.0,
    "vitamin_c_mg": 45.0, "vitamin_d_iu": 600.0, "vitamin_b12_ug": 2.4, "folate_ug": 400.0,
    "iron_mg": 14.0, "calcium_mg": 1000.0, "magnesium_mg": 260.0, "zinc_mg": 10.0,
]
private let PRESETS: [String: [String: Double]] = ["us": US, "eu": EU, "who": WHO]

private let EU_COUNTRIES: Set<String> = [
    "GB", "IE", "FR", "DE", "ES", "IT", "PT", "NL", "BE", "LU", "AT", "DK", "SE", "FI",
    "NO", "PL", "CZ", "SK", "HU", "RO", "BG", "GR", "HR", "SI", "EE", "LV", "LT", "CY", "MT",
]

func presetForCountry(_ country: String?) -> String {
    let c = (country ?? "").uppercased()
    if c == "US" || c == "CA" { return "us" }
    if EU_COUNTRIES.contains(c) { return "eu" }
    return "who"
}

func resolvePreset(_ goal: NutritionGoalOut?, _ country: String?) -> String {
    let p = goal?.dri_preset
    return (p == "us" || p == "eu" || p == "who") ? p! : presetForCountry(country)
}

/// Effective per-nutrient daily targets: preset, with the goal's macro columns + any
/// per-nutrient overrides applied on top.
func effectiveTargets(_ goal: NutritionGoalOut?, _ country: String?) -> [String: Double] {
    var base = PRESETS[resolvePreset(goal, country)] ?? US
    if let goal {
        base["calories"] = Double(goal.calorie_target)
        base["protein_g"] = Double(goal.protein_g)
        base["carbs_g"] = Double(goal.carbs_g)
        base["fat_g"] = Double(goal.fat_g)
        for (k, v) in goal.nutrient_targets { base[k] = v }
    }
    return base
}

func presetValue(_ preset: String, _ key: String) -> Double? { PRESETS[preset]?[key] }

/// Default meal slots when a person hasn't customised them. Twin: web `nutrition.ts` MEALS.
let DEFAULT_MEALS = ["breakfast", "lunch", "dinner", "snack"]

private let DEFAULT_MEAL_LABELS: [String: String] = [
    "breakfast": "Breakfast", "lunch": "Lunch", "dinner": "Dinner", "snack": "Snacks",
]

/// Display label for a meal slot — the known default, else the name title-cased.
/// Twin: web `nutrition.ts` `mealLabel`.
func mealLabel(_ m: String) -> String {
    DEFAULT_MEAL_LABELS[m] ?? (m.isEmpty ? m : m.prefix(1).uppercased() + m.dropFirst())
}

/// The meal slots to show for a person: their custom NutritionGoal.meals, else the defaults.
/// Twin: web `nutrition.ts` `mealsFor`.
func mealsFor(_ goal: NutritionGoalOut?) -> [String] {
    if let meals = goal?.meals, !meals.isEmpty { return meals }
    return DEFAULT_MEALS
}

/// Compact nutrient number: whole number at ≥100, else one decimal. Twin of web NutrientsCard `fmt`.
func fmtNutrient(_ v: Double) -> String {
    v >= 100 ? String(Int64(mathRound(v))) : String(mathRound(v * 10) / 10.0)
}

/// Source toggle options for the Nutrients breakdown (value → label). Combined is the default.
/// Twin: web `web/src/lib/nutrition.ts` `NutritionSource`.
let NUTRITION_SOURCES = [("combined", "Combined"), ("food", "Food"), ("supplements", "Supplements")]

/// Java `Math.round` parity (half-up) — matches the Kotlin/web twins.
private func mathRound(_ v: Double) -> Double { (v + 0.5).rounded(.down) }

// MARK: - Data quality: how a diary row's numbers were arrived at
// Twin: web `web/src/lib/nutrition.ts` ↔ Android `ui/Nutrients.kt` — same names, same wording,
// same thresholds.

/// True when the numbers were ESTIMATED rather than looked up or typed.
/// Twin: web `nutrition.ts` `isApprox`.
func isApprox(_ source: String?) -> Bool {
    source == "text_estimate" || source == "photo_estimate"
}

/// Short label per provenance. Twin: web `nutrition.ts` `FOOD_SOURCE_LABELS`.
let FOOD_SOURCE_LABELS: [String: String] = [
    "manual": "Typed in",
    "catalog": "From the food catalog",
    "barcode": "Barcode scan",
    "preset": "Saved meal",
    "text_estimate": "Estimated from a description",
    "photo_estimate": "Estimated from a photo",
]

/// The chip's full accessible name. Named `foodSourceLabel`, not `sourceLabel`: that name is
/// already a top-level function in this module for MEASUREMENT provenance (`UI/Metrics.swift`).
/// `hasPhoto` degrades the wording for a Recents re-log, which inherits `photo_estimate` but
/// not the photo.
/// Twin: web `nutrition.ts` `foodSourceLabel`.
func foodSourceLabel(_ source: String?, hasPhoto: Bool = true) -> String {
    if source == "photo_estimate" && !hasPhoto { return "Approximate — estimated, re-logged" }
    if source == "photo_estimate" { return "Approximate — estimated from a photo" }
    if source == "text_estimate" { return "Approximate — estimated from a description" }
    return FOOD_SOURCE_LABELS[source ?? "manual"] ?? "Typed in"
}

/// Open Food Facts publishes under the ODbL, which asks for credit wherever its data is used:
/// shown under food search and on a picked product, only when an OFF product is on screen.
/// Twin: web `nutrition.ts` ↔ Android `ui/Nutrients.kt` (same names, same copy).
let OFF_ATTRIBUTION = "Product data from Open Food Facts (ODbL)"
let OFF_URL = URL(string: "https://world.openfoodfacts.org")!
let ODBL_URL = URL(string: "https://opendatacommons.org/licenses/odbl/1-0/")!

func showsOffAttribution(_ sources: [String?]) -> Bool {
    sources.contains { $0 == "off" }
}

/// The share of a day's calories that came from an estimate, 0...1 (0 when the day has none).
/// Twin: web `nutrition.ts` `estimatedShare`.
func estimatedShare(_ entries: [FoodEntryOut]) -> Double {
    var total = 0.0
    var approx = 0.0
    for e in entries {
        let calories = e.nutrients.calories
        total += calories
        if isApprox(e.source) { approx += calories }
    }
    return total > 0 ? approx / total : 0
}

/// Below this the day-level line is noise. Twin: web `ESTIMATED_SHARE_FLOOR`.
let ESTIMATED_SHARE_FLOOR = 0.05

/// "~40% of these calories are estimated", or "" when there is nothing worth saying.
/// Twin: web `nutrition.ts` `estimatedShareLine`.
func estimatedShareLine(_ share: Double) -> String {
    share < ESTIMATED_SHARE_FLOOR
        ? ""
        : "~\(Int(mathRound(share * 100)))% of these calories are estimated"
}

private let WEIGHED_MACROS: Set<String> = ["protein_g", "carbs_g", "fat_g"]

/// The unit one nutrient is shown in: protein, carbs and fat follow the family's food units.
/// TWIN: web `nutrientDisplayUnit`, Android.
func nutrientDisplayUnit(_ key: String, _ imperial: Bool) -> String {
    WEIGHED_MACROS.contains(key) ? massUnit(imperial) : NUTRIENT_UNITS[key] ?? ""
}

/// An amount in `nutrientDisplayUnit`, unrounded, for plotting. TWIN: web, Android.
func nutrientToDisplay(_ key: String, _ value: Double, _ imperial: Bool) -> Double {
    imperial && WEIGHED_MACROS.contains(key) ? value / G_PER_OZ : value
}

/// One nutrient's amount as text: "2,008 kcal", "92 g", "18.3 mg". TWIN: web, Android.
func nutrientAmount(_ key: String, _ value: Double, _ imperial: Bool) -> String {
    if WEIGHED_MACROS.contains(key) { return formatMass(value, imperial) }
    let shown = key == "calories" || value >= 100 ? mathRound(value) : value
    return "\(fmtReadingValue(shown)) \(NUTRIENT_UNITS[key] ?? "")"
}

// MARK: - Goal status/gap/day aggregation
// Twins: web/src/lib/nutrition.ts ↔ Android ui/Nutrients.kt. These remain goal semantics;
// the separate NIH/FNB assessment below never reads a goal or these tolerances.
let LIMIT_KEYS: Set<String> = ["saturated_fat_g", "sugar_g", "sodium_mg", "cholesterol_mg"]
let SECONDARY_MACRO_KEYS = ["saturated_fat_g", "fiber_g", "sugar_g", "sodium_mg", "cholesterol_mg", "potassium_mg"]
let TRACKED_NUTRIENT_KEYS = SECONDARY_MACRO_KEYS + MICRO_KEYS
let GOAL_MET_FRACTION = 0.9
let GOAL_PARTIAL_FRACTION = 0.5
let LIMIT_TOLERANCE = 1.001
let CALORIE_BAND = 0.1

typealias NutrientStatus = String

func nutrientStatus(_ key: String, _ value: Double, _ target: Double?, _ declared: Bool) -> NutrientStatus {
    if !declared { return "untracked" }
    guard let target, target > 0 else { return "met" }
    if LIMIT_KEYS.contains(key) { return value > target * LIMIT_TOLERANCE ? "over" : "met" }
    if value >= target * GOAL_MET_FRACTION { return "met" }
    if value >= target * GOAL_PARTIAL_FRACTION { return "partial" }
    return "low"
}

func nutrientGap(_ key: String, _ value: Double, _ target: Double?) -> Double {
    guard let target, target > 0 else { return 0 }
    return LIMIT_KEYS.contains(key) ? max(0, value - target) : max(0, target - value)
}

func lowNutrients(_ values: [String: Double], _ targets: [String: Double],
                  _ declared: (String) -> Bool) -> [String] {
    TRACKED_NUTRIENT_KEYS.filter { key in
        if LIMIT_KEYS.contains(key) { return false }
        let status = nutrientStatus(key, values[key] ?? 0, targets[key], declared(key))
        return status == "low" || status == "partial"
    }.sorted { a, b in
        let fa = (values[a] ?? 0) / ((targets[a] ?? 0) == 0 ? 1 : targets[a]!)
        let fb = (values[b] ?? 0) / ((targets[b] ?? 0) == 0 ? 1 : targets[b]!)
        if fa == fb { return TRACKED_NUTRIENT_KEYS.firstIndex(of: a)! < TRACKED_NUTRIENT_KEYS.firstIndex(of: b)! }
        return fa < fb
    }
}

struct DayTotal {
    let day: String
    let nutrients: [String: Double]
    let logged: Bool
}

func dailyTotals(_ entries: [FoodEntryOut], _ start: String, _ end: String) -> [DayTotal] {
    var byDay: [String: [String: Double]] = [:]
    for entry in entries {
        for (key, value) in entry.nutrients.byKey() {
            byDay[entry.logged_on, default: [:]][key, default: 0] += value
        }
    }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    let formatter = DateFormatter()
    formatter.calendar = calendar
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = calendar.timeZone
    formatter.dateFormat = "yyyy-MM-dd"
    guard var date = formatter.date(from: start), let last = formatter.date(from: end) else { return [] }
    var days: [DayTotal] = []
    while date <= last {
        let day = formatter.string(from: date)
        let rows = byDay[day]
        days.append(DayTotal(day: day, nutrients: rows?.mapValues { mathRound($0 * 10) / 10 } ?? Nutrients().byKey(),
                             logged: rows != nil))
        date = calendar.date(byAdding: .day, value: 1, to: date)!
    }
    return days
}

func dayWithinTarget(_ nutrients: [String: Double], _ targets: [String: Double], _ key: String) -> Bool {
    guard let target = targets[key], target > 0 else { return false }
    let value = nutrients[key] ?? 0
    if key == "calories" { return abs(value - target) <= target * CALORIE_BAND }
    if LIMIT_KEYS.contains(key) { return value <= target * LIMIT_TOLERANCE }
    return value >= target * GOAL_MET_FRACTION
}

struct Consistency: Equatable {
    let totalDays: Int
    let loggedDays: Int
    let withinTarget: Int
}

func consistency(_ days: [DayTotal], _ targets: [String: Double], _ key: String) -> Consistency {
    let logged = days.filter(\.logged)
    return Consistency(totalDays: days.count, loggedDays: logged.count,
                       withinTarget: logged.filter { dayWithinTarget($0.nutrients, targets, key) }.count)
}

// MARK: - Reference upper limits (independent of DRI/personal goals)
// Twins: web/src/lib/nutrition.ts, app/services/nutrient_interpretation.py, Android ui/Nutrients.kt.
// Adult NIH/FNB Tolerable Upper Intake Level literals; no clock, patient read or URL fetch.
let UPPER_LIMIT_VERSION = "nih-fnb-adult-ul-2026-10-16-v1"

struct NutrientUpperLimitReference: Codable, Equatable {
    let key: String
    let amount: Double?
    let unit: String
    let source_url: String
    var min_age: Int = 19
    var max_age: Int? = nil
    var population: String = "general_adult"
    var source: String = "NIH/FNB"
    var scope: String = "all_sources"
    var form: String? = nil
    var availability: String = "established"
    var version: String = UPPER_LIMIT_VERSION
}

private func upperReference(_ key: String, _ amount: Double?, _ unit: String, _ suffix: String,
                            minAge: Int = 19, maxAge: Int? = nil, scope: String = "all_sources",
                            form: String? = nil, availability: String = "established") -> NutrientUpperLimitReference {
    NutrientUpperLimitReference(key: key, amount: amount, unit: unit,
        source_url: "https://ods.od.nih.gov/factsheets/\(suffix)-HealthProfessional/",
        min_age: minAge, max_age: maxAge, scope: scope, form: form, availability: availability)
}

let NUTRIENT_UPPER_LIMITS = [
    upperReference("vitamin_c_mg", 2000, "mg", "VitaminC"),
    upperReference("vitamin_d_iu", 4000, "IU", "VitaminD"),
    upperReference("iron_mg", 45, "mg", "Iron"),
    upperReference("calcium_mg", 2500, "mg", "Calcium", maxAge: 50),
    upperReference("calcium_mg", 2000, "mg", "Calcium", minAge: 51),
    upperReference("zinc_mg", 40, "mg", "Zinc"),
    upperReference("magnesium_mg", 350, "mg", "Magnesium", scope: "supplements"),
    upperReference("vitamin_a_ug", nil, "µg", "VitaminA", scope: "preformed",
                   form: "preformed vitamin A", availability: "form_required"),
    upperReference("folate_ug", nil, "µg", "Folate", scope: "synthetic",
                   form: "synthetic folic acid", availability: "form_required"),
    upperReference("vitamin_b12_ug", nil, "µg", "VitaminB12", availability: "not_established"),
]

typealias UpperLimitStatus = String
typealias NutrientAmounts = [String: Double]

struct ReferenceContext: Codable {
    let as_of: String
    var birth_date: String? = nil
    var birth_year: Int? = nil
    var population: String? = "unknown"
}

struct IntakeEvidence: Codable, Equatable {
    var food: NutrientAmounts = [:]
    var recorded_supplements: NutrientAmounts = [:]
    var planned_supplements: NutrientAmounts = [:]
    var unquantified_doses: Int = 0
    var complete: Bool = false
    var planned_complete: Bool = false
}

struct UpperLimitAssessment {
    let status: UpperLimitStatus
    let amount: Double?
    let reference: NutrientUpperLimitReference?
    let basis: String
    let reason: String
}

private func nutrientReferenceDate(_ value: String?) -> (year: Int, month: Int, day: Int)? {
    guard let value, value.range(of: "^[0-9]{4}-[0-9]{2}-[0-9]{2}$", options: .regularExpression) != nil else { return nil }
    let parts = value.split(separator: "-").compactMap { Int($0) }
    guard parts.count == 3, parts[0] >= 1 else { return nil }
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(secondsFromGMT: 0)!
    guard let date = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])) else { return nil }
    let check = calendar.dateComponents([.year, .month, .day], from: date)
    guard check.year == parts[0], check.month == parts[1], check.day == parts[2] else { return nil }
    return (parts[0], parts[1], parts[2])
}

/// Age only; adult age enables a choice, never establishes population applicability.
func ageBand(_ context: ReferenceContext) -> String? {
    guard let asOf = nutrientReferenceDate(context.as_of) else { return nil }
    let lower: Int
    let upper: Int
    if let birthDate = context.birth_date {
        guard let born = nutrientReferenceDate(birthDate), born <= asOf else { return nil }
        upper = asOf.year - born.year - ((asOf.month, asOf.day) < (born.month, born.day) ? 1 : 0)
        lower = upper
    } else {
        guard let year = context.birth_year, year >= 1, year <= asOf.year else { return nil }
        upper = asOf.year - year
        lower = upper - 1
    }
    if lower >= 19 && upper <= 50 { return "19_50" }
    return lower >= 51 ? "51_plus" : nil
}

/// No goal parameter: a goal edit cannot raise a reference ceiling.
func nutrientUpperLimit(_ key: String, _ context: ReferenceContext, _ evidence: IntakeEvidence, _ basis: String,
                        references: [NutrientUpperLimitReference] = NUTRIENT_UPPER_LIMITS) -> UpperLimitAssessment {
    let band = ageBand(context)
    let reference = references.first { r in
        r.key == key && r.population == "general_adult" && band != nil &&
            r.min_age <= (band == "19_50" ? 19 : 51) &&
            (r.max_age == nil || (band == "19_50" && r.max_age! >= 50))
    }
    let supplemental = reference?.scope == "supplements"
    var sources = supplemental ? [] : [evidence.food]
    if basis != "food_only" { sources.append(basis == "planned" ? evidence.planned_supplements : evidence.recorded_supplements) }
    let values = sources.map { $0[key] ?? 0 }
    let valid: (Double) -> Bool = { $0.isFinite && $0 >= 0 }
    let total = values.filter { valid($0) && $0 > 0 }.reduce(0, +)
    let amount: Double? = total > 0 && total.isFinite ? total : nil
    func result(_ status: String, _ reason: String) -> UpperLimitAssessment {
        UpperLimitAssessment(status: status, amount: amount, reference: reference, basis: basis, reason: reason)
    }
    if band == nil || context.population != "general_adult" { return result("not_assessable", "person_unknown") }
    guard let reference, reference.availability != "not_established" else { return result("not_established", "no_reference") }
    if reference.availability == "form_required" { return result("not_assessable", "form_unknown") }
    if supplemental && basis == "food_only" { return result("not_assessable", "source_scope_missing") }
    if let amount, let ceiling = reference.amount, amount > ceiling { return result("above", "above") }
    let complete = basis == "planned" ? evidence.planned_complete : evidence.complete
    if amount == nil || !values.allSatisfy(valid) || !complete || (basis == "recorded" && evidence.unquantified_doses > 0) {
        return result("not_assessable", "intake_incomplete")
    }
    return result("within", "within")
}

// MARK: - Recorded doses, planned doses and food, kept apart at full precision
// Twins: web/src/lib/nutrition.ts `nutrientIntake`/`nutrientDoseRatio`, Android ui/Nutrients.kt.
// Day projection: Data/Offline/IntakeCoverage.swift `intakeEvidenceDay`. Vectors: dose_cases /
// day_cases in tests/fixtures/nutrient_interpretation.json. Planned counts come only from
// `plannedDoses` (UI/DoseSchedule.swift). The supplement evidence is the SupplementOut DTO itself.
struct FoodEvidence: Codable, Equatable {
    let member_id: String
    let logged_on: String
    let nutrients: [String: Double?]
}

/// An acknowledged server/vault intake row. `status` is optional: missing means taken.
struct IntakeEvidenceRow: Codable, Equatable {
    let id: String
    let supplement_id: String
    let member_id: String
    let taken_on: String
    var taken_at: String? = nil
    var dose: String? = nil
    var status: String? = nil
}

private let doseWhitespace = #"[\t\n\x0B\f\r ]"#
private let doseOverride = try! NSRegularExpression(pattern:
    "^\(doseWhitespace)*([0-9]+(?:[.,][0-9]+)?)\(doseWhitespace)+([^\\t\\n\\x0B\\f\\r ]+)\(doseWhitespace)*\\z")
private let massToMicrograms: [String: Double] = [
    "g": 1_000_000, "mg": 1_000, "ug": 1, "\u{00B5}g": 1, "\u{03BC}g": 1, "mcg": 1,
]

/// How many usual doses a recorded override is: 1 without an override; nil unless the whole
/// string is a positive plain decimal and one unit that matches the usual unit exactly or on the
/// mass ladder. No IU↔mass, mL↔mg, fraction, range, word or plural inference.
func nutrientDoseRatio(_ override: String?, _ dose: Double?, _ doseUnit: String?) -> Double? {
    guard let override else { return 1 }
    let range = NSRange(override.startIndex..., in: override)
    guard let match = doseOverride.firstMatch(in: override, range: range),
          let numberRange = Range(match.range(at: 1), in: override),
          let unitRange = Range(match.range(at: 2), in: override),
          let value = parseNumber(String(override[numberRange])), value > 0,
          let dose, dose.isFinite, dose > 0, let doseUnit else { return nil }
    let unit = String(override[unitRange]).lowercased()
    let usual = doseUnit.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    var ratio: Double?
    if unit == usual {
        ratio = value / dose
    } else if let from = massToMicrograms[unit], let to = massToMicrograms[usual] {
        ratio = (value * from) / (dose * to)
    }
    guard let ratio, ratio.isFinite, ratio > 0 else { return nil }
    return ratio
}

/// Declared label amounts: known keys with a finite positive amount.
private func labelAmounts(_ nutrients: [String: Double]) -> NutrientAmounts {
    var out: NutrientAmounts = [:]
    for key in MACRO_KEYS + MICRO_KEYS {
        if let value = nutrients[key], value.isFinite, value > 0 { out[key] = value }
    }
    return out
}

/// One person's selected day: food, recorded doses and planned doses, never added together.
/// Unrounded. A skipped row counts nothing; an unknown status, invalid day or failed read leaves
/// the evidence incomplete; a taken row that can't be quantified counts once.
func nutrientIntake(_ day: String, _ zone: String, _ foods: [FoodEvidence], _ supplements: [SupplementOut],
                    _ intakes: [IntakeEvidenceRow], _ complete: Bool) -> IntakeEvidence {
    let zoneOk = TimeZone(identifier: zone) != nil
    var out = IntakeEvidence(complete: complete && zoneOk, planned_complete: complete && zoneOk)
    for food in foods where food.logged_on == day {
        for key in MACRO_KEYS + MICRO_KEYS {
            guard let entry = food.nutrients[key], let value = entry, value != 0 else { continue }
            if !value.isFinite || value < 0 {
                out.complete = false
                out.planned_complete = false
                continue
            }
            out.food[key, default: 0] += value
        }
    }
    for row in intakes {
        let status = row.status ?? "taken"
        if status == "skipped" { continue }
        guard status == "taken", let rowDay = intakeEvidenceDay(row.taken_on, row.taken_at, zone) else {
            out.complete = false
            continue
        }
        if rowDay != day { continue }
        let supplement = supplements.first { $0.id == row.supplement_id }
        let label = supplement.map { $0.member_id == row.member_id ? labelAmounts($0.nutrients) : [:] } ?? [:]
        guard let supplement, let ratio = nutrientDoseRatio(row.dose, supplement.dose, supplement.dose_unit),
              !label.isEmpty else {
            out.unquantified_doses += 1
            continue
        }
        for (key, value) in label { out.recorded_supplements[key, default: 0] += value * ratio }
    }
    guard zoneOk else { return out }
    for supplement in supplements {
        if scheduleOf(supplement, day).pattern == "as_needed" { continue }
        guard let count = plannedDoses(supplement, day, zone) else {
            out.planned_complete = false
            continue
        }
        if count == 0 { continue }
        let label = labelAmounts(supplement.nutrients)
        if label.isEmpty {
            out.planned_complete = false
        } else {
            // One label dose per planned occurrence, added (not multiplied) identically on every twin.
            for _ in 0..<count {
                for (key, value) in label { out.planned_supplements[key, default: 0] += value }
            }
        }
    }
    return out
}

// MARK: - Shared copy and the per-key assessment map behind every nutrient card
// Twins: web/src/lib/nutrition.ts `NUTRIENT_COPY`/`upperLimitAssessments`/`upperLimitMessage`,
// Android ui/Nutrients.kt.
enum NUTRIENT_COPY {
    static let recorded = "Recorded intake"
    static let planned = "Planned supplements — not recorded as taken"
    static let recordedEstimate = "Estimated from recorded doses and current label"
    static let incompleteDoses = "Some recorded doses could not be quantified."
    static let incompleteRead = "Some of this day's records could not be loaded, so no upper limit is shown as met."
    static let above = "Above the reference upper limit — check the amount and discuss it with your clinician. "
        + "This does not establish toxicity."
    static let plannedAbove = "The planned amount exceeds the reference upper limit; it has not been recorded as taken."
    static let formRequired = "Upper limit needs the nutrient form from the label"
    static let b12 = "No upper limit established; a higher percentage is not a benefit score."
    static let noReference = "No upper limit in this reference dataset"
    static let supplementsOnly = "This upper limit covers supplement intake only; food is not compared with it."
    static let personUnknown = "Upper limit not assessed for this person"
    static let microMet = "Reference intake reached"
    static let within = "Recorded amount at or below this reference upper limit"
    static let unlinked = "Unlinked dose logs do not include nutrient composition."
    static let referenceTitle = "Upper-limit reference"
    static let notAssessedChoice = "Not assessed for this person"
    static let adultChoice = "Compare with general adult (19+) reference"
    static let adultCompared = "Compared with the general adult (19+) reference."
    static let adultUnavailable = "An adult comparison needs a known adult age."
    // Report, hub and viewer outputs are recorded FOOD only.
    static let foodOnlyScope = "Recorded intake · Food only"
    static let supplementsExcluded = "Supplement intake is not included in this view."
    static let plannedRegimen = "Planned regimen — not recorded as taken"
    // The offline viewer's archive-frozen reference (web viewer only; kept for parity).
    static let referenceUnavailable = "Upper-limit reference unavailable in this archive"
    static let chooseOnePerson = "Choose one person to compare reference intakes."
}

/// One assessment per micronutrient on `basis`, for one person's evidence. No goal input.
func upperLimitAssessments(_ context: ReferenceContext, _ evidence: IntakeEvidence, _ basis: String,
                           references: [NutrientUpperLimitReference] = NUTRIENT_UPPER_LIMITS) -> [String: UpperLimitAssessment] {
    var out: [String: UpperLimitAssessment] = [:]
    for key in MICRO_KEYS { out[key] = nutrientUpperLimit(key, context, evidence, basis, references: references) }
    return out
}

/// The per-nutrient line an assessment shows, or nil when it adds nothing to the card's one
/// population line (person_unknown and intake_incomplete are stated once, not per nutrient).
func upperLimitMessage(_ assessment: UpperLimitAssessment?) -> String? {
    guard let assessment else { return nil }
    switch assessment.reason {
    case "above":
        return assessment.basis == "planned" ? NUTRIENT_COPY.plannedAbove : NUTRIENT_COPY.above
    case "within":
        guard let r = assessment.reference else { return nil }
        let band = r.max_age.map { "\(r.min_age)–\($0)" } ?? "\(r.min_age)+"
        let scope = r.scope == "supplements" ? "supplements only" : "all sources"
        return "\(NUTRIENT_COPY.within) (general adult \(band), \(r.source), \(scope))."
    case "form_unknown":
        return NUTRIENT_COPY.formRequired
    case "no_reference":
        return assessment.reference != nil ? NUTRIENT_COPY.b12 : NUTRIENT_COPY.noReference
    case "source_scope_missing":
        return NUTRIENT_COPY.supplementsOnly
    default:
        return nil
    }
}
