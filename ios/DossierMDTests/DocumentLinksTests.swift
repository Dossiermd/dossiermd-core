import XCTest
@testable import DossierMD

/// Twin of web documentLinks.test.ts ↔ Android DocumentLinksTest.kt — same vectors.
final class DocumentLinksTests: XCTestCase {
    private let names = ["alex": "Alex Morgan", "sam": "Sam Morgan"]

    private func rec(_ id: String, _ member: String, _ title: String, _ on: String? = nil, type: String = "condition") -> RecordOut {
        RecordOut(id: id, member_id: member, record_type: type, occurred_on: on, title: title)
    }

    private func doc(_ id: String, _ collection: String?) -> DocumentOut {
        DocumentOut(id: id, member_id: "alex", collection_id: collection, filename: "\(id).pdf",
                    content_type: "application/pdf", document_type: "letter")
    }

    private func study(_ id: String) -> CollectionOut {
        CollectionOut(id: id, member_id: "alex", name: id, document_type: "imaging")
    }

    func testScopesIdsAndLabelsIdenticalConditionsWithoutTitlesAsIdentity() {
        let records = [
            rec("11111111-0000", "alex", "Essential hypertension"),
            rec("22222222-0000", "sam", "Essential hypertension"),
            rec("33333333-0000", "alex", "Questions", type: "note"),
        ]
        XCTAssertEqual(documentConditionOptions(records, memberNames: names, memberId: nil), [
            ConditionOption(id: "11111111-0000", label: "Essential hypertension · Alex Morgan"),
            ConditionOption(id: "22222222-0000", label: "Essential hypertension · Sam Morgan"),
        ])
        let sam = documentConditionOptions(records, memberNames: names, memberId: "sam")
        XCTAssertEqual(sam, [ConditionOption(id: "22222222-0000", label: "Essential hypertension")])
        XCTAssertEqual(validConditionSelection(["11111111-0000"], sam), [])
        XCTAssertEqual(visibleRecordDocuments([doc("slice", "study"), doc("loose", nil)], [study("study")]).map(\.id), ["loose"])
    }

    func testDatesSamePersonRepeatsThenAddsStableIdSuffixes() {
        let records = [
            rec("aaaaaaaa-1111-0000", "alex", "Asthma", "2020-04-03"),
            rec("bbbbbbbb-2222-0000", "alex", " asthma ", nil),
            rec("cccccccc-3333-0000", "alex", "Asthma", "2021-05-06"),
            rec("dddddddd-4444-0000", "alex", "Migraine"),
            rec("dddddddd-5555-0000", "alex", "Migraine"),
            rec("eeeeeeee-6666-0000", "alex", "Eczema"),
        ]
        let options = documentConditionOptions(records, memberNames: names, memberId: "alex")
        XCTAssertEqual(options, [
            ConditionOption(id: "aaaaaaaa-1111-0000", label: "Asthma · \(fmtDate("2020-04-03"))"),
            ConditionOption(id: "bbbbbbbb-2222-0000", label: "asthma · Date unknown"),
            ConditionOption(id: "cccccccc-3333-0000", label: "Asthma · \(fmtDate("2021-05-06"))"),
            ConditionOption(id: "dddddddd-4444-0000", label: "Migraine · Date unknown · dddddddd-444"),
            ConditionOption(id: "dddddddd-5555-0000", label: "Migraine · Date unknown · dddddddd-555"),
            ConditionOption(id: "eeeeeeee-6666-0000", label: "Eczema"),
        ])
        let reversed = documentConditionOptions(records.reversed(), memberNames: names, memberId: "alex")
        XCTAssertEqual(Set(reversed), Set(options))
        XCTAssertEqual(reversed.map(\.id), records.reversed().map(\.id))
    }

    func testDisambiguatesTwoPeopleWithTheSameNameById() {
        let options = documentConditionOptions(
            [rec("12345678-aaaa", "m1", "Asthma"), rec("87654321-bbbb", "m2", "Asthma")],
            memberNames: ["m1": "Alex Morgan", "m2": "Alex Morgan"],
            memberId: nil
        )
        XCTAssertEqual(options.map(\.label), ["Asthma · Alex Morgan · 12345678", "Asthma · Alex Morgan · 87654321"])
    }

    func testNeverNamesAnotherPersonAndLabelsDatesHonestly() {
        XCTAssertEqual(
            documentConditionOptions([rec("r1", "ghost", "Asthma")], memberNames: names, memberId: nil),
            [ConditionOption(id: "r1", label: "Asthma · Unknown person")]
        )
        XCTAssertEqual(conditionDateLabel(nil, approximate: false), "Date unknown")
        XCTAssertEqual(conditionDateLabel("2020-04-03", approximate: true), "~\(fmtDate("2020-04-03"))")
        XCTAssertEqual(
            visibleRecordDocuments([doc("slice", "other-study"), doc("loose", nil)], [study("study")]).map(\.id),
            ["slice", "loose"]
        )
    }

    // JS trim() parity (U+FEFF, NBSP) and the linked-record labels.
    func testTrimsTitlesExactlyAsJavaScriptDoes() {
        let options = documentConditionOptions(
            [rec("aaaaaaaa-1", "alex", "\u{feff}Asthma\u{00a0}"), rec("bbbbbbbb-2", "alex", "Asthma")],
            memberNames: names,
            memberId: "alex"
        )
        XCTAssertEqual(options.map(\.label), ["Asthma · Date unknown · aaaaaaaa", "Asthma · Date unknown · bbbbbbbb"])
    }

    func testAMissingRecordIsFinalAndOtherFailuresRetry() {
        XCTAssertEqual(recordReadFailureMessage(notFound: true), "This record could not be found.")
        XCTAssertEqual(recordReadFailureMessage(notFound: false), "Could not load this record. Try again.")
        XCTAssertEqual(LINKED_RECORDS_HEADING, "Linked records")
        XCTAssertEqual(NOT_LINKED_YET, "Not linked to a record yet.")
    }

    func testLabelsOnlyTheTargetPersonsLinkedRecords() {
        let records = [
            rec("a1", "alex", "Asthma", "2020-04-03"),
            rec("a2", "alex", "asthma"),
            rec("n1", "alex", "Questions", type: "note"),
            rec("t1", "sam", "Eczema"),
            rec("u1", "alex", "Unlinked"),
        ]
        let linked = ["a2", "a1", "n1", "t1", "missing"]
        let options = linkedRecordOptions(records, linkedIds: linked, memberName: "Alex Morgan", memberId: "alex")
        XCTAssertEqual(options.map(\.record.id), ["a1", "a2", "n1"])
        XCTAssertEqual(options.map(\.label), [
            "Asthma · \(fmtDate("2020-04-03")) · Alex Morgan",
            "asthma · Date unknown · Alex Morgan",
            "Questions · Alex Morgan",
        ])
        XCTAssertEqual(
            linkedRecordOptions(records, linkedIds: ["n1"], memberName: nil, memberId: "alex").map(\.label),
            ["Questions · Unknown person"]
        )
    }

    func testAbsentCombinedArraysDecodeAsEmpty() throws {
        let value = try JSONDecoder().decode(RecordDocumentsOut.self, from: Data("{}".utf8))
        XCTAssertTrue(value.documents.isEmpty)
        XCTAssertTrue(value.collections.isEmpty)
    }

    // Repeated conditions label year-only and unknown dates canonically, never blank or 1 January.
    func testRepeatedConditionsUseTheCanonicalRecordDate() {
        var year = rec("r1", "alex", "Asthma"); year.date_precision = "year"; year.occurred_year = 2015; year.occurred_on_approximate = true
        var unknown = rec("r2", "alex", "Asthma"); unknown.date_precision = "unknown"
        let day = rec("r3", "alex", "Asthma", "2020-04-03")
        XCTAssertEqual(documentConditionOptions([year, unknown, day], memberNames: names, memberId: "alex").map(\.label),
                       ["Asthma · Around 2015", "Asthma · Date unknown", "Asthma · \(fmtDate("2020-04-03"))"])
    }
}
