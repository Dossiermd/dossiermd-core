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
            XCTAssertTrue(text.contains("retryRead {"), "\(name) has a retry that does not arm OfflineState.retry()")
        }
        XCTAssertFalse(try source("DicomViewer.swift").contains("Button(\"Retry\", action: onRetry)"),
                       "FetchFailed's Retry must go through retryRead")
    }

    func testMeasurementReadFailuresCannotRenderTheEmptyChartOrStatistics() throws {
        let text = try source("MeasurementsScreen.swift")
        XCTAssertTrue(text.contains("if measurements.error != nil || probe.error != nil || (wantGrain != .raw && dailyRollup.error != nil)"))
        XCTAssertTrue(text.contains("else if measurements.isLoading"))
        XCTAssertTrue(text.contains("if rawSummary.error != nil"))
        XCTAssertTrue(text.contains("if analyticsRaw.error != nil"))
        XCTAssertTrue(text.contains("else if !series.isEmpty && rawSummary.error == nil"))
        XCTAssertTrue(text.contains("if let api = error as? ApiError, api.status == 409 { throw error }"))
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

    func testATravelRowRecordedByALaterReadDropsItsStaleFailure() throws {
        XCTAssertTrue(try source("TravelScreen.swift").contains("if !recorded, let error = write.error"))
    }

    func testTreeAndTravelErrorLinesAreAnnounced() throws {
        XCTAssertTrue(try source("TreeScreen.swift").contains("WriteErrorText("))
        XCTAssertTrue(try source("TravelScreen.swift").contains("WriteErrorText("))
    }

    func testTheRelationshipRetryUsesItsOwnCopy() throws {
        let tree = try source("TreeScreen.swift")
        XCTAssertTrue(tree.contains("retry: true"))
        // TWIN: Android TreeScreen.kt retry-failure copy.
        XCTAssertTrue(tree.contains("The person is saved. Their relationship could not be saved yet."))
    }
}
