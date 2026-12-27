import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twin: Android ui/LabPanelClearingTest.kt. Uses the real prefill, field state and save callback.
@MainActor final class LabPanelDecimalInputTests: XCTestCase {
    private func descendants<T: UIView>(_ view: UIView, _ type: T.Type) -> [T] {
        ((view as? T).map { [$0] } ?? [])
            + view.subviews.flatMap { descendants($0, type) }
    }

    private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<1500 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTFail("Lab editor did not settle")
        throw NSError(domain: "LabPanelDecimalInputTests", code: 1)
    }

    private func saveControl(in root: NSObject) -> NSObject? {
        var visited = Set<ObjectIdentifier>()
        func find(_ object: NSObject) -> NSObject? {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return nil }
            if object.accessibilityLabel == "Save changes", object.accessibilityTraits.contains(.button) { return object }
            if let view = object as? UIView {
                for child in view.subviews { if let found = find(child) { return found } }
            }
            let count = object.accessibilityElementCount()
            if count > 0 && count != NSNotFound {
                for i in 0..<count {
                    if let child = object.accessibilityElement(at: i) as? NSObject, let found = find(child) { return found }
                }
            }
            return nil
        }
        return find(root)
    }

    func testUnchangedPanelSavesEverySmallAndLargeDecimalRow() async throws {
        let values: [Double] = [0.0001, 1e-7, 1.2345678901234568e20, 75.5, -0.5, 0, -0.0, 5e-324]
        let results = values.enumerated().map { i, value in
            LabResultOut(id: "result-\(i)", analyte: "synthetic_\(i)", value: value,
                ref_low: 1e-7, ref_high: 1.2345678901234568e20)
        }
        let panel = LabPanelOut(id: "panel", member_id: "mem-1", panel_type: "other",
            panel_name: "Synthetic panel", collected_on: "2026-10-01", results: results)
        var saved: LabPanelUpdate?
        let host = UIHostingController(rootView: AddLabPanelDialog(memberId: "mem-1", catalog: LabCatalog(),
            onDismiss: {}, onSave: { _, _ in XCTFail("Editing must update the panel") },
            panel: panel, onUpdate: { saved = $0 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }

        try await waitFor { self.descendants(host.view, UITextField.self).contains { $0.text == "0.0001" } }
        host.view.layoutIfNeeded()
        // Invoke the real toolbar control, whether SwiftUI hosts it as a UIButton or an accessibility element.
        try await waitFor { self.saveControl(in: host.view) != nil }
        let button = try XCTUnwrap(saveControl(in: host.view))
        XCTAssertFalse(button.accessibilityTraits.contains(.notEnabled))
        if let control = button as? UIButton { control.sendActions(for: .touchUpInside) }
        else { XCTAssertTrue(button.accessibilityActivate()) }
        try await waitFor { saved != nil }
        let rows = try XCTUnwrap(saved?.results)
        XCTAssertEqual(rows.count, values.count)
        guard rows.count == values.count else { return }
        for (i, value) in values.enumerated() {
            XCTAssertEqual(rows[i].analyte, "synthetic_\(i)")
            XCTAssertEqual(try XCTUnwrap(rows[i].value).bitPattern, value.bitPattern)
            XCTAssertEqual(rows[i].ref_low, 1e-7)
            XCTAssertEqual(rows[i].ref_high, 1.2345678901234568e20)
        }
    }
}
