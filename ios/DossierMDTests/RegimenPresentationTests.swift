import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Mount the real edit form; class reads never rewrite legacy identity.
@MainActor final class RegimenPresentationTests: XCTestCase {
    func testPrivateActualCardNamesAmountAndBadgeWithoutWriting() {
        var item = SupplementOut(id: "private", member_id: "self", name: "Zinnia private name")
        item.kind = "medication"; item.dose = 7.5; item.dose_unit = "mg"; item.exclude_from_processing = true
        var writes = 0
        let host = UIHostingController(rootView: SupplementRow(supplement: item,
            presentationAt: ISO8601DateFormatter().date(from: "2026-09-07T07:00:00Z")!, todayDoses: [], dosesKnown: true,
            doseBlocked: false, editable: false, onLogDose: { writes += 1 }, onRemoveDose: { _ in writes += 1 },
            onLogEarlier: {}, onOpen: {}, onHistory: {}))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1000))
        window.rootViewController = host; window.makeKeyAndVisible(); host.view.layoutIfNeeded()
        defer { window.isHidden = true }
        var visited = Set<ObjectIdentifier>()
        let text = labels(host.view, visited: &visited).joined(separator: " · ")
        XCTAssertTrue(text.contains("Zinnia private name")); XCTAssertTrue(text.contains("7.5")); XCTAssertTrue(text.contains("Kept private"))
        XCTAssertEqual(writes, 0)
    }

    private func labels(_ object: NSObject, visited: inout Set<ObjectIdentifier>) -> [String] {
        guard visited.insert(ObjectIdentifier(object)).inserted else { return [] }
        var result = object.accessibilityLabel.map { [$0] } ?? []
        if let view = object as? UIView {
            for child in view.subviews { result += labels(child, visited: &visited) }
        }
        let count = object.accessibilityElementCount()
        if count > 0 && count != NSNotFound {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject {
                    result += labels(child, visited: &visited)
                }
            }
        }
        return result
    }

    func testEditMountUsesTheKindRegistryAndHumanFallbackWithoutWrites() {
        for kind in ["medication", "supplement"] {
            var row = SupplementOut(id: "example", member_id: "person", name: "Vitamin D")
            row.kind = kind
            row.supplement_class = "future_code"
            var saves = 0
            let host = UIHostingController(rootView: EditSupplementDialog(supplement: row,
                onDismiss: {}, onSave: { _, _ in saves += 1 }, onDeactivate: {}, onDelete: {}))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1800))
            window.rootViewController = host
            window.makeKeyAndVisible()
            host.view.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(0.1))
            var visited = Set<ObjectIdentifier>()
            let text = labels(host.view, visited: &visited).joined(separator: " · ")
            XCTAssertTrue(text.contains(kind == "medication" ? "Other medicine" : "Other"))
            XCTAssertEqual(text.contains("ACE inhibitor"), kind == "medication")
            XCTAssertFalse(text.contains("future_code"))
            XCTAssertEqual(saves, 0)
            window.isHidden = true
        }
    }


    func testLongActualCardAtLargestTypeKeepsNamesTwelveSlotsAndActions() {
        for width in [CGFloat(320), CGFloat(839), CGFloat(840), CGFloat(1024)] {
            var row = SupplementOut(id: "long", member_id: "person", name: String(repeating: "FictionalLongUnbreakableMedicationName", count: 4))
            row.kind = "medication"; row.dose = 10; row.dose_unit = "mg"; row.active = true
            row.started_on = "2026-09-07"; row.adherence_30d = 0.75
            row.schedule = DoseScheduleDto(pattern: "weekdays", weekdays: [0], anchor_date: "2026-09-07",
                slots: (8...19).map { DoseSlotDto(time: String(format: "%02d:00", $0)) }, tz: "Europe/London")
            var writes = 0
            let card = SupplementRow(supplement: row, presentationAt: ISO8601DateFormatter().date(from: "2026-09-07T12:00:00Z")!, todayDoses: [], dosesKnown: true, doseBlocked: false,
                editable: true, onLogDose: { writes += 1 }, onRemoveDose: { _ in writes += 1 },
                onLogEarlier: {}, onOpen: {}, onHistory: {})
                .environment(\.dynamicTypeSize, .accessibility5).preferredColorScheme(.dark)
            let host = UIHostingController(rootView: card.padding(16))
            let size = host.sizeThatFits(in: CGSize(width: width, height: 30000))
            XCTAssertLessThanOrEqual(size.width, width)
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: width, height: size.height))
            window.rootViewController = host; window.makeKeyAndVisible()
            host.view.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(0.1))
            var visited = Set<ObjectIdentifier>()
            let text = labels(host.view, visited: &visited).joined(separator: " · ")
            XCTAssertTrue(text.contains(row.name)); XCTAssertTrue(text.contains(supplementSummary(row)))
            let font = UIFont.preferredFont(forTextStyle: .headline,
                compatibleWith: UITraitCollection(preferredContentSizeCategory: .accessibilityExtraExtraExtraLarge))
            let expectedName = (row.name as NSString).boundingRect(
                with: CGSize(width: width - 32 - 64, height: 30000),
                options: [.usesLineFragmentOrigin, .usesFontLeading], attributes: [.font: font], context: nil)
            XCTAssertGreaterThanOrEqual(size.height, expectedName.height, "The whole card must accommodate every name line")
            var framesVisited = Set<ObjectIdentifier>()
            assertTextFrames(host.view, width: width, visited: &framesVisited)
            for action in ["History", "Edit", "Log dose", "Earlier…"] { XCTAssertTrue(text.contains(action), action) }
            XCTAssertTrue(text.contains("Next due:")); XCTAssertTrue(text.contains("75"))
            XCTAssertEqual(writes, 0)
            window.isHidden = true
        }
    }

    // TWIN: web SupplementsPage/HomePage boundary mounts, Android RegimenAdaptiveTest.
    func testLegacySundayWithMondayServerCountWithholdsNextDueOnActualCard() {
        let previousZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "America/Los_Angeles"
        defer { DateFormatPrefs.timeZone = previousZone }
        let at = ISO8601DateFormatter().date(from: "2026-09-07T00:30:00Z")!
        var row = SupplementOut(id: "sunday", member_id: "person", name: "Fictional Sunday medication")
        row.kind = "medication"; row.active = true; row.started_on = "2026-09-01"; row.doses_today = 0
        row.schedule = DoseScheduleDto(pattern: "weekdays", weekdays: [6], anchor_date: "2026-09-06",
            slots: [DoseSlotDto(time: nil)], tz: nil)
        XCTAssertNil(regimenNextDueLabel(row, row.doses_today, at))
        var writes = 0
        let card = SupplementRow(supplement: row, presentationAt: at, todayDoses: [], dosesKnown: true,
            doseBlocked: false, editable: true, onLogDose: { writes += 1 }, onRemoveDose: { _ in writes += 1 },
            onLogEarlier: {}, onOpen: {}, onHistory: {})
        let host = UIHostingController(rootView: card.padding(16))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1800))
        window.rootViewController = host; window.makeKeyAndVisible()
        host.view.layoutIfNeeded()
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        var visited = Set<ObjectIdentifier>()
        let text = labels(host.view, visited: &visited).joined(separator: " · ")
        XCTAssertTrue(text.contains(row.name)); XCTAssertFalse(text.contains("Next due:"))
        XCTAssertEqual(writes, 0)
        window.isHidden = true
    }

    private func assertTextFrames(_ object: NSObject, width: CGFloat, visited: inout Set<ObjectIdentifier>) {
        guard visited.insert(ObjectIdentifier(object)).inserted else { return }
        if object.accessibilityLabel != nil {
            let frame = object.accessibilityFrame
            if !frame.isEmpty {
                XCTAssertGreaterThanOrEqual(frame.minX, -1)
                XCTAssertLessThanOrEqual(frame.maxX, width + 1)
            }
        }
        if let view = object as? UIView {
            for child in view.subviews { assertTextFrames(child, width: width, visited: &visited) }
        }
        let count = object.accessibilityElementCount()
        if count > 0 && count != NSNotFound {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject {
                    assertTextFrames(child, width: width, visited: &visited)
                }
            }
        }
    }

    private func control(_ object: NSObject, _ label: String, visited: inout Set<ObjectIdentifier>) -> NSObject? {
        guard visited.insert(ObjectIdentifier(object)).inserted else { return nil }
        if object.accessibilityLabel == label && object.accessibilityTraits.contains(.button) { return object }
        if let view = object as? UIView {
            for child in view.subviews {
                if let found = control(child, label, visited: &visited) { return found }
            }
        }
        let count = object.accessibilityElementCount()
        if count > 0 && count != NSNotFound {
            for index in 0..<count {
                if let child = object.accessibilityElement(at: index) as? NSObject,
                    let found = control(child, label, visited: &visited) { return found }
            }
        }
        return nil
    }

    private func activate(_ label: String, in view: UIView) throws {
        var visited = Set<ObjectIdentifier>()
        let button = try XCTUnwrap(control(view, label, visited: &visited))
        if let button = button as? UIButton { button.sendActions(for: .touchUpInside) }
        else { XCTAssertTrue(button.accessibilityActivate()) }
        RunLoop.main.run(until: Date().addingTimeInterval(0.2))
    }

    func testStopMountKeepsHistoryAndOnlyConfirmsTheExplicitAction() throws {
        for kind in ["medication", "supplement"] {
            var row = SupplementOut(id: "example", member_id: "person", name: "Example")
            row.kind = kind
            row.active = true
            var writes = 0
            let host = UIHostingController(rootView: EditSupplementDialog(supplement: row,
                onDismiss: {}, onSave: { _, _ in }, onDeactivate: { writes += 1 }, onDelete: {}))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1800))
            window.rootViewController = host
            window.makeKeyAndVisible()
            host.view.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(0.1))
            try activate("Stop taking", in: host.view)
            var visited = Set<ObjectIdentifier>()
            XCTAssertTrue(labels(window, visited: &visited).contains {
                $0.contains("Stop taking Example? Reminders will stop. Your dose history will be kept.")
            })
            try activate("Keep taking", in: XCTUnwrap(host.presentedViewController).view)
            XCTAssertEqual(writes, 0)
            try activate("Stop taking", in: host.view)
            try activate("Stop taking", in: XCTUnwrap(host.presentedViewController).view)
            XCTAssertEqual(writes, 1)
            window.isHidden = true
        }
    }

    func testPersonAndRegimenSummariesUseTheSameKindLabels() {
        var row = SupplementOut(id: "example", member_id: "person", name: "Vitamin D")
        row.kind = "medication"
        row.supplement_class = "ace_inhibitor"
        XCTAssertTrue(supplementSummary(row).contains("ACE inhibitor"))
        row.supplement_class = "vitamin"
        XCTAssertTrue(supplementSummary(row).contains("Other medicine"))
        row.kind = "supplement"
        row.supplement_class = "future_code"
        XCTAssertTrue(supplementSummary(row).contains("Other supplement"))
        XCTAssertFalse(supplementSummary(row).contains("future_code"))
    }
}
