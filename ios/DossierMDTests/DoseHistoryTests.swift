import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// TWIN: web lib/doseHistory.test.ts ↔ Android DoseHistoryTest.
@MainActor final class DoseHistoryTests: XCTestCase {
    private func labels(_ start: String, _ end: String) -> [String] {
        gridMonthLabels(doseHistoryWeeks(start, end), start, end).sorted { $0.key < $1.key }.map { "\($0.key) \($0.value)" }
    }

    // A year back from 1 January starts on 1 January, in the week of Monday 29 December: "Dec" and "Jan" printed over each other.
    func testAPartFirstWeekNeverPrintsTwoMonthsOnTopOfEachOther() {
        let year = labels("2026-01-01", "2027-01-01")
        XCTAssertEqual(Array(year.prefix(3)), ["0 Jan", "4 Feb", "8 Mar"])
        XCTAssertEqual(year.last, "52 Jan")
        // Two days of November, then December: only December has room.
        XCTAssertEqual(labels("2026-11-29", "2026-12-20"), ["1 Dec"])
        // A month is named once, however its days fall.
        XCTAssertEqual(labels("2026-09-01", "2026-09-07"), ["0 Sep"])
    }

    func testFiveWeeksAreWholeMondayWeeksEndingWithThisOne() {
        for today in ["2027-01-01", "2026-12-28", "2027-01-03"] { XCTAssertEqual(doseHistoryStart("5w", today), "2026-11-30") }
        XCTAssertEqual(doseHistoryStart("1y", "2027-01-01"), "2026-01-01")
        XCTAssertNil(doseHistoryStart("all", "2027-01-01"))
    }

    func testAPartlyTakenDayIsNotAMissedOne() {
        XCTAssertEqual([doseDayLook(2, taken: 1), doseDayLook(1, taken: 1), doseDayLook(1, taken: 0), doseDayLook(0, taken: 0), doseDayLook(-1, taken: 0)],
                       [.all, .some, .missed, .off, .unknown])
    }

    func testAWeeklyItemWithNoStartReadsTheSameInTheCardAndTheGrid() {
        var weekly = SupplementOut(id: "s", member_id: "m", name: "N")
        weekly.frequency = "weekly"
        XCTAssertEqual(doseDaySummary(weekly, [], "2026-12-29", outside: false, today: "2027-01-01"), "0 taken · not scheduled")
        XCTAssertEqual(doseDaySummary(weekly, [], "2026-12-25", outside: false, today: "2027-01-01"), "0 of 1 dose taken")
    }

    func testAnItemWithNoStartDateStartsOnItsFirstDoseTakenNotOnASkip() {
        var item = SupplementOut(id: "s", member_id: "m", name: "N")
        item.ended_on = "2026-12-30"
        func dose(_ day: String, _ status: String = "taken") -> SupplementIntakeOut {
            SupplementIntakeOut(id: day, supplement_id: "s", member_id: "m", taken_on: day, status: status)
        }
        let doses = [dose("2026-12-28"), dose("2026-12-25", "skipped"), dose("2026-12-27")]
        XCTAssertEqual(effectiveStart(item, doses, fallback: "2027-01-01"), "2026-12-27")
        XCTAssertEqual(effectiveStart(item, [], fallback: "2027-01-01"), "2027-01-01")
        XCTAssertEqual(["2026-12-26", "2026-12-27", "2026-12-30", "2026-12-31"].map { outsideRegimen(item, "2026-12-27", $0) }, [true, false, false, true])
    }

    func testTheLeadingFigureCountsOnlyDaysThatCount() {
        let previous = DateFormatPrefs.dateStyle
        DateFormatPrefs.dateStyle = "dmy"
        defer { DateFormatPrefs.dateStyle = previous }
        let days: [(day: String, look: DoseDayLook)] = [("2026-12-29", .off), ("2026-12-30", .missed), ("2026-12-31", .some), ("2027-01-01", .all)]
        let scheduled = doseHistorySummary(days, asNeeded: false, skipped: 1, today: "2027-01-01")
        XCTAssertEqual(scheduled.figure, "1 of 3 days")
        XCTAssertEqual(scheduled.caption, "all doses taken, since 30 Dec · 1 dose skipped")
        let asNeeded = doseHistorySummary(Array(days.suffix(1)), asNeeded: true, skipped: 0, today: "2027-01-01")
        XCTAssertEqual(asNeeded.figure, "1 day")
        XCTAssertEqual(asNeeded.caption, "with a dose, since 1 Jan")
        XCTAssertEqual(doseHistorySummary(Array(days.prefix(1)), asNeeded: true, skipped: 0, today: "2027-01-01").figure, "No doses in this period")
        let none = doseHistorySummary(Array(days.prefix(1)), asNeeded: false, skipped: 0, today: "2027-01-01")
        XCTAssertEqual(none.figure, "No days to count in this period")
        XCTAssertNil(none.caption)
    }

    /// The year opened on its oldest weeks, which looked like nothing had been logged.
    func testAYearOpensOnTheNewestWeek() throws {
        var row = SupplementOut(id: "regimen", member_id: "person", name: "Example medicine")
        row.frequency = "daily"; row.started_on = "2026-12-20"; row.target_per_day = 1
        let host = UIHostingController(rootView: IntakeHeatmap(supplement: row, intakes: [], windowStart: "2026-01-01", today: "2027-01-01",
                                                               onDayTap: { _ in }, personName: "Pat"))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 360, height: 800))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        func scroller(_ view: UIView) -> UIScrollView? {
            (view as? UIScrollView) ?? view.subviews.lazy.compactMap { scroller($0) }.first
        }
        var gap = CGFloat.infinity
        AccessibilityTree.settle {
            guard let scroll = scroller(host.view), scroll.contentSize.width > scroll.bounds.width else { return false }
            gap = scroll.contentSize.width - scroll.bounds.width - scroll.contentOffset.x
            return abs(gap) < 1
        }
        XCTAssertEqual(gap, 0, accuracy: 1)
    }
}
