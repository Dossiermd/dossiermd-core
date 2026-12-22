import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Hosted production forms and encoded callback/HTTP bodies; twin: DecimalNutritionFormsTest.kt.
@MainActor final class DecimalNutritionFormsTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var tokens: TokenStore!
    private let valid: [(String, Double)] = [("6,2", 6.2), ("6.2", 6.2), (" 6,2 ", 6.2), (",5", 0.5),
        (".5", 0.5), ("6,", 6), ("6.", 6), ("1,234", 1.234)]
    private let invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"]
    private var allKeys: [String] { MACRO_KEYS + MICRO_KEYS }
    private var targetKeys: [String] { Array(MACRO_KEYS.dropFirst(4)) + MICRO_KEYS }
    override func setUp() async throws {
        executionTimeAllowance = 600 // many values typed into real fields, on CI machines whose speed varies twofold
        CreateSubmitStore.shared.clearAll()
        RepoStubURLProtocol.reset(); tokens = TokenStore(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        try stubResponses(estimateValue: 1e-7)
    }
    private func stubResponses(estimateValue: Double) throws {
        let nutrients = Dictionary(uniqueKeysWithValues: allKeys.map { ($0, estimateValue) })
        let estimate = String(data: try JSONSerialization.data(withJSONObject: ["items": [["name": "Synthetic oats", "quantity": estimateValue,
            "serving_unit": "g", "source": "text_estimate", "confidence": 0.8, "nutrients": nutrients]]]), encoding: .utf8)!
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let food = #"{"id":"food","name":"Synthetic oats","serving_qty":100,"serving_unit":"g","calories":100,"protein_g":10,"source":"seed"}"#
            let saved = #"{"id":"entry","member_id":"m1","logged_on":"2026-10-01","meal":"breakfast","name":"Synthetic oats","quantity":1,"serving_unit":"g","nutrients":{}}"#
            let body: String
            if path.hasSuffix("/food-catalog") { body = request.httpMethod == "POST" ? food : "[\(food)]" }
            else if path.contains("/food-barcode/") { body = food }
            else if path.hasSuffix("/food-entries/batch") { body = "[\(saved)]" }
            else if path.hasSuffix("/food-entries"), request.httpMethod == "POST" { body = saved }
            else if path.hasSuffix("/food-estimate/status") { body = #"{"text":true,"photo":false}"# }
            else if path.hasSuffix("/food-estimate") { body = estimate }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws {
        RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); repo = nil; tokens = nil
    }
    private func label(_ key: String) -> String { "\(NUTRIENT_LABELS[key]!) (\(NUTRIENT_UNITS[key]!))" }
    private func count(_ suffix: String) -> Int { RepoStubURLProtocol.requests(pathSuffix: "/\(suffix)", method: "POST").count }
    private func body(_ suffix: String) throws -> [String: Any] {
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/\(suffix)", method: "POST").last)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
    }
    private func json<T: Encodable>(_ value: T) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
    }
    private func disabled<C: View>(_ host: DecimalFormHost<C>, _ label: String) async throws {
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == label && $0.accessibilityTraits.contains(.notEnabled) } }
    }
    private func foodHost(_ logged: @escaping () -> Void) -> DecimalFormHost<AddFoodDialog> {
        DecimalFormHost(AddFoodDialog(repo: repo, familyId: "f1", memberId: "m1", day: "2026-10-01", initialMeal: "breakfast",
            imperial: false, onDismiss: {}, onLogged: { _ in logged() }))
    }

    func testDecimalCaseKeysCoverTheCompleteNutrientRegistry() {
        XCTAssertEqual(Set(allKeys), Set(NUTRIENT_LABELS.keys))
        XCTAssertEqual(allKeys.count, Set(allKeys).count)
        XCTAssertEqual(Set(targetKeys), Set(NUTRIENT_LABELS.keys).subtracting(["calories", "protein_g", "carbs_g", "fat_g"]))
    }

    // DECIMAL_FORM_CASE D10.quantity
    // Catalog/custom/saved-meal/water forms open new drafts; they have no stored numeric prefill.
    func testCatalogAndBarcodeCommaAndDotReachTheRealSave() async throws {
        for barcode in [false, true] {
            var completed = 0
            let host = foodHost { completed += 1 }; defer { host.close() }
            if barcode {
                try await host.activate("Scan barcode")
                try await host.waitFor { host.fields.contains { $0.placeholder == "Barcode number" } }
                try await host.paste("0012345678901", into: host.field("Barcode number")); try await host.activate("Look up")
            } else {
                try await host.waitFor { host.fields.contains { $0.placeholder == "Search foods" } }
                try await host.paste("oats", into: host.field("Search foods"))
                try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel?.hasPrefix("Synthetic oats") == true && $0.accessibilityTraits.contains(.button) } }
                let row = try XCTUnwrap(host.accessibleObjects.first { $0.accessibilityLabel?.hasPrefix("Synthetic oats") == true && $0.accessibilityTraits.contains(.button) })
                XCTAssertTrue(row.accessibilityActivate())
            }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Amount" } }
            let baseline = count("food-entries")
            for raw in invalid {
                try await host.paste(raw, into: host.field("Amount")); try await disabled(host, "Add to diary")
                XCTAssertTrue(try host.field("Amount").accessibilityHint?.contains("Enter a number") == true)
                XCTAssertEqual(count("food-entries"), baseline)
            }
            for (raw, expected) in valid + [("1,5", 1.5)] {
                try await host.paste(raw, into: host.field("Amount"))
                XCTAssertEqual(try host.field("Amount").accessibilityHint, DECIMAL_HINT)
                let before = completed; try await host.activate("Add to diary"); try await host.waitFor { completed == before + 1 }
                let saved = try body("food-entries"), n = try XCTUnwrap(saved["nutrients"] as? [String: Double])
                XCTAssertEqual(saved["quantity"] as? Double, expected); XCTAssertEqual(n["calories"]!, 100 * expected, accuracy: 1e-9)
                XCTAssertEqual(n["protein_g"]!, 10 * expected, accuracy: 1e-9)
                XCTAssertEqual(saved["source"] as? String, barcode ? "barcode" : "catalog")
                XCTAssertEqual(saved["member_id"] as? String, "m1"); XCTAssertEqual(saved["serving_unit"] as? String, "serving")
            }
            host.close()
        }
    }

    // DECIMAL_FORM_CASE D11.quantity
    // DECIMAL_FORM_CASE D11.nutrients
    // Two halves: every nutrient × every vector takes minutes on a CI simulator.
    func testCustomFoodFirstNutrientsReachBothWritesAndMalformedNonblankBlocksThem() async throws {
        try await customFoodNutrients(allKeys.prefix(allKeys.count / 2))
    }

    func testCustomFoodOtherNutrientsReachBothWritesAndMalformedNonblankBlocksThem() async throws {
        try await customFoodNutrients(allKeys.dropFirst(allKeys.count / 2))
    }

    /// A custom food that is also saved to the catalog.
    private func fillCustomFood(_ host: DecimalFormHost<AddFoodDialog>) async throws {
        try await host.activate("Custom"); try await host.paste("Synthetic lunch", into: host.field("Food name"))
        try await host.activate("Micronutrients (optional)")
        let toggleLabel = "Save to my foods for next time"
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == toggleLabel } }
        let toggle = try XCTUnwrap(host.accessibleObjects.first { $0.accessibilityLabel == toggleLabel })
        XCTAssertTrue(toggle.accessibilityActivate())
        try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == toggleLabel && $0.accessibilityValue == "1" } }
    }

    private func customFoodNutrients(_ keys: ArraySlice<String>) async throws {
        var completed = 0; let host = foodHost { completed += 1 }; defer { host.close() }
        try await fillCustomFood(host)
        try await host.paste("1,5", into: host.field("Number of servings"))
        for key in keys {
            for raw in invalid {
                try await host.paste(raw, into: host.field(label(key))); try await disabled(host, "Add to diary")
                XCTAssertEqual(count("food-catalog"), completed); XCTAssertEqual(count("food-entries"), completed)
            }
            for (raw, expected) in valid {
                try await host.paste(raw, into: host.field(label(key))); let before = completed
                try await host.activate("Add to diary"); try await host.waitFor { completed == before + 1 }
                let catalog = try body("food-catalog"), saved = try body("food-entries")
                XCTAssertEqual(catalog["serving_qty"] as? Double, 1); XCTAssertEqual(catalog["serving_unit"] as? String, "g")
                XCTAssertEqual(catalog[key] as? Double, expected); XCTAssertEqual(saved["quantity"] as? Double, 1.5)
                let nutrients = try XCTUnwrap(saved["nutrients"] as? [String: Double])
                XCTAssertEqual(nutrients[key]!, expected * 1.5, accuracy: 1e-9)
            }
            try await host.paste("", into: host.field(label(key)))
        }
    }

    func testCustomFoodServingsReachTheRealSaveAndMalformedNonblankBlocksIt() async throws {
        var completed = 0; let host = foodHost { completed += 1 }; defer { host.close() }
        try await fillCustomFood(host)
        for raw in invalid {
            try await host.paste(raw, into: host.field("Number of servings")); try await disabled(host, "Add to diary")
        }
        for (raw, expected) in valid + [("", 1)] {
            try await host.paste(raw, into: host.field("Number of servings")); let before = completed
            try await host.activate("Add to diary"); try await host.waitFor { completed == before + 1 }
            let saved = try body("food-entries")
            XCTAssertEqual(saved["quantity"] as? Double, expected)
            XCTAssertEqual(saved["nutrients"] as? [String: Double], Dictionary(uniqueKeysWithValues: allKeys.map { ($0, 0.0) }))
        }
    }

    // DECIMAL_FORM_CASE D12.nutrients
    func testSavedMealCommaAndDotReachTheRealSaveAndBlankKeepsExistingMeaning() async throws {
        var saves: [MealPresetCreate] = []
        let host = DecimalFormHost(CreateMealPresetDialog(repo: repo, writeOwner: formWriteOwner(repo, "family-1", "m", "meal-presets"),
            onDismiss: {}, onSave: { snapshot in saves.append(try snapshot.decoded(MealPresetCreate.self)) }, onSaved: {})); defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.placeholder == "Name" } }
        try await host.paste("Synthetic lunch", into: host.field("Name"))
        for key in MACRO_KEYS.prefix(4) {
            for raw in invalid {
                try await host.paste(raw, into: host.field(label(key))); try await disabled(host, "Save")
            }
            for (raw, expected) in valid + [("", 0)] {
                try await host.paste(raw, into: host.field(label(key))); let before = saves.count
                try await host.activate("Save"); try await host.waitFor { saves.count == before + 1 }
                let nutrients = try XCTUnwrap(json(XCTUnwrap(saves.last))["nutrients"] as? [String: Double])
                XCTAssertEqual(nutrients[key], expected)
            }
        }
    }

    // DECIMAL_FORM_CASE D14.nutrientTargets
    func testTargetsCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() async throws {
        executionTimeAllowance = 900 // every nutrient × every vector
        var saves: [NutritionGoalUpdate] = []
        let host = DecimalFormHost(NutritionTargetsDialog(goal: nil, country: "GB", defaultTab: "micros", onDismiss: {}, onSave: { saves.append($0) }))
        defer { host.close() }
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Iron daily target" } }
        for key in targetKeys {
            let label = "\(NUTRIENT_LABELS[key]!) daily target"
            for raw in invalid {
                try await host.paste(raw, into: host.field(label)); try await disabled(host, "Save targets")
            }
            for (raw, expected) in valid {
                try await host.paste(raw, into: host.field(label)); let before = saves.count
                try await host.activate("Save targets"); try await host.waitFor { saves.count == before + 1 }
                XCTAssertEqual(saves.last?.nutrient_targets[key], expected)
            }
            try await host.paste("", into: host.field(label)); let before = saves.count
            try await host.activate("Save targets"); try await host.waitFor { saves.count == before + 1 }
            XCTAssertNil(saves.last?.nutrient_targets[key])
        }
    }
    func testTargetsPrefillRoundTripsWithoutExponent() async throws {
        for number in [0.0, 0.0001, 1e-7, 6.2, 1e20, -6.2, -0.0] {
            let targets = Dictionary(uniqueKeysWithValues: targetKeys.map { ($0, number) })
            let goal = NutritionGoalOut(member_id: "m1", nutrient_targets: targets)
            var saved: NutritionGoalUpdate?
            let host = DecimalFormHost(NutritionTargetsDialog(goal: goal, country: "GB", defaultTab: "micros", onDismiss: {}, onSave: { saved = $0 }))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Iron daily target" } }
            for key in targetKeys { XCTAssertEqual(try host.field("\(NUTRIENT_LABELS[key]!) daily target").text, formatDecimalInput(number)) }
            try await host.activate("Save targets"); try await host.waitFor { saved != nil }
            XCTAssertEqual(saved?.nutrient_targets, targets)
            // Dictionary equality treats signed zeros as equal; the edit/save path must preserve their bits.
            for key in targetKeys {
                XCTAssertEqual(try XCTUnwrap(saved?.nutrient_targets[key]).bitPattern, number.bitPattern)
            }
            host.close()
        }
    }

    // DECIMAL_FORM_CASE D14.water
    func testWaterTargetsKeepConversionAndIntegerTargetsRefuseFractions() async throws {
        for imperial in [false, true] {
            var saves: [NutritionGoalUpdate] = []
            let host = DecimalFormHost(NutritionTargetsDialog(goal: nil, country: "GB", imperial: imperial, onDismiss: {}, onSave: { saves.append($0) }))
            defer { host.close() }
            let label = "Water target (\(waterUnit(imperial)))"
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label } }
            XCTAssertEqual(try host.field(label).text, formatDecimalInput(Double(waterToDisplay(2000, imperial))))
            for raw in invalid { try await host.paste(raw, into: host.field(label)); try await disabled(host, "Save targets") }
            for (raw, expected) in valid {
                try await host.paste(raw, into: host.field(label)); let before = saves.count
                try await host.activate("Save targets"); try await host.waitFor { saves.count == before + 1 }
                XCTAssertEqual(saves.last?.water_target_ml, Int(waterFromDisplay(expected, imperial)))
            }
            try await host.paste("", into: host.field(label)); let before = saves.count
            try await host.activate("Save targets"); try await host.waitFor { saves.count == before + 1 }
            XCTAssertEqual(saves.last?.water_target_ml, 2000) // Existing native blank inherits the prior target.
            let integerFields = [("Calorie target (kcal)", "calorie_target", 2000),
                ("Protein (g)", "protein_g", 100), ("Carbs (g)", "carbs_g", 250), ("Fat (g)", "fat_g", 67)]
            for (integerLabel, key, fallback) in integerFields {
                let field = try host.field(integerLabel)
                XCTAssertEqual(field.keyboardType, .numberPad)
                for raw in ["6.2", "6,2"] {
                    let before = saves.count
                    try await host.paste(raw, into: field); try await disabled(host, "Save targets")
                    XCTAssertEqual(field.accessibilityHint, "Enter a whole number.")
                    XCTAssertEqual(host.accessibleObjects.filter { $0.accessibilityLabel == "Enter a whole number." }.count, 0)
                    XCTAssertEqual(saves.count, before)
                }
                for (raw, expected) in [("6", 6), ("", fallback)] {
                    try await host.paste(raw, into: field)
                    try await host.waitFor { (field.accessibilityHint ?? "").isEmpty }
                    XCTAssertTrue((field.accessibilityHint ?? "").isEmpty)
                    let before = saves.count
                    try await host.activate("Save targets"); try await host.waitFor { saves.count == before + 1 }
                    XCTAssertEqual(try json(XCTUnwrap(saves.last))[key] as? Int, expected)
                }
            }
            host.close()
        }
    }

    // DECIMAL_FORM_CASE D13.quantity
    // DECIMAL_FORM_CASE D13.nutrients
    func testEstimatePrefillRoundTripsTinyLargeAndAllowedNegativeValues() async throws {
        for number in [0.0001, 1e-7, 6.2, 1e20, -6.2, -0.0] {
            try stubResponses(estimateValue: number)
            var completed = false
            let host = DecimalFormHost(ScrollView { EstimatePanelHost { submit, retry in FoodEstimatePanel(repo: self.repo, familyId: "f1", memberId: "m1", day: "2026-10-01",
                meal: "breakfast", photoEnabled: false, status: nil, submit: submit, retryAction: retry, onLogged: { _ in completed = true }) } })
            defer { host.close() }
            try await requestEstimate(host)
            for label in ["Amount"] + MACRO_KEYS.prefix(4).map({ self.label($0) }) {
                XCTAssertEqual(try host.field(label).text, formatDecimalInput(number))
            }
            try await host.activate("Save 1 item"); try await host.waitFor { completed }
            let row = try XCTUnwrap((body("food-entries/batch")["entries"] as? [[String: Any]])?.first)
            XCTAssertEqual(row["quantity"] as? Double, number)
            XCTAssertEqual(row["nutrients"] as? [String: Double], Dictionary(uniqueKeysWithValues: allKeys.map { ($0, number) }))
            host.close()
        }
    }
    func testEstimatePrefillRoundTripsWithoutExponentAndEveryEditableNumberReachesTheRealSave() async throws {
        var completed = 0
        let host = DecimalFormHost(ScrollView { EstimatePanelHost { submit, retry in FoodEstimatePanel(repo: self.repo, familyId: "f1", memberId: "m1", day: "2026-10-01",
            meal: "breakfast", photoEnabled: false, status: nil, submit: submit, retryAction: retry, onLogged: { _ in completed += 1 }) } })
        defer { host.close() }
        try await requestEstimate(host)
        XCTAssertEqual(try host.field("Amount").text, "0.0000001")
        for key in MACRO_KEYS.prefix(4) { XCTAssertEqual(try host.field(label(key)).text, "0.0000001") }
        try await host.activate("Save 1 item"); try await host.waitFor { completed == 1 }
        let first = try XCTUnwrap((body("food-entries/batch")["entries"] as? [[String: Any]])?.first)
        XCTAssertEqual(first["quantity"] as? Double, 1e-7)
        XCTAssertEqual(first["nutrients"] as? [String: Double], Dictionary(uniqueKeysWithValues: allKeys.map { ($0, 1e-7) }))
        for label in ["Amount"] + MACRO_KEYS.prefix(4).map({ self.label($0) }) {
            for raw in invalid {
                try await host.paste(raw, into: host.field(label)); try await disabled(host, "Save 1 item")
                XCTAssertEqual(count("food-entries/batch"), completed)
            }
            for (raw, expected) in valid {
                try await host.paste(raw, into: host.field(label)); let before = completed
                try await host.activate("Save 1 item"); try await host.waitFor { completed == before + 1 }
                let row = try XCTUnwrap((body("food-entries/batch")["entries"] as? [[String: Any]])?.first)
                let nutrients = try XCTUnwrap(row["nutrients"] as? [String: Double])
                if label == "Amount" { XCTAssertEqual(row["quantity"] as? Double, expected) }
                else { XCTAssertEqual(nutrients[MACRO_KEYS.first { self.label($0) == label }!], expected) }
                for key in allKeys.dropFirst(4) { XCTAssertEqual(nutrients[key], 1e-7) }
            }
        }
    }
    private func requestEstimate<C: View>(_ host: DecimalFormHost<C>) async throws {
        try await host.waitFor { host.accessibleObjects.contains { $0 is UITextView } }
        let description = try XCTUnwrap(host.accessibleObjects.compactMap { $0 as? UITextView }.first)
        // A text view shown this instant refuses focus until its first layout.
        try await host.waitFor { description.isFirstResponder || description.becomeFirstResponder() }
        UIPasteboard.general.string = "Synthetic oats"
        description.paste(nil)
        try await host.waitFor { description.text == "Synthetic oats" }
        try await host.settle()
        description.resignFirstResponder()
        try await host.settle()
        try await host.activate("Estimate")
        try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Amount" } }
    }

    // DECIMAL_FORM_CASE D15.water
    func testWaterCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() async throws {
        for imperial in [false, true] {
            var values: [Double] = []
            let host = DecimalFormHost(WaterCard(readings: [], day: "2026-10-01", imperial: imperial, editable: true,
                targetMl: 2000, error: nil, onLog: { values.append($0) }, onDelete: { _ in }))
            defer { host.close() }
            let label = waterUnit(imperial)
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label } }
            for raw in invalid + ["", "0", "-1"] {
                try await host.paste(raw, into: host.field(label)); try await disabled(host, "Add")
                XCTAssertTrue(values.isEmpty)
            }
            for (raw, expected) in valid {
                try await host.paste(raw, into: host.field(label)); let before = values.count
                try await host.activate("Add"); try await host.waitFor { values.count == before + 1 }
                XCTAssertEqual(values.last, waterFromDisplay(expected, imperial))
            }
            host.close()
        }
    }
}

/// Owns the keyed-write state FoodEstimatePanel binds to, as its dialog host does.
private struct EstimatePanelHost: View {
    let make: (Binding<CreateSubmit>, Binding<(() -> Void)?>) -> FoodEstimatePanel
    @State private var submit = CreateSubmit()
    @State private var retry: (() -> Void)? = nil
    var body: some View { make($submit, $retry) }
}
