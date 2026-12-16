import XCTest
@testable import DossierMD

/// The UI-side debounce/Resume later regression runs in Android WorkoutDurationEntryTest.
final class WorkoutDurationEntryTests: XCTestCase {
    func testDurationOnlyDraftRoundTripsWithItsCaptureKeyAndEmptyExercises() throws {
        let draft = WorkoutDraftData(familyId: "family-1", memberId: "mem-1", day: "2026-10-07",
            title: "Walking draft", activity: "walking", durationInput: "1", submissionKey: "walking-draft-key")
        let json = try XCTUnwrap(WorkoutDraftStore.toJson(draft))
        let resumed = try JSONDecoder().decode(WorkoutDraftData.self, from: Data(json.utf8))
        XCTAssertEqual(resumed, draft)
        XCTAssertEqual(resumed.durationInput, "1")
        XCTAssertTrue(resumed.exercises.isEmpty)
        XCTAssertEqual(resumed.submissionKey, "walking-draft-key")
    }

    func testResumeLaterFlushesCurrentDraftBeforeDismissAndRetainsItOnPersistenceFailure() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/WorkoutEditor.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        let close = String(source.components(separatedBy: "private func closeNow(clearDraft: Bool) {")[1]
            .components(separatedBy: "private func requestClose()")[0])
        XCTAssertTrue(close.contains("guard await captureStillCurrent() else"))
        XCTAssertTrue(close.contains("WorkoutDraftStore.toJson(draftData())"))
        let persist = try XCTUnwrap(close.range(of: "try WorkoutDraftStore.save(json, generation: phiGeneration)"))
        let dismiss = try XCTUnwrap(close.range(of: "onDismiss()", options: .backwards))
        XCTAssertLessThan(persist.lowerBound, dismiss.lowerBound)
        XCTAssertTrue(close.contains("catch"))
        XCTAssertTrue(close.contains("draftSuppressed = false"))
        XCTAssertTrue(close.contains("Could not save your draft on this device. Keep this editor open and retry."))
    }


    func testStrictDecimalAndOverflowDurationTwins() {
        for (raw, seconds) in [("6,2",372),("6.2",372),("2:29",149),("1:02:10",3730),("35791394:07",2147483647),("596523:14:07",2147483647)] { XCTAssertEqual(parseDurationToSecondsW(raw), seconds) }
        for raw in ["1e3", "1,234,5", "1 234", "Infinity", "35791394.2", "35791394,2", "2147483647:00", "596523:14:08", "9223372036854775807:00", "0:9223372036854775807", String(repeating: "9", count: 308) + ".5", String(repeating: "9", count: 308) + ",5", String(repeating: "9", count: 308) + ":00"] {
            XCTAssertNil(parseDurationToSecondsW(raw), raw)
            XCTAssertEqual(filterDurationInput(raw), raw)
        }
    }
}
