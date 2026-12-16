import Foundation

// Wire models for the DossierMD API — port of android `data/ApiModels.kt` (part 7:
// exercise catalog / workout sessions + sets / GPS routes / goals / reusable routines /
// multi-day training plans).
// Property names are the JSON keys verbatim (snake_case, no CodingKeys).

// --- exercise / workouts -------------------------------------------------

struct ExerciseCatalogItemOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    @DefaultEmptyString var measurement_type: String = "weight_reps"
    @DefaultEmptyString var category: String = "strength"
    @DefaultEmptyList var primary_muscles: [String] = []
    @DefaultEmptyList var secondary_muscles: [String] = []
    var equipment: String?
    var mechanic: String?
    var force: String?
    @DefaultZeroDouble var met: Double = 3.5
    var default_unit: String?
    @DefaultFalse var is_distance_based: Bool = false
    @DefaultFalse var verified: Bool = false
    @DefaultFalse var is_custom: Bool = false
}

/// One logged set. Used for both create + read (id null on create). Only the fields
/// relevant to the exercise's measurement type are populated.
struct WorkoutSetDto: Codable, Hashable, Identifiable {
    var id: String?
    @DefaultEmptyString var set_type: String = "working"
    @DefaultTrue var completed: Bool = true
    var weight: Double?
    var reps: Int?
    var distance_m: Double?
    var duration_seconds: Int?
    var rpe: Double?
    var rir: Int?
    var note: String?
}

struct WorkoutExerciseDto: Codable, Hashable, Identifiable {
    var id: String?
    var catalog_item_id: String?
    var name: String
    @DefaultEmptyString var measurement_type: String = "weight_reps"
    var superset_group: Int?
    var rest_seconds: Int?
    var note: String?
    @DefaultEmptyList var sets: [WorkoutSetDto] = []
}

struct WorkoutSessionOut: Codable, Hashable, Identifiable {
    var id: String
    var member_id: String
    var performed_on: String
    @DefaultEmptyString var activity_type: String = "strength_training"
    @DefaultEmptyString var status: String = "completed"
    var started_at: String?
    var ended_at: String?
    @DefaultEmptyString var source: String = "manual"
    @DefaultZeroInt var position: Int = 0
    var title: String?
    var notes: String?
    // Attended-class metadata (classes-family sessions).
    var class_name: String?
    var studio: String?
    var instructor: String?
    // Retrospective session duration in minutes (live sessions carry started/ended).
    var duration_min: Double?
    @DefaultEmptyList var exercises: [WorkoutExerciseDto] = []
    // Tier-0 GPS route summary (the full track is at .../workout-sessions/{id}/route).
    @DefaultFalse var has_route: Bool = false
    var total_distance_m: Double?
    var elevation_gain_m: Double?
    var elevation_loss_m: Double?
    var moving_seconds: Int?
    var break_count: Int?
    var source_app: String? = nil
    var external_id: String? = nil
    var elapsed_seconds: Int? = nil
    var avg_hr: Int? = nil
    var max_hr: Int? = nil
    var calories: Double? = nil
    var tz_offset_min: Int? = nil
}

struct WorkoutSessionCreate: Codable, Hashable {
    var member_id: String
    var performed_on: String
    @DefaultEmptyString var activity_type: String = "strength_training"
    @DefaultEmptyString var status: String = "completed"
    var started_at: String?
    var ended_at: String?
    @DefaultEmptyString var source: String = "manual"
    var title: String?
    var notes: String?
    var class_name: String?
    var studio: String?
    var instructor: String?
    var duration_min: Double?
    @DefaultEmptyList var exercises: [WorkoutExerciseDto] = []
    var route: [RoutePoint]?
    var source_app: String? = nil
}

/// One GPS fix on a cardio route (Tier-1). t = epoch seconds; ele metres; hr/cad optional.
struct RoutePoint: Codable, Hashable {
    var lat: Double
    var lng: Double
    var ele: Double?
    var t: Double?
    var hr: Int?
    var cad: Int?
}

/// The decrypted GPS track for a session — lazy-loaded, never in the session list.
struct WorkoutRouteOut: Codable, Hashable {
    @DefaultEmptyList var points: [RoutePoint] = []
}

struct WorkoutGoalOut: Codable, Hashable {
    var member_id: String
    @DefaultZeroInt var weekly_sessions_target: Int = 3
    @DefaultZeroInt var weekly_active_minutes_target: Int = 150
    var weekly_sets_target: Int?
    var weekly_distance_m_target: Int?
    var max_hr_override: Int?
    var resting_hr: Int?
}

struct WorkoutGoalUpdate: Codable, Hashable {
    @DefaultZeroInt var weekly_sessions_target: Int = 3
    @DefaultZeroInt var weekly_active_minutes_target: Int = 150
    var weekly_sets_target: Int?
    var weekly_distance_m_target: Int?
    var max_hr_override: Int?
    var resting_hr: Int?
}

/// A planned set in a routine — the numbers are targets (no completion flag).
struct RoutineSetDto: Codable, Hashable {
    @DefaultEmptyString var set_type: String = "working"
    var weight: Double?
    var reps: Int?
    var distance_m: Double?
    var duration_seconds: Int?
}

struct RoutineExerciseDto: Codable, Hashable {
    var catalog_item_id: String?
    var name: String
    @DefaultEmptyString var measurement_type: String = "weight_reps"
    var superset_group: Int?
    var rest_seconds: Int?
    @DefaultEmptyList var sets: [RoutineSetDto] = []
}

struct RoutineOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    @DefaultEmptyString var activity_type: String = "strength_training"
    var member_id: String?
    var notes: String?
    @DefaultEmptyList var exercises: [RoutineExerciseDto] = []
    @DefaultFalse var shared: Bool = false
}

struct RoutineCreate: Codable, Hashable {
    var name: String
    @DefaultEmptyString var activity_type: String = "strength_training"
    var member_id: String?
    var notes: String?
    @DefaultEmptyList var exercises: [RoutineExerciseDto] = []
    @DefaultFalse var shared: Bool = false
}

struct RoutineUpdate: Codable, Hashable {
    var shared: Bool?
    var name: String?
}

struct RoutineCopy: Codable, Hashable {
    var routine_id: String
}

// --- training plans (multi-day programs) ---------------------------------
struct WorkoutPlanDayDto: Codable, Hashable {
    var label: String
    var routine_id: String?
}

struct WorkoutPlanOut: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var member_id: String?
    var notes: String?
    @DefaultEmptyList var days: [WorkoutPlanDayDto] = []
}

struct WorkoutPlanCreate: Codable, Hashable {
    var name: String
    var member_id: String?
    var notes: String?
    @DefaultEmptyList var days: [WorkoutPlanDayDto] = []
}
