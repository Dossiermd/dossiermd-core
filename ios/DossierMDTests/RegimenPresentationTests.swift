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
        let text = labels(host.view, awaiting: "Zinnia private name")
        XCTAssertTrue(text.contains("Zinnia private name")); XCTAssertTrue(text.contains("7.5")); XCTAssertTrue(text.contains("Kept private"))
        XCTAssertEqual(writes, 0)
    }

    /// Every label under `view` once `text` is among them.
    private func labels(_ view: UIView, awaiting text: String) -> String {
        AccessibilityTree.settle { AccessibilityTree.labels(view).contains { $0.contains(text) } }
        return AccessibilityTree.labels(view).joined(separator: " · ")
    }

    func testEditMountUsesTheKindRegistryAndHumanFallbackWithoutWrites() throws {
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
            let text = labels(host.view, awaiting: "Class")
            XCTAssertEqual(AccessibilityTree.button(host.view, "Class")?.accessibilityValue,
                kind == "medication" ? "Other medicine" : "Other")
            XCTAssertFalse(text.contains("future_code"))
            XCTAssertFalse(AccessibilityTree.nodes(host.view).contains { $0.accessibilityValue == "future_code" })
            // The list behind the field holds this kind's classes only.
            try activate("Class", in: host.view)
            func search() -> UITextField? {
                host.presentedViewController.flatMap { AccessibilityTree.nodes($0.view).lazy.compactMap { $0 as? UITextField }.first }
            }
            AccessibilityTree.settle { search() != nil }
            let sheet = try XCTUnwrap(host.presentedViewController), field = try XCTUnwrap(search())
            field.text = "ACE inhibitor"
            field.sendActions(for: .editingChanged)
            let found = kind == "medication" ? "ACE inhibitor" : "No matches for “ACE inhibitor”"
            AccessibilityTree.settle { AccessibilityTree.labels(sheet.view).contains(found) }
            XCTAssertTrue(AccessibilityTree.labels(sheet.view).contains(found))
            XCTAssertEqual(AccessibilityTree.labels(sheet.view).contains("ACE inhibitor"), kind == "medication")
            XCTAssertEqual(saves, 0)
            host.dismiss(animated: false)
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
            let text = labels(host.view, awaiting: row.name)
            XCTAssertTrue(text.contains(row.name)); XCTAssertTrue(text.contains(supplementSummary(row)))
            let font = UIFont.preferredFont(forTextStyle: .headline,
                compatibleWith: UITraitCollection(preferredContentSizeCategory: .accessibilityExtraExtraExtraLarge))
            let expectedName = (row.name as NSString).boundingRect(
                with: CGSize(width: width - 32 - 64, height: 30000),
                options: [.usesLineFragmentOrigin, .usesFontLeading], attributes: [.font: font], context: nil)
            XCTAssertGreaterThanOrEqual(size.height, expectedName.height, "The whole card must accommodate every name line")
            for node in AccessibilityTree.nodes(host.view) where node.accessibilityLabel != nil && !node.accessibilityFrame.isEmpty {
                XCTAssertGreaterThanOrEqual(node.accessibilityFrame.minX, -1, node.accessibilityLabel ?? "")
                XCTAssertLessThanOrEqual(node.accessibilityFrame.maxX, width + 1, node.accessibilityLabel ?? "")
            }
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
        let text = labels(host.view, awaiting: row.name)
        XCTAssertTrue(text.contains(row.name)); XCTAssertFalse(text.contains("Next due:"))
        XCTAssertEqual(writes, 0)
        window.isHidden = true
    }

    private func activate(_ label: String, in view: UIView) throws {
        AccessibilityTree.settle { AccessibilityTree.button(view, label) != nil }
        XCTAssertTrue(try XCTUnwrap(AccessibilityTree.button(view, label)).accessibilityActivate())
    }

    /// Opens the stop confirmation and chooses `title` once it has come up with its message. A tap
    /// right after the last confirmation closed can come before SwiftUI has seen it close, and then
    /// opens nothing, so the button is tapped again until the confirmation is up.
    private func stop(choosing title: String, in view: UIView) throws {
        for _ in 0..<5 where AlertActions.presentedAlert() == nil {
            try activate("Stop taking", in: view)
            AccessibilityTree.settle(timeout: 3) { AlertActions.presentedAlert()?.isBeingPresented == false }
        }
        XCTAssertEqual(AlertActions.presentedAlert()?.message,
            "Stop taking Example? Reminders will stop. Your dose history will be kept.")
        XCTAssertTrue(AlertActions.choose(title))
        AccessibilityTree.settle { AlertActions.presentedAlert() == nil }
        RunLoop.main.run(until: Date().addingTimeInterval(0.2))
    }

    func testStopMountKeepsHistoryAndOnlyConfirmsTheExplicitAction() throws {
        for kind in ["medication", "supplement"] {
            var row = SupplementOut(id: "example", member_id: "person", name: "Example")
            row.kind = kind
            row.active = true
            // Each choice gets its own dialog: a confirmation the test closes itself can leave SwiftUI
            // believing it is still open, and the next tap then opens nothing.
            for (choice, expected) in [("Keep taking", 0), ("Stop taking", 1)] {
                var writes = 0
                let host = UIHostingController(rootView: EditSupplementDialog(supplement: row,
                    onDismiss: {}, onSave: { _, _ in }, onDeactivate: { writes += 1 }, onDelete: {}))
                let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 1800))
                window.rootViewController = host
                window.makeKeyAndVisible()
                host.view.layoutIfNeeded()
                try stop(choosing: choice, in: host.view)
                // On a busy machine the choice can arrive after the confirmation has gone.
                AccessibilityTree.settle { writes == expected }
                XCTAssertEqual(writes, expected)
                window.isHidden = true
            }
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
