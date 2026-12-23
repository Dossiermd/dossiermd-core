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

    func testALiveClockPastThreeHoursNeedsATypedLengthWithinIt() {
        XCTAssertEqual(liveWorkoutSeconds(2400, ""), 2400)
        XCTAssertEqual(liveWorkoutSeconds(10800, ""), 10800)
        XCTAssertEqual(liveWorkoutSeconds(10801, ""), nil)
        XCTAssertEqual(liveWorkoutSeconds(82800, "40"), 2400)
        XCTAssertEqual(liveWorkoutSeconds(12630, "3:30"), 12600)
        XCTAssertEqual(liveWorkoutSeconds(82800, "1:15 "), 4500)
        XCTAssertEqual(liveWorkoutSeconds(82800, "45:30"), nil)
        XCTAssertEqual(liveWorkoutSeconds(82800, "1:02:10"), 3730)
        XCTAssertEqual(liveWorkoutSeconds(82800, "23:00:00"), 82800)
        XCTAssertEqual(liveWorkoutSeconds(82800, "23:00:01"), nil)
        XCTAssertEqual(liveWorkoutSeconds(82800, "0"), nil)
        XCTAssertEqual(liveWorkoutSeconds(82800, "abc"), nil)
        XCTAssertEqual(realLengthPrompt(83100), "The clock ran for 23h 5m. How long was the workout?")
    }

    func testAnEditOpensOnTheLengthTheCardShows() {
        let start = "2026-07-19T18:00:00", end = "2026-07-19T18:50:00Z"
        XCTAssertEqual(sessionDurationInputW(start, end, 45, "manual"), "50:00")
        XCTAssertEqual(sessionDurationInputW(start, end, 45, "strava"), "45:00")
        XCTAssertEqual(sessionDurationInputW(nil, nil, 45, "manual"), "45:00")
    }

    func testATypedLengthMovesTheRecordedEndNeverStravas() {
        let start = "2026-07-19T18:00:00.600", end = "2026-07-20T17:00:00Z"
        let corrected = correctedEndedAt(start, end, "manual", 2700)
        XCTAssertEqual(corrected, "2026-07-19T18:45:00.600Z")
        XCTAssertEqual(sessionDurationSecondsK(start, corrected, 45, 0), 2700)
        XCTAssertEqual(correctedEndedAt(start, end, "strava", 2700), end)
        XCTAssertEqual(correctedEndedAt(start, end, "manual", nil), end)
        XCTAssertNil(correctedEndedAt(start, nil, "manual", 2700))
    }

    func testAnEditShowsTheRoutesMovingTimeThenTheTypedLengthThenTheSpan() {
        let start = "2026-07-19T18:00:00Z", end = "2026-07-19T19:00:00Z"
        XCTAssertEqual(editedWorkoutSeconds(start, end, 1800, ""), 1800)
        XCTAssertEqual(editedWorkoutSeconds(start, end, 0, "45"), 0)
        XCTAssertEqual(editedWorkoutSeconds(start, end, nil, "45"), 2700)
        XCTAssertEqual(editedWorkoutSeconds(start, end, nil, ""), 3600)
        XCTAssertEqual(editedWorkoutSeconds(start, end, nil, "abc"), nil)
    }
}
