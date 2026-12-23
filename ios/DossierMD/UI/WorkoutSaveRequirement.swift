import Foundation

/// Twin: Android ui/WorkoutSaveRequirement.kt ↔ web lib/workouts.ts. Duration-only activities need no strength sets.
func workoutSaveRequirement(activity: String, durationSeconds: Int?, setCounts: [Int], routine: Bool = false) -> String? {
    if !setCounts.isEmpty {
        return setCounts.allSatisfy { $0 > 0 } ? nil : "Add at least one set to each exercise."
    }
    if routine || activityView(activity) == "strength" { return "Add an exercise with at least one set." }
    if (durationSeconds ?? 0) > 0 { return nil }
    return "Enter a duration greater than zero or add an exercise with a set."
}

/// A live clock that has run longer than this may have been forgotten, so Finish asks for the real
/// length instead of saving the clock. Twin: Android ui/WorkoutSaveRequirement.kt ↔ web lib/workouts.ts.
let liveClockCheckSeconds: Int64 = 3 * 3600
let realLengthError = "Enter a time no longer than the clock ran, such as 45 or 1:15."

func realLengthPrompt(_ elapsedSeconds: Int64) -> String {
    "The clock ran for \(formatDurationW(Double(elapsedSeconds))). How long was the workout?"
}

/// A live workout's length: its clock, or past the check the typed length (above zero, at most the
/// clock); nil while that is still to be entered. Two parts read as h:mm: after a clock of over
/// three hours "3:30" means hours, and a mm:ss reading would save minutes.
func liveWorkoutSeconds(_ elapsedSeconds: Int64, _ typed: String) -> Int64? {
    if elapsedSeconds <= liveClockCheckSeconds { return elapsedSeconds }
    let text = typed.filter { $0 == ":" }.count == 1 ? typed + ":00" : typed
    guard let seconds = parseDurationToSecondsW(text), seconds > 0, Int64(seconds) <= elapsedSeconds else { return nil }
    return Int64(seconds)
}

/// The recorded start-to-end length in seconds, or 0 when there is none.
func recordedSpanSeconds(_ startedAt: String?, _ endedAt: String?) -> Double {
    sessionDurationSecondsK(startedAt, endedAt, nil, 0)
}

/// What an edit's Duration field opens on: the recorded length the workout's card shows, so a typed
/// correction replaces it. Twin: web lib/workouts.ts sessionDurationInput.
func sessionDurationInputW(_ startedAt: String?, _ endedAt: String?, _ durationMin: Double?, _ source: String) -> String {
    let span = source == "strava" && durationMin != nil ? 0 : recordedSpanSeconds(startedAt, endedAt)
    if span > 0 { return formatMmSsW(Int(span.rounded())) }
    return durationMin.map { $0 == 0 ? "0:00" : formatMmSsW(Int(($0 * 60).rounded())) } ?? ""
}

/// The length an edited workout will show: a route's moving time, else the typed length, else (an
/// empty field) the recorded span; nil for an unreadable one.
func editedWorkoutSeconds(_ startedAt: String?, _ endedAt: String?, _ movingSeconds: Int?, _ typed: String) -> Int? {
    if let movingSeconds { return movingSeconds }
    return typed.isBlank ? Int(recordedSpanSeconds(startedAt, endedAt)) : parseDurationToSecondsW(typed)
}

/// The end to save with an edit: a typed length moves it, because the recorded span is what every
/// surface shows; Strava's own duration already wins over its span, which is kept.
/// Twin: web lib/workouts.ts sessionSpanForSave.
func correctedEndedAt(_ startedAt: String?, _ endedAt: String?, _ source: String, _ typedSeconds: Int?) -> String? {
    guard let startedAt, let typedSeconds, typedSeconds > 0, source != "strava",
          recordedSpanSeconds(startedAt, endedAt) > 0, let start = workoutInstantMillisW(startedAt) else { return endedAt }
    // Milliseconds kept, or a start of 18:00:00.600 would give back a second less than was typed.
    return isoInstantW((start / 1000 + Int64(typedSeconds)) * 1000).dropLast() + String(format: ".%03dZ", Int(start % 1000))
}
