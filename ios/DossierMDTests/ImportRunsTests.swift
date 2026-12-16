import XCTest
import SwiftUI
@testable import DossierMD

/// The import-figure vocabulary. Android twin: `ImportRunsTest.kt` over `ui/ImportRuns.kt`.
///
/// Exactly five count names exist across the feature — rows / staged (preview) or created
/// (completed run) / duplicates / skipped / truncated — and "In file" is not one of them:
/// it is rows + truncated + skipped, computed from addends the SERVER sends, never guessed.
final class ImportRunsTests: XCTestCase {

    private let limits = ImportLimits(max_import_rows: 10000, max_parse_rows: 20000, max_upload_mb: 25)

    /// Twin: Android ImportGateTest. Import needs explicit availability plus edit authority.
    func testFileImportRequiresResolvedExplicitTrueAndEditableVisibleSession() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"a@example.com","display_name":"A"}"#.utf8))
        var session = Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", flagResolution: .resolved)
        XCTAssertFalse(fileImportEnabled(session))
        session.featureFlags = ["integration_file_import": true]
        XCTAssertTrue(fileImportEnabled(session))
        for state in [FlagResolution.pending, .error] {
            session.flagResolution = state
            XCTAssertFalse(fileImportEnabled(session))
        }
        session.flagResolution = .resolved
        session.role = "viewer"
        XCTAssertFalse(fileImportEnabled(session))
        session.role = "member"
        session.featureFlags = ["integration_file_import": false]
        XCTAssertFalse(fileImportEnabled(session))
        session.role = "owner"
        XCTAssertFalse(fileImportEnabled(session))
        var hiddenMe = me
        hiddenMe.hidden_features = ["integration_file_import"]
        let hidden = Session(me: hiddenMe, activeFamilyId: "f1", selfMemberId: "m1",
                             featureFlags: ["integration_file_import": true], flagResolution: .resolved)
        XCTAssertFalse(fileImportEnabled(hidden))
    }

    private func preview(
        rows: Int,
        staged: Int,
        duplicates: Int = 0,
        skipped: Int = 0,
        truncated: Int = 0,
        rejected: [ImportRejection] = [],
        errors: [String] = [],
        issues: [ImportIssue]? = nil
    ) -> ImportPreviewOut {
        ImportPreviewOut(
            run_id: "r1", member_id: "m1", format: "csv", detection: "unknown",
            filename: "readings.csv", rows: rows, staged: staged, duplicates: duplicates,
            skipped: skipped, truncated: truncated, rejected: rejected, errors: errors,
            limits: limits, expires_at: "2026-08-26T09:00:00Z", issues: issues
        )
    }

    private func run(
        status: String,
        rows: Int,
        created: Int,
        duplicates: Int = 0,
        skipped: Int = 0,
        truncated: Int = 0,
        rejectedCount: Int = 0
    ) -> ImportRunOut {
        ImportRunOut(
            id: "run1", member_id: "m1", format: "apple_health",
            filename: "apple_health_export.zip", status: status, rows: rows, created: created,
            duplicates: duplicates, skipped: skipped, truncated: truncated,
            rejected_count: rejectedCount, created_at: "2026-08-23T10:00:00Z"
        )
    }

    func testInFileCountsRecognisedPlusCappedPlusUnreadable() {
        XCTAssertEqual(importInFile(rows: 4120, truncated: 84, skipped: 5), 4209)
        XCTAssertEqual(importInFile(rows: 0, truncated: 0, skipped: 0), 0)
    }

    func testFigureRowLabelsFourFiguresAndGroupsThousands() {
        // truncated > 0 forces staged === the cap (10000): the server stages exactly
        // max_import_rows and reports the remainder via `truncated`
        // (measurement_import.py plan_import: `staged = kept[:max_rows]`), never a
        // partial-of-the-cap count alongside a nonzero truncated. Android twin: same
        // numbers in ImportRunsTest.kt.
        let p = preview(rows: 10088, staged: 10000, duplicates: 88, skipped: 5, truncated: 84)
        let row = importFigureRow(p)
        XCTAssertEqual(row.map { $0.0 }, ["New", "Already there", "Unreadable", "In file"])
        XCTAssertEqual(row.map { $0.1 }, ["10,000", "88", "5", "10,177"])
    }

    @MainActor func testNarrowLargeTypeFiguresFitAsFourHorizontalRows() {
        let p = preview(rows: 3, staged: 1, duplicates: 2, skipped: 4)
        let type = DynamicTypeSize.accessibility1
        let width: CGFloat = 224 // 320-point phone minus the sheet/card insets.
        let host = UIHostingController(rootView: ImportFigures(preview: p).environment(\.dynamicTypeSize, type))
        let size = host.sizeThatFits(in: CGSize(width: width, height: 10000))
        let figures = importFigureRow(p)
        let sizes = figures.map { label, value in
            let labelHost = UIHostingController(rootView: MutedText(label).fixedSize().environment(\.dynamicTypeSize, type))
            let valueHost = UIHostingController(rootView: Text(value).font(.title3).fixedSize().environment(\.dynamicTypeSize, type))
            let proposal = CGSize(width: 10000, height: 10000)
            return (labelHost.sizeThatFits(in: proposal), valueHost.sizeThatFits(in: proposal))
        }
        // This fixture cannot fit two intact labels side by side, but can fit value + label.
        XCTAssertGreaterThan(sizes[0].0.width + sizes[1].0.width + 8, width)
        for (label, value) in sizes { XCTAssertLessThanOrEqual(label.width + value.width + 8, width) }
        let rowHeight = sizes.reduce(CGFloat(0)) { $0 + max($1.0.height, $1.1.height) }
        XCTAssertLessThanOrEqual(size.width, width)
        XCTAssertEqual(size.height, rowHeight + 3 * 8, accuracy: 1,
                       "Each figure must have one intact label beside its value, not split words in two columns")
    }

    @MainActor func testSingleColumnWrapsWholeWordsToLeaveRoomForLargeValues() {
        let p = preview(rows: 20000, staged: 9999, duplicates: 10001, skipped: 5)
        let type = DynamicTypeSize.accessibility3
        func labelSize(_ text: String) -> CGSize {
            UIHostingController(rootView: MutedText(text).fixedSize().environment(\.dynamicTypeSize, type))
                .sizeThatFits(in: CGSize(width: 10000, height: 10000))
        }
        let figures = importFigureRow(p)
        let valueSizes = figures.map { _, value in
            UIHostingController(rootView: Text(value).font(.title3).fixedSize().environment(\.dynamicTypeSize, type))
                .sizeThatFits(in: CGSize(width: 10000, height: 10000))
        }
        // Fit each intact word AND its whole count, but require "Already there" to wrap.
        let width = ceil(figures.indices.map { i in
            let wordWidth = figures[i].0.split(separator: " ").map { labelSize(String($0)).width }.max()!
            return wordWidth + valueSizes[i].width + 8
        }.max()!)
        XCTAssertGreaterThan(labelSize("Already there").width + valueSizes[1].width + 8, width)
        var expectedHeight: CGFloat = 3 * 8
        for i in figures.indices {
            let label = figures[i].0
            let needsWrap = labelSize(label).width + valueSizes[i].width + 8 > width
            let intactWords = needsWrap ? label.replacingOccurrences(of: " ", with: "\n") : label
            expectedHeight += max(labelSize(intactWords).height, valueSizes[i].height)
        }
        let host = UIHostingController(rootView: ImportFigures(preview: p).environment(\.dynamicTypeSize, type))
        let size = host.sizeThatFits(in: CGSize(width: width, height: 10000))
        XCTAssertLessThanOrEqual(size.width, width)
        XCTAssertEqual(size.height, expectedHeight, accuracy: 1,
                       "Wrap at spaces when needed; neither split a word nor squeeze a count onto extra lines")
    }

    // The server caps the itemised `errors` list at 25 (measurement_import.py) but `skipped`
    // is the real, uncapped Tier-0 count. A file with 812 bad rows must read "Show 812 row
    // problem(s)", never "Show 25 row problem(s)". Android twin: same numbers in
    // ImportRunsTest.kt.
    func testRowProblemsLabelCountsSkippedNotTheCappedErrorMessageList() {
        let p = preview(
            rows: 4208, staged: 4120, skipped: 812,
            errors: ["ValueError PHI_SENTINEL"],
            issues: (0..<25).map { ImportIssue(row: $0 + 2, column: "Value", code: "not_number", value: "abc", message: "Row \($0 + 2): 'abc' isn't a number.") }
        )
        XCTAssertEqual(importErrorsLabel(p), "Show 812 row problem(s)")
        XCTAssertEqual(importErrorsTruncatedNote(p), "Showing the first 25.")
        XCTAssertEqual(importFigureRow(p).first { $0.0 == "Unreadable" }?.1, "812")
        XCTAssertEqual(importInFile(rows: p.rows, truncated: p.truncated, skipped: p.skipped), 5020)
        var legacy = p; legacy.issues = nil
        XCTAssertNil(importErrorsTruncatedNote(legacy))
    }

    func testRowProblemsNoteIsAbsentWhenEverySkippedRowGotItsOwnMessage() {
        let p = preview(
            rows: 20, staged: 15, skipped: 5,
            issues: (0..<5).map { ImportIssue(row: $0 + 2, column: "Value", code: "not_number", value: "abc", message: "Row \($0 + 2): 'abc' isn't a number.") }
        )
        XCTAssertEqual(importErrorsLabel(p), "Show 5 row problem(s)")
        XCTAssertNil(importErrorsTruncatedNote(p))
    }

    func testHeadlineCarriesTheRealCount() {
        XCTAssertEqual(
            importPreviewHeadline(preview(rows: 4208, staged: 4120, duplicates: 88)),
            "4,120 new reading(s) ready to import"
        )
    }

    func testHeadlineNamesTheAllDuplicatesState() {
        XCTAssertEqual(
            importPreviewHeadline(preview(rows: 30, staged: 0, duplicates: 30)),
            "Nothing new — you already have every reading in this file"
        )
    }

    func testHeadlineNamesTheNothingReadableState() {
        XCTAssertEqual(
            importPreviewHeadline(preview(rows: 0, staged: 0, skipped: 812)),
            "Nothing readable in this file"
        )
    }

    func testHeadlineNamesThePartialParseState() {
        let p = preview(rows: 2, staged: 0, duplicates: 1,
                        rejected: [ImportRejection(reason: "implausible weight")])
        XCTAssertEqual(importPreviewHeadline(p), "Nothing new to import")
    }

    func testDedupLineRendersEvenWhenNothingWasDuplicated() {
        XCTAssertEqual(importDedupLine(0), "Nothing here duplicates what you already have.")
        XCTAssertEqual(
            importDedupLine(1204),
            "1,204 reading(s) are already in your record and will be skipped."
        )
    }

    func testCommitLabelCarriesTheStagedCountAndPluralises() {
        XCTAssertEqual(importCommitLabel(preview(rows: 4120, staged: 4120)), "Import 4,120 readings")
        XCTAssertEqual(importCommitLabel(preview(rows: 1, staged: 1)), "Import 1 reading")
    }

    func testCompletedRunReadsNewThenAlreadyThere() {
        XCTAssertEqual(
            importRunSummary(run(status: "completed", rows: 4208, created: 4120, duplicates: 88)),
            "4,120 new · 88 already there"
        )
    }

    func testRunThatAddedNothingStillStatesWhatItFound() {
        XCTAssertEqual(
            importRunSummary(run(status: "completed", rows: 30, created: 0, duplicates: 30)),
            "0 new · 30 already there"
        )
    }

    func testCappedRunSaysWhatIsLeftForASecondImport() {
        XCTAssertEqual(
            importRunSummary(run(status: "completed", rows: 10000, created: 10000, truncated: 5000)),
            "10,000 new · 5,000 left for a second import"
        )
    }

    /// status="failed" is written ONLY after the parse succeeded and the COMMIT write raised
    /// (`mark_import_run_failed`) — rows/skipped are real, non-zero Tier-0 counts staged by
    /// the preview. `rows: 0` would make "the file couldn't be read" look plausible and is
    /// what hid this bug; the realistic failed run has most of the file parse fine and the
    /// SAVE fail, so the copy must say that, not accuse the file. Android twin: same numbers
    /// in ImportRunsTest.kt.
    func testFailedRunSaysTheSaveDidNotFinishNeverThatTheFileCouldNotBeRead() {
        XCTAssertEqual(
            importRunSummary(run(status: "failed", rows: 4208, created: 0, skipped: 12)),
            "Import failed · 0 of 4,220 saved"
        )
    }

    func testCommitMessageReusesTheHistoryVocabulary() {
        XCTAssertEqual(
            importCommitMessage(run(status: "completed", rows: 4208, created: 4120, duplicates: 88)),
            "Imported — 4,120 new · 88 already there"
        )
    }
}
