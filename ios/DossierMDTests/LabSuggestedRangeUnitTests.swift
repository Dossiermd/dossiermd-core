import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// A suggestion holds only in a unit it can be stated in (`LabRow.withUnit`): drives the real
/// AddLabPanelDialog through its template seed and reads the body it hands to save.
/// TWIN: Android LabRangeSourceEditorTest ↔ web AddLabPanelDialog.test.tsx.
@MainActor final class LabSuggestedRangeUnitTests: XCTestCase {
    private let catalog = LabCatalog(
        analytes: [AnalyteCatalogEntry(key: "potassium", label: "Potassium", unit: "mmol/L", ref_low: 3.5, ref_high: 5.1)],
        panels: [PanelCatalogEntry(key: "lipid", label: "Electrolytes", analytes: ["potassium"])]
    )

    // Attempts outlive their form in the shared store, so one test must not reopen another's draft.
    override func setUp() async throws { CreateSubmitStore.shared.clearAll() }
    override func tearDown() async throws { CreateSubmitStore.shared.clearAll() }

    /// Opens the template row, applies `edits`, saves and returns the one result sent.
    private func saved(_ edits: (DecimalFormHost<AddLabPanelDialog>) async throws -> Void) async throws -> LabResultIn {
        var saves: [LabPanelCreate] = []
        let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: catalog, onDismiss: {},
            onSave: { value, _ in saves.append(value) }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Unit" || $0.accessibilityLabel == "Unit" } }
        XCTAssertEqual(try host.field("Ref. low").text, "3.5")
        try await edits(host)
        try await host.activate("Save results")
        try await host.waitFor { saves.count == 1 }
        return try XCTUnwrap(saves.last?.results.first)
    }

    func testASuggestedRangeIsDroppedWhenTheUnitChangesToOneItCannotBeStatedIn() async throws {
        let row = try await saved { host in
            try await host.paste("95", into: host.field("Value"))
            try await host.paste("mg/dL", into: host.field("Unit"))
            try await host.waitFor { (try? host.field("Ref. low").text ?? "") == "" }
            try await host.waitFor { (try? host.field("Ref. high").text ?? "") == "" }
        }
        XCTAssertEqual(row.value, 95)
        XCTAssertEqual(row.unit, "mg/dL")
        XCTAssertNil(row.ref_low)
        XCTAssertNil(row.ref_high)
        XCTAssertNil(row.ref_source)
    }

    // Typing passes through units the suggestion can't be stated in ("mmol/"): the row stays
    // suggested with blank bounds, so finishing the unit brings the range back.
    func testASuggestedRangeReturnsWhenTheUnitReturnsToTheCataloguesOwn() async throws {
        let row = try await saved { host in
            try await host.paste("4.2", into: host.field("Value"))
            try await host.paste("mmol/", into: host.field("Unit"))
            try await host.waitFor { (try? host.field("Ref. low").text ?? "") == "" }
            try await host.waitFor { (try? host.field("Ref. high").text ?? "") == "" }
            try await host.paste("mmol/l", into: host.field("Unit"))
            try await host.waitFor { (try? host.field("Ref. low").text ?? "") == "3.5" }
            try await host.waitFor { (try? host.field("Ref. high").text ?? "") == "5.1" }
        }
        XCTAssertEqual(row.unit, "mmol/l")
        XCTAssertEqual(row.ref_low, 3.5)
        XCTAssertEqual(row.ref_high, 5.1)
        XCTAssertEqual(row.ref_source, "suggested")
    }

    func testASuggestedRowBlankedByItsUnitIsSentWithNoRange() async throws {
        let row = try await saved { host in
            try await host.paste("4.2", into: host.field("Value"))
            try await host.paste("mmol/", into: host.field("Unit"))
        }
        XCTAssertEqual(row.unit, "mmol/")
        XCTAssertNil(row.ref_low)
        XCTAssertNil(row.ref_high)
        XCTAssertNil(row.ref_source, "A blank suggested row is sent as no range")
    }

    func testASuggestedRangeIsRestatedInAnotherSpellingOfItsUnit() async throws {
        let row = try await saved { host in
            try await host.paste("4.2", into: host.field("Value"))
            try await host.paste("mmol/l", into: host.field("Unit"))
        }
        XCTAssertEqual(row.unit, "mmol/l")
        XCTAssertEqual(row.ref_low, 3.5)
        XCTAssertEqual(row.ref_high, 5.1)
        XCTAssertEqual(row.ref_source, "suggested")
    }

    func testARangeThePersonTypedSurvivesAUnitChange() async throws {
        let row = try await saved { host in
            try await host.paste("16", into: host.field("Value"))
            try await host.paste("13", into: host.field("Ref. low"))
            try await host.paste("20", into: host.field("Ref. high"))
            try await host.paste("mg/dL", into: host.field("Unit"))
        }
        XCTAssertEqual(row.unit, "mg/dL")
        XCTAssertEqual(row.ref_low, 13)
        XCTAssertEqual(row.ref_high, 20)
        XCTAssertEqual(row.ref_source, "user")
    }
}
