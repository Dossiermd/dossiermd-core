import Foundation
import XCTest
@testable import DossierMD

/// Onset twins: same vectors as web `recordOnset.test.ts` and Android `RecordOnsetTest.kt`.
final class RecordOnsetTests: XCTestCase {
    func testOnsetLabelsAndPossessiveCopy() {
        XCTAssertEqual(onsetAgeLabel(42, "years"), "Onset at age 42")
        XCTAssertEqual(onsetAgeLabel(42, "approximate"), "Onset around age 42")
        XCTAssertEqual(onsetAgeLabel(nil, "unknown"), "Onset age unknown")
        XCTAssertEqual(relationshipPreview("Tom", "Father", "Alex", true), "Tom will be added as your father")
        XCTAssertEqual(relationshipPreview("Tom", "Father", "Alex", false), "Tom will be added as Alex's father")
    }

    func testBoundsAndMalformedInputNeverInventAnAge() {
        XCTAssertEqual(onsetAgeLabel(nil, nil), "Onset age unknown")
        XCTAssertEqual(onsetAgeLabel(0, "years"), "Onset at age 0")
        XCTAssertEqual(onsetAgeLabel(130, "years"), "Onset at age 130")
        XCTAssertEqual(onsetAgeLabel(131, "years"), "Onset age unknown")
        XCTAssertEqual(onsetAgeLabel(-1, "approximate"), "Onset age unknown")
        XCTAssertEqual(onsetAgeLabel(42, "unknown"), "Onset age unknown")
        XCTAssertEqual(onsetAgeLabel(42, nil), "Onset age unknown")
        XCTAssertEqual(onsetAgeLabel(42, "decades"), "Onset age unknown")
    }

    func testFormCopyIsTheFrozenContract() {
        XCTAssertEqual("Age at onset", OnsetCopy.field)
        XCTAssertEqual(["Exact age", "Approximate age", "I don't know"], ONSET_PRECISIONS.map { $0.1 })
        XCTAssertEqual(["years", "approximate", "unknown"], ONSET_PRECISIONS.map { $0.0 })
        XCTAssertEqual("Relevant to blood relatives", OnsetCopy.hereditary)
        XCTAssertEqual("This can help blood relatives understand their family history. Keep private still controls whether it can be shared.", OnsetCopy.hereditaryExplanation)
        XCTAssertEqual("Enter an age from 0 to 130, or choose unknown.", OnsetCopy.invalid)
        XCTAssertEqual("Relative saved. The condition wasn't saved. Try again.", FamilyHistoryCopy.conditionFailed)
    }

    func testFormStateValidatesWholeAsciiYears() {
        XCTAssertNil(onsetError(OnsetFormState(precision: "unknown", age: "abc")))
        XCTAssertNil(onsetError(OnsetFormState(precision: "years", age: "0")))
        XCTAssertNil(onsetError(OnsetFormState(precision: "years", age: "130")))
        for bad in ["", "131", "-1", "4.5", " 42", "+42", "٤٢"] {
            XCTAssertEqual(OnsetCopy.invalid, onsetError(OnsetFormState(precision: "years", age: bad)), bad)
        }
        XCTAssertEqual(42, onsetFields(OnsetFormState(precision: "years", age: "42")).years)
        XCTAssertNil(onsetFields(OnsetFormState(precision: "unknown", age: "42")).years)
    }

    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }
    private func object(_ value: some Encodable) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any])
    }

    func testOldPayloadsDecodeAsUnknownAndBothRiskShapesKeepOnset() throws {
        let old = #"{"title":"T","relative_id":"r"}"#
        let new = #"{"title":"T","relative_id":"r","onset_age_years":42,"onset_age_precision":"approximate"}"#
        let item = try decode(HereditaryRiskItem.self, old)
        XCTAssertEqual("Onset age unknown", onsetAgeLabel(item.onset_age_years, item.onset_age_precision))
        let risk = try decode(HereditaryRiskOut.self, new)
        XCTAssertEqual("Onset around age 42", onsetAgeLabel(risk.onset_age_years, risk.onset_age_precision))
        let report = try decode(HereditaryRiskItem.self, new)
        XCTAssertEqual(42, report.onset_age_years)
        let entry = try decode(FamilyHistoryEntry.self, #"{"shared_id":"s","record_type":"condition","title":"T","onset_age_years":7,"onset_age_precision":"years"}"#)
        XCTAssertEqual("Onset at age 7", onsetAgeLabel(entry.onset_age_years, entry.onset_age_precision))
        let record = try decode(RecordOut.self, #"{"id":"r","member_id":"m","record_type":"condition","title":"T","onset_age_years":42,"onset_age_precision":"years"}"#)
        XCTAssertEqual(OnsetFormState(precision: "years", age: "42"), onsetFormState(record))
        XCTAssertEqual(OnsetFormState(), onsetFormState(try decode(RecordOut.self, #"{"id":"r","member_id":"m","record_type":"condition","title":"T"}"#)))
    }

    /// A deliberate clear ENCODES `"onset_age_years": null`; an unrelated sparse PATCH omits both.
    func testUpdateBodyEncodesADeliberateClearAndOmitsAnUnrelatedEdit() throws {
        var record = RecordCreate(member_id: "m", record_type: "condition", title: "T")
        record.onset_age_precision = "unknown"
        let cleared = try object(RecordUpdateBody(record: record, coding: .preserve))
        XCTAssertTrue(cleared.keys.contains("onset_age_years"))
        XCTAssertTrue(cleared["onset_age_years"] is NSNull)
        XCTAssertEqual("unknown", cleared["onset_age_precision"] as? String)
        let sparse = try object(RecordUpdateBody(record: RecordCreate(member_id: "m", record_type: "condition", title: "T"), coding: .preserve))
        XCTAssertFalse(sparse.keys.contains("onset_age_years"))
        XCTAssertFalse(sparse.keys.contains("onset_age_precision"))
    }

    func testReservedOnsetKeysNeverRideInDetails() throws {
        var record = RecordCreate(member_id: "m", record_type: "condition", title: "T",
                                  details: ["dose": "5 mg", "onset_age_years": "40", "onset_age_precision": "years"])
        record.onset_age_years = 42; record.onset_age_precision = "approximate"
        let update = try object(RecordUpdateBody(record: record, coding: .preserve))
        XCTAssertEqual(["dose"], (update["details"] as? [String: String]).map { Array($0.keys) })
        XCTAssertEqual(42, update["onset_age_years"] as? Int)
        let create = try object(record)
        XCTAssertEqual(["dose"], (create["details"] as? [String: String]).map { Array($0.keys) })
        XCTAssertNil(withoutOnsetKeys(["onset_age_years": "40"]))
    }

    func testOnsetShowsForConditionsOrAKnownOnsetAndIsSentOnlyWhenKnownOrChanged() throws {
        let known = try decode(RecordOut.self, #"{"id":"r","member_id":"m","record_type":"note","title":"T","onset_age_years":4,"onset_age_precision":"years"}"#)
        XCTAssertTrue(showsOnsetField("condition", nil))
        XCTAssertTrue(showsOnsetField("family_history", nil))
        XCTAssertFalse(showsOnsetField("medication", nil))
        XCTAssertTrue(showsOnsetField("note", known))
        XCTAssertNil(onsetWirePair(OnsetFormState(), initial: nil, shown: true))
        XCTAssertEqual(42, onsetWirePair(OnsetFormState(precision: "approximate", age: "42"), initial: nil, shown: true)?.years)
        XCTAssertNil(onsetWirePair(OnsetFormState(precision: "approximate", age: "42"), initial: nil, shown: false))
        let initial = OnsetFormState(precision: "years", age: "4")
        XCTAssertNil(onsetWirePair(initial, initial: initial, shown: true))
        let cleared = try XCTUnwrap(onsetWirePair(OnsetFormState(), initial: initial, shown: true))
        XCTAssertNil(cleared.years); XCTAssertEqual("unknown", cleared.precision)
    }

    func testLabelsDoNotMoveWithTheZone() {
        // A whole-year age is not a date: no account zone or DST instant can change the label.
        for _ in ["Europe/London", "Asia/Kathmandu"] { XCTAssertEqual("Onset around age 42", onsetAgeLabel(42, "approximate")) }
    }
}
