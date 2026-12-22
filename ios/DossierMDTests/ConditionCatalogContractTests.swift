import XCTest
@testable import DossierMD

/// Contract and production selection-state vectors; SwiftUI wiring tripwires do not prove
/// hardware-keyboard focus or VoiceOver speech. Those stay manual release checks.
final class ConditionCatalogContractTests: XCTestCase {
    func testRepairHintIsOptionalAndSurvivesCacheRoundTrip() throws {
        let legacy = Data(#"{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy"}"#.utf8)
        var record = try JSONDecoder().decode(RecordOut.self, from: legacy)
        XCTAssertNil(record.catalog_repair_status)
        record.catalog_repair_status = "available"
        record.exclude_from_processing = true
        XCTAssertEqual(record, try JSONDecoder().decode(RecordOut.self, from: JSONEncoder().encode(record)))
    }

    func testRepairAdapterPostsOnlyTheSavedIdentityAndReadsStatus() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        try tokens.save(TokenPair(access_token: "catalog-access", refresh_token: "catalog-refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        AuthStubURLProtocol.respond { request in
            let body = request.httpMethod == "POST"
                ? #"{"id":"r1","member_id":"m1","record_type":"allergy","title":"Tree nut allergy","code":"Z91.018","exclude_from_processing":true}"#
                : #"{"repair_key":"condition_catalog_tree_nut_v1","version":1,"phase":"paused","scanned":2,"changed":0,"ambiguous":1,"private_skipped":1,"unresolved":2,"counts_complete":false,"busy":false,"unavailable":false}"#
            return .init(status: 200, contentType: "application/json", body: body)
        }
        let repaired = try await api.repairCatalogRecord("f1", "r1")
        XCTAssertEqual(repaired.code, "Z91.018")
        XCTAssertTrue(repaired.exclude_from_processing)
        XCTAssertNil(repaired.catalog_repair_status)
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.httpMethod, "POST")
        XCTAssertEqual(request.url?.path, "/families/f1/records/r1/repair-catalog")
        XCTAssertNil(request.httpBody)
        let status = try await api.catalogRepairStatus("f1")
        XCTAssertEqual(status.unresolved, 2)
        XCTAssertFalse(status.counts_complete)
        XCTAssertEqual(AuthStubURLProtocol.requests.last?.url?.path, "/families/f1/catalog-repair")
    }

    private let scope = "f1|m1|condition|icd10"
    private let previous = ConditionConceptOut(label: "Previous myocardial infarction", icd10: "I25.2", snomed: "", loinc: "", category: "Condition")
    private let miJSON = #"{"concepts":[{"label":"Myocardial infarction","icd10":"","snomed":"","loinc":"","category":"Condition"},{"label":"Acute myocardial infarction","icd10":"I21.9","snomed":"","loinc":"","category":"Condition"},{"label":"Previous myocardial infarction","icd10":"I25.2","snomed":"","loinc":"","category":"Condition"}]}"#

    func testTypedCanonicalPayloadKeepsUnsupportedCodesEmpty() throws {
        let response = try JSONDecoder().decode(ConditionCatalogOut.self, from: Data(miJSON.utf8))
        XCTAssertEqual(response.concepts.last, previous)
        XCTAssertEqual(response.concepts.first?.icd10, "")
        XCTAssertEqual(response.concepts.first?.snomed, "")
        XCTAssertEqual(response.concepts.first?.loinc, "")
        XCTAssertTrue(try JSONDecoder().decode(ConditionCatalog.self, from: Data(#"{"concepts":[]}"#.utf8)).concepts.isEmpty)
        let old = try JSONDecoder().decode(ConditionCatalog.self, from: Data(#"{"concepts":[{"label":"Legacy"}]}"#.utf8))
        XCTAssertNil(old.concepts.first?.icd10); XCTAssertNil(old.concepts.first?.snomed)
        XCTAssertNil(old.concepts.first?.loinc); XCTAssertNil(old.concepts.first?.category)
    }

    func testAdapterSendsLiteralAliasAndCategory() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        try! tokens.save(TokenPair(access_token: "catalog-access", refresh_token: "catalog-refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        let body = miJSON
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: body) }
        let response = try await api.conditionCatalog("f1", q: "heart attack", category: "Condition")
        XCTAssertEqual(response.concepts.map(\.label), ["Myocardial infarction", "Acute myocardial infarction", previous.label])
        let request = try XCTUnwrap(AuthStubURLProtocol.requests.last)
        XCTAssertEqual(request.url?.path, "/families/f1/condition-catalog")
        let items = URLComponents(url: try XCTUnwrap(request.url), resolvingAgainstBaseURL: false)?.queryItems
        XCTAssertEqual(items?.first { $0.name == "q" }?.value, "heart attack")
        XCTAssertEqual(items?.first { $0.name == "category" }?.value, "Condition")
    }

    func testAliasIsNotAnAutomaticChoice() {
        var selection = ConditionCatalogSelection()
        selection.retain(title: "heart attack", scope: scope)
        XCTAssertNil(selection.concept); XCTAssertNil(selection.codeFor("icd10"))
    }
    func testSnomedGenericChoiceAndUnsupportedRemainFreeText() throws {
        let response = try JSONDecoder().decode(ConditionCatalogOut.self, from: Data(miJSON.utf8))
        var selection = ConditionCatalogSelection()
        for concept in response.concepts {
            selection.choose(concept, scope: scope)
            for taxonomy in ["snomed", "loinc", "none", "unknown"] { XCTAssertNil(selection.codeFor(taxonomy)) }
        }
        selection.choose(response.concepts[0], scope: scope); XCTAssertNil(selection.codeFor("icd10"))
    }
    func testSnomedSupportedChoice() {
        var selection = ConditionCatalogSelection()
        selection.choose(ConditionConceptOut(label: "Type 2 diabetes mellitus", icd10: "E11", snomed: "44054006", loinc: "", category: "Condition"), scope: scope)
        XCTAssertEqual(selection.codeFor("snomed"), "44054006")
    }
    func testTreeNutMilkPeanutRemainDistinct() {
        var selection = ConditionCatalogSelection()
        for (title, code) in [("Tree nut allergy", "Z91.018"), ("Milk allergy", "Z91.011"), ("Peanut allergy", "Z91.010")] {
            selection.choose(ConditionConceptOut(label: title, icd10: code, snomed: "", loinc: "", category: "Allergy"), scope: scope)
            XCTAssertEqual(selection.codeFor("icd10"), code)
        }
    }
    func testAChosenConceptSurvivesAReadFailureButCannotCrossScope() {
        var selection = ConditionCatalogSelection()
        selection.choose(previous, scope: scope)
        // Neither failure nor retry supplies a new choice.
        for title in ["  PREVIOUS   myocardial infarction  ", "PREVIOUS\u{00a0}myocardial infarction", "\u{feff}PREVIOUS\u{0085}myocardial infarction"] {
            selection.retain(title: title, scope: scope)
            XCTAssertEqual(selection.codeFor("icd10"), "I25.2")
        }
        for other in ["f2|m1|condition|icd10", "f1|m2|condition|icd10", "f1|m1|allergy|icd10", "f1|m1|condition|snomed"] {
            selection.choose(previous, scope: scope)
            selection.retain(title: previous.label, scope: other); XCTAssertNil(selection.concept)
        }
        selection.choose(previous, scope: scope)
        selection.retain(title: "Changed title", scope: scope); XCTAssertNil(selection.concept)
        selection.choose(previous, scope: scope); selection.clear(); XCTAssertNil(selection.concept)
    }

    func testSavedAndSelectedCodingAreNotAlternatives() throws {
        let current = ConditionConceptOut(label: "Type 2 diabetes", icd10: "E11.9", snomed: "", loinc: "", category: "Condition")
        let sameCode = ConditionConceptOut(label: "Type 2 diabetes mellitus", icd10: "E11.9", snomed: "", loinc: "", category: "Condition")
        let alternative = ConditionConceptOut(label: "Type 2 diabetes with retinopathy", icd10: "E11.3", snomed: "", loinc: "", category: "Condition")
        let catalog = [current, sameCode, alternative]
        let saved = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r1","member_id":"m1","record_type":"condition","occurred_on":"2020-04-03","title":"Type 2 diabetes","code_system":"icd10","code":"E11.9","code_display":"Original clinician wording"}"#.utf8))
        var selection = ConditionCatalogSelection()
        XCTAssertEqual(selection.alternatives(catalog, taxonomy: "icd10", retained: saved).map(\.label), ["Type 2 diabetes with retinopathy"])
        selection.choose(current, scope: scope)
        XCTAssertEqual(selection.alternatives(catalog, taxonomy: "icd10").map(\.label), ["Type 2 diabetes with retinopathy"])
        XCTAssertEqual(selection.codeFor("icd10"), "E11.9")
        selection.clear()
        var uncoded = saved
        uncoded.code = nil
        // An uncoded exact title is still a choice, and a title edit passes no retained record.
        for retained in [nil, uncoded] as [RecordOut?] {
            XCTAssertEqual(selection.alternatives(catalog, taxonomy: "icd10", retained: retained).map(\.label),
                           ["Type 2 diabetes", "Type 2 diabetes mellitus", "Type 2 diabetes with retinopathy"])
        }
    }

    func testFailureAfterChoicePreservesCodingAndDeliberateFreeTextAfterFailure() async throws {
        AuthStubURLProtocol.reset()
        let tokens = TokenStore()
        try! tokens.save(TokenPair(access_token: "catalog-access", refresh_token: "catalog-refresh", token_type: "bearer"))
        defer { tokens.clear(); AuthStubURLProtocol.reset() }
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
        var selection = ConditionCatalogSelection()
        selection.choose(previous, scope: scope)
        AuthStubURLProtocol.respond { _ in .init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#) }
        for _ in 0..<2 {
            do {
                _ = try await api.conditionCatalog("f1", q: previous.label, category: "Condition")
                XCTFail("Expected the catalogue-only 503")
            } catch {
                XCTAssertEqual((error as? ApiError)?.status, 503)
            }
            selection.retain(title: previous.label, scope: scope)
            XCTAssertEqual(selection.codeFor("icd10"), "I25.2")
        }
        let body = miJSON
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: body) }
        _ = try await api.conditionCatalog("f1", q: previous.label, category: "Condition")
        XCTAssertEqual(selection.codeFor("icd10"), "I25.2")
        selection.clear()
        XCTAssertNil(selection.concept); XCTAssertNil(selection.codeFor("icd10"))
    }

    private func dialogSource() throws -> String {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/WriteDialogs.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        let start = try XCTUnwrap(source.range(of: "struct AddRecordDialog: View"))
        let end = try XCTUnwrap(source.range(of: "// --- Add relationship", range: start.upperBound..<source.endIndex))
        return String(source[start.lowerBound..<end.lowerBound])
    }
    func testCatalogueReadFailureUsesAnnouncedErrorAndKeyboardButtons() throws {
        let source = try dialogSource()
        XCTAssertTrue(source.contains("WriteErrorText(message: RecordCopy.codingError)"))
        XCTAssertEqual(RecordCopy.codingError, "Couldn't load coded suggestions. Try again, or save as free text.")
        XCTAssertTrue(source.contains("Button(\"Try again\") { retryRead { catalogRetry += 1 } }"))
        XCTAssertTrue(source.contains("Button(\"Save as free text\") { selection.clear() }"))
        XCTAssertTrue(source.contains("selection.choose(concept, scope: selectionScope)"))
        XCTAssertTrue(source.contains("selection.retain(title: $0, scope: selectionScope)"))
        XCTAssertTrue(source.contains("guard !Task.isCancelled"))
        XCTAssertTrue(source.contains("catalogScope == selectionScope"))
    }
    func testCodingStatusChangesAreAnnounced() throws {
        let source = try dialogSource()
        XCTAssertTrue(source.contains(".accessibilityLabel(\"Coding status\")"))
        XCTAssertTrue(source.contains(".accessibilityValue(codingStatus)"))
        XCTAssertTrue(source.contains(".onChange(of: codingStatus) { _, new in AccessibilityNotification.Announcement(new).post() }"))
        XCTAssertTrue(source.contains("currentSelection.codeFor(preferredTaxonomy)"))
        XCTAssertTrue(source.contains("currentSelection.alternatives(catalog, taxonomy: preferredTaxonomy, retained: retainCode ? existing : nil)"),
                      "An exact canonical query must remain selectable until chosen")
    }
}
