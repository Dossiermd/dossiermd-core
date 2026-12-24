import XCTest
import SwiftUI
@testable import DossierMD

// G1–G3: web/src/lib/dateGrid.test.ts ↔ Android ui/DateGridTest.kt.
final class DateGridTests: XCTestCase {
    func testVisualRows() {
        for (key, month, heatmap) in [
            ("ArrowLeft", "2026-09-08", "2026-09-02"), ("ArrowRight", "2026-09-10", "2026-09-16"),
            ("ArrowUp", "2026-09-02", "2026-09-08"), ("ArrowDown", "2026-09-16", "2026-09-10"),
            ("Home", "2026-09-07", "2026-09-06"), ("End", "2026-09-13", "2026-09-12"),
        ] {
            XCTAssertEqual(dateGridMove("2026-09-09", key, "month", "2026-08-31", "2026-10-11", 1), month)
            XCTAssertEqual(dateGridMove("2026-09-09", key, "heatmap", "2026-09-01", "2026-09-30", 0), heatmap)
        }
    }
    func testPagesAndBounds() {
        for (day, key, expected) in [
            ("2026-01-31", "PageDown", "2026-02-28"), ("2024-01-31", "PageDown", "2024-02-29"),
            ("2026-03-31", "PageUp", "2026-02-28"), ("2026-12-31", "PageDown", "2027-01-31"),
            ("2026-01-31", "PageUp", "2025-12-31"), ("2026-03-28", "ArrowRight", "2026-03-29"),
            ("2026-10-25", "ArrowRight", "2026-10-26"),
        ] { XCTAssertEqual(dateGridMove(day, key, "month", "2024-01-01", "2027-12-31", 1), expected) }
        XCTAssertEqual(dateGridMove("2026-09-07", "ArrowLeft", "month", "2026-09-07", "2026-09-30", 1), "2026-09-07")
        XCTAssertEqual(dateGridMove("2026-09-09", "PageDown", "heatmap", "2026-09-07", "2026-09-30", 0), "2026-09-30")
        XCTAssertEqual(dateGridFallback("2026-08-20", "2026-09-07", "2026-09-30"), "2026-09-07")
        XCTAssertEqual(dateGridFallback("2030-01-01", "2026-09-07", "2026-09-30"), "2026-09-30")
        XCTAssertEqual(dateGridFallback("2026-09-09", "2026-09-07", "2026-09-30"), "2026-09-09")
    }
    @MainActor func testHostedMonthKeepsAllDatesAccessibleAtLargestType() throws {
        let previous = DateFormatPrefs.dateStyle
        DateFormatPrefs.dateStyle = "ymd"
        defer { DateFormatPrefs.dateStyle = previous }
        let host = UIHostingController(rootView: MonthGrid(events: [], members: [], hidePast: false,
            today: try XCTUnwrap(LocalDate.parse("2026-09-09")), onEventClick: { _ in XCTFail("Inspection cannot act on an event") })
            .environment(\.dynamicTypeSize, .accessibility5))
        // The grid receives the narrow pane width, not the whole two-pane screen.
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 1366))
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        let dates = Self.accessibleElements(window).filter { ($0.accessibilityLabel ?? "").contains(" — 0 events") }
        XCTAssertEqual(dates.count, 42, "Roving keyboard focus must not hide dates from VoiceOver")
        for name in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"] {
            let header = try XCTUnwrap(Self.accessibleElements(window).first { $0.accessibilityLabel == name })
            XCTAssertGreaterThan(header.accessibilityFrame.width, 0)
            XCTAssertLessThanOrEqual(header.accessibilityFrame.width, window.bounds.width / 7 + 1)
        }
        let today = try XCTUnwrap(dates.first { ($0.accessibilityLabel ?? "").hasPrefix(fmtDate("2026-09-09")) })
        XCTAssertTrue(today.accessibilityActivate())
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        let sheet = Self.accessibleElements(window)
        XCTAssertTrue(sheet.contains { $0.accessibilityLabel == "0 events" })
        XCTAssertTrue(sheet.contains { $0.accessibilityLabel == "Wednesday, 2026 September 9" })
        XCTAssertFalse(sheet.contains { $0.accessibilityLabel == "2026-09-09" })
        let back = try XCTUnwrap(sheet.first { $0.accessibilityLabel == "Go back" })
        XCTAssertTrue(back.accessibilityActivate())
        window.isHidden = true
    }

    @MainActor func testHostedMonthPagingReplacesDateTargets() throws {
        let host = UIHostingController(rootView: MonthGrid(events: [], members: [], hidePast: false,
            today: try XCTUnwrap(LocalDate.parse("2026-09-09")), onEventClick: { _ in XCTFail("Paging cannot act on an event") }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 840, height: 1100))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        for (control, expected, retired) in [
            ("Previous month", "2026-08-13", "2026-09-13"),
            ("Next month", "2026-09-13", "2026-08-13"),
        ] {
            let button = try XCTUnwrap(Self.accessibleElements(window).first { $0.accessibilityLabel == control })
            XCTAssertTrue(button.accessibilityActivate())
            RunLoop.main.run(until: Date().addingTimeInterval(0.1))
            let elements = Self.accessibleElements(window)
            // TWIN: Android DateGridTest — post the range; never render a second text row.
            XCTAssertFalse(elements.contains { ($0.accessibilityLabel ?? "").hasPrefix("Visible dates:") })
            let dates = elements.filter { ($0.accessibilityLabel ?? "").contains(" — 0 events") }
            XCTAssertEqual(dates.count, 42)
            XCTAssertTrue(dates.contains { $0.accessibilityLabel == "\(fmtDate(expected)) — 0 events" })
            XCTAssertFalse(dates.contains { $0.accessibilityLabel == "\(fmtDate(retired)) — 0 events" })
        }
    }

    // TWIN: Android DateGridTest.narrowDayNumbersFitWithoutLosingEitherDigit.
    @MainActor func testNarrowDayNumbersFitAtLargestType() throws {
        let host = UIHostingController(rootView: VStack(spacing: 0) {
            ForEach(1...31, id: \.self) { day in
                DateGridDayNumber(dayOfMonth: day, isToday: day == 12, color: .primary)
            }
        }.frame(width: 24).environment(\.dynamicTypeSize, .accessibility5))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 1366))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        let elements = Self.accessibleElements(window)
        for day in 1...31 {
            let numeral = try XCTUnwrap(elements.first { $0.accessibilityLabel == String(day) })
            // The single-line numeral must shrink within the proposed width at largest type.
            XCTAssertGreaterThan(numeral.accessibilityFrame.width, 0)
            XCTAssertLessThanOrEqual(numeral.accessibilityFrame.width, 24)
            XCTAssertTrue(window.bounds.contains(window.convert(numeral.accessibilityFrame, from: nil)))
        }
    }

    @MainActor func testNormalSizeMonthStillShowsLongEventSummaries() throws {
        @MainActor func rendered(_ title: String, settle: TimeInterval) throws -> Data {
            let fixture = ["id": "event", "member_id": "person", "event_type": "appointment",
                "scheduled_for": "2026-09-09", "status": "scheduled", "title": title]
            let event = try JSONDecoder().decode(EventOut.self, from: JSONSerialization.data(withJSONObject: fixture))
            let host = UIHostingController(rootView: MonthGrid(events: [event], members: [], hidePast: false,
                today: try XCTUnwrap(LocalDate.parse("2026-09-09")), onEventClick: { _ in })
                .environment(\.dynamicTypeSize, .large).environment(\.colorScheme, .light))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 320, height: 700))
            // The signed-out test host is dark: without this the light text lies on a black window.
            window.overrideUserInterfaceStyle = .light
            defer { window.isHidden = true }
            window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(settle))
            let image = UIGraphicsImageRenderer(bounds: window.bounds).image { _ in
                XCTAssertTrue(window.drawHierarchy(in: window.bounds, afterScreenUpdates: true))
            }
            let shown = XCTAttachment(image: image)
            shown.name = title; shown.lifetime = .deleteOnSuccess
            add(shown)
            return try XCTUnwrap(image.pngData())
        }
        // Accessibility labels contain titles even when their visible text disappears.
        // These images differ only if a normal-size cell still draws the (ellipsized) title.
        // An overloaded simulator can need longer to settle, so a match is drawn again before it counts.
        for settle in [0.3, 2, 10] {
            if try rendered("Cardiology follow-up appointment", settle: settle)
                != rendered("Dental assessment appointment", settle: settle) { return }
        }
        XCTFail("a normal-size cell no longer shows its event's title")
    }

    // TWIN: Android CycleCalendarTileParityTest — a future date cannot open the editor.
    @MainActor func testHostedCycleFutureDatesRemainDisabled() throws {
        let today = LocalDate.now()
        let future = today.plusMonths(1).description
        let host = UIHostingController(rootView: CycleCalendarCard(logByDay: [:],
            stats: analyzeCycles([], today.description), selected: future,
            onSelect: { _ in XCTFail("A future day opened an editor") }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 840, height: 1100))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        let day = try XCTUnwrap(Self.accessibleElements(window).first {
            $0.accessibilityLabel == "\(fmtDate(future)), selected"
        })
        XCTAssertTrue(day.accessibilityTraits.contains(.notEnabled))
    }

    @MainActor func testHostedHistoryKeepsEveryDateAndContextAtLargestType() throws {
        var row = SupplementOut(id: "regimen", member_id: "person", name: "Example medicine")
        row.frequency = "daily"; row.started_on = "2026-09-01"; row.target_per_day = 1
        let entries = [SupplementIntakeOut(id: "date-only", supplement_id: row.id, member_id: row.member_id,
            taken_on: "2026-09-06", taken_at: nil, dose: nil)]
        var selected: String?
        let host = UIHostingController(rootView: IntakeHeatmap(supplement: row, intakes: entries,
            windowStart: "2026-09-01", today: "2026-09-07", onDayTap: { selected = $0 }, personName: "Pat")
            .environment(\.dynamicTypeSize, .accessibility5)
            )
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 840, height: 1100))
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        var dates: [NSObject] = []
        AccessibilityTree.settle {
            dates = Self.accessibleElements(window).filter { ($0.accessibilityLabel ?? "").contains(" · Pat · Example medicine") }
            return dates.count == 7
        }
        XCTAssertEqual(dates.count, 7)
        let day = try XCTUnwrap(dates.first { ($0.accessibilityLabel ?? "").hasPrefix(fmtDate("2026-09-06")) })
        XCTAssertTrue((day.accessibilityLabel ?? "").contains("1 taken · 1 expected"))
        XCTAssertTrue((day.accessibilityLabel ?? "").contains("time not recorded"))
        XCTAssertTrue(day.accessibilityActivate()); XCTAssertEqual(selected, "2026-09-06")
        window.isHidden = true
    }

    // TWIN: Android RegimenPresentationTest, web supplements.test.ts `inForce`.
    func testAPauseOrAnOlderScheduleIsNotAMissedDay() {
        var row = SupplementOut(id: "r", member_id: "m", name: "N")
        row.frequency = "twice_daily"; row.started_on = "2026-09-01"; row.schedule_from = "2026-09-04"
        row.spans = [SupplementSpanOut(started_on: "2026-09-01", ended_on: "2026-09-05"),
                     SupplementSpanOut(started_on: "2026-09-10", ended_on: nil)]
        let once = SupplementIntakeOut(id: "i", supplement_id: "r", member_id: "m", taken_on: "2026-09-03", taken_at: nil, dose: nil)
        let level = intakeLevelOf(row, [once], "2026-09-20")
        // Under the older schedule (neither full nor missed), scored, paused, scored again.
        XCTAssertEqual(["2026-09-02", "2026-09-03", "2026-09-04", "2026-09-07", "2026-09-10"].map(level), [0, 0, 1, 0, 1])
        // The day sheet and the spoken label name the same target: none in a pause.
        let target = { (day: String) in doseTargetLabel(row, scheduleOf(row, day), day) }
        XCTAssertEqual(["2026-09-03", "2026-09-04", "2026-09-07", "2026-09-10"].map(target),
                       ["earlier schedule", "2 expected", "not scheduled", "2 expected"])
    }

    // TWIN: web SupplementsPage.test.tsx / Android RegimenInspectionTest — today is still in progress.
    @MainActor func testHostedNeutralTodayExplainsOneOfTwoScheduledDoses() throws {
        var row = SupplementOut(id: "regimen", member_id: "person", name: "Example medicine")
        row.frequency = "twice_daily"; row.started_on = "2026-09-01"; row.target_per_day = 2
        let entries = [SupplementIntakeOut(id: "partial-today", supplement_id: row.id, member_id: row.member_id,
            taken_on: "2026-09-07", taken_at: nil, dose: nil)]
        XCTAssertEqual(intakeLevelOf(row, entries, "2026-09-07")("2026-09-07"), 0)
        let host = UIHostingController(rootView: IntakeHeatmap(supplement: row, intakes: entries,
            windowStart: "2026-09-01", today: "2026-09-07", onDayTap: { _ in }, personName: "Pat")
            .environment(\.dynamicTypeSize, .accessibility5)
            )
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 840, height: 1100))
        defer { window.isHidden = true }
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        var elements: [NSObject] = []
        AccessibilityTree.settle {
            elements = Self.accessibleElements(window)
            return elements.contains { ($0.accessibilityLabel ?? "").contains("Example medicine") }
        }
        XCTAssertTrue(elements.contains { ($0.accessibilityLabel ?? "").contains("1 taken · 2 expected · Pat · Example medicine") })
        XCTAssertTrue(elements.contains {
            $0.accessibilityLabel == "Full · Incomplete · Not yet complete today / not scheduled / earlier schedule / outside active period · Unknown"
        })
    }

    @MainActor static func accessibleElements(_ root: NSObject) -> [NSObject] {
        AccessibilityTree.nodes(root).filter(\.isAccessibilityElement)
    }
}
