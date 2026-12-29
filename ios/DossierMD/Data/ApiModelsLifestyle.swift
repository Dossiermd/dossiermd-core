import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 5:
// sleep / menstrual cycle + intimacy / pregnancy / newborn logs / daily journal /
// social history / weight goals).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

// --- sleep ---------------------------------------------------------------

struct SleepStage: Codable, Hashable {
    var stage: String
    var start: String
    var end: String
}

struct SleepEntryOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var night_of: String // YYYY-MM-DD (morning you woke)
    @DefaultEmptyString var source: String = "manual"
    var sleep_start: String?
    var sleep_end: String?
    var duration_min: Double?
    var duration_basis: String? = nil // Missing old-cache basis means unknown.
    var in_bed_min: Double? = nil
    var legacy_duration_min: Double? = nil
    var quality: Int? // 1–5 perceived
    var awakenings: Int?
    var nocturia: Int? // times up to urinate
    var latency_min: Double?
    var journal: String?
    /// Minutes east of UTC the clock times were ENTERED in, so a night logged abroad still
    /// reads back as the bedtime that was typed.
    var tz_offset_min: Int?
    var stages: [SleepStage]?
    var source_app: String? = nil
    var synced_night_of: String? = nil // the vendor's date of a synced night that was moved
}

struct SleepEntryCreate: Codable, Hashable {
    var member_id: String
    var night_of: String
    var sleep_start: String?
    var sleep_end: String?
    var duration_min: Double?
    var quality: Int?
    var awakenings: Int?
    var nocturia: Int?
    var latency_min: Double?
    var journal: String?
    var tz_offset_min: Int?
    var stages: [SleepStage]?
    @DefaultEmptyString var source: String = "manual"
    var source_app: String? = nil
    var duration_basis: String? = nil
    var synced_night_of: String? = nil
}

/// Partial edit of a logged night (PATCH). A nil field is OMITTED from the body, so the
/// server leaves that field as stored; `member_id` is deliberately absent (moving a night
/// to a different person isn't an edit).
struct SleepEntryUpdate: Codable, Hashable {
    var night_of: String?
    var sleep_start: String?
    var sleep_end: String?
    var duration_min: Double?
    var quality: Int?
    var awakenings: Int?
    var nocturia: Int?
    var latency_min: Double?
    var journal: String?
    var tz_offset_min: Int?
    var stages: [SleepStage]?
    var source: String?

    /// Keys to encode as an explicit JSON null.
    ///
    /// The synthesized encoder uses `encodeIfPresent`, so a nil is OMITTED — which is exactly
    /// what the endpoint reads as *unchanged*. A field the editor means to CLEAR therefore
    /// cannot simply be left nil. The case that needs it: switching an already-timed night to
    /// "Just how long" must clear `sleep_start`/`sleep_end`, or the new duration lands while
    /// the old clock times survive and that night keeps counting toward the schedule card.
    /// Not itself encoded (it is absent from `CodingKeys`).
    var clear: Set<String> = []
    var duration_basis: String? = nil

    private enum CodingKeys: String, CodingKey {
        case night_of, sleep_start, sleep_end, duration_min, quality, awakenings
        case nocturia, latency_min, journal, tz_offset_min, stages, source, duration_basis
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(night_of, forKey: .night_of)
        try c.encodeIfPresent(sleep_start, forKey: .sleep_start)
        try c.encodeIfPresent(sleep_end, forKey: .sleep_end)
        try c.encodeIfPresent(duration_min, forKey: .duration_min)
        try c.encodeIfPresent(duration_basis, forKey: .duration_basis)
        try c.encodeIfPresent(quality, forKey: .quality)
        try c.encodeIfPresent(awakenings, forKey: .awakenings)
        try c.encodeIfPresent(nocturia, forKey: .nocturia)
        try c.encodeIfPresent(latency_min, forKey: .latency_min)
        try c.encodeIfPresent(journal, forKey: .journal)
        try c.encodeIfPresent(tz_offset_min, forKey: .tz_offset_min)
        try c.encodeIfPresent(stages, forKey: .stages)
        try c.encodeIfPresent(source, forKey: .source)
        for key in clear {
            if let k = CodingKeys(stringValue: key) { try c.encodeNil(forKey: k) }
        }
    }
}

// --- cycle (menstrual tracking) ------------------------------------------

struct CycleLogOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var logged_on: String // YYYY-MM-DD
    var flow: String? // "spotting" | "light" | "medium" | "heavy"
    @DefaultEmptyList var symptoms: [String] = []
    var mood: String?
    var notes: String?
    // Fertility-awareness fields (Tier-1, all optional).
    var bbt: Double? // basal body temperature, °C
    var lh_test: String? // "positive" | "negative"
    var cervical_mucus: String? // "dry"|"sticky"|"creamy"|"eggwhite"|"watery"
    var sexual_activity: String? // "none"|"protected"|"unprotected"
    // Tier-2 opt-out ("Keep private"): filtered from the physician report, the caregiver
    // digest and the assistant — still in the owner's own archive.
    @DefaultFalse var exclude_from_processing: Bool = false
    // The day's revision: sent back as CycleLogCreate.expected_updated_at to replace this day.
    // Nil only in an offline copy saved before the server sent one.
    var updated_at: String? = nil
    // "damaged" | "locked": the saved day can't be opened, so everything it says is missing here.
    var unreadable: String? = nil
}

struct CyclePreferenceOut: Codable, Hashable {
    var member_id: String
    var expected_cycle_length: Int?
    var expected_period_length: Int?
    // User-declared: contraception that suppresses ovulation (continuous pill, hormonal IUD,
    // implant). Never inferred from a medication name.
    @DefaultFalse var suppresses_ovulation: Bool = false
}

struct CyclePreferenceUpdate: Codable, Hashable {
    var expected_cycle_length: Int?
    var expected_period_length: Int?
    var suppresses_ovulation: Bool?
}

/// Partial update of the cycle preference (PATCH) — only the fields sent are written.
struct CyclePreferencePatch: Codable, Hashable {
    var expected_cycle_length: Int?
    var expected_period_length: Int?
    var suppresses_ovulation: Bool?
}

struct CycleLogCreate: Codable, Hashable {
    var member_id: String
    var logged_on: String
    var flow: String?
    @DefaultEmptyList var symptoms: [String] = []
    var mood: String?
    var notes: String?
    var bbt: Double?
    var lh_test: String?
    var cervical_mucus: String?
    var sexual_activity: String?
    var exclude_from_processing: Bool?
    // The revision of the saved day this whole-day write replaces (nil: none was saved). A
    // stale one is refused with 409 `cycle_day_conflict`, so a late capture can't erase a newer day.
    var expected_updated_at: String? = nil
    // True only after the person agreed to replace a damaged day; without it DossierMD answers 409
    // `cycle_day_unreadable`.
    var replace_unreadable: Bool? = nil
}

/// Partial update of one logged day (PATCH) — only the fields sent are written, so a quick
/// "mark this day private" doesn't blank the flow/symptoms the POST upsert would rewrite.
/// Optionals encode as absent (`encodeIfPresent`), which is exactly the contract.
struct CycleLogPatch: Codable, Hashable {
    var member_id: String
    var logged_on: String
    var flow: String?
    var symptoms: [String]?
    var mood: String?
    var notes: String?
    var bbt: Double?
    var lh_test: String?
    var cervical_mucus: String?
    var sexual_activity: String?
    var exclude_from_processing: Bool?
    // When set, checked like CycleLogCreate's; left out (nil), the merge is unchecked.
    var expected_updated_at: String? = nil
}

/// Standalone intimacy log — sexual activity only, no period/fertility fields.
struct IntimacyLogCreate: Codable, Hashable {
    var member_id: String
    var logged_on: String
    var sexual_activity: String?
}

// --- pregnancy (week-by-week, kicks, contractions) -----------------------

struct PregnancyOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var due_date: String? // YYYY-MM-DD
    var last_period_date: String? // YYYY-MM-DD
    var started_on: String
    var active: Bool?
    var ended_on: String?
    var notes: String?
    var exclude_from_processing: Bool?
}

struct PregnancyCreate: Codable, Hashable {
    var member_id: String
    var due_date: String?
    var last_period_date: String?
    var started_on: String?
    var notes: String?
    var exclude_from_processing: Bool?
}

struct PregnancyUpdate: Codable, Hashable {
    var due_date: String?
    var last_period_date: String?
    var active: Bool?
    var ended_on: String?
    var notes: String?
    var exclude_from_processing: Bool?
}

struct PregnancyLogOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var pregnancy_id: String
    var kind: String // "kick_session" | "contraction"
    var started_at: String // ISO-8601 instant
    var ended_at: String?
    var count: Int?
    var intensity: Int?
    var notes: String?
}

struct PregnancyLogCreate: Codable, Hashable {
    var pregnancy_id: String
    var kind: String
    var started_at: String
    var ended_at: String?
    var count: Int?
    var intensity: Int?
    var notes: String?
}

// --- newborn logs ------------------------------------------------------------

struct NewbornLogOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var kind: String
    var started_at: String
    var ended_at: String?
    var side: String?
    var volume_ml: Double?
    var diaper: String?
    var notes: String?
}

struct NewbornLogCreate: Codable, Hashable {
    var member_id: String
    var kind: String
    var started_at: String
    var ended_at: String?
    var side: String?
    var volume_ml: Double?
    var diaper: String?
    var notes: String?
}

struct NewbornLogUpdate: Codable, Hashable {
    var started_at: String?
    var ended_at: String?
    var side: String?
    var volume_ml: Double?
    var diaper: String?
    var notes: String?
}

// --- daily journal (private diary — one entry per person per day; never in reports) ---

struct JournalEntryOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var entry_date: String
    var text: String
    var encrypted_text: String? = nil
    var author_user_id: String? = nil
    var mood: Int? // 1 rough – 5 great
    @DefaultEmptyList var tags: [String] = []
    // Linked condition/record ids — kept inside the encrypted payload, never a cleartext join.
    @DefaultEmptyList var record_ids: [String] = []
    // The entry's revision, sent back as [JournalEntryUpsert.expected_updated_at]. Opaque: never parsed.
    var updated_at: String? = nil
    // Why the saved entry can't be opened: "damaged" (it never will) or "locked" (its key is missing).
    var unreadable: String? = nil
    // Set by `VaultCustody.decryptJournalEntry` from inside the seal, never taken from the server (it
    // has no coding key): the words were sealed for this journal. TWIN: web `sealed_elsewhere` (its opposite).
    var words_from_here = false

    private enum CodingKeys: String, CodingKey {
        case id, member_id, entry_date, text, encrypted_text, author_user_id, mood, tags, record_ids, updated_at, unreadable
    }
}

struct JournalEntryUpsert: Codable, Hashable {
    var member_id: String
    var entry_date: String
    var text: String
    var encrypted_text: String? = nil
    var mood: Int?
    @DefaultEmptyList var tags: [String] = []
    @DefaultEmptyList var record_ids: [String] = []
    // The revision this save replaces; nil = no entry was saved. A stale one is refused (409).
    var expected_updated_at: String? = nil
    // The person agreed to replace a damaged entry.
    var replace_unreadable: Bool? = nil
}

// --- lifestyle: social history + weight goals -------------------------------------
// One row per person each. drug_use_notes is encrypted like everything AND never
// included in any report/share egress. DTOs kept in lockstep with the contract.

struct SocialHistoryOut: Codable, Hashable {
    var member_id: String
    var smoking_status: String? // never | former | current
    var smoking_quit_date: String?
    var cigarettes_per_day: Double?
    var smoking_years: Double?
    var alcohol_units_per_week: Double?
    var alcohol_notes: String?
    var drug_use_notes: String?
    var updated_at: String?
}

struct SocialHistoryUpdate: Codable, Hashable {
    var smoking_status: String?
    var smoking_quit_date: String?
    var cigarettes_per_day: Double?
    var smoking_years: Double?
    var alcohol_units_per_week: Double?
    var alcohol_notes: String?
    var drug_use_notes: String?
}

struct WeightGoalOut: Codable, Hashable {
    var member_id: String
    var target_value: Double
    @DefaultEmptyString var unit: String = "kg" // kg | lb
    var start_value: Double?
    var start_date: String?
    var target_date: String?
    @DefaultTrue var active: Bool = true
    var updated_at: String?
}

struct WeightGoalUpdate: Codable, Hashable {
    var target_value: Double
    @DefaultEmptyString var unit: String = "kg"
    var start_value: Double?
    var start_date: String?
    var target_date: String?
    @DefaultTrue var active: Bool = true
}
