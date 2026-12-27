import XCTest

/// Source tripwires for the screen-level read retries and the Tree/Travel error lines.
/// A screen "Try again" that only bumped a counter stayed short-circuited while
/// OfflineState was known-offline; `retryRead { … }` arms the retry token first, as Android's
/// read-error retries do (ListReadStates.kt, PeopleScreen.kt, Documents.kt). XCTest cannot observe a
/// SwiftUI button's action or a VoiceOver announcement, so these read the screen sources.
///
/// Xcode-only like the rest of DossierMDTests.
final class ReadRetryTripwireTests: XCTestCase {
    private func source(_ name: String) throws -> String {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        return try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
    }

    func testEveryScreenRetryArmsTheRetryToken() throws {
        let files = [
            "TreeScreen.swift", "TravelScreen.swift", "YearReviewScreen.swift",
            "SearchScreen.swift", "CdaViewer.swift", "DicomViewer.swift",
        ]
        for name in files {
            let text = try source(name)
            // The shared failed-read view arms the token itself.
            XCTAssertTrue(text.contains("retryRead {") || text.contains("PollReadError("),
                          "\(name) has a retry that does not arm OfflineState.retry()")
        }
        XCTAssertTrue(try source("../UI/ListReadStates.swift").contains("retryRead(onRetry)"))
        XCTAssertFalse(try source("DicomViewer.swift").contains("Button(\"Retry\""),
                       "FetchFailed must use the shared failed-read view")
    }

    /// The app has no pull-to-refresh, so no failure may tell anyone to pull.
    func testNoCopyAsksForAPullToRefresh() throws {
        let app = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("DossierMD")
        let files = try XCTUnwrap(FileManager.default.enumerator(at: app, includingPropertiesForKeys: nil))
        var read = 0
        for case let file as URL in files where file.pathExtension == "swift" {
            read += 1
            let text = try String(contentsOf: file, encoding: .utf8)
            XCTAssertFalse(text.contains("pull again later"), file.lastPathComponent)
        }
        XCTAssertGreaterThan(read, 100)
    }

    func testMeasurementReadFailuresCannotRenderTheEmptyChartOrStatistics() throws {
        let text = try source("MeasurementsScreen.swift")
        XCTAssertTrue(text.contains("if measurements.error != nil || probe.error != nil || (wantGrain != .raw && dailyRollup.error != nil)"))
        XCTAssertTrue(text.contains("else if measurements.isLoading"))
        // The statistics come from one summary: it can be read again, and a failed one shows no figure
        // (AnalyticsPanelTests).
        XCTAssertTrue(text.contains("let retrySummary = { retryRead { refresh += 1 } }"))
        XCTAssertTrue(text.contains("if let api = error as? ApiError, [401, 403, 409, 422].contains(api.status) { throw error }"))
        XCTAssertFalse(text.contains("let raw = try? await vm.repo.api.measurements("))
        XCTAssertTrue(text.contains("message: \"Could not load measurement history.\""))
    }

    func testMeasurementTableReadFailurePrecedesTheEmptyState() throws {
        let text = try source("MeasurementDataScreen.swift")
        let failed = try XCTUnwrap(text.range(of: "if readings.error != nil || seriesReadings.error != nil"))
        let empty = try XCTUnwrap(text.range(of: "if rows.isEmpty"))
        XCTAssertLessThan(failed.lowerBound, empty.lowerBound)
        XCTAssertTrue(text.contains("Could not load measurement history."))
    }

    func testCorruptOldOnlyMeasurementProbePrecedesSetupAndEmptyWithRetry() throws {
        // A 400-day-old corrupt-only series leaves bounded reads empty but fails the probe.
        // SwiftUI is not mounted here; guard the screen wiring in addition to LoadStateTests.
        let text = try source("MeasurementsScreen.swift")
        let failed = try XCTUnwrap(text.range(of: "if measurements.error != nil || probe.error != nil"))
        let setup = try XCTUnwrap(text.range(of: "else if measFirstRun"))
        let card = try XCTUnwrap(text.range(of: "metricCard(\n"))
        XCTAssertLessThan(failed.lowerBound, setup.lowerBound)
        XCTAssertLessThan(failed.lowerBound, card.lowerBound)
        let failureBranch = String(text[failed.lowerBound..<setup.lowerBound])
        XCTAssertTrue(failureBranch.contains("PollReadError(message: \"Could not load measurement history.\""))
        XCTAssertTrue(failureBranch.contains("retryRead { refresh += 1 }"))
        XCTAssertTrue(text.contains("let probed: SeriesProbe? = probe.value?.key == probeKey ? probe.value : nil"))
        XCTAssertTrue(text.contains("let knownTotal: Int? = probed.flatMap"))
        XCTAssertTrue(text.contains("(measurements.value == nil || probed == nil) ? nil"))
    }

    /// A vaccine row a later read finds recorded shows "Recorded" once no attempt of its own is
    /// pending; a frozen attempt keeps its Retry. TWIN: Android TravelScreen.kt.
    func testATravelRowRecordedByALaterReadShowsRecordedOnceNoAttemptIsPending() throws {
        XCTAssertTrue(try source("TravelScreen.swift").contains("if (recorded || write.phase == .CONFIRMED) && write.snapshot == nil"))
    }

    /// Travel's write failures and the tree's add-person form use the announced action message.
    func testTreeAndTravelErrorLinesAreAnnounced() throws {
        XCTAssertTrue(try source("TravelScreen.swift").contains("FormActionMessage("))
        XCTAssertTrue(try source("TreeScreen.swift").contains("AddMemberDialog("))
        XCTAssertTrue(try source("PeopleDialogs.swift").contains("DialogSheet(title: \"Edit person\""))
    }

    /// The person and their relationship are one POST /members, so the tree has no separate
    /// relationship write (and no "person saved, relationship not yet" retry) to recover.
    func testTheTreeSendsThePersonAndRelationshipInOneRequest() throws {
        let tree = try source("TreeScreen.swift")
        XCTAssertTrue(tree.contains("repo.api.createMember(fid, idempotencyKey: memberKey, bodyJson:"))
        XCTAssertFalse(tree.contains("createRelationship("))
    }
}
