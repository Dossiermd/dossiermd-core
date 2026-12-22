import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Hosted production forms and their actual submissions; Android twin: DecimalMedicationFormsTest.
@MainActor final class DecimalMedicationFormsTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var tokens: TokenStore!
    private let valid: [(String, Double)] = [("6,2", 6.2), ("6.2", 6.2), ("2,5", 2.5), (" 6,2 ", 6.2), (",5", 0.5),
        (".5", 0.5), ("6,", 6), ("6.", 6), ("1,234", 1.234)]
    private let invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"]
    private var nutrientKeys: [String] { ["protein_g", "fiber_g"] + MICRO_KEYS }
    override func setUp() async throws {
        executionTimeAllowance = 600 // many values typed into real fields, on CI machines whose speed varies twofold
        CreateSubmitStore.shared.clearAll()
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        OfflineState.shared.markOnline()
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
            else if path.hasSuffix("/supplements"), request.httpMethod == "POST" {
                body = #"{"id":"s","member_id":"m1","name":"Vitamin C","kind":"supplement"}"#
            } else if path.hasSuffix("/supplement-catalog"), request.httpMethod == "POST" {
                body = #"{"id":"cat","name":"Vitamin C"}"#
            } else if path.hasSuffix("/questionnaire-catalog") { body = #"{"questionnaires":[]}"# }
            else if path.hasSuffix("/intake-submissions") {
                body = #"{"id":"intake","member_id":"m1","status":"applied","source":"local","created_at":"2026-10-19T08:05:00Z"}"#
            } else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws {
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); repo = nil; tokens = nil
    }
    private func disabled<C: View>(_ host: DecimalFormHost<C>, _ label: String) async throws {
        try await host.waitFor { host.accessibleObjects.contains {
            $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.notEnabled)
        } }
    }
    private func json<T: Encodable>(_ value: T) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
    }
    private func supplement(_ kind: String = "supplement", _ value: Double = 1) throws -> SupplementOut {
        let data = try JSONSerialization.data(withJSONObject: ["id": "s", "member_id": "m1", "kind": kind,
            "name": "Vitamin C", "dose": value, "dose_unit": "mg",
            "nutrients": Dictionary(uniqueKeysWithValues: nutrientKeys.map { ($0, value) })])
        return try JSONDecoder().decode(SupplementOut.self, from: data)
    }
    private var panel: LabPanelOut {
        LabPanelOut(id: "panel", member_id: "m1", panel_type: "other", panel_name: "Synthetic panel",
            collected_on: "2026-10-01", results: [
                LabResultOut(id: "result", analyte: "synthetic", value: 1, ref_low: 0, ref_high: 10),
            ])
    }

    // DECIMAL_FORM_CASE D06.value
    // DECIMAL_FORM_CASE D06.refLow
    // DECIMAL_FORM_CASE D06.refHigh
    func testLabRowAssociatesTheSharedHintWithEachNumberAndKeepsFieldErrors() async throws {
        let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: LabCatalog(), onDismiss: {},
            onSave: { _, _ in XCTFail("Expected edit") }, panel: panel,
            onUpdate: { _ in XCTFail("Editing a field must not save") }))
        defer { host.close() }
        let labels = ["Value", "Ref. low", "Ref. high"]
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Value" } }
        for label in labels {
            XCTAssertEqual(try host.field(label).accessibilityHint, DECIMAL_HINT)
            try await host.paste("1e3", into: host.field(label))
            try await host.waitFor {
                (try? host.field(label).accessibilityHint?.contains("Enter a number")) == true
            }
            XCTAssertEqual(host.fields.filter { $0.accessibilityHint?.contains(DECIMAL_HINT) == true }.count, 3)
            for other in labels where other != label {
                XCTAssertEqual(try host.field(other).accessibilityHint, DECIMAL_HINT)
            }
            try await host.paste("6,2", into: host.field(label))
            try await host.waitFor { (try? host.field(label).accessibilityHint) == DECIMAL_HINT }
        }
        // Shared helper copy is not an extra VoiceOver traversal stop.
        XCTAssertEqual(host.accessibleObjects.filter { $0.accessibilityLabel == DECIMAL_HINT }.count, 0)
        try await host.activate("Add analyte")
        try await host.waitFor { host.fields.filter { $0.accessibilityHint == DECIMAL_HINT }.count == 6 }
        try await host.activate("Add text result")
        try await host.waitFor { host.fields.contains { $0.placeholder == "Result" || $0.accessibilityLabel == "Result" } }
        XCTAssertEqual(host.fields.filter { $0.accessibilityHint == DECIMAL_HINT }.count, 6)
    }

    func testLabsCommaAndDotReachTheRealSave() async throws {
        for label in ["Value", "Ref. low", "Ref. high"] {
            for (raw, expected) in valid {
                var saved: LabPanelUpdate?
                let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: LabCatalog(),
                    onDismiss: {}, onSave: { _, _ in XCTFail("Expected edit") }, panel: panel, onUpdate: { saved = $0 }))
                defer { host.close() }
                try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label || $0.placeholder == label } }
                let field = try host.field(label)
                try await host.paste(raw, into: field)
                XCTAssertEqual(field.accessibilityHint, DECIMAL_HINT)
                try await host.activate("Save changes"); try await host.waitFor { saved != nil }
                let row = try XCTUnwrap(saved?.results?.first)
                XCTAssertEqual(label == "Value" ? row.value : label == "Ref. low" ? row.ref_low : row.ref_high, expected)
                host.close()
            }
        }
    }
    func testLabsMalformedNonblankBlocksTheRealSave() async throws {
        var saves = 0
        let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: LabCatalog(), onDismiss: {},
            onSave: { _, _ in XCTFail("Expected edit") }, panel: panel, onUpdate: { _ in saves += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Value" || $0.accessibilityLabel == "Value" } }
        for label in ["Value", "Ref. low", "Ref. high"] {
            let field = try host.field(label)
            for raw in invalid {
                try await host.paste(raw, into: field); try await disabled(host, "Save changes")
                XCTAssertTrue(field.accessibilityHint?.contains("Enter a number") == true)
                XCTAssertEqual(saves, 0)
            }
            try await host.paste("6,2", into: field)
        }
        try await host.activate("Save changes"); try await host.waitFor { saves == 1 }
    }
    func testLabsBlankKeepsExistingMeaning() async throws {
        var saved: LabPanelUpdate?
        let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: LabCatalog(), onDismiss: {},
            onSave: { _, _ in XCTFail("Expected edit") }, panel: panel, onUpdate: { saved = $0 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Value" || $0.accessibilityLabel == "Value" } }
        try await host.paste("", into: host.field("Ref. low")); try await host.paste("", into: host.field("Ref. high"))
        try await host.activate("Add analyte"); try await host.activate("Save changes")
        try await host.waitFor { saved != nil }
        XCTAssertEqual(saved?.results?.count, 1)
        XCTAssertNil(saved?.results?.first?.ref_low); XCTAssertNil(saved?.results?.first?.ref_high)
    }

    func testLabCreateTemplateAndExtractionUseTheSameFields() async throws {
        let catalog = LabCatalog(analytes: [AnalyteCatalogEntry(key: "synthetic", label: "Synthetic", unit: "widgets", ref_low: 0, ref_high: 10)],
            panels: [PanelCatalogEntry(key: "lipid", label: "Synthetic panel", analytes: ["synthetic"])])
        let seed = LabPanelSeed(panelType: "lipid", panelName: "Synthetic panel", collectedOn: "2026-10-01", documentId: "doc",
            results: [ExtractedLabResult(analyte: "synthetic", analyte_label: "Synthetic", value: 1e-7, unit: "widgets", ref_low: 0, ref_high: 10)])
        for source in ["custom", "template", "extraction"] {
            var saves: [LabPanelCreate] = []
            let host = DecimalFormHost(AddLabPanelDialog(memberId: "m1", catalog: source == "custom" ? LabCatalog() : catalog,
                onDismiss: {}, onSave: { value, _ in saves.append(value) }, seed: source == "extraction" ? seed : nil))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.placeholder == "Value" || $0.accessibilityLabel == "Value" } }
            if source == "custom" { try await host.paste("Synthetic", into: host.field("Analyte name")) }
            if source == "extraction" { XCTAssertEqual(try host.field("Value").text, "0.0000001") }
            for label in ["Value", "Ref. low", "Ref. high"] {
                for raw in invalid {
                    try await host.paste(raw, into: host.field(label)); try await disabled(host, "Save results")
                    XCTAssertEqual(saves.count, 0)
                }
                try await host.paste("6,2", into: host.field(label))
            }
            for (raw, expected) in valid {
                for label in ["Value", "Ref. low", "Ref. high"] { try await host.paste(raw, into: host.field(label)) }
                let before = saves.count
                try await host.activate("Save results"); try await host.waitFor { saves.count == before + 1 }
                let row = try XCTUnwrap(saves.last?.results.first)
                XCTAssertEqual(row.value, expected); XCTAssertEqual(row.ref_low, expected); XCTAssertEqual(row.ref_high, expected)
                XCTAssertEqual(saves.last?.member_id, "m1")
                if source == "extraction" { XCTAssertEqual(saves.last?.document_id, "doc") }
                // A saved create clears the form back to what it opened on.
                let opened = source == "extraction" ? "0.0000001" : ""
                try await host.waitFor { host.fields.first { $0.placeholder == "Value" || $0.accessibilityLabel == "Value" }?.text == opened }
                if source == "custom" { try await host.paste("Synthetic", into: host.field("Analyte name")) }
            }
            host.close()
        }
    }

    func testNutrientCasesCoverEveryRenderedPerDoseField() async throws {
        let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement(), onDismiss: {},
            onSave: { _, _ in }, onDeactivate: {}, onDelete: {}))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Protein per dose" } }
        let labels = host.fields.compactMap { $0.accessibilityLabel }.filter { $0.hasSuffix(" per dose") }
        XCTAssertEqual(Set(nutrientKeys.map { "\(NUTRIENT_LABELS[$0]!) per dose" }), Set(labels))
        XCTAssertEqual(nutrientKeys.count, labels.count)
    }

    // DECIMAL_FORM_CASE D07.dose
    // DECIMAL_FORM_CASE D07.nutrients
    func testRegimenCommaAndDotReachTheRealSave() async throws {
        for locale in ["en_US", "de_DE"] {
            for kind in ["medication", "supplement"] {
                var saves: [SupplementUpdate] = []
                let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement(kind), onDismiss: {},
                    onSave: { update, _ in saves.append(update) }, onDeactivate: {}, onDelete: {}).environment(\.locale, Locale(identifier: locale)))
                defer { host.close() }
                try await host.waitFor { host.fields.contains { $0.placeholder == "Dose" || $0.accessibilityLabel == "Dose" } }
                for (raw, expected) in valid {
                    let count = saves.count
                    try await host.paste(raw, into: host.field("Dose"))
                    try await host.activate("Save"); try await host.waitFor { saves.count == count + 1 }
                    XCTAssertEqual(saves.last?.dose, expected)
                    XCTAssertNil(try json(XCTUnwrap(saves.last))["unii_code"])
                }
                host.close()
            }
        }
    }
    func testRegimenMalformedNonblankBlocksTheRealSave() async throws {
        var saves = 0
        let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement(), onDismiss: {},
            onSave: { _, _ in saves += 1 }, onDeactivate: {}, onDelete: {}))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Dose" || $0.accessibilityLabel == "Dose" } }
        for label in ["Dose"] + nutrientKeys.map({ "\(NUTRIENT_LABELS[$0]!) per dose" }) {
            let field = try host.field(label)
            for raw in invalid {
                try await host.paste(raw, into: field); try await disabled(host, "Save")
                XCTAssertTrue(field.accessibilityHint?.contains("Enter a number") == true)
                XCTAssertEqual(saves, 0)
            }
            try await host.paste("6,2", into: field)
        }
        try await host.activate("Save"); try await host.waitFor { saves == 1 }
    }
    func testEveryNutrientCommaAndDotReachTheRealSave() async throws {
        var saves: [SupplementUpdate] = []
        let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement(), onDismiss: {},
            onSave: { update, _ in saves.append(update) }, onDeactivate: {}, onDelete: {}))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Dose" || $0.accessibilityLabel == "Dose" } }
        for key in nutrientKeys {
            for (raw, expected) in valid {
                let count = saves.count
                try await host.paste(raw, into: host.field("\(NUTRIENT_LABELS[key]!) per dose"))
                try await host.activate("Save"); try await host.waitFor { saves.count == count + 1 }
                XCTAssertEqual(saves.last?.nutrients?[key], expected)
            }
        }
    }
    func testPrefillRoundTripsWithoutExponent() async throws {
        for value in [0.0001, 1e-7, 6.2, 1e20] {
            var saved: SupplementUpdate?
            let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement("supplement", value), onDismiss: {},
                onSave: { update, _ in saved = update }, onDeactivate: {}, onDelete: {}))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.placeholder == "Dose" || $0.accessibilityLabel == "Dose" } }
            for label in ["Dose"] + nutrientKeys.map({ "\(NUTRIENT_LABELS[$0]!) per dose" }) {
                XCTAssertEqual(try host.field(label).text, formatDecimalInput(value))
            }
            try await host.activate("Save"); try await host.waitFor { saved != nil }
            let body = try json(XCTUnwrap(saved))
            XCTAssertNil(body["dose"], "an untouched dose is not sent"); XCTAssertNil(body["dose_unit"])
            for key in nutrientKeys { XCTAssertEqual(saved?.nutrients?[key], value) }
            host.close()
        }
    }
    func testRegimenBlankKeepsExistingMeaning() async throws {
        var saved: SupplementUpdate?
        let host = DecimalFormHost(EditSupplementDialog(supplement: try supplement(), onDismiss: {},
            onSave: { update, _ in saved = update }, onDeactivate: {}, onDelete: {}))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Dose" || $0.accessibilityLabel == "Dose" } }
        try await host.toggle(DOSE_NOT_KNOWN)
        for label in nutrientKeys.map({ "\(NUTRIENT_LABELS[$0]!) per dose" }) { try await host.paste("", into: host.field(label)) }
        try await host.activate("Save"); try await host.waitFor { saved != nil }
        let body = try json(XCTUnwrap(saved))
        XCTAssertTrue(body["dose"] is NSNull); XCTAssertTrue(body["dose_unit"] is NSNull); XCTAssertEqual(saved?.nutrients, [:]); XCTAssertNil(body["unii_code"])
    }

    // DECIMAL_FORM_CASE D07.defaultDose
    // One test per kind and locale: every nutrient × every vector takes minutes on a CI simulator.
    func testCustomSupplementAndCatalogShareTheParsedDefaultDose() async throws {
        try await customCatalogAndRegimen(kind: "supplement", locale: "en_US")
    }

    func testCustomSupplementAndCatalogShareTheParsedDefaultDoseInGerman() async throws {
        try await customCatalogAndRegimen(kind: "supplement", locale: "de_DE")
    }

    func testCustomMedicationAndCatalogShareTheParsedDefaultDose() async throws {
        try await customCatalogAndRegimen(kind: "medication", locale: "en_US")
    }

    func testCustomMedicationAndCatalogShareTheParsedDefaultDoseInGerman() async throws {
        try await customCatalogAndRegimen(kind: "medication", locale: "de_DE")
    }

    private func customCatalogAndRegimen(kind: String, locale: String) async throws {
        for (raw, expected) in valid {
            let host = DecimalFormHost(AddSupplementDialog(repo: repo, familyId: "f1", memberId: "m1", kind: kind,
                onDismiss: {}, onSaved: {}).environment(\.locale, Locale(identifier: locale)))
            defer { host.close() }
            try await host.activate("Custom")
            try await host.paste("Vitamin C", into: host.field("Name")); try await host.activate("mg")
            let toggleLabel = "Save to my \(kind)s for next time"
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == toggleLabel } }
            let toggle = try XCTUnwrap(host.accessibleObjects.first { $0.accessibilityLabel == toggleLabel })
            XCTAssertTrue(toggle.accessibilityActivate())
            let labels = ["Dose"] + (kind == "supplement" ? nutrientKeys.map { "\(NUTRIENT_LABELS[$0]!) per dose" } : [])
            let before = RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count
            if before == 0 { for label in labels {
                for bad in invalid {
                    try await host.paste(bad, into: host.field(label)); try await disabled(host, "Add \(kind)")
                    XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").isEmpty)
                    XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/supplement-catalog", method: "POST").isEmpty)
                }
                try await host.paste("", into: host.field(label))
            } }
            for label in labels { try await host.paste(raw, into: host.field(label)) }
            try await host.activate("Add \(kind)")
            try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count == before + 1 }
            for (suffix, key) in [("/supplements", "dose"), ("/supplement-catalog", "default_dose")] {
                let writes = RepoStubURLProtocol.requests(pathSuffix: suffix, method: "POST")
                XCTAssertEqual(writes.count, before + 1)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(writes.last?.body)) as? [String: Any])
                XCTAssertEqual(body[key] as? Double, expected)
                if suffix == "/supplements" {
                    XCTAssertEqual(body["member_id"] as? String, "m1"); XCTAssertEqual(body["kind"] as? String, kind)
                    if kind == "supplement" { for k in nutrientKeys { XCTAssertEqual((body["nutrients"] as? [String: Double])?[k], expected) } }
                }
            }
            host.close()
        }
    }

    // Twin: Android DecimalMedicationFormsTest; saving locks the draft and both writes keep 500 mg.
    func testCatalogAwaitKeepsTheValidatedAmountAndUnitTogether() async throws {
        for kind in ["supplement", "medication"] {
            let gate = RecoveryResponseGate()
            defer { gate.release() }
            let catalogBefore = RepoStubURLProtocol.requests(pathSuffix: "/supplement-catalog", method: "POST").count
            let regimenBefore = RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count
            RepoStubURLProtocol.respond { request in
                let path = request.url!.path
                if path.hasSuffix("/usage") {
                    return .init(status: 200, contentType: "application/json", body: #"{"default_private":false}"#)
                }
                if path.hasSuffix("/supplement-catalog"), request.httpMethod == "POST" {
                    return .init(status: 200, contentType: "application/json",
                        body: #"{"id":"cat","name":"Synthetic medicine"}"#, gate: gate)
                }
                if path.hasSuffix("/supplements"), request.httpMethod == "POST" {
                    return .init(status: 200, contentType: "application/json",
                        body: #"{"id":"s","member_id":"m1","name":"Synthetic medicine"}"#)
                }
                return .init(status: 200, contentType: "application/json", body: "[]")
            }
            var completed = false
            let host = DecimalFormHost(AddSupplementDialog(repo: repo, familyId: "f1", memberId: "m1", kind: kind,
                onDismiss: {}, onSaved: { completed = true }))
            defer { host.close() }
            try await host.activate("Custom")
            try await host.paste("Synthetic medicine", into: host.field("Name"))
            try await host.paste("500", into: host.field("Dose"))
            // Exercise the same editing lock for both the amount and custom-unit fields.
            try await host.activate("Other…")
            try await host.paste("mg", into: host.field("Custom unit"))
            let toggle = try XCTUnwrap(host.accessibleObjects.first {
                $0.accessibilityLabel == "Save to my \(kind)s for next time"
            })
            XCTAssertTrue(toggle.accessibilityActivate())
            try await host.activate("Add \(kind)")
            try await host.waitFor { gate.isPending }
            XCTAssertFalse(completed)
            let amount = try host.field("Dose")
            let unit = try host.field("Custom unit")
            try await host.waitFor { !amount.isEnabled && !unit.isEnabled }
            try await disabled(host, "Custom")
            try await disabled(host, "g")
            for (field, original, attempted) in [(amount, "500", "0.5"), (unit, "mg", "g")] {
                var ancestor = field.superview
                while let view = ancestor {
                    if let scroll = view as? UIScrollView {
                        scroll.scrollRectToVisible(field.convert(field.bounds, to: scroll), animated: false)
                        scroll.layoutIfNeeded()
                    }
                    ancestor = view.superview
                }
                let window = try XCTUnwrap(field.window)
                XCTAssertTrue(window.bounds.intersects(field.convert(field.bounds, to: window)))
                XCTAssertFalse(field.isEnabled)
                XCTAssertEqual(field.text, original)
                // User paste starts by acquiring focus; disabled fields must refuse it.
                // Do not assign .text/send editingChanged, which bypasses UIKit's lock.
                UIPasteboard.general.string = attempted
                let focused = field.becomeFirstResponder()
                XCTAssertFalse(focused)
                if focused {
                    field.selectedTextRange = field.textRange(from: field.beginningOfDocument, to: field.endOfDocument)
                    field.paste(nil)
                }
                field.resignFirstResponder()
                await Task.yield()
                XCTAssertEqual(field.text, original)
            }
            XCTAssertEqual(try host.field("Dose").text, "500")
            XCTAssertEqual(try host.field("Custom unit").text, "mg")
            XCTAssertFalse(completed)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/supplement-catalog", method: "POST").count, catalogBefore + 1)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count, regimenBefore)
            gate.release()
            try await host.waitFor { completed }
            try await host.waitFor { amount.isEnabled && unit.isEnabled }
            XCTAssertTrue(amount.isEnabled)
            XCTAssertTrue(unit.isEnabled)
            XCTAssertEqual(try host.field("Dose").text, "500")
            XCTAssertEqual(try host.field("Custom unit").text, "mg")
            for (suffix, amountKey, unitKey, before) in [
                ("/supplement-catalog", "default_dose", "default_unit", catalogBefore),
                ("/supplements", "dose", "dose_unit", regimenBefore),
            ] {
                let requests = RepoStubURLProtocol.requests(pathSuffix: suffix, method: "POST")
                XCTAssertEqual(requests.count, before + 1)
                let request = try XCTUnwrap(requests.last)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
                XCTAssertEqual(body[amountKey] as? Double, 500)
                XCTAssertEqual(body[unitKey] as? String, "mg")
                XCTAssertEqual(body["kind"] as? String, kind)
                if suffix == "/supplements" {
                    XCTAssertEqual(body["member_id"] as? String, "m1")
                    XCTAssertFalse(try XCTUnwrap(request.request.value(forHTTPHeaderField: "Idempotency-Key")).isEmpty)
                }
            }
            try await host.paste("0.5", into: host.field("Dose"))
            try await host.paste("g", into: host.field("Custom unit"))
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/supplement-catalog", method: "POST").count, catalogBefore + 1)
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count, regimenBefore + 1)
            host.close()
        }
    }

    func testCatalogDosePrefillAndCorrectionReachTheRealSave() async throws {
        for kind in ["medication", "supplement"] { for value in [0.0001, 1e-7, 6.2, 1e18, 1e20] {
            RepoStubURLProtocol.respond { request in
                let path = request.url!.path
                let body: String
                if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
                else if path.hasSuffix("/supplement-catalog") {
                    body = "[{\"id\":\"cat\",\"name\":\"Synthetic catalog\",\"default_dose\":\(value),\"default_unit\":\"mg\",\"unii\":\"CODE\"}]"
                } else if path.hasSuffix("/supplements"), request.httpMethod == "POST" {
                    body = #"{"id":"s","member_id":"m1","name":"Synthetic catalog","kind":"supplement"}"#
                } else { body = "[]" }
                return .init(status: 200, contentType: "application/json", body: body)
            }
            var completed = false
            let host = DecimalFormHost(AddSupplementDialog(repo: repo, familyId: "f1", memberId: "m1", kind: kind,
                onDismiss: {}, onSaved: { completed = true }))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Search \(kind)s" } }
            try await host.paste("Synthetic", into: host.field("Search \(kind)s"))
            try await host.waitFor { host.accessibleObjects.contains {
                $0.accessibilityLabel?.contains("Synthetic catalog") == true && $0.accessibilityTraits.contains(.button)
            } }
            let item = try XCTUnwrap(host.accessibleObjects.first {
                $0.accessibilityLabel?.contains("Synthetic catalog") == true && $0.accessibilityTraits.contains(.button)
            })
            XCTAssertTrue(item.accessibilityActivate())
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Dose" || $0.placeholder == "Dose" } }
            XCTAssertEqual(try host.field("Dose").text, formatDecimalInput(value))
            let before = RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count
            try await host.paste("1e3", into: host.field("Dose")); try await disabled(host, "Add \(kind)")
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").count, before)
            try await host.paste(formatDecimalInput(value), into: host.field("Dose"))
            try await host.activate("Add \(kind)"); try await host.waitFor { completed }
            let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/supplements", method: "POST").last)
            let saved = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
            XCTAssertEqual(saved["dose"] as? Double, value); XCTAssertEqual(saved["unii_code"] as? String, "CODE")
            XCTAssertEqual(saved["kind"] as? String, kind)
            host.close()
        } }
    }

    // DECIMAL_FORM_CASE D08.amount
    func testDoseCommaAndDotReachTheRealSave() async throws {
        var saves: [DoseLogCreate] = []
        let host = DecimalFormHost(LogDoseDialog(onDismiss: {}, onSave: { saves.append($0) }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Amount" || $0.accessibilityLabel == "Amount" } }
        try await host.paste("Synthetic insulin", into: host.field("Name (e.g. Insulin rapid)"))
        // No edit/prefill path. Person/time are supplied by the existing caller's repository wrapper.
        XCTAssertEqual(try host.field("Amount").text, "")
        for (raw, expected) in valid {
            let count = saves.count
            try await host.paste(raw, into: host.field("Amount")); try await host.activate("Log")
            try await host.waitFor { saves.count == count + 1 }
            XCTAssertEqual(saves.last?.amount, expected); XCTAssertEqual(saves.last?.kind, "insulin"); XCTAssertEqual(saves.last?.unit, "units")
        }
    }
    func testDoseMalformedNonblankBlocksTheRealSave() async throws {
        var saves = 0
        let host = DecimalFormHost(LogDoseDialog(onDismiss: {}, onSave: { _ in saves += 1 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Amount" || $0.accessibilityLabel == "Amount" } }
        try await host.paste("Synthetic insulin", into: host.field("Name (e.g. Insulin rapid)"))
        for raw in invalid + ["0", "-0.5"] {
            try await host.paste(raw, into: host.field("Amount"))
            try await host.activate("Log")
            try await host.waitFor { (try? host.field("Amount").accessibilityHint?.contains("amount")) == true }
            XCTAssertEqual(saves, 0)
        }
        try await host.paste("6,2", into: host.field("Amount")); try await host.activate("Log")
        try await host.waitFor { saves == 1 }
    }
    func testDoseBlankKeepsExistingMeaning() async throws {
        var saved: DoseLogCreate?
        let host = DecimalFormHost(LogDoseDialog(onDismiss: {}, onSave: { saved = $0 }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Amount" || $0.accessibilityLabel == "Amount" } }
        try await host.paste("Synthetic insulin", into: host.field("Name (e.g. Insulin rapid)"))
        XCTAssertTrue(host.accessibleObjects.contains { $0.accessibilityLabel == "Leave the amount blank for the usual dose. Insulin with no amount is left out of charts and totals." })
        try await host.activate("Log"); try await host.waitFor { saved != nil }
        XCTAssertNil(saved?.amount)
    }

    // DECIMAL_FORM_CASE D09.dose
    func testIntakeCommaAndDotReachTheRealSave() async throws {
        let catalog = #"{"version":1,"groups":[{"key":"medications","label":"Medications","kind":"list","entry_fields":[{"id":"name","group":"medications","kind":"text","label":"Name","optional":false},{"id":"dose","group":"medications","kind":"number","label":"Dose","optional":true}]},{"key":"procedures","label":"Procedures","kind":"list","entry_fields":[{"id":"name","group":"procedures","kind":"text","label":"Procedure","optional":false},{"id":"year","group":"procedures","kind":"number","label":"Year","optional":true}]}]}"#
        // Preserve the existing stub for writes; only the catalog response is replaced.
        let definition = try JSONDecoder().decode(IntakeCatalogOut.self, from: Data(catalog.utf8))
        let host = DecimalFormHost(IntakeWizardBody(repo: repo, familyId: "f1", memberId: "m1", memberName: "Robin",
            catalog: definition, screenerDefs: [], preferred: "none", onDismiss: {}, onApplied: {}))
        defer { host.close() }
        try await host.activate("Add medication"); try await host.paste("Synthetic medicine", into: host.field("Name *"))
        // No numeric prefill. Invalid optional doses survive navigation but refuse final submit.
        for raw in invalid {
            try await host.paste(raw, into: host.field("Dose"))
            try await host.activate("Next"); try await host.activate("Next")
            try await disabled(host, "Submit")
            XCTAssertTrue(RepoStubURLProtocol.requests(pathSuffix: "/intake-submissions", method: "POST").isEmpty)
            try await host.activate("Back"); try await host.activate("Back")
        }
        for (raw, expected) in valid + [("", Double.nan)] {
            try await host.paste(raw, into: host.field("Dose")); try await host.activate("Next")
            if !host.fields.contains(where: { $0.placeholder == "Year" || $0.accessibilityLabel == "Year" }) {
                try await host.activate("Add procedure")
                try await host.paste("Synthetic procedure", into: host.field("Procedure *")); try await host.paste("2020", into: host.field("Year"))
            }
            try await host.activate("Next")
            let before = RepoStubURLProtocol.requests(pathSuffix: "/intake-submissions", method: "POST").count
            try await host.activate("Submit")
            try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/intake-submissions", method: "POST").count == before + 1 }
            let seen = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/intake-submissions", method: "POST").last)
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(seen.body)) as? [String: Any])
            let answers = try XCTUnwrap(body["answers"] as? [String: Any])
            let meds = try XCTUnwrap(answers["medications"] as? [[String: Any]])
            if raw.isEmpty { XCTAssertNil(meds[0]["dose"]) } else { XCTAssertEqual(meds[0]["dose"] as? Double, expected) }
            XCTAssertEqual((answers["procedures"] as? [[String: Any]])?.first?["year"] as? Int, 2020)
            try await host.activate("Back"); try await host.activate("Back")
        }
    }
}
