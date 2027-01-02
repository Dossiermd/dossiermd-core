import XCTest
@testable import DossierMD

/// iOS half: a failed source read on Medical history is not an empty
/// history. The screen used to say "No dated history yet" whenever the combined timeline was
/// empty — including when the records, events, lab-results, immunisations or episodes read had
/// failed — and its Try again could not re-read four of the five sources, because only the
/// records `loadTask` id carried the `refresh` counter.
///
/// Twins: Android `MedicalHistoryScreen.kt` (`timelineFailed`), web `PersonTimeline` (names each
/// failed category). Xcode-only like the rest of DossierMDTests.
final class MedicalHistoryGateTests: XCTestCase {

    func testAFailedLabsReadWithNoRecordsIsNotEmpty() {
        // Records landed empty; labs failed; the rest landed empty.
        let gate = historyTimelineGate(landed: [true, true, false, true, true], failed: ["lab results"])
        XCTAssertEqual(gate, .readError(["lab results"]))
        XCTAssertNotEqual(gate, .empty)
    }

    func testEverySourceLandedEmptyIsEmpty() {
        XCTAssertEqual(historyTimelineGate(landed: [true, true, true, true, true], failed: []), .empty)
    }

    func testAStillLoadingSourceIsNotEmpty() {
        XCTAssertEqual(historyTimelineGate(landed: [true, false, true, true, true], failed: []), .loading)
        // A failure outranks a source that is still loading: the user learns now what didn't load.
        XCTAssertEqual(
            historyTimelineGate(landed: [false, false, true, true, true], failed: ["records"]),
            .readError(["records"])
        )
    }

    func testTheCopyNamesEachFailedSource() {
        XCTAssertEqual(emergencySectionError("your email schedules"), "We can't tell you about your email schedules yet — this didn't load. Nothing has been lost.")
        XCTAssertEqual(
            historyReadErrorMessage(["lab results"]),
            "We can't tell you about this person's lab results yet — this didn't load. Nothing has been lost."
        )
        XCTAssertEqual(
            historyReadErrorMessage(["lab results", "immunisations"]),
            "We can't tell you about this person's lab results and immunisations yet — this didn't load. Nothing has been lost."
        )
        XCTAssertEqual(
            historyReadErrorMessage(["records", "events", "episodes"]),
            "We can't tell you about this person's records, events and episodes yet — this didn't load. Nothing has been lost."
        )
    }

    // --- source tripwires: XCTest cannot drive a SwiftUI `.task(id:)`, so these read the screen ---

    private func screenSource() throws -> String {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/MedicalHistoryScreen.swift")
        return try String(contentsOf: file, encoding: .utf8)
    }

    /// Try again bumps `refresh`; a source whose `loadTask` id lacks it is never re-read.
    func testEverySourceLoadTaskIdCarriesRefresh() throws {
        let text = try screenSource()
        for suffix in ["rec", "evt", "lab", "imm", "epi"] {
            XCTAssertTrue(
                text.contains("\\(memberId ?? \"\")|\\(refresh)|\(suffix)\""),
                "the \(suffix) loadTask id does not carry \\(refresh), so Try again cannot re-read it"
            )
        }
    }

    /// Resolved entries were read and the rest was not: a current one may be in the part that is missing.
    func testNeitherCardSaysNoneCurrentForAPartlyReadHistory() throws {
        let text = try screenSource()
        XCTAssertEqual(text.components(separatedBy: "MutedText(noneText(").count - 1, 2)
        for list in ["ongoing", "current"] {
            XCTAssertTrue(text.contains("if \(list).isEmpty, recordsState.value?.complete == true { MutedText(noneText("))
        }
    }

    func testTheEmptyPreviewIsGatedAndTheRetryArmsTheRetryToken() throws {
        let text = try screenSource()
        // An empty timeline alone is not an empty history: the preview sits behind the gate.
        guard let preview = text.range(of: "title: \"No dated history yet\""),
              let gated = text.range(of: "if case .empty = gate {") else {
            return XCTFail("'No dated history yet' must be shown only for HistoryGate.empty")
        }
        XCTAssertTrue(gated.lowerBound < preview.lowerBound)
        XCTAssertTrue(text.contains("ReadFactSectionError(\n                        message: historyReadErrorMessage(names)"))
        XCTAssertTrue(text.contains("retryRead { refresh += 1 }"))
    }

    func testReportsHistoryAndEmergencyUseTheCanonicalReadSection() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let reports = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/ReportsScreen.swift"), encoding: .utf8)
        let sections = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/PersonSections.swift"), encoding: .utf8)
        XCTAssertFalse(reports.contains("ReportReadSection"))
        XCTAssertTrue(reports.contains("ReadFactSection(templates"))
        XCTAssertTrue(reports.contains("ReadFactSection(schedules"))
        XCTAssertTrue(sections.contains("func ReadFactSection<T, Content: View>"))
        XCTAssertTrue(sections.contains("ReadFactSectionError(message: emergencySectionError(section.subject), retryLabel: \"Try again\")"))
        XCTAssertTrue(sections.contains("PollReadError(message: message, checking: checking, retryLabel: retryLabel, failure: failure, includeReason: true, succeededAt: succeededAt, onRetry: onRetry)"))
        XCTAssertTrue(sections.contains("retryLabel: \"Try again\""), "Reports keeps its existing retry copy")
    }
}
