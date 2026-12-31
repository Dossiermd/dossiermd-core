import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 6:
// nutrition / food catalog + diary / goals / meal presets / supplements + medications).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

// --- nutrition -----------------------------------------------------------

/// Nutrient set — flat fields matching the API's Nutrients schema.
struct Nutrients: Codable, Hashable {
    @DefaultZeroDouble var calories: Double = 0.0
    @DefaultZeroDouble var protein_g: Double = 0.0
    @DefaultZeroDouble var carbs_g: Double = 0.0
    @DefaultZeroDouble var fat_g: Double = 0.0
    @DefaultZeroDouble var saturated_fat_g: Double = 0.0
    @DefaultZeroDouble var fiber_g: Double = 0.0
    @DefaultZeroDouble var sugar_g: Double = 0.0
    @DefaultZeroDouble var sodium_mg: Double = 0.0
    @DefaultZeroDouble var cholesterol_mg: Double = 0.0
    @DefaultZeroDouble var potassium_mg: Double = 0.0
    // micronutrients (vitamins + minerals)
    @DefaultZeroDouble var vitamin_a_ug: Double = 0.0
    @DefaultZeroDouble var vitamin_c_mg: Double = 0.0
    @DefaultZeroDouble var vitamin_d_iu: Double = 0.0
    @DefaultZeroDouble var vitamin_b12_ug: Double = 0.0
    @DefaultZeroDouble var folate_ug: Double = 0.0
    @DefaultZeroDouble var iron_mg: Double = 0.0
    @DefaultZeroDouble var calcium_mg: Double = 0.0
    @DefaultZeroDouble var magnesium_mg: Double = 0.0
    @DefaultZeroDouble var zinc_mg: Double = 0.0
}

/// Catalog item — the API flattens the nutrients onto the item (FoodCatalogItemOut
/// extends Nutrients), so these are top-level fields, not a nested object.
struct FoodCatalogItemOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var brand: String?
    @DefaultZeroDouble var serving_qty: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    @DefaultFalse var verified: Bool = false
    @DefaultFalse var is_custom: Bool = false
    /// custom | seed | off | usda; nil from servers older than the Open Food Facts credit.
    var source: String?
    @DefaultZeroDouble var calories: Double = 0.0
    @DefaultZeroDouble var protein_g: Double = 0.0
    @DefaultZeroDouble var carbs_g: Double = 0.0
    @DefaultZeroDouble var fat_g: Double = 0.0
    @DefaultZeroDouble var saturated_fat_g: Double = 0.0
    @DefaultZeroDouble var fiber_g: Double = 0.0
    @DefaultZeroDouble var sugar_g: Double = 0.0
    @DefaultZeroDouble var sodium_mg: Double = 0.0
    @DefaultZeroDouble var cholesterol_mg: Double = 0.0
    @DefaultZeroDouble var potassium_mg: Double = 0.0
    // micronutrients (vitamins + minerals) — present when the source DB carries them
    @DefaultZeroDouble var vitamin_a_ug: Double = 0.0
    @DefaultZeroDouble var vitamin_c_mg: Double = 0.0
    @DefaultZeroDouble var vitamin_d_iu: Double = 0.0
    @DefaultZeroDouble var vitamin_b12_ug: Double = 0.0
    @DefaultZeroDouble var folate_ug: Double = 0.0
    @DefaultZeroDouble var iron_mg: Double = 0.0
    @DefaultZeroDouble var calcium_mg: Double = 0.0
    @DefaultZeroDouble var magnesium_mg: Double = 0.0
    @DefaultZeroDouble var zinc_mg: Double = 0.0
}

/// Create a family-custom catalog food (nutrients per serving, flat).
struct FoodCatalogCreate: Codable, Hashable {
    var name: String
    var brand: String?
    @DefaultZeroDouble var serving_qty: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    @DefaultZeroDouble var calories: Double = 0.0
    @DefaultZeroDouble var protein_g: Double = 0.0
    @DefaultZeroDouble var carbs_g: Double = 0.0
    @DefaultZeroDouble var fat_g: Double = 0.0
    @DefaultZeroDouble var saturated_fat_g: Double = 0.0
    @DefaultZeroDouble var fiber_g: Double = 0.0
    @DefaultZeroDouble var sugar_g: Double = 0.0
    @DefaultZeroDouble var sodium_mg: Double = 0.0
    @DefaultZeroDouble var cholesterol_mg: Double = 0.0
    @DefaultZeroDouble var potassium_mg: Double = 0.0
    // micronutrients (vitamins + minerals) — so a saved custom food carries them too
    @DefaultZeroDouble var vitamin_a_ug: Double = 0.0
    @DefaultZeroDouble var vitamin_c_mg: Double = 0.0
    @DefaultZeroDouble var vitamin_d_iu: Double = 0.0
    @DefaultZeroDouble var vitamin_b12_ug: Double = 0.0
    @DefaultZeroDouble var folate_ug: Double = 0.0
    @DefaultZeroDouble var iron_mg: Double = 0.0
    @DefaultZeroDouble var calcium_mg: Double = 0.0
    @DefaultZeroDouble var magnesium_mg: Double = 0.0
    @DefaultZeroDouble var zinc_mg: Double = 0.0
}

struct FoodEntryOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var logged_on: String // YYYY-MM-DD
    var meal: String // breakfast | lunch | dinner | snack
    var name: String
    var brand: String?
    @DefaultZeroDouble var quantity: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    // NOTE: Kotlin default `Nutrients()`; no wrapper exists for struct defaults, so decoding
    // throws if the key is entirely missing (the server always sends it).
    var nutrients: Nutrients = Nutrients()
    // How these numbers were arrived at (Tier-0 provenance) — see UI/Nutrients.swift isApprox.
    @DefaultEmptyString var source: String = "manual"
    var confidence: Double? // estimates only
    var meal_photo_id: String?
}

struct FoodEntryCreate: Codable, Hashable {
    var member_id: String
    var logged_on: String
    @DefaultEmptyString var meal: String = "snack"
    var name: String
    var brand: String?
    @DefaultZeroDouble var quantity: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    var nutrients: Nutrients
    // The SERVER cannot infer this — every tab posts an identical body — so the client says
    // which path produced the row and the server only re-validates it.
    @DefaultEmptyString var source: String = "manual"
    var confidence: Double?
    var meal_photo_id: String?
}

/// One row of a batch confirm (what an estimate saves).
struct FoodEntryItem: Codable, Hashable {
    var name: String
    var brand: String?
    @DefaultZeroDouble var quantity: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    var nutrients: Nutrients
    @DefaultEmptyString var source: String = "manual"
    var confidence: Double?
}

struct FoodEntryBatch: Codable, Hashable {
    var member_id: String
    var logged_on: String
    @DefaultEmptyString var meal: String = "snack"
    var meal_photo_id: String?
    var entries: [FoodEntryItem]
}

struct FoodEntryBatchReplayOut: Codable, Hashable {
    var id: String
    var idempotent_replay: Bool
}

/// TWIN: Android FoodBatchCreateResult / web api.ts foodBatchResult. Replay supplies no rows.
enum FoodBatchCreateResult: Decodable {
    case created([FoodEntryOut])
    case replayed(memberId: String)

    private static func unconfirmed() -> DecodingError {
        .dataCorrupted(.init(codingPath: [], debugDescription: "Food batch response was not confirmed"))
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        let raw = try container.decode(JSONValue.self)
        if case .array(let rows) = raw {
            // Existing read DTO defaults are permissive; a write ACK cannot coerce bad fields.
            for row in rows {
                guard case .object(let fields) = row,
                      let nutrients = fields["nutrients"]?.objectValue,
                      nutrients.values.allSatisfy({ if case .number(let n) = $0 { return n.isFinite }; return false })
                else { throw Self.unconfirmed() }
                for key in ["quantity", "confidence"] {
                    guard let scalar = fields[key] else { continue }
                    if key == "confidence", scalar == .null { continue }
                    guard case .number(let n) = scalar, n.isFinite else { throw Self.unconfirmed() }
                }
                for key in ["serving_unit", "source", "brand", "meal_photo_id"] {
                    guard let scalar = fields[key] else { continue }
                    if ["brand", "meal_photo_id"].contains(key), scalar == .null { continue }
                    guard case .string = scalar else { throw Self.unconfirmed() }
                }
            }
            let entries = try container.decode([FoodEntryOut].self)
            guard !entries.isEmpty, entries.allSatisfy({
                !$0.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !$0.member_id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            }) else { throw Self.unconfirmed() }
            self = .created(entries)
        } else {
            let marker = try container.decode(FoodEntryBatchReplayOut.self)
            guard marker.idempotent_replay, !marker.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            else { throw Self.unconfirmed() }
            self = .replayed(memberId: marker.id)
        }
    }

    func verifiedFor(_ memberId: String) throws -> FoodBatchCreateResult {
        guard !memberId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { throw Self.unconfirmed() }
        switch self {
        case .created(let entries):
            guard !entries.isEmpty, entries.allSatisfy({ $0.member_id == memberId }) else { throw Self.unconfirmed() }
        case .replayed(let original):
            guard original == memberId else { throw Self.unconfirmed() }
        }
        return self
    }
}

struct MealPhotoOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var logged_on: String
    var meal: String
    @DefaultEmptyString var content_type: String = "image/jpeg"
    @DefaultZeroInt var size_bytes: Int = 0
}

struct FoodEstimateRequest: Codable, Hashable {
    var member_id: String
    var description: String?
    var meal_photo_id: String?
}

struct EstimatedItemOut: Codable, Hashable {
    var name: String
    @DefaultZeroDouble var quantity: Double = 1.0
    @DefaultEmptyString var serving_unit: String = "serving"
    var nutrients: Nutrients? // nil = unresolved; the user must say what it was
    var confidence: Double?
    @DefaultEmptyString var source: String = "text_estimate"
    @DefaultEmptyString var raw_text: String = ""
}

struct FoodEstimateOut: Codable, Hashable {
    var meal_photo_id: String?
    @DefaultEmptyList var items: [EstimatedItemOut] = []
    // EU AI Act Art. 50 disclosure — present only when a generative model was involved.
    @DefaultEmptyString var ai_disclosure: String = ""
}

/// What this deployment can actually do, so the camera is hidden rather than failing.
struct FoodEstimateStatusOut: Codable, Hashable {
    @DefaultTrue var text: Bool = true
    @DefaultFalse var photo: Bool = false
    @DefaultEmptyString var provider: String = ""
    @DefaultFalse var external: Bool = false
    var provider_host: String?
    @DefaultFalse var consent_required: Bool = false
    @DefaultFalse var consent_granted: Bool = false
}

struct NutritionGoalOut: Codable, Hashable {
    var member_id: String
    @DefaultZeroInt var calorie_target: Int = 2000
    @DefaultZeroInt var protein_g: Int = 100
    @DefaultZeroInt var carbs_g: Int = 250
    @DefaultZeroInt var fat_g: Int = 67
    @DefaultZeroInt var water_target_ml: Int = 2000 // daily hydration target (ml); 0 = no target
    @DefaultEmptyString var dri_preset: String = ""
    @DefaultEmptyMap var nutrient_targets: [String: Double] = [:]
    var meals: [String]? // custom meal slots; null = default meals
}

// --- saved meals (meal presets) ------------------------------------------
// A reusable meal (name + defined macros) re-logged to the diary in one tap.

struct MealPresetOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    @DefaultEmptyString var meal: String = "snack" // breakfast | lunch | dinner | snack
    var items: String? // optional free-text list of what's in the meal
    var member_id: String?
    // NOTE: Kotlin default `Nutrients()` — see FoodEntryOut.nutrients.
    var nutrients: Nutrients = Nutrients()
}

struct MealPresetCreate: Codable, Hashable {
    var name: String
    @DefaultEmptyString var meal: String = "snack"
    var items: String?
    var member_id: String?
    var nutrients: Nutrients
}

struct MealPresetLog: Codable, Hashable {
    var member_id: String
    var logged_on: String // YYYY-MM-DD
    var meal: String? // override the preset's meal; null = use the preset's
}

struct NutritionGoalUpdate: Codable, Hashable {
    var calorie_target: Int
    var protein_g: Int
    var carbs_g: Int
    var fat_g: Int
    @DefaultZeroInt var water_target_ml: Int = 2000 // daily hydration target (ml); 0 = no target
    @DefaultEmptyString var dri_preset: String = ""
    @DefaultEmptyMap var nutrient_targets: [String: Double] = [:]
    var meals: [String]? // custom meal slots; null = leave unchanged / default
}

// --- supplements ---------------------------------------------------------

/// Whether a regimen's adherence figure can exist yet:
/// `available` | `waiting` (with `minimum_days`/`available_on`) | `start_unknown` | `too_sparse`.
/// Port of android `AdherenceAvailabilityOut`.
struct AdherenceAvailabilityOut: Codable, Hashable {
    var status: String
    var minimum_days: Int? = nil
    var available_on: String? = nil
}

struct SupplementOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    @DefaultEmptyString var kind: String = "supplement" // supplement | medication
    @DefaultTrue var active: Bool = true
    // daily | twice_daily | thrice_daily | weekly | as_needed | custom — DERIVED from `schedule`
    // since the dose-schedule change (custom = anything richer than the five legacy values).
    @DefaultEmptyString var frequency: String = "daily"
    // A finite course (antibiotics) vs an ongoing regimen (blood pressure); course_complete
    // = past its planned end; days_remaining = days left in an active course (0 = today).
    @DefaultFalse var is_course: Bool = false
    @DefaultFalse var course_complete: Bool = false
    var days_remaining: Int?
    var started_on: String?
    var ended_on: String?
    var name: String
    var brand: String?
    var dose: Double?
    var dose_unit: String?
    var form: String?
    var timing: String? // time-of-day label (morning/noon/…); null = any time
    // How to take it relative to food/water (no_preference/with_food/empty_stomach/…);
    // distinct from `timing` (time of day). Null = unset.
    var intake_timing: String?
    var route: String? // medication route (oral/topical/injection/…)
    var prescriber: String?
    var source_url: String? // optional reference/product link
    // Clock-times ("HH:MM") of the supplement's current reminders, for edit prefill.
    @DefaultEmptyList var reminder_times: [String] = []
    var notes: String?
    var storage: String? // optional storage instructions ("Keep refrigerated", …)
    // taken_today = today's target met; doses_today = #taken today; target_per_day =
    // doses per dose day (the schedule's slot count; null only for as_needed).
    @DefaultFalse var taken_today: Bool = false
    @DefaultZeroInt var doses_today: Int = 0
    // Doses skipped today: answered, but not taken.
    @DefaultZeroInt var skipped_today: Int = 0
    // The times of today's reminders that a dose in either count was logged from.
    var answered_times: [String]?
    // The days near today whose reminders are not at reminder_times (one moved on a cycle), by date.
    var reminder_times_by_day: [String: [String]]?
    var target_per_day: Int?
    // adherence_30d = doses taken / expected over the days the regimen was active, schedule-aware
    // (the expected count comes from the dose schedule). Its nil means TWO different things and must
    // never be collapsed: as_needed (no schedule to be adherent to) OR a scheduled regimen with too
    // little history to score yet (the server's _MIN_ACTIVE_DAYS / _MIN_EXPECTED_DOSES). Render the
    // second with ADHERENCE_NO_HISTORY(availability), never "As needed".
    var adherence_30d: Double?
    // Why there is no figure yet, and when there will be; nil for as needed. Absent
    // from responses cached before it existed (decodes as nil): regimenHistoryMessage then works
    // it out with the same pure helper.
    var adherence_availability: AdherenceAvailabilityOut?
    var reminder_event_id: String?
    // Optional nutrient contributions per dose-day (nutrient key -> amount).
    @DefaultEmptyMap var nutrients: [String: Double] = [:]
    // Structured identity. supplement_class is always populated (stored override or derived
    // from supplement names server-side; medication defaults to other); code_system = "unii" when coded; unii_code/_display decrypted.
    var supplement_class: String?
    var code_system: String?
    var unii_code: String?
    var unii_display: String?
    // "Keep private": excluded from reports, the caregiver digest, and the assistant.
    @DefaultFalse var exclude_from_processing: Bool = false
    // Every recorded period, oldest first. started_on/ended_on above describe only the
    // CURRENT period — reactivating clears the end date — so this is the history the
    // regimen overlay draws. Absent on a response from a server older than that change.
    var spans: [SupplementSpanOut]?
    // When it is taken — the source of truth `frequency` is derived from. Absent from an older
    // server and in cached snapshots written before it, so read it through scheduleOf() in
    // UI/DoseSchedule.swift, never raw. due_today = today is a dose day on the SERVER's day; it
    // stays for other API consumers, but the app never reads it: isDueToday() decides from the
    // schedule on the schedule's own local day.
    var schedule: DoseScheduleDto?
    var due_today: Bool?
    // The server's supply projection; nil when the
    // item does not track supply, from an older server, and in snapshots cached before it existed.
    var supply: SupplyOut?
    // The first day the current schedule set the doses (YYYY-MM-DD); nil = since the start.
    // The server's adherence leaves earlier days out, because an older schedule set their doses.
    var schedule_from: String?
}

/// A regimen item's supply as the server computed it (`SupplyOut`). Clients only FORMAT it, through
/// the copy twin in UI/Supply.swift. Every field has a default (android: a Gson no-arg constructor),
/// so a field an older payload lacks reads as its default (a missing `status` is `needs_count`:
/// "Supply unknown"), never a decode failure. Dates are ISO strings: `runs_out_on`/`enough_until`/
/// `as_of` civil dates, `counted_at`/`last_refill_at` instants. Port of android `SupplyOut`.
struct SupplyOut: Codable, Hashable {
    @DefaultDoseUnit var unit: String = "dose"
    @DefaultOneDouble var per_dose: Double = 1.0
    var pack_size: Double?
    @DefaultSevenInt var warn_days: Int = 7
    @DefaultZeroDouble var warn_left: Double = 0.0
    var on_hand: Double?
    @DefaultNeedsCount var status: String = "needs_count" // ok | low | out | enough | paused | needs_count
    @DefaultFalse var as_needed: Bool = false
    var runs_out_on: String?
    var enough_until: String?
    var days_left: Int?
    @DefaultFalse var beyond_horizon: Bool = false
    var counted_at: String?
    var last_refill_at: String?
    @DefaultEmptyString var as_of: String = ""
}

enum DoseUnitSource: CodableDefaultSource { static var defaultValue: String { "dose" } }
typealias DefaultDoseUnit = CodableDefault<DoseUnitSource>
enum NeedsCountSource: CodableDefaultSource { static var defaultValue: String { "needs_count" } }
typealias DefaultNeedsCount = CodableDefault<NeedsCountSource>
enum OneDoubleSource: CodableDefaultSource { static var defaultValue: Double { 1.0 } }
typealias DefaultOneDouble = CodableDefault<OneDoubleSource>
enum SevenIntSource: CodableDefaultSource { static var defaultValue: Int { 7 } }
typealias DefaultSevenInt = CodableDefault<SevenIntSource>

/// A regimen item's supply settings on create/update (`SupplyIn`). On create, and to start tracking
/// or change the unit, `on_hand` is required (422 `supply_count_required`); clients send it only then
/// or when the person changed the number. Built by UI/SupplyFields.swift `supplyBody`.
///
/// The encoder writes ALL five settings, a blank refill size or warn-left as an explicit null (ruling
/// the object replaces what is stored), and `on_hand` only when set — web's body exactly, on
/// create and update alike. `warn_days` is never null on the wire: the contract's is a plain integer
/// (default 7), so a nil one is omitted and the server defaults it (`supplyBody` always sets it).
/// Android's create omits the nulls (Gson drops them) and only its PATCH writes them
/// (`supplementEditPatch`, which never writes `warn_days` null either); the server reads an omitted
/// and a null refill size or warn-left alike and defaults them. Port of android `SupplyIn`.
struct SupplyIn: Codable, Hashable {
    var unit: String
    var per_dose: Double
    var pack_size: Double? = nil
    var warn_days: Int? = nil
    var warn_left: Double? = nil
    var on_hand: Double? = nil

    private enum CodingKeys: String, CodingKey {
        case unit, per_dose, pack_size, warn_days, warn_left, on_hand
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(unit, forKey: .unit)
        try c.encode(per_dose, forKey: .per_dose)
        if let pack_size { try c.encode(pack_size, forKey: .pack_size) } else { try c.encodeNil(forKey: .pack_size) }
        try c.encodeIfPresent(warn_days, forKey: .warn_days)
        if let warn_left { try c.encode(warn_left, forKey: .warn_left) } else { try c.encodeNil(forKey: .warn_left) }
        try c.encodeIfPresent(on_hand, forKey: .on_hand)
    }
}

/// POST …/supplements/{id}/stock — a refill (> 0) or a count (≥ 0). Answers the item
/// (`SupplementOut`). Port of android `StockEventIn`.
struct StockEventIn: Codable, Hashable {
    var kind: String // refill | count
    var quantity: Double
    /// The unit the dialog showed: 409 `supply_unit_changed` when the item is counted in another one by now.
    var expected_unit: String? = nil
}

/// One supply-history entry (GET …/supplements/{id}/stock, newest first, at most 100). `unit` is the
/// unit in force when it was written, which can differ from the item's current `supply.unit`:
///every row and its remove label are worded in it. `removable` is exactly what
/// DELETE accepts. Port of android `StockEventOut`.
struct StockEventOut: Codable, Hashable, Identifiable {
    var id: String
    @DefaultEmptyString var kind: String = "" // refill | count | dose_size | rebase
    @DefaultZeroDouble var quantity: Double = 0.0
    @DefaultDoseUnit var unit: String = "dose"
    @DefaultEmptyString var recorded_at: String = ""
    @DefaultFalse var removable: Bool = false
}

/// One contiguous period a regimen item was being taken. Tier-0; backs the chart overlay.
struct SupplementSpanOut: Codable, Hashable {
    var started_on: String // YYYY-MM-DD
    var ended_on: String? // nil = still open (the item is active)
}

/// When a regimen item is taken. Tier-0, so reminders and adherence run without a key. This IS the
/// schedule type on iOS — the twin maths and the editor operations in UI/DoseSchedule.swift work
/// on it directly (no separate domain model). Port of android `DoseScheduleDto`.
struct DoseScheduleDto: Codable, Hashable {
    @DefaultEmptyString var pattern: String = "daily" // daily | weekdays | interval | monthly | cycle | as_needed
    // weekdays: every N weeks (1–52); interval: every N days (2–366); monthly: every N months
    // (1–12); 1 for the rest — and 1 when absent, the server's default (android's Gson keeps the
    // Kotlin default the same way).
    @DefaultOneInt var every: Int = 1
    @DefaultEmptyList var weekdays: [Int] = [] // 0 = Mon … 6 = Sun; non-empty iff pattern = weekdays
    var month_day: Int? // 1–28 iff monthly
    var cycle_on: Int? // 1–90 iff cycle
    var cycle_off: Int? // 1–90 iff cycle
    var anchor_date: String? // YYYY-MM-DD phase reference; the server always fills it
    @DefaultEmptyList var slots: [DoseSlotDto] = [] // [] iff as_needed, else 1–12
    @DefaultFalse var remind: Bool = false // reminders at every timed slot
    var tz: String? // IANA zone the times are in; nil = legacy day-granular reminders
}

/// A missing/null `every` decodes as 1, not `DefaultZeroInt`'s 0 (see CodableDefaults.swift).
enum OneIntSource: CodableDefaultSource { static var defaultValue: Int { 1 } }
typealias DefaultOneInt = CodableDefault<OneIntSource>

/// One dose time in a `DoseScheduleDto`. `time` = "HH:MM" 24h or nil ("any time"); `label` =
/// a routine/meal slot label (with_breakfast, bedtime, … — SLOT_LABELS) or nil. Tier-0.
struct DoseSlotDto: Codable, Hashable {
    var time: String?
    var label: String?
}

/// GET /notifications/next-due — the earliest upcoming timed reminder the bell would show once
/// due (ISO-8601 instant, nil = none). Port of android `NextDueOut`.
struct NextDueOut: Codable, Hashable {
    var next_due_at: String?
}

struct SupplementCreate: Codable, Hashable {
    var member_id: String
    @DefaultEmptyString var kind: String = "supplement"
    var name: String
    var brand: String?
    // A positive finite amount with a nonblank unit, or both nil (dose not known).
    var dose: Double?
    var dose_unit: String?
    var form: String?
    var timing: String? // time-of-day label chosen from a dropdown; null = unset
    var intake_timing: String? // food/water relationship; distinct from `timing`
    var route: String?
    var prescriber: String?
    var source_url: String?
    var notes: String?
    var storage: String?
    @DefaultEmptyMap var nutrients: [String: Double] = [:]
    // Structured identity: class (auto-derived server-side when null) + FDA UNII code/display.
    var supplement_class: String?
    var unii_code: String?
    var unii_display: String?
    @DefaultEmptyString var frequency: String = "daily"
    @DefaultFalse var is_course: Bool = false
    var started_on: String?
    var ended_on: String?
    // Omit an unchosen flag; app/services/private_egress.py creation_private owns the family default.
    // Twins: Android ApiModels.kt SupplementCreate and web lib/api.ts; explicit toggles survive.
    var exclude_from_processing: Bool?
    @DefaultEmptyList var reminder_times: [String] = [] // each "HH:MM"
    @DefaultZeroInt var reminder_days_before: Int = 0
    // When present, `frequency` and `reminder_times` in the same request are ignored.
    var schedule: DoseScheduleDto?
    // ↔ Android SupplementCreate; request-only duplicate preconditions.
    // nil (omitted; the server default is false) unless a duplicate was confirmed: an always-sent false
    // leaked into every Inbox medication draft, so an untouched change was never {}.
    var confirm_duplicate: Bool?
    var review_version: String?
    // Supply tracking from the start (UI/SupplyFields.swift): present only while the switch is on,
    // and then with `on_hand`. Never in a draft. ↔ Android SupplementCreate.supply.
    var supply: SupplyIn?
    // Also keep it as an own catalogue item, stored in the same step. Nil unless ticked.
    var save_to_catalog: Bool?
}

struct SupplementUpdate: Codable, Hashable {
    var name: String?
    var brand: String?
    // The server validates changed effective pairs; use clear for both explicit nulls.
    var dose: Double?
    var dose_unit: String?
    var form: String?
    var timing: String?
    var intake_timing: String?
    var route: String?
    var prescriber: String?
    var source_url: String?
    var notes: String?
    var storage: String?
    var nutrients: [String: Double]?
    var supplement_class: String?
    var unii_code: String?
    var unii_display: String?
    var frequency: String?
    var is_course: Bool?
    var active: Bool?
    var started_on: String?
    var ended_on: String?
    var exclude_from_processing: Bool?
    // On PATCH this REPLACES all reminders ([] clears them).
    var reminder_times: [String]?
    @DefaultZeroInt var reminder_days_before: Int = 0
    // When present, `frequency` and `reminder_times` in the same request are ignored.
    var schedule: DoseScheduleDto?

    // ↔ Android SupplementUpdate; request-only duplicate preconditions.
    // nil (omitted; the server default is false) unless a duplicate was confirmed: an always-sent false
    // leaked into every Inbox medication draft, so an untouched change was never {}.
    var confirm_duplicate: Bool?
    var review_version: String?
    // An object replaces every stored supply setting; nil here is OMITTED (unchanged).
    // Stopping tracking is an explicit JSON null, which only `supplementEditUpdate(…, stopSupply:
    // true)` asks for (it leaves "supply" in `clear`). ↔ Android SupplementUpdate.supply.
    var supply: SupplyIn?

    /// Keys to encode as an explicit JSON null while their field is nil (the `SleepEntryUpdate`
    /// shape). The synthesized encoder uses `encodeIfPresent`, so a nil is OMITTED — which the
    /// endpoint reads as *unchanged* — and a field the user emptied would keep its old value. Set
    /// only by the edit dialog's `supplementEditUpdate` (Screens/SupplementDialogs.swift), to its
    /// optional fields; a value always wins over a key listed here, and every other
    /// nil field is still omitted. Not itself encoded (it is absent from `CodingKeys`). Android's
    /// twin is `SupplementUpdate.toBody(clear)`. A NEW field needs a case in `CodingKeys` and a
    /// line in `encode(to:)` below, or it is never sent.
    var clear: Set<String> = []

    private enum CodingKeys: String, CodingKey {
        case name, brand, dose, dose_unit, form, timing, intake_timing, route, prescriber, source_url
        case notes, storage, nutrients, supplement_class, unii_code, unii_display, frequency, is_course
        case active, started_on, ended_on, exclude_from_processing, reminder_times, reminder_days_before
        case schedule, confirm_duplicate, review_version, supply
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try put(name, .name, &c)
        try put(brand, .brand, &c)
        try put(dose, .dose, &c)
        try put(dose_unit, .dose_unit, &c)
        try put(form, .form, &c)
        try put(timing, .timing, &c)
        try put(intake_timing, .intake_timing, &c)
        try put(route, .route, &c)
        try put(prescriber, .prescriber, &c)
        try put(source_url, .source_url, &c)
        try put(notes, .notes, &c)
        try put(storage, .storage, &c)
        try put(nutrients, .nutrients, &c)
        try put(supplement_class, .supplement_class, &c)
        try put(unii_code, .unii_code, &c)
        try put(unii_display, .unii_display, &c)
        try put(frequency, .frequency, &c)
        try put(is_course, .is_course, &c)
        try put(active, .active, &c)
        try put(started_on, .started_on, &c)
        try put(ended_on, .ended_on, &c)
        try put(exclude_from_processing, .exclude_from_processing, &c)
        try put(reminder_times, .reminder_times, &c)
        // Always sent, as the synthesized encoder did (the wrapper is not optional).
        try c.encode(reminder_days_before, forKey: .reminder_days_before)
        try put(schedule, .schedule, &c)
        try put(confirm_duplicate, .confirm_duplicate, &c)
        try put(review_version, .review_version, &c)
        // An object, an explicit null when "supply" is in `clear` (stop tracking), else omitted.
        try put(supply, .supply, &c)
    }

    /// The value; else an explicit null when `key` is in `clear`; else nothing (unchanged).
    private func put<T: Encodable>(
        _ value: T?,
        _ key: CodingKeys,
        _ c: inout KeyedEncodingContainer<CodingKeys>
    ) throws {
        if let value {
            try c.encode(value, forKey: key)
        } else if clear.contains(key.stringValue) {
            try c.encodeNil(forKey: key)
        }
    }
}

struct SupplementIntakeOut: Codable, Hashable, Identifiable {
    var id: String
    var supplement_id: String
    var member_id: String
    var taken_on: String // YYYY-MM-DD
    var taken_at: String?
    // The dose recorded for this intake when it differed from the regimen (e.g. an
    // adjusted "Taken — adjust" entry); null = took the prescribed dose.
    var dose: String?
    @DefaultEmptyString var source: String = "manual"
    // "taken" or "skipped".
    var status: String?
}

/// One food commonly high in a nutrient (GET food-catalog/sources). Port of Android NutrientSourceOut.
struct NutrientSourceOut: Codable, Hashable {
    var name: String
    var per_100g: Double
}

struct SupplementIntakeCreate: Codable, Hashable {
    var taken_on: String?
    var source: String?
    // ISO-8601 instant of when it was actually taken (for an adjusted intake); the
    // server derives taken_on from it when taken_on is omitted.
    var taken_at: String?
    // Free-text dose taken when it differed from the regimen (e.g. "10 mg").
    var dose: String?
    // The reminder this dose answers: its clock time and its day.
    var reminder_time: String?
    var reminder_on: String?
    // "skipped" for a dose that was not taken; nil (omitted) = taken.
    var status: String?
}

struct SupplementCatalogItemOut: Codable, Hashable, Identifiable {
    var id: String
    @DefaultEmptyString var kind: String = "supplement"
    var name: String
    var default_dose: Double?
    var default_unit: String?
    var form: String?
    var category: String? // ingredient class — same vocabulary as SUPPLEMENT_CLASSES
    var unii: String? // FDA UNII substance code (seeded / DSLD-imported), if known
    @DefaultEmptyString var source: String = "seed" // seed | custom | dsld
    @DefaultFalse var is_custom: Bool = false
}

// TWIN: Android data/ApiModels.kt; retain dose/class, string and validation-list alternatives.
struct RegimenClassInvalidDetail: Codable, Hashable {
    var code: String
}
struct RegimenDoseInvalidDetail: Codable, Hashable {
    var code: String
    var message: String
}
// ↔ Android Data/ApiModels.kt; clinical reviews remain transient in authorized forms.
struct RegimenDuplicateCandidate: Codable, Hashable {
    var id: String
    var member_id: String
    var kind: String
    var name: String
    var dose: Double?
    var dose_unit: String?
    var is_course: Bool
    var started_on: String?
    var ended_on: String?
}
struct RegimenDuplicateReviewDetail: Codable, Hashable {
    var code: String
    var message: String
    var member_id: String
    var kind: String
    var candidates: [RegimenDuplicateCandidate]
    var review_version: String?
}
struct RegimenIntentChangedDetail: Codable, Hashable {
    var code: String
    var resource_id: String
    var member_id: String
}
struct RegimenConflictResponse: Codable, Hashable { var detail: JSONValue }
struct IntakeRegimenConflictResponse: Codable, Hashable { var detail: JSONValue }
struct IntakeRegimenValidationResponse: Codable, Hashable { var detail: JSONValue }
struct RegimenClassInvalidResponse: Codable, Hashable {
    var detail: JSONValue
}
