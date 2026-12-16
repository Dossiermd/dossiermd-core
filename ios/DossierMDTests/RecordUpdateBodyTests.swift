import Foundation
import XCTest
@testable import DossierMD

final class RecordUpdateBodyTests: XCTestCase {
    func testRenamedUncodedRecordSendsExplicitCodingNullsOnly() throws {
        let record = RecordCreate(member_id: "member", record_type: "condition", title: "New term")
        let encoded = try JSONEncoder().encode(RecordUpdateBody(record: record))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertTrue(json["code"] is NSNull)
        XCTAssertTrue(json["code_system"] is NSNull)
        XCTAssertTrue(json["code_display"] is NSNull)
        XCTAssertNil(json["body"])
        XCTAssertNil(json["details"])
    }

    func testUnchangedCodeAndUnknownMetadataSurviveEncoding() throws {
        var record = RecordCreate(member_id: "member", record_type: "condition", title: "Hypertension")
        record.code_system = "icd10"
        record.code = "I10"
        record.code_display = "Essential hypertension"
        record.details = ["imported_evidence": "Original coded source"]
        let encoded = try JSONEncoder().encode(RecordUpdateBody(record: record))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertEqual(json["code"] as? String, "I10")
        XCTAssertEqual((json["details"] as? [String: String])?["imported_evidence"], "Original coded source")
    }
    func testConditionResolutionSurvivesEditorAndUpdateEncoding() throws {
        var record = RecordCreate(member_id: "member", record_type: "condition", title: "Resolved condition")
        record.ended_on = recordEditorEndDate(type: "condition", ongoing: false, endedOn: "2025-06-01")
        let encoded = try JSONEncoder().encode(RecordUpdateBody(record: record))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        XCTAssertEqual(json["ended_on"] as? String, "2025-06-01")
        record.ended_on = nil
        let reopened = try JSONEncoder().encode(RecordUpdateBody(record: record))
        let reopenedJSON = try XCTUnwrap(JSONSerialization.jsonObject(with: reopened) as? [String: Any])
        XCTAssertTrue(reopenedJSON["ended_on"] is NSNull)
        XCTAssertNil(recordEditorEndDate(type: "condition", ongoing: true, endedOn: "2025-06-01"))
        XCTAssertNil(recordEditorEndDate(type: "condition", ongoing: false, endedOn: ""))
        XCTAssertEqual(recordEditorEndDate(type: "medication", ongoing: false, endedOn: "2025-06-01"), "2025-06-01")
        XCTAssertNil(recordEditorEndDate(type: "allergy", ongoing: false, endedOn: "2025-06-01"))
    }


    // --- Explicit dates and the coding decision ---
    func testYearUpdateEncodesNullDay() throws {
        var record = RecordCreate(member_id: "member-1", record_type: "condition", title: "Synthetic")
        record.date_precision = "year"
        record.occurred_year = 2015
        let bytes = try JSONEncoder().encode(RecordUpdateBody(record: record))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        XCTAssertEqual(body["date_precision"] as? String, "year")
        XCTAssertEqual(body["occurred_year"] as? Int, 2015)
        XCTAssertTrue(body["occurred_on"] is NSNull)
    }

    func testDayClearsTheYearAndUnknownClearsBoth() throws {
        let base = RecordCreate(member_id: "m", record_type: "condition", title: "x")
        let day = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record:
            base.withDates(recordDates(RecordFormState(precision: "day", occurredOn: "2020-04-03", occurredYear: "2015")))))) as? [String: Any])
        XCTAssertEqual(day["occurred_on"] as? String, "2020-04-03")
        XCTAssertTrue(day["occurred_year"] is NSNull)
        let unknown = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record:
            base.withDates(recordDates(RecordFormState(precision: "unknown", occurredOn: "2020-04-03", occurredYear: "2015", approximate: true)))))) as? [String: Any])
        XCTAssertEqual(unknown["date_precision"] as? String, "unknown")
        XCTAssertTrue(unknown["occurred_on"] is NSNull)
        XCTAssertTrue(unknown["occurred_year"] is NSNull)
        XCTAssertEqual(unknown["occurred_on_approximate"] as? Bool, false)
    }

    func testCodingPreserveReplaceClear() throws {
        var coded = RecordCreate(member_id: "m", record_type: "condition", title: "Type 2 diabetes")
        coded.code_system = "icd10"; coded.code = "E11"; coded.code_display = "Type 2 diabetes"
        func json(_ coding: RecordCoding?) throws -> [String: Any] {
            try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record: coded, coding: coding))) as? [String: Any])
        }
        for key in ["code_system", "code", "code_display"] { XCTAssertNil(try json(.preserve)[key]) }
        for key in ["code_system", "code", "code_display"] { XCTAssertTrue(try json(.clear)[key] is NSNull) }
        XCTAssertEqual(try json(.replace)["code"] as? String, "E11")
        XCTAssertEqual(try json(nil)["code"] as? String, "E11", "no decision: a coded body replaces, as before")
        XCTAssertThrowsError(try JSONEncoder().encode(RecordUpdateBody(record: coded, coding: .choiceRequired)))
        // The record's own decision is what ApiService.updateRecord sends.
        coded.coding = .preserve
        XCTAssertNil(try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(RecordUpdateBody(record: coded))) as? [String: Any])["code"])
    }

    func testRenameStateAndOldPayloadsDecode() throws {
        XCTAssertEqual(codingAfterTitleEdit(.preserve, hasCode: true, original: "Type 2 diabetes", edited: "Diabetes"), .choiceRequired)
        let old = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r","member_id":"m","record_type":"condition","title":"x","occurred_on":"2015-01-01"}"#.utf8))
        XCTAssertNil(old.date_precision)
        XCTAssertEqual(recordDateGroup(old), .day("2015-01-01"))
        let year = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r","member_id":"m","record_type":"condition","title":"x","date_precision":"year","occurred_year":2015}"#.utf8))
        let reread = try JSONDecoder().decode(RecordOut.self, from: JSONEncoder().encode(year))
        XCTAssertEqual(reread.occurred_year, 2015)
        XCTAssertEqual(reread.date_precision, "year")
        let risk = try JSONDecoder().decode(HereditaryRiskItem.self, from: Data(#"{"title":"x","relative_id":"r"}"#.utf8))
        XCTAssertNil(risk.date_precision)
    }
}
