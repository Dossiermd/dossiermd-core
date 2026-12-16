import XCTest
@testable import DossierMD

/// Twin: Android WorkoutSaveRequirementTest + the pending-write UI integration test.
final class WorkoutSaveRequirementTests: XCTestCase {
    func testDurationOnlyActivitiesNeedNoExerciseSets() {
        for activity in ["walking", "running", "cycling", "swimming", "rowing", "hiit", "yoga", "pilates", "sport", "other"] {
            XCTAssertNil(workoutSaveRequirement(activity: activity, durationSeconds: 60, setCounts: []), activity)
        }
    }

    func testStrengthAndRoutinesStillRequireExerciseSets() {
        XCTAssertEqual(workoutSaveRequirement(activity: "strength_training", durationSeconds: 60, setCounts: []),
            "Add an exercise with at least one set.")
        XCTAssertEqual(workoutSaveRequirement(activity: "walking", durationSeconds: 60, setCounts: [], routine: true),
            "Add an exercise with at least one set.")
        XCTAssertEqual(workoutSaveRequirement(activity: "walking", durationSeconds: 60, setCounts: [0]),
            "Add at least one set to each exercise.")
        XCTAssertNil(workoutSaveRequirement(activity: "strength_training", durationSeconds: nil, setCounts: [1]))
    }

    func testMissingOrZeroDurationExplainsDisabledAction() {
        for duration in [nil, 0, -1] as [Int?] {
            XCTAssertEqual(workoutSaveRequirement(activity: "walking", durationSeconds: duration, setCounts: []),
                "Enter a duration greater than zero or add an exercise with a set.")
        }
    }
}
