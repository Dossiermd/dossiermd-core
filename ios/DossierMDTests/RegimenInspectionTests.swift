import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// TWIN: web RegimenDaySheet tests / Android RegimenInspectionTest.
@MainActor final class RegimenInspectionTests: XCTestCase {
    func testFutureCustomRangeHasNoHistoryPickerDates() {
        let bounds = rangeBounds(TimeRangeSel(preset: "custom", start: "2026-12-01", end: "2026-12-31"), today: "2026-09-07")
        XCTAssertNil(regimenHistoryDates(bounds.start!, "2026-09-07"))
    }
    func testAllForFutureStartHasNoHistoryPickerDates() {
        let bounds = rangeBounds(TimeRangeSel(preset: "all"), today: "2026-09-07")
        XCTAssertNil(regimenHistoryDates(bounds.start ?? "2026-12-01", "2026-09-07"))
    }
    func testHistoryPickerIncludesTodayWithoutReversingBounds() {
        XCTAssertEqual(regimenHistoryDates("2026-09-07", "2026-09-07"), "2026-09-07"..."2026-09-07")
        XCTAssertEqual(regimenHistoryDates("2024-01-01", "2026-09-07"), "2024-01-01"..."2026-09-07")
    }
    func testOnlyExplicitConfirmationReturnsTheSelectedId() {
        var state = RegimenDaySheetState()
        state.select("2026-09-06")
        XCTAssertNil(state.confirmRemoval())
        state.requestRemoval("intake-0802")
        XCTAssertEqual(state.removalId, "intake-0802")
        state.dismiss()
        XCTAssertNil(state.date); XCTAssertNil(state.removalId); XCTAssertNil(state.confirmRemoval())
        state.select("2026-09-06"); state.requestRemoval("intake-date-only")
        XCTAssertEqual(state.confirmRemoval(), "intake-date-only")
        XCTAssertNil(state.confirmRemoval())
    }
    func testChoosingAnotherDateClearsTheRemovalTarget() {
        var state = RegimenDaySheetState()
        state.select("2026-09-06"); state.requestRemoval("intake-0802")
        state.select("2026-09-05")
        XCTAssertNil(state.removalId); XCTAssertNil(state.confirmRemoval())
    }
    func testAccountZoneUnknownTimeAndDuplicateDescriptions() {
        let previous = DateFormatPrefs.timeZone; let previousStyle = DateFormatPrefs.timeStyle
        DateFormatPrefs.timeZone = "Europe/London"; DateFormatPrefs.timeStyle = "h24"
        defer { DateFormatPrefs.timeZone = previous; DateFormatPrefs.timeStyle = previousStyle }
        XCTAssertEqual(regimenInspectionTime(nil), "Time not recorded")
        XCTAssertEqual(regimenInspectionTime("2026-09-06T07:02:00Z"), "08:02")
        let description = regimenRemovalDescription(time: "08:02", person: "Sam Rivera", item: "Example medicine", date: "2026-09-06", amount: "2.5 mg", position: 1, count: 2, duplicate: true)
        XCTAssertTrue(description.contains("Remove the 08:02 dose")); XCTAssertTrue(description.contains("2.5 mg · entry 1 of 2"))
        XCTAssertTrue(description.contains("Sam Rivera")); XCTAssertTrue(description.contains("Example medicine"))
    }
    // TWIN: Android RegimenInspectionTest / web SupplementsPage.test.tsx "C dated inspection".
    func testHistoryLinesKeepTheRecordedAmount() {
        let previous = DateFormatPrefs.timeZone; let previousStyle = DateFormatPrefs.timeStyle
        DateFormatPrefs.timeZone = "Europe/London"; DateFormatPrefs.timeStyle = "h24"
        defer { DateFormatPrefs.timeZone = previous; DateFormatPrefs.timeStyle = previousStyle }
        func dose(_ at: String?, _ amount: String?) -> SupplementIntakeOut {
            SupplementIntakeOut(id: "i", supplement_id: "regimen", member_id: "person", taken_on: "2026-09-06", taken_at: at, dose: amount)
        }
        let morning = dose("2026-09-06T07:02:00Z", "2.5 mg")
        let evening = dose("2026-09-06T19:00:00Z", nil)
        XCTAssertEqual(intakeHistoryDetail([evening, morning]), "08:02 · 2.5 mg, 20:00")
        XCTAssertEqual(intakeHistoryDetail([morning, dose(nil, nil)]), "time not recorded, 08:02 · 2.5 mg")
        XCTAssertEqual(intakeHistoryDetail([dose(nil, "1000 IU (half dose)")]), "time not recorded · 1000 IU (half dose)")
        XCTAssertEqual(intakeHistoryDetail([dose(nil, nil), dose(nil, " ")]), "2 doses")
        XCTAssertEqual(intakeHistoryDetail([dose(nil, nil)]), "1 dose")
        var skipped = evening; skipped.status = "skipped"
        XCTAssertEqual(intakeHistoryDetail([skipped]), "Skipped · 20:00")
        XCTAssertEqual(takenLabel([morning, skipped]), "1 taken · 1 skipped")
    }
    func testHostedSheetAtLargestTextIncreasedContrastAndReducedMotion() {
        var row = SupplementOut(id: "regimen", member_id: "person", name: "Example medicine")
        row.frequency = "daily"; row.started_on = "2026-09-01"
        let records = [SupplementIntakeOut(id: "intake-0802", supplement_id: row.id, member_id: row.member_id, taken_on: "2026-09-06", taken_at: "2026-09-06T07:02:00Z", dose: "2.5 mg"),
            SupplementIntakeOut(id: "intake-date-only", supplement_id: row.id, member_id: row.member_id, taken_on: "2026-09-06", taken_at: nil, dose: nil)]
        for (width, editable) in [(CGFloat(320), true), (CGFloat(840), false)] {
            var writes = 0
            let sheet = RegimenDaySheet(date: "2026-09-06", personName: "Sam Rivera", supplement: row, history: .loaded(records), editable: editable,
                busy: false, error: nil, onDismiss: {}, onRemove: { _ in writes += 1 })
                .environment(\.dynamicTypeSize, .accessibility5)
                
                .preferredColorScheme(.dark).dossierMDTheme(highContrast: true)
            let host = UIHostingController(rootView: sheet)
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: width, height: 1600))
            window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
            AccessibilityTree.settle { AccessibilityTree.labels(host.view).contains { $0.contains("Go back") } }
            let text = AccessibilityTree.labels(host.view).joined(separator: " · ")
            for expected in ["Dose history", "Sam Rivera", "Time not recorded", "2.5 mg", "Go back"] { XCTAssertTrue(text.contains(expected), expected) }
            XCTAssertEqual(text.contains("Remove this entry"), editable)
            XCTAssertLessThanOrEqual(host.view.bounds.width, width); XCTAssertEqual(writes, 0)
            window.isHidden = true
        }
    }
}
