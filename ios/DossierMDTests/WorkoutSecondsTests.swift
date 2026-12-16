import XCTest
@testable import DossierMD

final class WorkoutSecondsTests: XCTestCase {
    func testMillisecondTruncationKeepsTheBoundaryPaceIdenticalAcrossTwins() {
        let seconds = sessionDurationSecondsK("2026-10-16T10:00:00.000600Z",
            "2026-10-16T10:32:27.400400Z", nil, 0)
        XCTAssertEqual(seconds, 1947.4, accuracy: 1e-9)
        XCTAssertEqual(formatPaceW(5200, seconds), "6:15 /km")
    }

    func testReportPaceNeedsSuppliedSecondsWhileOldMinutesRemainVisible() throws {
        let old = try JSONDecoder().decode(ReportWorkoutItem.self, from: Data(#"{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33,"distance_km":5.2}"#.utf8))
        XCTAssertTrue(reportWorkoutLine(old).contains("33m"))
        XCTAssertFalse(reportWorkoutLine(old).contains("/km"))
        var precise = old
        precise.duration_seconds = 1950
        XCTAssertTrue(reportWorkoutLine(precise).contains("32m 30s"))
        XCTAssertTrue(reportWorkoutLine(precise).contains("6:15 /km"))
        precise.duration_seconds = 0
        XCTAssertTrue(reportWorkoutLine(precise).contains("0s"))
        XCTAssertFalse(reportWorkoutLine(precise).contains("/km"))
    }

    func testDurationEntryPreserves149SecondsAnd400MeterPaceForSave() throws {
        let minutes = try XCTUnwrap(workoutDurationMinutesForSaveW("2:29", false))
        XCTAssertEqual(minutes, 149.0 / 60.0)
        let seconds = sessionDurationSecondsK(nil, nil, minutes, 0)
        XCTAssertEqual(seconds, 149)
        XCTAssertEqual(formatPaceW(400, seconds), "6:13 /km")
        XCTAssertNil(workoutDurationMinutesForSaveW("2:29", true))
        XCTAssertNil(workoutDurationMinutesForSaveW("", false))
        XCTAssertNil(workoutDurationMinutesForSaveW("0", false))
    }

    func testExactArithmeticAndPresentation() {
        var run = WorkoutSessionOut(id: "seconds", member_id: "member", performed_on: "2026-09-01")
        run.activity_type = "running"
        run.duration_min = 32.5
        run.total_distance_m = 5200
        XCTAssertEqual(formatDurationW(sessionDurationSeconds(run)), "32m 30s")
        XCTAssertEqual(formatPaceW(5200, sessionDurationSeconds(run)), "6:15 /km")
        XCTAssertEqual(cardioPRs([run]).fastestPaceSecPerKm!, 375, accuracy: 1e-9)
        XCTAssertEqual(sessionLoad(run), 195, accuracy: 1e-9)
        XCTAssertEqual(6 * 3.5 * 70 / 200 * sessionMinutes(run), 238.875, accuracy: 1e-9)
        XCTAssertEqual(activityBreakdown([run, run])[0].1, 65, accuracy: 1e-9)
        var faster = run
        faster.duration_min = 32.499
        XCTAssertEqual(cardioPRs([run, faster]).fastestPaceSecPerKm!, 32.499 * 60 / 5.2, accuracy: 1e-9)
        XCTAssertEqual(cardioPRs([faster]).longestDurationSec, 1949.94, accuracy: 1e-9)
        XCTAssertEqual(activityBreakdown([faster])[0].1, 32.499, accuracy: 1e-9)
        run.total_distance_m = 399.999
        XCTAssertNil(cardioPRs([run]).fastestPaceSecPerKm)
        run.total_distance_m = 400
        run.duration_min = 2.5
        XCTAssertEqual(cardioPRs([run]).fastestPaceSecPerKm!, 375, accuracy: 1e-9)
        run.moving_seconds = 0
        XCTAssertNil(cardioPRs([run]).fastestPaceSecPerKm)
        XCTAssertEqual(formatDurationW(59.6), "1m")
        XCTAssertEqual(formatDurationW(3599.6), "1h 0m")
        XCTAssertEqual(formatPaceW(1000, 374.5), "6:15 /km")
        XCTAssertEqual(formatPaceForSystem(1609.344, 374.5, "imperial"), "6:15 /mi")
        let setSeconds: Int = 60
        XCTAssertEqual(formatDurationW(setSeconds), "1m")
        XCTAssertEqual(formatPaceForSystem(1000, setSeconds, "metric"), "1:00 /km")
        var setsOnly = run
        setsOnly.moving_seconds = nil
        setsOnly.duration_min = nil
        setsOnly.exercises = [WorkoutExerciseDto(name: "Run", sets: [
            WorkoutSetDto(set_type: "warmup", duration_seconds: 1900), WorkoutSetDto(duration_seconds: 50),
            WorkoutSetDto(completed: false, duration_seconds: 900), WorkoutSetDto(duration_seconds: -10),
        ])]
        XCTAssertEqual(sessionDurationSeconds(setsOnly), 1950, accuracy: 1e-9)
        for invalid in [Double.nan, Double.infinity, -Double.infinity] {
            setsOnly.source = "strava"
            setsOnly.duration_min = invalid
            XCTAssertEqual(sessionDurationSeconds(setsOnly), 1950, accuracy: 1e-9)
        }
        run.moving_seconds = nil
        run.duration_min = nil
        run.started_at = "2026-10-16T10:00:00Z"
        run.ended_at = "2026-10-16T10:32:30.250Z"
        XCTAssertEqual(formatDurationW(sessionDurationSeconds(run)), "32m 30s")
        XCTAssertEqual([run, run].reduce(0.0) { $0 + sessionMinutes($1) }, 65.00833333333334, accuracy: 1e-9)
        XCTAssertEqual(formatDurationW(workoutFinishSecondsW(1950, "40", 900)), "32m 30s")
        XCTAssertEqual(formatDurationW(workoutFinishSecondsW(nil, "32:30", 900)), "32m 30s")
        XCTAssertEqual(formatDurationW(workoutFinishSecondsW(nil, "", 1950)), "32m 30s")
    }

    func testOldAndNewReportDurationPayloadsDecode() throws {
        let old = try JSONDecoder().decode(ReportWorkoutItem.self, from: Data(#"{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33}"#.utf8))
        XCTAssertEqual(old.duration_minutes, 33)
        XCTAssertNil(old.duration_seconds)
        let precise = try JSONDecoder().decode(ReportWorkoutItem.self, from: Data(#"{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33,"duration_seconds":1950.25}"#.utf8))
        XCTAssertEqual(precise.duration_seconds ?? .nan, 1950.25, accuracy: 1e-9)
        let zero = try JSONDecoder().decode(ReportWorkoutItem.self, from: Data(#"{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":33,"duration_seconds":0}"#.utf8))
        XCTAssertEqual(zero.duration_seconds ?? .nan, 0, accuracy: 1e-9)
        let missing = try JSONDecoder().decode(ReportWorkoutItem.self, from: Data(#"{"performed_on":"2026-10-16","activity_type":"running","duration_minutes":null,"duration_seconds":null}"#.utf8))
        XCTAssertNil(missing.duration_minutes)
        XCTAssertNil(missing.duration_seconds)
    }
}
