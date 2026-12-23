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
