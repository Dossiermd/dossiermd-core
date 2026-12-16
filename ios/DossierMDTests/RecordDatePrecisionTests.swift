import Foundation
import XCTest
@testable import DossierMD

/// Twin vectors, read from the ONE fixture shared with web `records.test.ts` and Android
/// `RecordDatePrecisionTest.kt`: tests/fixtures/record_dates_v1.json.
final class RecordDatePrecisionTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "record_dates_v1", withExtension: "json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }
    private func str(_ o: [String: Any], _ k: String) -> String? { o[k] as? String }
    private func int(_ o: [String: Any], _ k: String) -> Int? { (o[k] as? NSNumber)?.intValue }
    private func bool(_ o: [String: Any], _ k: String) -> Bool { (o[k] as? Bool) ?? false }
    private func label(_ r: [String: Any]) -> String {
        recordDateLabel(precision: str(r, "date_precision"), year: int(r, "occurred_year"), day: str(r, "occurred_on"), approximate: bool(r, "occurred_on_approximate"))
    }
    private func form(_ f: [String: Any]) -> RecordFormState {
        RecordFormState(precision: f["precision"] as! String, occurredOn: f["occurred_on"] as! String,
                        occurredYear: f["occurred_year"] as! String, approximate: bool(f, "approximate"), endedOn: f["ended_on"] as! String)
    }
    override func tearDown() { DateFormatPrefs.clear() }

    func testYearAndUnknownLabelsMatchTheFixture() throws {
        for case let c as [String: Any] in try XCTUnwrap(fixture()["labels"] as? [Any]) {
            XCTAssertEqual(label(c["record"] as! [String: Any]), c["label"] as? String, "\(c)")
        }
    }

    func testDayLabelsUseTheAccountFormatAndKeepTheTilde() throws {
        for style in ["dmy", "mdy", "ymd"] {
            DateFormatPrefs.dateStyle = style
            for case let c as [String: Any] in try XCTUnwrap(fixture()["day_labels"] as? [Any]) {
                let expected = (bool(c, "approximate") ? "~" : "") + fmtDate(c["day"] as? String)
                XCTAssertEqual(label(c["record"] as! [String: Any]), expected)
            }
        }
        XCTAssertEqual(recordDateLabel(precision: nil, year: nil, day: "2015-01-01"), fmtDate("2015-01-01"))
    }

    func testCivilDaysDoNotMoveWithTheAccountZone() {
        DateFormatPrefs.timeZone = "UTC"
        let expected = recordDateLabel(precision: "day", year: nil, day: "2020-03-29")
        for zone in ["Europe/London", "Asia/Kathmandu", "Pacific/Auckland"] {
            DateFormatPrefs.timeZone = zone
            XCTAssertEqual(recordDateLabel(precision: "day", year: nil, day: "2020-03-29"), expected, zone)
            XCTAssertEqual(recordDateLabel(precision: "year", year: 2015, day: nil), "2015", zone)
        }
    }

    func testRangesAddTheFormattedEnd() throws {
        for case let c as [String: Any] in try XCTUnwrap(fixture()["ranges"] as? [Any]) {
            let r = c["record"] as! [String: Any]
            let expected = (c["start"] as! String) + ((c["end"] as? String).map { " – " + fmtDate($0) } ?? "")
            XCTAssertEqual(recordDateRangeLabel(precision: str(r, "date_precision"), year: int(r, "occurred_year"), day: str(r, "occurred_on"),
                                                approximate: bool(r, "occurred_on_approximate"), endedOn: str(r, "ended_on")), expected)
        }
    }

    func testGroupsMatchTheFixture() throws {
        for case let c as [String: Any] in try XCTUnwrap(fixture()["groups"] as? [Any]) {
            let r = c["record"] as! [String: Any], g = c["group"] as! [String: Any]
            let expected: RecordDateGroup
            switch g["kind"] as? String {
            case "day": expected = .day(g["date"] as! String)
            case "year": expected = .year(int(g, "year")!)
            default: expected = .unknown
            }
            XCTAssertEqual(recordDateGroup(precision: str(r, "date_precision"), year: int(r, "occurred_year"), day: str(r, "occurred_on")), expected, "\(c)")
        }
    }

    func testVocabularyAndStatusesMatchTheFixture() throws {
        let f = try fixture()
        for (type, value) in try XCTUnwrap(f["vocabulary"] as? [String: [String: String]]) {
            XCTAssertEqual(recordVocabulary(type), RecordVocabulary(titleExample: value["titleExample"]!, dateLabel: value["dateLabel"]!, statusFallback: value["statusFallback"]!))
        }
        let statuses = try XCTUnwrap(f["statuses"] as? [String: Any])
        let today = try XCTUnwrap(statuses["today"] as? String)
        for case let c as [String: Any] in try XCTUnwrap(statuses["cases"] as? [Any]) {
            let r = c["record"] as! [String: Any]
            XCTAssertEqual(recordStatus(type: r["record_type"] as! String, endedOn: str(r, "ended_on"), details: r["details"] as? [String: String], today: today),
                           c["status"] as? String, "\(c)")
        }
    }

    func testCodingAfterTitleEditMatchesTheFixture() throws {
        for case let c as [String: Any] in try XCTUnwrap(fixture()["coding_after_title_edit"] as? [Any]) {
            let next = codingAfterTitleEdit(RecordCoding(rawValue: c["state"] as! String)!, hasCode: bool(c, "has_code"),
                                            original: c["original"] as! String, edited: c["edited"] as! String)
            XCTAssertEqual(next.rawValue, c["next"] as? String, "\(c)")
        }
    }

    func testUpdateBodiesSendExactlyTheSelectedPrecisionsFields() throws {
        var base = RecordCreate(member_id: "member-1", record_type: "condition", title: "Synthetic")
        base.code_system = "icd10"; base.code = "E11"; base.code_display = "Type 2 diabetes"
        for case let c as [String: Any] in try XCTUnwrap(fixture()["update_bodies"] as? [Any]) {
            let f = c["form"] as! [String: Any]
            let state = form(f)
            XCTAssertNil(recordDateError(state))
            let bytes = try JSONEncoder().encode(RecordUpdateBody(record: base.withDates(recordDates(state)), coding: RecordCoding(rawValue: f["coding"] as! String)))
            let body = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
            for (key, value) in c["dates"] as! [String: Any] {
                XCTAssertNotNil(body[key], "\(c["name"]!) \(key) present")
                if value is NSNull { XCTAssertTrue(body[key] is NSNull, "\(c["name"]!) \(key)") }
                else { XCTAssertEqual(body[key] as? NSObject, value as? NSObject, "\(c["name"]!) \(key)") }
            }
            if let coding = c["coding"] as? [String: Any] {
                for key in coding.keys { XCTAssertTrue(body[key] is NSNull) }
            } else {
                for key in ["code_system", "code", "code_display"] { XCTAssertNil(body[key], "\(c["name"]!) omits \(key)") }
            }
        }
    }

    func testSwitchingPrecisionKeepsTypedValuesButSendsOnlyTheSelectedMode() {
        let typed = RecordFormState(precision: "day", occurredOn: "2020-04-03", occurredYear: "2015", approximate: true, endedOn: "")
        var asYear = typed; asYear.precision = "year"
        XCTAssertEqual(recordDates(asYear), RecordDates(date_precision: "year", occurred_on: nil, occurred_year: 2015, occurred_on_approximate: true, ended_on: nil))
        var back = asYear; back.precision = "day"
        XCTAssertEqual(back, typed)
        var unknown = typed; unknown.precision = "unknown"
        XCTAssertEqual(recordDates(unknown), RecordDates(date_precision: "unknown", occurred_on: nil, occurred_year: nil, occurred_on_approximate: false, ended_on: nil))
    }

    func testTypedYearsParseStrictlyPerTheFixture() throws {
        for case let c as [String: Any] in try XCTUnwrap(fixture()["years"] as? [Any]) {
            XCTAssertEqual(parseRecordYear(c["text"] as! String), int(c, "year"), "\(c)")
        }
    }

    func testOnlyCatalogueBackedTypesAreCodeable() {
        XCTAssertEqual(["condition", "allergy", "intolerance", "family_history", "medication", "note"].filter(isCodeableRecordType),
                       ["condition", "allergy", "intolerance"])
    }

    func testYear1And9999AreValidAndStayYears() {
        for year in ["1", "0001", "9999"] {
            let state = RecordFormState(precision: "year", occurredYear: year)
            XCTAssertNil(recordDateError(state))
            XCTAssertEqual(recordDates(state).occurred_year, Int(year))
            XCTAssertNil(recordDates(state).occurred_on)
        }
    }

    func testInvalidFormsAreRefusedWithTheFixtureCopy() throws {
        let f = try fixture()
        let copy = try XCTUnwrap(f["copy"] as? [String: String])
        for case let c as [String: Any] in try XCTUnwrap(f["invalid_forms"] as? [Any]) {
            XCTAssertEqual(recordDateError(form(c)), copy["invalid_date"], "\(c)")
        }
    }

    func testCopyIsVerbatim() throws {
        let copy = try XCTUnwrap(fixture()["copy"] as? [String: String])
        let actual: [String: String] = [
            "precision_day": RecordCopy.precisionDay, "precision_year": RecordCopy.precisionYear,
            "precision_unknown": RecordCopy.precisionUnknown, "approximate": RecordCopy.approximate,
            "year_field": RecordCopy.yearField, "date_unknown": RecordCopy.dateUnknown, "around": RecordCopy.around,
            "choose_code": RecordCopy.chooseCode, "save_free_text": RecordCopy.saveFreeText,
            "coding_error": RecordCopy.codingError, "coding_choice_required": RecordCopy.codingChoiceRequired,
            "invalid_date": RecordCopy.invalidDate, "year_group_unknown": RecordCopy.yearGroupUnknown,
        ]
        XCTAssertEqual(actual, copy)
    }

    func testNewRecordsDefaultToUnknownAndEditsLoadTheResolvedFields() throws {
        XCTAssertEqual(recordFormState(nil), RecordFormState())
        let year = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r","member_id":"m","record_type":"condition","title":"Asthma","date_precision":"year","occurred_year":2015,"occurred_on_approximate":true}"#.utf8))
        XCTAssertEqual(recordFormState(year), RecordFormState(precision: "year", occurredOn: "", occurredYear: "2015", approximate: true, endedOn: ""))
        let legacy = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r","member_id":"m","record_type":"condition","title":"Asthma","occurred_on":"2015-01-01"}"#.utf8))
        XCTAssertEqual(recordFormState(legacy).precision, "day")
    }
}
