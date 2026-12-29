import XCTest
import CryptoKit
import SwiftUI
@testable import DossierMD

/// For a test about what an ANSWER does: on an overloaded simulator the app's 12 s can pass first, and
/// the saved copy is then read instead.
private let ANSWERED_BUDGET: TimeInterval = 120

final class RecordExplanationTests: XCTestCase {
    private struct Collection: Decodable {
        struct Case: Decodable { let id: String; let source_preview: SourcePreviewOut; let explanation: ExplanationOut }
        struct State: Decodable { let id: String; let explanation: ExplanationOut }
        let cases: [Case]
        let state_cases: [State]
        let terminal_reasons: [ExplanationReason]
    }
    func testRecordExplanationYearLabelsAndMetadata() throws {
        var source = try XCTUnwrap(fixture().cases[0].explanation.result?.sources.first)
        source.source.kind = .record
        source.occurred_on = nil
        for (approximate, expected) in [(false, "2015"), (true, "Around 2015")] {
            source.canonical = ["date_precision": .string("year"), "occurred_year": .number("2015"),
                                "occurred_on_approximate": .bool(approximate)]
            XCTAssertEqual(explanationDate(source), expected)
        }
        source.canonical = ["date_precision": .string("unknown")]
        XCTAssertEqual(explanationDate(source), "Date unknown")
        XCTAssertFalse(showExplanationField("date_precision"))
        XCTAssertFalse(showExplanationField("occurred_year"))
    }

    // TWIN: Android RecordExplanationTest ↔ web recordExplanationPresentation.
    func testALabResultsRangeSourceIsLabelledAndItsReportFlagStaysTechnical() {
        XCTAssertTrue(showExplanationField("ref_source"))
        XCTAssertEqual(explanationFieldLabel("ref_source"), "Reference range source")
        XCTAssertFalse(showExplanationField("report_flag"))
        XCTAssertFalse(showExplanationField("flag_source"))
    }

    private func fixture() throws -> Collection {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_explanations_v1", withExtension: "json"))
        return try ExplanationJSONCodec.decode(Collection.self, from: Data(contentsOf: url))
    }
    override func tearDown() {
        ExplanationURLProtocol.contentType = "application/json"
        super.tearDown()
    }
    func testCustomDocumentHeadingKeepsTheOriginalFilename() throws {
        var source = try XCTUnwrap(fixture().cases[0].explanation.result?.sources.first)
        source.source.kind = .document
        source.canonical["filename"] = .string("original.pdf")
        source.canonical["display_name"] = .string("Sleep_test-results.final")
        XCTAssertEqual(explanationTitle(source).title, "Sleep_test-results.final")
        XCTAssertEqual(explanationTitle(source).exactFilename, "original.pdf")
        source.title = "Sleep_test-results.final"
        source.canonical = [:]
        source.coverage.scope = .selected_passages
        XCTAssertEqual(explanationTitle(source).title, "Sleep_test-results.final")
        XCTAssertNil(explanationTitle(source).exactFilename)
    }
    func testSyntheticCacheEnvelopeCodecRoundTrip() throws {
        let out = try fixture().cases[0].explanation
        let entry = RecordExplanationCache.Entry(out: out, savedAt: 1)
        func roundTrip<T: Codable>(_ value: T, _ stage: String) -> T? {
            do { return try ExplanationJSONCodec.decode(T.self, from: ExplanationJSONCodec.encode(value)) }
            catch { XCTFail("Synthetic codec stage \(stage): \(String(reflecting: error))"); return nil }
        }
        _ = roundTrip(out, "direct DTO")
        _ = roundTrip(["synthetic-id": out], "dictionary DTO")
        _ = roundTrip(entry, "cache entry")
        _ = roundTrip(["synthetic-id": entry], "dictionary entry")
        let restored = try XCTUnwrap(roundTrip(RecordExplanationCache.Envelope(entriesById: ["synthetic-id": entry]), "cache envelope"))
        XCTAssertEqual(restored.entriesById["synthetic-id"]?.out, out)
        XCTAssertEqual(restored.entriesById["synthetic-id"]?.savedAt, 1)
        XCTAssertEqual(restored.version, 1)
        XCTAssertEqual(restored.revision, 0)
        XCTAssertEqual(restored.sourceIndex, [:])
    }
    func testDisplayedReadingPreservesTrackedJobAndRevokesEvidence() throws {
        let item = try fixture().cases[0]
        var reading = RecordExplanationReading()
        reading.opened(ExplanationOpening(saved: ExplanationRead(out: item.explanation, isSaved: true)))
        XCTAssertEqual(reading.id, item.explanation.id)
        reading.evidence = item.explanation.result!.sources[0].blocks[0]
        reading.id = "submitted-job"
        var preview = item.source_preview; preview.latest_result_id = "older-ready"
        reading.opened(ExplanationOpening(preview: preview))
        XCTAssertEqual(reading.id, "submitted-job")
        reading.opened(ExplanationOpening(saved: ExplanationRead(out: item.explanation, isSaved: true)))
        XCTAssertNil(reading.read)
        var failed = item.explanation; failed.id = "submitted-job"; failed.state = .failed; failed.result = nil; failed.reason = .model_context_limit
        reading.read = ExplanationRead(out: failed)
        XCTAssertEqual(explanationReasonCopy(reading.read?.out.reason), "The selected content is too long. Choose fewer passages and try again.")
        reading.evidence = item.explanation.result!.sources[0].blocks[0]
        reading.discard()
        XCTAssertNil(reading.id); XCTAssertNil(reading.read); XCTAssertNil(reading.evidence)
    }
    func testAuthoritativeCacheDiscardNotifiesMountedReaderWithoutRealtime() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        let item = try fixture().cases[0]
        vault.setActiveScope("user", item.explanation.result!.sources[0].family_id)
        let cache = RecordExplanationCache(vault); let stamp = vault.scopeStamp()
        try cache.put(stamp, item.explanation)
        let changed = expectation(forNotification: .recordExplanationAuthorizationChanged, object: vault)
        try cache.reconcile(stamp, [item.explanation.id], [])
        wait(for: [changed], timeout: 30)
        XCTAssertNil(try cache.get(stamp, item.explanation.id))
    }
    func testSavedCacheRejectsOneSourceConnections() throws {
        var out = try fixture().cases[0].explanation
        out.result!.statements = [ExplanationStatement(evidence_ids: [out.result!.sources[0].blocks[0].id], section: .connections, text: "One source")]
        XCTAssertFalse(explanationCacheEligible(out))
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        vault.setActiveScope("user", out.result!.sources[0].family_id)
        let stamp = vault.scopeStamp(); let cache = RecordExplanationCache(vault)
        try cache.put(stamp, out); XCTAssertNil(try cache.get(stamp, out.id))
        let old = RecordExplanationCache.Envelope(entriesById: [out.id: RecordExplanationCache.Entry(out: out, savedAt: 1)])
        vault.write("user", out.result!.sources[0].family_id, VaultDatasets.RECORD_EXPLANATIONS, String(decoding: try ExplanationJSONCodec.encode(old), as: UTF8.self))
        XCTAssertNil(try cache.get(stamp, out.id))
    }
    func testRelatedEvidenceSelectsExactOriginalAndPreservesReadingOnReturn() throws {
        let fixtures = try fixture()
        for fixtureID in ["record-medication-basic", "document-partial-ocr", "lab-panel-ready", "regimen-medication"] {
            let related = try XCTUnwrap(fixtures.cases.first { $0.id == fixtureID }).explanation.result!.sources[0]
            var reading = RecordExplanationReading()
            reading.read = ExplanationRead(out: fixtures.cases[0].explanation)
            reading.evidence = related.blocks[0]
            reading.openOriginal()
            XCTAssertEqual(reading.original, related.source)
            XCTAssertEqual(reading.evidence?.text, related.blocks[0].text)
            XCTAssertEqual(reading.read?.out.id, fixtures.cases[0].explanation.id)
            reading.discard(); XCTAssertNil(reading.original)
        }
    }
    func testGeneratedSelectedFactsRetainExactValuesWithoutCanonicalFallback() throws {
        for item in try fixture().cases.filter({ ["record-medication-basic", "lab-panel-ready", "regimen-medication"].contains($0.id) }) {
            var result = item.explanation.result!
            result.mode = .explanation
            for source in result.sources {
                let facts = source.blocks.flatMap { selectedExplanationFacts(source.source.kind, $0) }
                XCTAssertFalse(facts.isEmpty)
                if source.source.kind == .lab_panel { XCTAssertTrue(facts.contains { $0.1 == "Not recorded" }); XCTAssertTrue(facts.contains { $0.1 == "mmol/L" }) }
                if source.record_type == .medication { XCTAssertTrue(facts.contains { $0.1 == "500" }); XCTAssertTrue(facts.contains { $0.1 == "mg" }) }
            }
        }
    }
    func testClosedDTOsAndNullableHistoricalDiscovery() throws {
        let fixture = try fixture()
        let sources = fixture.cases.flatMap { $0.explanation.result!.sources }
        XCTAssertEqual(Set(sources.compactMap(\.record_type)), Set(ExplanationRecordType.allCases))
        XCTAssertEqual(Set(sources.map { $0.source.kind }), Set(SourceKind.allCases))
        XCTAssertEqual(Set(fixture.terminal_reasons), Set(ExplanationReason.allCases))
        let historical = try XCTUnwrap(fixture.cases.first { $0.id == "nullable-source-historical" })
        XCTAssertNil(historical.source_preview.source)
        XCTAssertNotNil(historical.source_preview.latest_historical_result_id)
        XCTAssertTrue(fixture.state_cases.allSatisfy { !explanationCacheEligible($0.explanation) })
        XCTAssertThrowsError(try ExplanationJSONCodec.decode(SourceKind.self, from: Data("\"future_kind\"".utf8)))
    }
    func testReviewedTerminalCopyAndScalarTypes() throws {
        let expected = [
            "This source is marked private and cannot be processed.",
            "No readable text is available for this source.",
            "Choose at least one readable passage from the primary record.",
            "The source changed after this explanation was saved.",
            "This saved explanation is temporarily unavailable. You can reread it or view basic details.",
            "The explanation could not be completed safely.",
            "The selected content is too long. Choose fewer passages and try again.",
            "The explanation was cancelled because the source or access changed.",
        ]
        XCTAssertEqual(ExplanationReason.allCases.map(explanationReasonCopy), expected)
        let source = SourceRef(id: "synthetic", kind: .record)
        let block = EvidenceBlock(field_path: "/details", id: "d", label: "Details", source: source,
            text: #"details: {"zero":0,"one":1,"yes":true,"no":false,"text_one":"1","text_yes":"true"}"#)
        let facts = Dictionary(uniqueKeysWithValues: selectedExplanationFacts(.record, block))
        XCTAssertEqual(facts["Zero"], "0"); XCTAssertEqual(facts["One"], "1")
        XCTAssertEqual(facts["Yes"], "Yes"); XCTAssertEqual(facts["No"], "No")
        XCTAssertEqual(facts["Text one"], "1"); XCTAssertEqual(facts["Text yes"], "true")
    }
    func testSectionLabelsAndStructuredCoverage() throws {
        XCTAssertEqual(ExplanationStatementSection.allCases.map(explanationSectionLabel), ["What this record says", "What remains unclear", "Plan recorded in this record", "Questions to take to an appointment", "Related-source connections"])
        var coverage = try fixture().cases[0].explanation.result!.sources[0].coverage
        XCTAssertEqual(explanationCoverage(coverage, .record), "Complete structured record")
        coverage.completeness = .partial
        XCTAssertEqual(explanationCoverage(coverage, .record), "Only part of this source was available.")
        coverage.completeness = .unknown
        XCTAssertEqual(explanationCoverage(coverage, .record), "The completeness of this saved source is unknown.")
        coverage.scope = .selected_passages; coverage.pages_read = 2; coverage.pages_total = 8
        coverage.method = "ocr"; coverage.text_truncated = true; coverage.warnings = ["Review the original"]
        let text = explanationCoverage(coverage, .document)
        for phrase in ["Selected passages only", "2 of 8 pages read", "Method: ocr", "truncated", "Review the original"] { XCTAssertTrue(text.contains(phrase)) }
    }
    func testPartialFieldSelectionIsNotPartialExtraction() throws {
        var coverage = try fixture().cases[0].explanation.result!.sources[0].coverage
        coverage.scope = .selected_passages; coverage.completeness = .partial
        for kind: SourceKind in [.record, .lab_panel, .supplement] {
            XCTAssertEqual(explanationCoverage(coverage, kind), "Selected fields only")
        }
        coverage.pages_total = 8; coverage.pages_read = 8; coverage.method = "text"
        XCTAssertEqual(explanationCoverage(coverage, .document), "Selected passages only · 8 of 8 pages read · Method: text")
    }
    func testUnicodeSelectionBudgetAndExplicitLinks() throws {
        var block = try fixture().cases[0].explanation.result!.sources[0].blocks[0]
        block.text = String(repeating: "😀", count: 24000)
        XCTAssertTrue(explanationWithinBudget([block]))
        block.text += "a"; XCTAssertFalse(explanationWithinBudget([block]))
        block.text = "a"; XCTAssertFalse(explanationWithinBudget(Array(repeating: block, count: 257)))
        block.text = String(repeating: "e\u{0301}", count: 12001)
        XCTAssertFalse(explanationWithinBudget([block]))
        let doc = try ExplanationJSONCodec.decode(DocumentOut.self, from: Data(#"{"id":"doc","member_id":"member","filename":"Linked","content_type":"text/plain","document_type":"other","linked_record_ids":["record"]}"#.utf8))
        let primary = SourceRef(id: "record", kind: .record)
        XCTAssertEqual(explanationLinkedSources(primary, [doc]), [SourceRef(id: "doc", kind: .document)])
        XCTAssertEqual(explanationLinkedSources(SourceRef(id: "doc", kind: .document), [doc]), [primary])
        XCTAssertTrue(explanationLinkedSources(SourceRef(id: "other", kind: .record), [doc]).isEmpty)
    }
    func testFlagAndPolling() {
        XCTAssertFalse(operatorFlagValue([:], "record_explanations"))
        XCTAssertTrue(operatorFlagValue(["record_explanations": true], "record_explanations"))
        XCTAssertEqual(explanationPollInterval(.queued, 0, true, true), 2000)
        XCTAssertEqual(explanationPollInterval(.working, 30000, true, true), 10000)
        XCTAssertNil(explanationPollInterval(.ready, 0, true, true))
        XCTAssertNil(explanationPollInterval(.working, 0, false, true))
        XCTAssertNil(explanationPollInterval(.working, 0, true, false))
    }
    func testEncryptedColdIndexRevocationAndSameScopeWipeFence() throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        var out = try fixture().cases[0].explanation
        out.result!.sources.append(try fixture().cases[1].explanation.result!.sources[0])
        let source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let stamp = vault.scopeStamp()
        let cache = RecordExplanationCache(vault)
        try cache.put(stamp, out)
        let cold = OfflineVault(baseDir: root, key: { key })
        XCTAssertEqual(try RecordExplanationCache(cold).primary(cold.scopeStamp(), source.source)?.out.id, out.id)
        for related in out.result!.sources.dropFirst() {
            XCTAssertNil(try cache.primary(stamp, related.source))
        }
        try cache.removeSource(stamp, source.source)
        XCTAssertTrue(try cache.allIds(stamp).isEmpty)
        try cache.put(stamp, out)
        var unavailable = out; unavailable.state = .failed; unavailable.result = nil
        try cache.put(stamp, unavailable)
        XCTAssertTrue(try cache.allIds(stamp).isEmpty)
        vault.wipeAll(); vault.setActiveScope("user", source.family_id)
        XCTAssertThrowsError(try cache.put(stamp, out))
        XCTAssertTrue(try cache.allIds(vault.scopeStamp()).isEmpty)
    }
    func testTransportOnlyDiscoveryAndRevocationAtURLSessionBoundary() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        var out = try fixture().cases[0].explanation
        out.result!.sources.append(try fixture().cases[1].explanation.result!.sources[0])
        let source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration)
        defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault, attemptBudget: ANSWERED_BUDGET)
        ExplanationURLProtocol.respond = { _ in (200, try ExplanationJSONCodec.encode(out)) }
        let live = try await access.read(source.family_id, out.id)
        XCTAssertFalse(live.isSaved)
        ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let cold = RecordExplanationAccess(api, OfflineVault(baseDir: root, key: { key }), attemptBudget: ANSWERED_BUDGET)
        let saved = try await cold.open(source.family_id, source.source)
        XCTAssertTrue(saved.saved?.isSaved == true)
        for block in ["{", "{\"state\": "] {
            ExplanationURLProtocol.respond = { _ in (200, Data(block.utf8)) }
            do { _ = try await access.read(source.family_id, out.id); XCTFail("decode must not fall back") } catch { XCTAssertTrue(error is DecodingError || error is ExplanationJSONError) }
        }
        for status in [401, 403, 404, 422] {
            try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
            let detail = status == 404 ? "source_not_found" : "excluded_from_processing"
            ExplanationURLProtocol.respond = { _ in (status, Data("{\"detail\":\"\(detail)\"}".utf8)) }
            do { _ = try await access.open(source.family_id, source.source); XCTFail("denial must surface") } catch { XCTAssertTrue(error is ApiError) }
            ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
            do { _ = try await access.open(source.family_id, source.source); XCTFail("revocation must evict") } catch { XCTAssertTrue(error is URLError) }
        }
        try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
        var unavailable = out; unavailable.state = .failed; unavailable.result = nil
        let unavailableData = try ExplanationJSONCodec.encode(unavailable)
        ExplanationURLProtocol.respond = { _ in (200, unavailableData) }
        _ = try await access.read(source.family_id, out.id)
        ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        do { _ = try await access.read(source.family_id, out.id); XCTFail("authoritative unavailable must evict") } catch { XCTAssertTrue(error is URLError) }
    }
    /// Degraded-network rule: the saved copy answers exactly when DossierMD could not be asked
    /// (`OfflinePolicy.isUnreachable`) — every URLError but a cancellation (TLS and a garbled response
    /// are what a captive portal's interception looks like), and any 5xx. A cancellation is the caller
    /// leaving, never an outage; a 2xx that fails to decode never authorizes it (the test above).
    func testEveryUnreachableAnswerPermitsTheSavedReadButACancellationNever() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let out = try fixture().cases[0].explanation; let source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault, attemptBudget: ANSWERED_BUDGET)
        ExplanationURLProtocol.respond = { _ in (200, try ExplanationJSONCodec.encode(out)) }
        _ = try await access.read(source.family_id, out.id)
        let unreachable: [URLError.Code] = [.cannotDecodeContentData, .cannotDecodeRawData, .cannotParseResponse, .badServerResponse, .httpTooManyRedirects, .redirectToNonExistentLocation, .secureConnectionFailed, .serverCertificateUntrusted, .unknown, .notConnectedToInternet, .timedOut, .networkConnectionLost, .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .dataNotAllowed, .internationalRoamingOff, .callIsActive]
        for code in unreachable {
            ExplanationURLProtocol.respond = { _ in throw URLError(code) }
            let read = try await access.read(source.family_id, out.id)
            let opening = try await access.open(source.family_id, source.source)
            XCTAssertTrue(read.isSaved, "\(code)"); XCTAssertTrue(opening.saved?.isSaved == true, "\(code)")
        }
        for status in [500, 502, 503, 504] {
            ExplanationURLProtocol.respond = { _ in (status, Data("gateway".utf8)) }
            let read = try await access.read(source.family_id, out.id)
            XCTAssertTrue(read.isSaved, "\(status)")
        }
        ExplanationURLProtocol.respond = { _ in throw URLError(.cancelled) }
        do { _ = try await access.read(source.family_id, out.id); XCTFail("a cancellation must not display the saved result") }
        catch { XCTAssertEqual((error as? URLError)?.code, .cancelled) }
        do { _ = try await access.open(source.family_id, source.source); XCTFail("a cancellation must not discover the saved result") }
        catch { XCTAssertEqual((error as? URLError)?.code, .cancelled) }
        XCTAssertEqual(try RecordExplanationCache(vault).allIds(vault.scopeStamp()), [out.id])
    }
    /// Only DossierMD's own JSON 401/403 may wipe anything (`OfflinePolicy.isApiRejection`). A hotel
    /// Wi-Fi's HTML 403 evicted the saved explanation on every path — read, discovery, the sweep's
    /// status check, the saved-question list and save — at the moment it was needed.
    func testOnlyDossierMDsOwnDenialRevokesASavedExplanation() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        var out = try fixture().cases[0].explanation
        let source = out.result!.sources[0], family = source.family_id
        out.result!.statements = [ExplanationStatement(evidence_ids: [source.blocks[0].id], section: .questions, text: "Question?")]; out.result!.saved_question_indices = [0]
        vault.setActiveScope("user", family)
        let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(), out)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! }), vault, attemptBudget: ANSWERED_BUDGET)
        ExplanationURLProtocol.contentType = "text/html; charset=utf-8"
        ExplanationURLProtocol.respond = { _ in (403, Data("<html>Sign in to the Wi-Fi</html>".utf8)) }
        let read = try await access.read(family, out.id)
        let opening = try await access.open(family, source.source)
        XCTAssertTrue(read.isSaved); XCTAssertTrue(opening.saved?.isSaved == true)
        do { try await access.revalidate(); XCTFail("an unanswered status check must surface") } catch { XCTAssertEqual((error as? ApiError)?.status, 403) }
        do { _ = try await access.savedQuestions(family, source.member_id); XCTFail("an unanswered list must surface") } catch { XCTAssertEqual((error as? ApiError)?.status, 403) }
        do { _ = try await access.saveQuestions(family, out.id, [0]); XCTFail("an unanswered save must surface") } catch { XCTAssertEqual((error as? ApiError)?.status, 403) }
        XCTAssertEqual(try cache.allIds(vault.scopeStamp()), [out.id])
        ExplanationURLProtocol.contentType = nil
        ExplanationURLProtocol.respond = { _ in (401, Data()) }
        let unlabelled = try await access.read(family, out.id)
        XCTAssertTrue(unlabelled.isSaved, "a 401 with no content type is not DossierMD's answer either")
        ExplanationURLProtocol.contentType = "application/json"
        ExplanationURLProtocol.respond = { _ in (403, Data("{\"detail\":\"Forbidden\"}".utf8)) }
        do { _ = try await access.read(family, out.id); XCTFail("DossierMD's denial must surface") } catch { XCTAssertEqual((error as? ApiError)?.status, 403) }
        XCTAssertTrue(try cache.allIds(vault.scopeStamp()).isEmpty, "DossierMD's own denial still revokes")
    }
    /// A read that never answers settles from the saved copy inside the screen's 20 s bound: the
    /// access has ONE inner budget (`vaultAttemptDeadline`), shared by discovery and the artifact
    /// re-read it falls back to — two full attempts would outlast the screen, which then cancelled
    /// the fallback and the saved copy was never read.
    func testAStalledReadOrDiscoveryAnswersFromTheSavedCopyInsideOneBudget() async throws {
        XCTAssertLessThan(OfflinePolicy.vaultAttemptDeadline, OfflinePolicy.readDeadline)
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        let out = try fixture().cases[0].explanation, source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault, attemptBudget: 4)
        let data = try ExplanationJSONCodec.encode(out)
        // No answer until the test is over, or two whole budgets would fit.
        let unanswered = DispatchSemaphore(value: 0)
        defer { for _ in 0..<10 { unanswered.signal() } }
        ExplanationURLProtocol.respond = { _ in _ = unanswered.wait(timeout: .now() + 30); return (200, data) }
        var start = Date()
        let read = try await access.read(source.family_id, out.id)
        XCTAssertTrue(read.isSaved); XCTAssertLessThan(Date().timeIntervalSince(start), 7)
        start = Date()
        let opening = try await access.open(source.family_id, source.source)
        XCTAssertTrue(opening.saved?.isSaved == true)
        XCTAssertLessThan(Date().timeIntervalSince(start), 7, "discovery and the re-read must share one budget")
    }
    /// The saved-copy gate is `OfflinePolicy.isUnreachable`, name for name with the Android twin.
    func testTheSavedCopyGateIsDossierMDUnreachable() {
        XCTAssertTrue(explanationTransportFailure(URLError(.secureConnectionFailed)))
        XCTAssertTrue(explanationTransportFailure(URLError(.timedOut)))
        XCTAssertTrue(explanationTransportFailure(ApiError.http(status: 502, body: "", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertTrue(explanationTransportFailure(ApiError.http(status: 403, body: "<html></html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertTrue(explanationTransportFailure(ApiError.http(status: 401, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertFalse(explanationTransportFailure(ApiError.http(status: 403, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertFalse(explanationTransportFailure(ApiError.http(status: 404, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertFalse(explanationTransportFailure(URLError(.cancelled)))
        XCTAssertFalse(explanationTransportFailure(CancellationError()))
        XCTAssertFalse(explanationTransportFailure(ExplanationJSONError.invalid))
    }
    /// A reader write the client stopped waiting for may still have landed: it reads as unconfirmed,
    /// never as "couldn't" (UI/WriteSubmit.swift). Everything else keeps the reader's own line.
    func testATimedOutReaderWriteIsUnconfirmedNotFailed() {
        XCTAssertEqual(explanationWriteFailure(URLError(.timedOut), "Couldn't delete this explanation."), UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(explanationWriteFailure(URLError(.notConnectedToInternet), "Couldn't delete this explanation."), "Couldn't delete this explanation.")
        XCTAssertEqual(explanationWriteFailure(ApiError.http(status: 422, body: "{\"detail\":\"selection_required\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil), "Couldn't create this result. Try again."), "Couldn't create this result. Try again.")
    }
    /// While an explanation generates, the reader polls its queued artifact every 2 s and discovery
    /// runs alongside (Explain's realtime event starts both). Reading a queued artifact that was never
    /// saved evicts nothing, so it must not move the revision fence: it did, and the discovery DossierMD
    /// had answered ended in a bare CancellationError the reader reported as "This record is
    /// unavailable". A real eviction still moves it.
    func testAQueuedPollTickNeitherMovesTheFenceNorCancelsDiscovery() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        let item = try fixture().cases[0], out = item.explanation, source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(), out)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! }), vault)
        let queued = ExplanationOut(id: "queued-artifact", reason: nil, result: nil, state: .queued)
        let started = expectation(description: "discovery started"), gate = DispatchSemaphore(value: 0)
        ExplanationURLProtocol.respond = { request in
            if request.url!.path.contains("/sources/") { started.fulfill(); _ = gate.wait(timeout: .now() + 30); return (200, try ExplanationJSONCodec.encode(item.source_preview)) }
            return (200, try ExplanationJSONCodec.encode(queued))
        }
        let revision = try cache.revision(vault.scopeStamp())
        let discovery = Task { try await access.open(source.family_id, source.source) }
        await fulfillment(of: [started], timeout: 30)
        let tick = try await access.read(source.family_id, queued.id)
        XCTAssertEqual(tick.out.state, .queued)
        XCTAssertEqual(try cache.revision(vault.scopeStamp()), revision, "nothing was evicted")
        gate.signal()
        let opening = try await discovery.value
        XCTAssertNotNil(opening.preview, "DossierMD answered the discovery")
        var failed = out; failed.state = .failed; failed.result = nil
        ExplanationURLProtocol.respond = { _ in (200, try ExplanationJSONCodec.encode(failed)) }
        _ = try await access.read(source.family_id, out.id)
        XCTAssertEqual(try cache.revision(vault.scopeStamp()), revision + 1, "a real eviction still moves the fence")
        XCTAssertNil(try cache.get(vault.scopeStamp(), out.id))
    }
    /// Only the explanation routes' own "source_not_found" revokes. A reverse proxy's HTML 404, or the
    /// JSON "Not Found" of a server without the route (rolled back to an older version), kept nothing:
    /// on the sweep's status check it emptied EVERY saved explanation. Twin: Android
    /// `only DossierMD's own source not found revokes a saved explanation`.
    func testOnlyDossierMDsOwnSourceNotFoundRevokesASavedExplanation() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        let out = try fixture().cases[0].explanation, source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let cache = RecordExplanationCache(vault)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! }), vault, attemptBudget: ANSWERED_BUDGET)
        for path in ["read", "open", "revalidate"] {
            try cache.put(vault.scopeStamp(), out)
            for (type, body) in [("text/html", "<html>Not Found</html>"), ("application/json", #"{"detail":"Not Found"}"#), ("application/json", #"{"detail":"source_not_found"}"#)] {
                ExplanationURLProtocol.contentType = type
                ExplanationURLProtocol.respond = { _ in (404, Data(body.utf8)) }
                switch path {
                case "read": _ = try? await access.read(source.family_id, out.id)
                case "open": _ = try? await access.open(source.family_id, source.source)
                default: _ = try? await access.revalidate()
                }
                XCTAssertEqual(try cache.allIds(vault.scopeStamp()).isEmpty, body.contains("source_not_found"), "\(path) \(body)")
            }
        }
    }
    /// A cancellation (the caller left, or the saved-copy fence moved mid-call), an
    /// unreachable server and an unreadable answer are not DossierMD's answer. Only that answer may
    /// withdraw an explanation (a Save or Remove question that timed out kept nothing on screen and
    /// read as "No saved appointment questions") or drop a related record.
    func testOnlyDossierMDsOwnAnswerWithdrawsOrDropsAnything() async throws {
        let answered: [Error] = [ApiError.http(status: 403, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil), ApiError.http(status: 404, body: #"{"detail":"source_not_found"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil), ApiError.http(status: 422, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)]
        let notAnswered: [Error] = [ApiError.http(status: 404, body: #"{"detail":"Not Found"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil), CancellationError(), URLError(.cancelled), URLError(.timedOut), URLError(.notConnectedToInternet), ApiError.http(status: 403, body: "<html/>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil), ApiError.http(status: 404, body: "<html/>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil), ApiError.http(status: 502, body: "", contentType: "text/html", requestId: nil, retryAfterSeconds: nil), ExplanationJSONError.invalid]
        answered.forEach { XCTAssertTrue(explanationAnswered($0), "\($0)"); XCTAssertFalse(explanationCancelled($0)) }
        notAnswered.forEach { XCTAssertFalse(explanationAnswered($0), "\($0)") }
        XCTAssertTrue(explanationCancelled(ExplanationFenceMoved())); XCTAssertTrue(explanationCancelled(CancellationError())); XCTAssertTrue(explanationCancelled(URLError(.cancelled)))
        XCTAssertFalse(explanationCancelled(URLError(.timedOut)))
        let item = try fixture().cases[0]
        func outcome(_ open: @escaping @Sendable () async throws -> ExplanationOpening) async -> String {
            switch await recheckExplanationSource(open) { case .unchecked: return "unchecked"; case .cancelled: return "cancelled"; case .current(let value): return value == nil ? "gone" : "current" }
        }
        let preview = item.source_preview, saved = ExplanationRead(out: item.explanation, isSaved: true)
        // The saved-copy fence moving mid-check (RecordExplanationCache.withRevision) asks again.
        let asks = Asks()
        let fence = await outcome { if asks.next() == 1 { throw ExplanationFenceMoved() }; return ExplanationOpening(preview: preview) }
        XCTAssertEqual(asks.count, 2)
        // A cancellation is what discovery ends on silently: it read as "Couldn't check the related
        // records.". Twin: Android rethrows the CancellationException.
        let cancelled = await outcome { throw CancellationError() }
        let left = await outcome { throw URLError(.cancelled) }
        let fromSaved = await outcome { ExplanationOpening(saved: saved) }
        let gateway = await outcome { throw ApiError.http(status: 502, body: "", contentType: "text/html", requestId: nil, retryAfterSeconds: nil) }
        let unreadable = await outcome { throw ExplanationJSONError.invalid }
        let gone = await outcome { throw ApiError.http(status: 404, body: #"{"detail":"source_not_found"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil) }
        let live = await outcome { ExplanationOpening(preview: preview) }
        XCTAssertEqual([fence, cancelled, left, fromSaved, gateway, unreadable, gone, live], ["current", "cancelled", "cancelled", "unchecked", "unchecked", "unchecked", "gone", "current"])
    }
    /// Offline alone is not a denial: an Original opened offline with no saved passages for its
    /// source said "This original is no longer available" (Android keeps it allowed). A historical
    /// owner without the source, or another person's passages, is still denied.
    func testOfflineAloneNeverDeniesTheOriginal() throws {
        let collection = try fixture()
        let out = collection.cases[0].explanation, source = out.result!.sources[0]
        var other = out; other.result!.sources = [collection.cases[1].explanation.result!.sources[0]]
        XCTAssertNotEqual(other.result!.sources[0].source, source.source)
        var historical = other; historical.state = .historical
        func outcome(_ owner: ExplanationOut?, _ member: String) -> String {
            switch savedOriginal(owner, source.source, source.family_id, member) { case .passages: return "passages"; case .unchecked: return "unchecked"; case .denied: return "denied" }
        }
        XCTAssertEqual(outcome(nil, source.member_id), "unchecked")
        XCTAssertEqual(outcome(other, source.member_id), "unchecked")
        XCTAssertEqual(outcome(historical, source.member_id), "denied")
        XCTAssertEqual(outcome(out, source.member_id), "passages")
        XCTAssertEqual(outcome(out, "someone-else"), "denied")
    }
    /// Offline, or with DossierMD unreachable, the saved list is this device's copies. None saved is a
    /// failed read, never "No saved appointment questions in these results.".
    func testAnEmptyVaultIsNotNoSavedQuestions() throws {
        XCTAssertThrowsError(try savedQuestionsNotChecked([], URLError(.notConnectedToInternet))) { XCTAssertTrue(OfflinePolicy.isUnreachable($0)) }
        let out = try fixture().cases[0].explanation
        XCTAssertEqual(try savedQuestionsNotChecked([ExplanationRead(out: out, isSaved: true)], URLError(.timedOut)).map(\.id), [out.id])
    }
    /// One model, on both phones, of who may retire the reader's status line. Twin: Android
    /// RecordExplanationTest `the reader status line has one lifetime` — the same steps and the same
    /// expectations. It replaces a model where a discovery that LANDED erased every line: a poll
    /// failure or a write's unconfirmed outcome said while it ran was wiped, and a poll tick on
    /// Android wiped a write's outcome within 2 s.
    func testTheReaderStatusLineHasOneLifetime() {
        let unreachable = LoadState<Void>.timedOutMessage
        XCTAssertEqual(unreachable, "Couldn't reach DossierMD. Check your connection and try again.")
        var status = RecordExplanationStatus()
        // A landed poll tick retires a failed poll read's line, never a write's outcome or a notice.
        status.failedRead(unreachable, denied: false, poll: true)
        XCTAssertEqual(status.line, unreachable); XCTAssertTrue(status.readFailed)
        status.pollLanded()
        XCTAssertNil(status.line); XCTAssertFalse(status.readFailed)
        status.failedRead("This explanation is unavailable. Try again.", denied: true, poll: true)
        XCTAssertFalse(status.readFailed)
        status.pollLanded()
        XCTAssertNil(status.line)
        // Nor a failed discovery's: the record itself is still unchecked.
        status.failedRead(unreachable, denied: false); status.pollLanded()
        XCTAssertEqual(status.line, unreachable)
        status.say(UNCONFIRMED_WRITE_MESSAGE); status.pollLanded()
        XCTAssertEqual(status.line, UNCONFIRMED_WRITE_MESSAGE)
        status.say("A related record is no longer available."); status.pollLanded()
        XCTAssertEqual(status.line, "A related record is no longer available.")
        // A discovery clears the line when it starts; the reason copy stays withheld until it lands,
        // and its landing retires the read failure said before it started.
        status.failedRead(unreachable, denied: false)
        var mark = status.discoveryStarted()
        XCTAssertNil(status.line); XCTAssertTrue(status.readFailed)
        status.discoveryLanded(since: mark)
        XCTAssertFalse(status.readFailed)
        // What is said while it runs stands when it lands: a failed poll read ...
        mark = status.discoveryStarted()
        status.failedRead(unreachable, denied: false)
        status.discoveryLanded(since: mark)
        XCTAssertEqual(status.line, unreachable); XCTAssertTrue(status.readFailed)
        // ... and a write's outcome.
        mark = status.discoveryStarted()
        status.say(UNCONFIRMED_WRITE_MESSAGE)
        status.discoveryLanded(since: mark)
        XCTAssertEqual(status.line, UNCONFIRMED_WRITE_MESSAGE); XCTAssertFalse(status.readFailed)
        // A write clears the line when it starts. It says its own outcome unless the reader was
        // withdrawn since; a later write is not held back by an earlier withdrawal.
        let write = status.writeStarted()
        XCTAssertNil(status.line)
        XCTAssertFalse(status.withdrawnSince(write))
        status.withdrawn()
        XCTAssertTrue(status.withdrawnSince(write))
        let later = status.writeStarted()
        XCTAssertFalse(status.withdrawnSince(later))
    }
    /// The PUT landed (a 2xx); only the read that confirms it did not come back. That is not a failed
    /// save: it is unconfirmed, never "Couldn't save this question.", and nothing is evicted.
    /// DossierMD's own answer to that read still surfaces as itself, and revokes. Twin: Android
    /// aSaveThatLandedButCouldNotBeConfirmedIsUnconfirmedNotCouldNotSave (InterruptedIOException).
    func testASaveThatLandedButCouldNotBeConfirmedIsUnconfirmedNotCouldNotSave() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        var out = try fixture().cases[0].explanation
        let family = out.result!.sources[0].family_id
        out.result!.statements = [ExplanationStatement(evidence_ids: [out.result!.sources[0].blocks[0].id], section: .questions, text: "Question?")]
        var saved = out; saved.result!.saved_question_indices = [0]
        vault.setActiveScope("user", family)
        let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(), saved)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! }), vault)
        let savedData = try ExplanationJSONCodec.encode(saved)
        let unanswered: [(URLRequest) throws -> (Int, Data)] = [
            { _ in throw URLError(.networkConnectionLost) },
            { _ in (503, Data("{\"detail\":\"provider_unavailable\"}".utf8)) },
        ]
        for confirming in unanswered {
            ExplanationURLProtocol.respond = { request in try request.httpMethod == "PUT" ? (200, savedData) : confirming(request) }
            do { _ = try await access.saveQuestions(family, out.id, [0]); XCTFail("an unconfirmed save must not read as confirmed") }
            catch {
                XCTAssertEqual((error as? URLError)?.code, .timedOut, "\(error)")
                XCTAssertEqual(explanationWriteFailure(error, "Couldn't save this question. Reread to check access."), UNCONFIRMED_WRITE_MESSAGE)
            }
            XCTAssertEqual(try cache.allIds(vault.scopeStamp()), [out.id])
        }
        ExplanationURLProtocol.respond = { request in request.httpMethod == "PUT" ? (200, savedData) : (404, Data("{\"detail\":\"source_not_found\"}".utf8)) }
        do { _ = try await access.saveQuestions(family, out.id, [0]); XCTFail("DossierMD's own answer must surface") }
        catch { XCTAssertEqual((error as? ApiError)?.status, 404) }
        XCTAssertTrue(try cache.allIds(vault.scopeStamp()).isEmpty, "DossierMD's own not-found still revokes")
    }
    /// DossierMD answers a repeated delete as done, so a 404 is a refusal: it surfaces and the saved copy
    /// stays, never "deleted". Twin: Android `a refused delete keeps the saved copy`.
    func testARefusedDeleteKeepsTheSavedCopy() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        let out = try fixture().cases[0].explanation, family = out.result!.sources[0].family_id
        vault.setActiveScope("user", family)
        let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(), out)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! }), vault)
        for (status, body) in [(404, #"{"detail":"source_not_found"}"#), (404, #"{"detail":"Not Found"}"#), (403, #"{"detail":"Forbidden"}"#)] {
            ExplanationURLProtocol.respond = { _ in (status, Data(body.utf8)) }
            do { try await access.delete(family, out.id); XCTFail("\(body) must surface") } catch { XCTAssertEqual((error as? ApiError)?.status, status) }
            XCTAssertEqual(try cache.allIds(vault.scopeStamp()), [out.id])
        }
        ExplanationURLProtocol.respond = { _ in (204, Data()) }
        try await access.delete(family, out.id)
        XCTAssertTrue(try cache.allIds(vault.scopeStamp()).isEmpty)
    }
    /// An answer that is not a denial (a rate limit, another 422) evicts nothing and says so plainly.
    /// Twin: Android `only a denial reads as unavailable`.
    func testOnlyADenialReadsAsUnavailable() {
        func failure(_ status: Int, _ detail: String) -> ApiError {
            .http(status: status, body: "{\"detail\":\"\(detail)\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        }
        for denied in [failure(401, "x"), failure(403, "x"), failure(404, "source_not_found"), failure(422, "excluded_from_processing")] {
            XCTAssertTrue(explanationDenied(denied))
            XCTAssertEqual(explanationReadFailure(denied, "Gone."), "Gone.")
        }
        for answered in [failure(429, "slow_down"), failure(422, "selection_required")] {
            XCTAssertFalse(explanationDenied(answered)); XCTAssertTrue(explanationAnswered(answered))
            XCTAssertEqual(explanationReadFailure(answered, "Gone."), "Couldn't load this. Try again.")
        }
        let unasked: [Error] = [failure(404, "Not Found"), failure(503, "down"), URLError(.notConnectedToInternet)]
        for error in unasked {
            XCTAssertFalse(explanationDenied(error)); XCTAssertFalse(explanationAnswered(error))
            XCTAssertEqual(explanationReadFailure(error, "Gone."), LoadState<Void>.timedOutMessage)
        }
    }
    /// A create is answered after the AI provider is, which can take 15 s: the session's 10 s
    /// inactivity timer ended it. Twin: Android anExplanationCreateAnsweredAfterFifteenSecondsSucceeds.
    func testACreateAnsweredAfterFifteenSecondsSucceeds() async throws {
        let item = try fixture().cases[0], out = item.explanation, source = out.result!.sources[0]
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        configuration.timeoutIntervalForRequest = 10
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        ExplanationURLProtocol.respond = { _ in Thread.sleep(forTimeInterval: 15); return (201, try ExplanationJSONCodec.encode(out)) }
        let created = try await api.createExplanation(source.family_id, ExplanationCreate(block_ids: [], mode: .auto, refresh: false, related_sources: [], source: source.source))
        XCTAssertEqual(created.id, out.id)
    }

    // MARK: the reader itself, hosted

    /// A poll or discovery DossierMD did not deny keeps the explanation on screen and says what went
    /// wrong; its own denial withdraws it. Both used to clear the reader on any failure. Twin: Android
    /// onlyADenialWithdrawsTheExplanationOnScreen.
    @MainActor func testOnlyADenialWithdrawsTheExplanationOnScreen() async throws {
        let server = try ReaderServer(fixture().cases[0].source_preview, fixture().cases[0].explanation)
        try await reader(server) { reader in
            try await reader.shows(server.statement)
            for path in ["read", "source"] {
                for (status, line) in [(503, LoadState<Void>.timedOutMessage), (429, "Couldn't load this. Try again.")] {
                    server.fail(path, status, "later")
                    RecordExplanationsRefresh.shared.bump()
                    try await reader.shows(line)
                    XCTAssertTrue(reader.has(server.statement), "\(path) \(status) withdrew the explanation")
                    server.fail(path, nil, "")
                    try await reader.press("Reread")
                    try await reader.settle("the retry") { !reader.has(line) }
                }
            }
            server.fail("read", 422, "excluded_from_processing")
            RecordExplanationsRefresh.shared.bump()
            try await reader.shows("This explanation is unavailable. Try again.")
            XCTAssertFalse(reader.has(server.statement))
        }
    }
    /// An Original opened while its explanation is being written stays open: each poll tick closed it.
    /// Twin: Android anOriginalOpenedWhileAnExplanationIsWrittenStaysOpenAcrossPollTicks.
    @MainActor func testAnOriginalOpenedWhileAnExplanationIsWrittenStaysOpenAcrossPollTicks() async throws {
        let server = try ReaderServer(fixture().cases[0].source_preview, fixture().cases[0].explanation)
        server.set(ExplanationOut(id: server.ready.id, reason: nil, result: nil, state: .queued))
        try await reader(server) { reader in
            try await reader.shows("Queued")
            try await reader.press("Show original")
            try await reader.settle("the Original") { reader.host.presentedViewController != nil }
            let before = server.count("read")
            try await reader.settle("two poll ticks", timeout: 20) { server.count("read") >= before + 2 }
            XCTAssertNotNil(reader.host.presentedViewController, "a poll tick closed the Original")
            // Its own check closes it once the record may no longer be read.
            server.fail("source", 404, "source_not_found")
            RecordExplanationsRefresh.shared.bump()
            try await reader.settle("the Original to close", timeout: 20) { reader.host.presentedViewController == nil }
        }
    }
    /// Explain after a failed explanation asks for a new one: without `refresh` the server answers with
    /// the same failed one. A first explanation is not a refresh. Twin: Android
    /// explainingAgainAfterAFailedExplanationAsksForANewOne and aFirstExplanationIsNotARefresh ↔ web.
    @MainActor func testExplainingAgainAfterAFailureAsksForANewExplanation() async throws {
        for failed in [true, false] {
            var preview = try fixture().cases[0].source_preview
            if !failed { preview.latest_result_id = nil }
            let server = try ReaderServer(preview, fixture().cases[0].explanation)
            server.set(ExplanationOut(id: server.ready.id, reason: .provider_unavailable, result: nil, state: .failed))
            try await reader(server) { reader in
                try await reader.settle("Explain") {
                    (!failed || server.count("read") > 0) && reader.button("Explain")?.accessibilityTraits.contains(.notEnabled) == false && !reader.has("Checking access…")
                }
                try await reader.press("Explain")
                try await reader.settle("the create") { server.createRefresh != nil }
                XCTAssertEqual(server.createRefresh, failed)
            }
        }
    }
    /// An eviction that overtakes a first discovery or a poll read makes it ask again. Each ended
    /// silently: an empty reader or a stopped poll. Twin: Android aDiscoveryOvertakenByAnEvictionAsksAgain
    /// and aPollOvertakenByAnEvictionAsksAgain.
    @MainActor func testADiscoveryAndAPollOvertakenByAnEvictionAskAgain() async throws {
        for path in ["source", "read"] {
            let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            defer { try? FileManager.default.removeItem(at: root) }
            let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
            let server = try ReaderServer(fixture().cases[0].source_preview, fixture().cases[0].explanation)
            vault.setActiveScope("user-1", server.source.family_id)
            let cache = RecordExplanationCache(vault)
            var other = server.ready; other.id = "another-explanation"
            try cache.put(vault.scopeStamp(), other)
            server.holdFirst(path)
            try await reader(server, vault: vault) { reader in
                try await reader.settle("the held \(path)") { server.count(path) == 1 }
                // Evicts an unrelated saved copy, which moves the fence without a notice.
                other.state = .failed; other.result = nil
                try cache.put(vault.scopeStamp(), other)
                server.release()
                try await reader.shows(server.statement)
            }
        }
    }
    /// A saved explanation opened offline that DossierMD did not refuse says it could not reach it, with
    /// a retry, and what is on screen stays. It said the copy was unavailable and dropped it. Twin:
    /// Android aSavedComparisonThatCouldNotBeOpenedOfflineOffersARetry.
    @MainActor func testASavedExplanationThatCouldNotBeOpenedOffersARetry() async throws {
        struct Vectors: Decodable { struct Row: Decodable { let sources: [SourceSnapshot]; let expected: RecordComparison }; let cases: [Row] }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_comparison_conformance_v1", withExtension: "json"))
        let row = try ExplanationJSONCodec.decode(Vectors.self, from: Data(contentsOf: url)).cases[0], source = row.sources[0]
        let base = try fixture().cases[0].explanation
        var normal = base; normal.result!.sources = [source]; normal.state = .basic; normal.result!.mode = .basic; normal.result!.statements = []; normal.result!.terms = []; normal.result!.comparison = nil
        var comparison = normal; comparison.id = "saved-comparison"; comparison.result!.sources = row.sources; comparison.result!.comparison = row.expected
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let vault = OfflineVault(baseDir: root, key: { SymmetricKey(data: Data(repeating: 7, count: 32)) })
        vault.setActiveScope("user-1", source.family_id)
        let cache = RecordExplanationCache(vault)
        try cache.put(vault.scopeStamp(), normal); try cache.put(vault.scopeStamp(), comparison)
        var preview = try fixture().cases[0].source_preview; preview.source = source
        let server = try ReaderServer(preview, normal)
        server.offline = true
        try await reader(server, vault: vault) { reader in
            try await reader.settle("the saved comparison") { reader.button("View saved comparison") != nil }
            server.fail("read", 404, "Not Found")
            try await reader.press("View saved comparison")
            // Offline, the same line can already be on screen; the retry appears only once this open failed.
            try await reader.settle("the retry") { reader.button("Try again") != nil }
            try await reader.shows(LoadState<Void>.timedOutMessage)
            XCTAssertNotNil(reader.button("View saved comparison"), "the saved copy was dropped")
            XCTAssertEqual(try cache.allIds(vault.scopeStamp()).count, 2)
            server.fail("read", nil, "")
            try await reader.press("Try again")
            try await reader.settle("the comparison to open") { !reader.has(LoadState<Void>.timedOutMessage) && reader.button("View saved comparison") == nil }
        }
    }

    /// Mounts the reader on `server` for `check`, and unmounts it.
    @MainActor private func reader(_ server: ReaderServer, vault: OfflineVault? = nil, _ check: (HostedReader) async throws -> Void) async throws {
        OfflineState.shared.markOnline()
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let urlSession = URLSession(configuration: configuration)
        ExplanationURLProtocol.respond = { try server.respond($0) }
        let tokens = TokenStore()
        let repo = DossierMDRepository(api: ApiService(tokens: tokens, session: urlSession, baseURL: { URL(string: "https://fixture.invalid/")! }), tokens: tokens, vault: vault)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user-1","email":"test@example.com","display_name":"Person","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: server.source.family_id, selfMemberId: nil, featureFlags: ["record_explanations": true, "documents": true, "labs": true], role: "owner", flagResolution: .resolved)
        let host = UIHostingController(rootView: AnyView(RecordExplanation(repo: repo, session: session, source: server.source.source)
            .environment(\.currentFeatureSession, { session }).environment(\.scenePhase, .active)))
        // Tall, so nothing the tests press is scrolled away.
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2400))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer {
            server.release(); host.presentedViewController?.dismiss(animated: false)
            window.rootViewController = nil; window.isHidden = true
            // Cancelled, not invalidated: a request the closing screen still starts on an invalidated session raises.
            urlSession.getAllTasks { $0.forEach { $0.cancel() } }
            OfflineState.shared.markOnline()
        }
        try await check(HostedReader(host: host))
    }
    func testOldStatusCannotEvictFreshAuthorizationOfSameId() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let out = try fixture().cases[0].explanation; let source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault)
        for denied in [false, true] {
            try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
            let started = expectation(description: "status started"); let gate = DispatchSemaphore(value: 0)
            ExplanationURLProtocol.respond = { request in
                if request.url!.path.hasSuffix("cache-status") {
                    started.fulfill(); _ = gate.wait(timeout: .now() + 30)
                    return denied ? (403, Data("denied".utf8)) : (200, try ExplanationJSONCodec.encode([CacheStatusOut(id: out.id, status: .discard)]))
                }
                if request.url!.path.contains("/sources/") { return (403, Data("denied".utf8)) }
                return (200, try ExplanationJSONCodec.encode(out))
            }
            let pending = Task { try await access.revalidate() }
            await fulfillment(of: [started], timeout: 30)
            do { _ = try await access.open(source.family_id, source.source); XCTFail("denial must surface") } catch { XCTAssertTrue(error is ApiError) }
            let fresh = try await access.read(source.family_id, out.id); XCTAssertFalse(fresh.isSaved)
            gate.signal()
            do { try await pending.value; XCTFail("old status must be cancelled") } catch { XCTAssertTrue(error is ExplanationFenceMoved) }
            ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
            let saved = try await access.read(source.family_id, out.id); XCTAssertTrue(saved.isSaved)
        }
    }
    func testCurrentStatusDenialReturnsDenialAndPreservesConcurrentAddition() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let out = try fixture().cases[0].explanation
        vault.setActiveScope("user", out.result!.sources[0].family_id)
        let cache = RecordExplanationCache(vault); let stamp = vault.scopeStamp()
        try cache.put(stamp, out)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        ExplanationURLProtocol.respond = { _ in
            var new = out; new.id = "new"; try cache.put(stamp, new)
            return (403, Data("denied".utf8))
        }
        do { try await RecordExplanationAccess(api, vault).revalidate(); XCTFail("status denial must surface") }
        catch { XCTAssertEqual((error as? ApiError)?.status, 403) }
        XCTAssertEqual(try cache.allIds(stamp), ["new"])
    }
    func testCanonicalOriginalActionRecoversAfterPreviewContentFailure() async throws {
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let repo = DossierMDRepository(api: api, tokens: TokenStore())
        let id = UUID().uuidString
        var stored = DocumentOut(id: id, member_id: "member", filename: "synthetic.txt", content_type: "text/plain", document_type: "note")
        stored.scan_status = "clean" // only a scanned file may be opened
        let document = stored
        let content = Data("Synthetic original content after recovery".utf8)
        ExplanationURLProtocol.respond = { request in
            if request.url!.path.hasSuffix("/content") { return (503, Data("unavailable".utf8)) }
            return (200, try ExplanationJSONCodec.encode(document))
        }
        let metadata = try await repo.api.document("family", id)
        XCTAssertEqual(metadata.id, id)
        do { _ = try await repo.api.documentContent("family", id); XCTFail("preview content should fail") }
        catch { XCTAssertEqual((error as? ApiError)?.status, 503) }
        ExplanationURLProtocol.respond = { request in
            XCTAssertTrue(request.url!.path.hasSuffix("/content"))
            return (200, content)
        }
        // Execute the existing action now composed below the preview; this must refetch bytes.
        let file = try await openDocument(repo: repo, familyId: "family", doc: metadata)
        XCTAssertEqual(try Data(contentsOf: file.url), content)
    }
    func testPausedReadAndRevalidationCannotCrossWipeGeneration() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let out = try fixture().cases[0].explanation
        let family = out.result!.sources[0].family_id
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault)
        for reconcile in [false, true] {
            vault.setActiveScope("user", family)
            try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
            let started = expectation(description: "request started")
            let gate = DispatchSemaphore(value: 0)
            ExplanationURLProtocol.respond = { _ in
                started.fulfill(); _ = gate.wait(timeout: .now() + 30)
                return (200, try ExplanationJSONCodec.encode(out))
            }
            if reconcile {
                ExplanationURLProtocol.respond = { _ in
                    started.fulfill(); _ = gate.wait(timeout: .now() + 30)
                    return (200, try ExplanationJSONCodec.encode([CacheStatusOut(id: out.id, status: .discard)]))
                }
            }
            let pending = Task { if reconcile { try await access.revalidate() } else { _ = try await access.read(family, out.id) } }
            await fulfillment(of: [started], timeout: 30)
            vault.wipeAll(); vault.setActiveScope("user", family)
            try RecordExplanationCache(vault).put(vault.scopeStamp(), out)
            gate.signal()
            do { try await pending.value; XCTFail("old generation must be cancelled") } catch { XCTAssertTrue(error is CancellationError) }
            XCTAssertEqual(try RecordExplanationCache(vault).allIds(vault.scopeStamp()), [out.id])
        }
    }
    func testDelayedReadCannotResurrectSourceIdOrStatusRevocation() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let out = try fixture().cases[0].explanation
        let source = out.result!.sources[0]
        vault.setActiveScope("user", source.family_id)
        let cache = RecordExplanationCache(vault)
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        let access = RecordExplanationAccess(api, vault)
        for cached in [false, true] {
            for denial in ["source", "id", "status"] {
                if cached { try cache.put(vault.scopeStamp(), out) }
                let started = expectation(description: "read started")
                let gate = DispatchSemaphore(value: 0)
                ExplanationURLProtocol.respond = { _ in
                    started.fulfill(); _ = gate.wait(timeout: .now() + 30)
                    return (200, try ExplanationJSONCodec.encode(out))
                }
                let pending = Task { try await access.read(source.family_id, out.id) }
                await fulfillment(of: [started], timeout: 30)
                // These are the exact atomic eviction operations the authoritative API paths use.
                if denial == "source" { try cache.removeSource(vault.scopeStamp(), source.source) }
                else if denial == "id" { try cache.removeIds(vault.scopeStamp(), [out.id]) }
                else { try cache.reconcile(vault.scopeStamp(), [out.id], [CacheStatusOut(id: out.id, status: .discard)]) }
                gate.signal()
                do { _ = try await pending.value; XCTFail("pre-revocation response must be cancelled") } catch { XCTAssertTrue(error is ExplanationFenceMoved) }
                XCTAssertTrue(try cache.allIds(vault.scopeStamp()).isEmpty)
                ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
                do { _ = try await access.read(source.family_id, out.id); XCTFail("revoked result must not return offline") } catch { XCTAssertTrue(error is URLError) }
            }
        }
        try cache.put(vault.scopeStamp(), out)
        let revision = try cache.revision(vault.scopeStamp())
        try cache.reconcile(vault.scopeStamp(), [out.id], [CacheStatusOut(id: out.id, status: .usable)])
        XCTAssertEqual(try cache.revision(vault.scopeStamp()), revision)
    }
    func testReconciliationBatchesEverySavedIdAndPreservesUnrelatedAddition() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        let original = try fixture().cases[0].explanation
        let family = original.result!.sources[0].family_id
        vault.setActiveScope("user", family)
        let cache = RecordExplanationCache(vault); let stamp = vault.scopeStamp()
        for index in 0..<205 { var item = original; item.id = "id-\(index)"; try cache.put(stamp, item) }
        let configuration = URLSessionConfiguration.ephemeral; configuration.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration: configuration); defer { session.invalidateAndCancel() }
        let api = ApiService(tokens: TokenStore(), session: session, baseURL: { URL(string: "https://fixture.invalid/")! })
        var sizes: [Int] = []
        ExplanationURLProtocol.respond = { request in
            let ids = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)!.queryItems!.compactMap(\.value)
            sizes.append(ids.count)
            var added = original; added.id = "new"; try cache.put(stamp, added)
            return (200, try ExplanationJSONCodec.encode(ids.map { CacheStatusOut(id: $0, status: .discard) }))
        }
        try await RecordExplanationAccess(api, vault).revalidate()
        XCTAssertEqual(sizes, [100, 100, 5])
        XCTAssertEqual(try cache.allIds(stamp), ["new"])
    }

    func testGuidedComparisonVectorsAndLosslessCanonicalCacheRoundTrip() throws {
        struct Vectors: Decodable { struct Row: Decodable { let name: String; let sources: [SourceSnapshot]; let expected: RecordComparison }; let cases: [Row] }
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_comparison_conformance_v1", withExtension: "json"))
        let vectors = try ExplanationJSONCodec.decode(Vectors.self, from: Data(contentsOf: url))
        XCTAssertEqual(vectors.cases.count, 16)
        for row in vectors.cases {
            XCTAssertTrue(recordComparisonMatches(row.sources,row.expected), row.name)
            var forged = row.expected; forged.items[0].label = "Forged"
            XCTAssertFalse(recordComparisonMatches(row.sources,forged), row.name)
        }
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: root) }
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: root, key: { key })
        var out = try fixture().cases[0].explanation
        let member = out.result!.sources[0].member_id, family = out.result!.sources[0].family_id
        out.result!.sources[0].canonical["details"] = try strictExplanationJSON(#"{"\u00e9":1,"e\u0301":2}"#)
        out.result!.statements = [ExplanationStatement(evidence_ids:[out.result!.sources[0].blocks[0].id],section:.questions,text:"Ask about the recorded plan?")]
        out.result!.saved_question_indices = [0]
        vault.setActiveScope("user",family)
        try RecordExplanationCache(vault).put(vault.scopeStamp(),out)
        let cold = OfflineVault(baseDir: root,key:{ key }); cold.setActiveScope("user",family)
        let restored = try XCTUnwrap(RecordExplanationCache(cold).questions(cold.scopeStamp(),member).first?.out)
        XCTAssertEqual(restored.result?.saved_question_indices,[0])
        let object = try XCTUnwrap(restored.result?.sources[0].canonical["details"]?.objectValue)
        XCTAssertEqual(object.count,2); XCTAssertEqual(object["é"],.number("1")); XCTAssertEqual(object["e\u{301}"],.number("2"))
        let files = FileManager.default.enumerator(at:root,includingPropertiesForKeys:nil)!.allObjects.compactMap { $0 as? URL }.filter { !$0.hasDirectoryPath }
        for file in files { XCTAssertFalse(String(decoding:try Data(contentsOf:file),as:UTF8.self).contains("Ask about the recorded plan?")) }
    }
    func testGuidedSaveUsesConfirmedGetAndNullWithdrawsRetainedArtifact() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:root) }
        let vault = OfflineVault(baseDir:root,key:{ SymmetricKey(data:Data(repeating:7,count:32)) })
        var out = try fixture().cases[0].explanation
        let family = out.result!.sources[0].family_id
        out.result!.statements = [ExplanationStatement(evidence_ids:[out.result!.sources[0].blocks[0].id],section:.questions,text:"Question?")]
        vault.setActiveScope("user",family)
        let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration:config); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens:TokenStore(),session:session,baseURL:{ URL(string:"https://fixture.invalid/")! }),vault)
        var methods: [String] = []
        var confirmed = out; confirmed.result!.saved_question_indices = [0]
        ExplanationURLProtocol.respond = { request in
            methods.append(request.httpMethod!)
            return (200,try ExplanationJSONCodec.encode(request.httpMethod == "PUT" ? out : confirmed))
        }
        let read = try await access.saveQuestions(family,out.id,[0])
        XCTAssertEqual(methods,["PUT","GET"]); XCTAssertEqual(read.out.result?.saved_question_indices,[0])
        XCTAssertEqual(try RecordExplanationCache(vault).get(vault.scopeStamp(),out.id)?.out.result?.saved_question_indices,[0])
        var withdrawn = out; withdrawn.result = nil; withdrawn.state = .failed
        methods = []
        ExplanationURLProtocol.respond = { request in methods.append(request.httpMethod!); return (200,try ExplanationJSONCodec.encode(withdrawn)) }
        let denied = try await access.saveQuestions(family,out.id,[])
        XCTAssertNil(denied.out.result); XCTAssertEqual(methods,["PUT"])
        XCTAssertNil(try RecordExplanationCache(vault).get(vault.scopeStamp(),out.id))
    }
    func testGuidedSavedListEmptyCursorAndWrongPersonResponse() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:root) }
        let vault = OfflineVault(baseDir:root,key:{ SymmetricKey(data:Data(repeating:7,count:32)) })
        var out = try fixture().cases[0].explanation
        let family = out.result!.sources[0].family_id, member = out.result!.sources[0].member_id
        out.result!.statements = [ExplanationStatement(evidence_ids:[out.result!.sources[0].blocks[0].id],section:.questions,text:"Question?")]; out.result!.saved_question_indices = [0]
        vault.setActiveScope("user",family)
        let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration:config); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens:TokenStore(),session:session,baseURL:{ URL(string:"https://fixture.invalid/")! }),vault)
        var queries: [[String:String]] = []
        ExplanationURLProtocol.respond = { request in
            let query = Dictionary(uniqueKeysWithValues: URLComponents(url:request.url!,resolvingAgainstBaseURL:false)!.queryItems!.map { ($0.name,$0.value!) }); queries.append(query)
            let page = query["cursor"] == nil ? SavedQuestionsPage(items:[],next_cursor:"opaque/+?=") : SavedQuestionsPage(items:[out],next_cursor:nil)
            return (200,try ExplanationJSONCodec.encode(page))
        }
        let first = try await access.savedQuestions(family,member)
        XCTAssertTrue(first.items.isEmpty); XCTAssertNotNil(first.next_cursor)
        let second = try await access.savedQuestions(family,member,first.next_cursor)
        XCTAssertEqual(second.items.map(\.id),[out.id]); XCTAssertEqual(queries.last?["cursor"],"opaque/+?="); XCTAssertEqual(queries.last?["member_id"],member)
        out.result!.sources[0].member_id = "wrong-person"
        ExplanationURLProtocol.respond = { _ in (200,try ExplanationJSONCodec.encode(SavedQuestionsPage(items:[out],next_cursor:nil))) }
        do { _ = try await access.savedQuestions(family,member); XCTFail("wrong-person page accepted") } catch { XCTAssertTrue(error is ExplanationJSONError) }
        XCTAssertEqual(try access.savedQuestionsOffline(family,member).first?.out.result?.sources.first?.member_id,member)
    }
    func testGuidedDelayedSaveCannotResurrectRevokedEntry() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:root) }
        let vault = OfflineVault(baseDir:root,key:{ SymmetricKey(data:Data(repeating:7,count:32)) })
        var out = try fixture().cases[0].explanation
        let family = out.result!.sources[0].family_id
        out.result!.statements = [ExplanationStatement(evidence_ids:[out.result!.sources[0].blocks[0].id],section:.questions,text:"Question?")]; out.result!.saved_question_indices = [0]
        vault.setActiveScope("user",family); let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(),out)
        let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration:config); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens:TokenStore(),session:session,baseURL:{ URL(string:"https://fixture.invalid/")! }),vault)
        let started = expectation(description:"PUT started"), gate = DispatchSemaphore(value:0)
        ExplanationURLProtocol.respond = { _ in started.fulfill(); _ = gate.wait(timeout:.now()+30); return (200,try ExplanationJSONCodec.encode(out)) }
        let pending = Task { try await access.saveQuestions(family,out.id,[0]) }
        await fulfillment(of:[started],timeout:30)
        try cache.removeIds(vault.scopeStamp(),[out.id]); gate.signal()
        do { _ = try await pending.value; XCTFail("revoked save completed") } catch { XCTAssertTrue(error is ExplanationFenceMoved) }
        XCTAssertNil(try cache.get(vault.scopeStamp(),out.id))
    }

    func testGuidedComparisonOnlyColdDiscoveryStillHonorsReachableDenial() async throws {
        struct Vectors: Decodable { struct Row: Decodable { let sources: [SourceSnapshot]; let expected: RecordComparison }; let cases: [Row] }
        let url = try XCTUnwrap(Bundle(for:Self.self).url(forResource:"record_comparison_conformance_v1",withExtension:"json"))
        let row = try ExplanationJSONCodec.decode(Vectors.self,from:Data(contentsOf:url)).cases[0]
        var out = try fixture().cases[0].explanation
        out.state = .basic; out.result!.mode = .basic; out.result!.statements = []; out.result!.terms = []; out.result!.sources = row.sources; out.result!.comparison = row.expected
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at:root) }
        let key = SymmetricKey(data:Data(repeating:7,count:32)), family = row.sources[0].family_id
        let vault = OfflineVault(baseDir:root,key:{ key }); vault.setActiveScope("user",family)
        let cache = RecordExplanationCache(vault); try cache.put(vault.scopeStamp(),out)
        XCTAssertNil(try cache.primary(vault.scopeStamp(),row.sources[0].source))
        let config = URLSessionConfiguration.ephemeral; config.protocolClasses = [ExplanationURLProtocol.self]
        let session = URLSession(configuration:config); defer { session.invalidateAndCancel() }
        let access = RecordExplanationAccess(ApiService(tokens:TokenStore(),session:session,baseURL:{ URL(string:"https://fixture.invalid/")! }),vault, attemptBudget: ANSWERED_BUDGET)
        ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let opening = try await access.open(family,row.sources[0].source)
        XCTAssertNil(opening.saved); XCTAssertEqual(opening.comparison?.out.id,out.id); XCTAssertEqual(opening.comparison?.isSaved,true)
        ExplanationURLProtocol.respond = { request in
            if request.url!.path.contains("/sources/") { throw URLError(.notConnectedToInternet) }
            return (403,Data("denied".utf8))
        }
        do { _ = try await access.open(family,row.sources[0].source); XCTFail("reachable denial cannot authorize comparison fallback") } catch { XCTAssertEqual((error as? ApiError)?.status,403) }
        XCTAssertNil(try cache.comparison(vault.scopeStamp(),row.sources[0].source))
        // Both flavors can coexist. Reader selection must authorize the comparison itself,
        // even when ordinary discovery fell back and the device still reports offline.
        var normal = out; normal.id = "ordinary-cache"; normal.result!.comparison = nil; normal.result!.sources = [row.sources[0]]
        for outcome in ["transport", "denied", "withdrawn"] {
            try cache.put(vault.scopeStamp(),normal); try cache.put(vault.scopeStamp(),out)
            ExplanationURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
            let mixed = try await access.open(family,row.sources[0].source)
            XCTAssertEqual(mixed.saved?.out.id,normal.id); XCTAssertNil(mixed.comparison)
            let candidate = try XCTUnwrap(access.savedComparison(family,row.sources[0].source))
            var selectedId: String?
            var withdrawn = out; withdrawn.result = nil
            ExplanationURLProtocol.respond = { request in
                selectedId = request.url!.lastPathComponent
                if outcome == "transport" { throw URLError(.notConnectedToInternet) }
                return outcome == "denied" ? (403,Data("denied".utf8)) : (200,try ExplanationJSONCodec.encode(withdrawn))
            }
            do {
                let selected = try await selectCachedExplanation(family,candidate,row.sources[0].source,row.sources[0].member_id,read:access.read)
                XCTAssertNotEqual(outcome,"denied")
                XCTAssertEqual(selected.isSaved,outcome == "transport")
                XCTAssertEqual(selected.out.result == nil,outcome == "withdrawn")
            } catch { XCTAssertEqual(outcome,"denied"); XCTAssertEqual((error as? ApiError)?.status,403) }
            XCTAssertEqual(selectedId,out.id)
            XCTAssertEqual(try cache.comparison(vault.scopeStamp(),row.sources[0].source) == nil,outcome != "transport")
        }
    }
    func testGuidedStrictSavedTokensAndUnicodeRoundTrip() throws {
        var out = try fixture().cases[0].explanation
        out.result!.statements = [ExplanationStatement(evidence_ids:[out.result!.sources[0].blocks[0].id],section:.questions,text:"Question?")]; out.result!.saved_question_indices = [0]
        let wire = String(decoding:try ExplanationJSONCodec.encode(out),as:UTF8.self)
        for token in ["0.0","0e0","-0","true","null","\"0\""] {
            let forged = wire.replacingOccurrences(of:"\"saved_question_indices\":[0]",with:"\"saved_question_indices\":[\(token)]")
            XCTAssertThrowsError(try ExplanationJSONCodec.decode(ExplanationOut.self,from:Data(forged.utf8)),token)
        }
        for raw in ["[1,]",#"{"x":1,}"#,#"{"x":1}{}"#,#"{/*c*/"x":1}"#,#"{"x":1e999}"#] { XCTAssertThrowsError(try strictExplanationJSON(raw)) }
        XCTAssertFalse(typedExplanationEqual(.string("é"),.string("e\u{301}")))
        XCTAssertFalse(typedExplanationEqual(.object(["é":.number("1")]),.object(["e\u{301}":.number("1")])))
        XCTAssertEqual(explanationValue(nil),"Not recorded"); XCTAssertEqual(explanationValue(.bool(false)),"No"); XCTAssertEqual(explanationValue(.number("0")),"0")
        for token in ["9007199254740993","1.0000000000000001"] { XCTAssertEqual(explanationValue(.number(token)),token) }
    }

}


/// Counts calls from any thread.
private final class Asks: @unchecked Sendable {
    private let lock = NSLock(); private var value = 0
    var count: Int { lock.withLock { value } }
    func next() -> Int { lock.withLock { value += 1; return value } }
}

/// The reader on screen, read through its accessibility tree.
@MainActor private struct HostedReader {
    let host: UIViewController
    func has(_ text: String) -> Bool { AccessibilityTree.labels(host.view).contains { $0.contains(text) } }
    func button(_ label: String) -> NSObject? { AccessibilityTree.button(host.view, label) }
    func settle(_ what: String, timeout: TimeInterval = 30, _ condition: () -> Bool) async throws {
        let deadline = Date().addingTimeInterval(timeout)
        while !condition() {
            guard Date() < deadline else {
                XCTFail("\(what) did not settle: \(AccessibilityTree.labels(host.view))")
                throw CancellationError()
            }
            try await Task.sleep(nanoseconds: 50_000_000)
        }
    }
    func shows(_ text: String) async throws { try await settle(text) { has(text) && !has("Checking access…") } }
    func press(_ label: String) async throws {
        try await settle(label) { button(label)?.accessibilityTraits.contains(.notEnabled) == false && !has("Checking access…") }
        let target = try XCTUnwrap(button(label))
        if let control = target as? UIControl { control.sendActions(for: .touchUpInside) } else { XCTAssertTrue(target.accessibilityActivate(), label) }
    }
}

/// DossierMD's explanation routes for one record, answering from memory.
private final class ReaderServer: @unchecked Sendable {
    let source: SourceSnapshot, ready: ExplanationOut
    private let preview: SourcePreviewOut
    private let lock = NSLock()
    private var shown: ExplanationOut
    private var failures: [String: (Int, String)] = [:], counts: [String: Int] = [:]
    private var held: String?, refresh: Bool?, isOffline = false
    private let gate = DispatchSemaphore(value: 0)
    init(_ preview: SourcePreviewOut, _ ready: ExplanationOut) throws {
        self.preview = preview; self.ready = ready; shown = ready; source = try XCTUnwrap(preview.source)
    }
    var statement: String { ready.result!.statements[0].text }
    var createRefresh: Bool? { lock.withLock { refresh } }
    /// Every route fails to connect, except one that `fail` answers for.
    var offline: Bool { get { lock.withLock { isOffline } } set { lock.withLock { isOffline = newValue } } }
    func set(_ out: ExplanationOut) { lock.withLock { shown = out } }
    func count(_ path: String) -> Int { lock.withLock { counts[path] ?? 0 } }
    /// `path` is "source" or "read"; a nil status lets it answer again.
    func fail(_ path: String, _ status: Int?, _ detail: String) { lock.withLock { failures[path] = status.map { ($0, detail) } } }
    func holdFirst(_ path: String) { lock.withLock { held = path } }
    func release() { gate.signal() }
    func respond(_ request: URLRequest) throws -> (Int, Data) {
        let path = request.url!.path
        let name = path.contains("/record-explanations/sources/") ? "source" : path.hasSuffix("/capability") ? "capability"
            : path.hasSuffix("/record-explanations") ? "create" : path.contains("/record-explanations/") ? "read" : "other"
        let (hold, failure, out, down) = lock.withLock { () -> (Bool, (Int, String)?, ExplanationOut, Bool) in
            counts[name, default: 0] += 1
            let hold = held == name; if hold { held = nil }
            return (hold, failures[name], shown, isOffline)
        }
        if hold { _ = gate.wait(timeout: .now() + 30) }
        if let failure { return (failure.0, Data("{\"detail\":\"\(failure.1)\"}".utf8)) }
        if down { throw URLError(.notConnectedToInternet) }
        switch name {
        case "source": return (200, try ExplanationJSONCodec.encode(preview))
        case "read": return (200, try ExplanationJSONCodec.encode(out))
        case "capability": return (200, Data(#"{"available":true,"max_block_ids":32,"max_characters":32000,"max_related_sources":4}"#.utf8))
        case "create":
            let sent = request.body.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            lock.withLock { refresh = sent?["refresh"] as? Bool }
            return (201, try ExplanationJSONCodec.encode(ready))
        default: return (200, Data("[]".utf8))
        }
    }
}
private extension URLRequest {
    /// URLSession hands a protocol the body as a stream.
    var body: Data? {
        if let httpBody { return httpBody }
        guard let stream = httpBodyStream else { return nil }
        stream.open(); defer { stream.close() }
        var data = Data(), buffer = [UInt8](repeating: 0, count: 4096)
        while case let read = stream.read(&buffer, maxLength: buffer.count), read > 0 { data.append(contentsOf: buffer[0..<read]) }
        return data
    }
}

/// Fixture-only transport. Every URL is intercepted; no account or live backend is contacted.
private final class ExplanationURLProtocol: URLProtocol {
    static var respond: ((URLRequest) throws -> (Int, Data))?
    /// DossierMD answers JSON; nil or HTML is a captive portal or proxy in front of it.
    static var contentType: String? = "application/json"
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let handler = Self.respond, type = Self.contentType
        DispatchQueue.global().async { self.deliver(handler, type) }
    }
    private func deliver(_ handler: ((URLRequest) throws -> (Int, Data))?, _ type: String?) {
        do {
            guard let respond = handler else { throw URLError(.unsupportedURL) }
            let (status, data) = try respond(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: type.map { ["Content-Type": $0] } ?? [:])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: data)
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }
    override func stopLoading() {}
}
