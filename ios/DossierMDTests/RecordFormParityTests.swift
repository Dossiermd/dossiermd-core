import Foundation
import XCTest
@testable import DossierMD

/// The wizard, the Add-record sheet and the edit sheet share ONE date model and body
/// builder (UI/Records.swift), and the edit PATCH that reaches ApiService carries every date key
/// and the coding decision explicitly. Captured through the real `ApiService.updateRecord` with the
/// shared `AuthStubURLProtocol` (ApiServiceAuthTests).
final class RecordFormParityTests: XCTestCase {
    private let tokens = TokenStore(apiBase: { "http://localhost/" })
    private var api: ApiService!

    override func setUp() {
        AuthStubURLProtocol.reset()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        api = ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }
    override func tearDown() { tokens.clear(); AuthStubURLProtocol.reset() }

    private func body(_ request: URLRequest) throws -> [String: Any] {
        var data = request.httpBody
        if data == nil, let stream = request.httpBodyStream {
            stream.open(); defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096); var out = Data()
            while stream.hasBytesAvailable { let n = stream.read(&buffer, maxLength: buffer.count); if n <= 0 { break }; out.append(buffer, count: n) }
            data = out
        }
        return try XCTUnwrap(JSONSerialization.jsonObject(with: try XCTUnwrap(data)) as? [String: Any])
    }

    func testAnEmptyDateFieldNeverOpensPastItsLimit() throws {
        // The phone is already on the 28th while the account is still on the 27th.
        let now = try XCTUnwrap(Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 28, hour: 9)))
        XCTAssertEqual(isoDate(datePickerStart("", max: "2026-12-27", now: now), in: .current), "2026-12-27")
        XCTAssertEqual(isoDate(datePickerStart("", max: "2026-12-29", now: now), in: .current), "2026-12-28")
        XCTAssertEqual(isoDate(datePickerStart("", max: nil, now: now), in: .current), "2026-12-28")
        XCTAssertEqual(isoDate(datePickerStart("2026-12-01", max: "2026-12-27", now: now), in: .current), "2026-12-01")
    }

    func testNoSurfaceDefaultsANewRecordToToday() throws {
        XCTAssertEqual(recordFormState(nil).precision, "unknown")
        let screens = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let dialogs = try String(contentsOf: screens.appendingPathComponent("WriteDialogs.swift"), encoding: .utf8)
        XCTAssertFalse(dialogs.contains("existing == nil ? today() : \"\""), "the Add-record sheet seeds today")
        XCTAssertTrue(dialogs.contains("RecordDateFields("), "the record form lost the canonical date fields")
    }

    // A coded family_history (intake stores codes) keeps its code on a date edit,
    // and a rename asks for a deliberate choice whose free-text answer clears it.
    func testCodedUncodableTypeKeepsItsCodeUntilARenameChoosesFreeText() throws {
        let original = "Family history of asthma"
        XCTAssertFalse(isCodeableRecordType("family_history"))
        var record = RecordCreate(member_id: "m", record_type: "family_history", title: original)
            .withDates(recordDates(RecordFormState(precision: "year", occurredYear: "2010")))
        record.code_system = "snomed"; record.code = "160377001"; record.code_display = original
        record.coding = effectiveRecordCoding(.preserve, conceptSelected: false, hasCode: true, original: original, edited: original)
        XCTAssertEqual(record.coding, .preserve)
        let kept = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record: record))) as? [String: Any])
        for key in ["code_system", "code", "code_display"] { XCTAssertNil(kept[key], "date edit keeps \(key) by omitting it") }
        let renamed = codingAfterTitleEdit(.preserve, hasCode: true, original: original, edited: "Family history of eczema")
        XCTAssertEqual(effectiveRecordCoding(renamed, conceptSelected: false, hasCode: true, original: original, edited: "Family history of eczema"), .choiceRequired)
        record.coding = .clear
        let cleared = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record: record))) as? [String: Any])
        for key in ["code_system", "code", "code_display"] { XCTAssertTrue(cleared[key] is NSNull) }
    }

    /// An edit never offers a type change; only a create shows the type chips,
    /// and an uncodable type's choice offers no code picker.
    func testEditKeepsTheTypeAndUncodableChoiceOffersOnlyFreeText() throws {
        let dialogs = try String(contentsOf: URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/WriteDialogs.swift"), encoding: .utf8)
        XCTAssertTrue(dialogs.contains("if existing == nil && allowedTypes.count > 1 {"), "an edit offers a record-type change")
        XCTAssertTrue(dialogs.contains("onChooseCode: canCode ?"), "an uncodable type offers a code picker it does not have")
        XCTAssertTrue(dialogs.contains("isCodeableRecordType(type)"), "the dialog decides codeability on its own")
        XCTAssertFalse(dialogs.contains("|| !canCode { return coding == .choiceRequired"), "an uncodable edit silently clears the code again")
    }

    func testYearEditReachesTheWireWithExplicitNulls() async throws {
        AuthStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json",
            body: #"{"id":"r","member_id":"m","record_type":"condition","title":"Asthma","date_precision":"year","occurred_year":2015}"#) }
        var record = RecordCreate(member_id: "m", record_type: "condition", title: "Asthma")
            .withDates(recordDates(RecordFormState(precision: "year", occurredOn: "2020-04-03", occurredYear: "2015", approximate: false, endedOn: "")))
        record.code_system = "icd10"; record.code = "J45"; record.code_display = "Asthma"
        record.coding = .preserve
        let saved = try await api.updateRecord("family-1", "r", record)
        XCTAssertEqual(saved.occurred_year, 2015)
        let sent = try XCTUnwrap(AuthStubURLProtocol.requests.last { $0.httpMethod == "PATCH" })
        let json = try body(sent)
        XCTAssertEqual(json["date_precision"] as? String, "year")
        XCTAssertEqual(json["occurred_year"] as? Int, 2015)
        XCTAssertTrue(json["occurred_on"] is NSNull)
        XCTAssertTrue(json["ended_on"] is NSNull)
        XCTAssertNil(json["code"], "preserve keeps the saved code by omitting the triad")
        XCTAssertNil(json["coding"], "the coding decision is client-only")
    }

    func testCreateBodyNeverCarriesTheCodingDecision() throws {
        var record = RecordCreate(member_id: "m", record_type: "condition", title: "Asthma").withDates(recordDates(RecordFormState()))
        record.coding = .clear
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(record)) as? [String: Any])
        XCTAssertNil(json["coding"])
        XCTAssertEqual(json["date_precision"] as? String, "unknown")
    }
}
