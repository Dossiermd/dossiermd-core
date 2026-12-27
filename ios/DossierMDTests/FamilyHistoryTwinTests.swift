import XCTest
@testable import DossierMD

/// One subject's family history reads the same on every client. Twin of the "shared vectors" in web
/// `familyHistory.test.ts` and Android `FamilyHistoryTwinTest.kt`: family_history_v1.json.
final class FamilyHistoryTwinTests: XCTestCase {
    private typealias Json = [String: Any]

    private func fixture() throws -> Json {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "family_history_v1", withExtension: "json"))
        return try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? Json)
    }

    private func cases(_ key: String) throws -> [Json] {
        let rows = try XCTUnwrap(try fixture()[key] as? [Json])
        XCTAssertFalse(rows.isEmpty, key)
        return rows
    }

    private func decode<T: Decodable>(_ type: T.Type, _ value: Json) throws -> T {
        try JSONDecoder().decode(type, from: JSONSerialization.data(withJSONObject: value))
    }

    private func entry(_ json: Json) throws -> FamilyHistoryEntry {
        let base: Json = ["shared_id": "s", "record_type": "condition", "title": "Gout"]
        return try decode(FamilyHistoryEntry.self, base.merging(json) { _, given in given })
    }

    private func rows(_ local: [Json], _ shared: [Json]) throws -> [HereditaryRow] {
        var people: [String: Json] = [:]
        let records = try local.enumerated().map { i, row in
            let relative = try XCTUnwrap(row["relative_id"] as? String)
            people[relative] = people[relative] ?? row
            return try decode(RecordOut.self, row.merging([
                "id": "r\(i)", "member_id": relative, "record_type": "condition", "is_hereditary": true,
            ]) { _, given in given })
        }
        return try hereditaryRows(
            history: shared.map(entry), records: records,
            members: people.map { try decode(MemberDto.self, ["id": $0.key, "display_name": $0.value["relative_name"] ?? "", "journal_visibility": "private"]) },
            tree: decode(TreeResponse.self, ["root_member_id": "subject", "edges": [Json](), "nodes": people.map { id, row -> Json in
                ["id": id, "display_name": row["relative_name"] ?? "", "degree": row["degree"] ?? NSNull(), "relation": row["relation"] ?? NSNull(), "relationship_label": "Stored label"]
            }])
        )
    }

    private func dateLabel(_ date: Json?) -> String? {
        date.map {
            recordDateLabel(precision: $0["date_precision"] as? String, year: $0["occurred_year"] as? Int,
                            day: $0["occurred_on"] as? String, approximate: $0["occurred_on_approximate"] as? Bool ?? false)
        }
    }

    func testGroupsConditionsOnTheSharedVectors() throws {
        for test in try cases("condition_groups") {
            let keys = try XCTUnwrap(test["keys"] as? [[Any]]).map {
                conditionKey($0[0] as? String ?? "", codeSystem: $0[1] as? String, code: $0[2] as? String)
            }
            XCTAssertEqual(conditionGroups(keys), test["first"] as? [Int], "\(test["name"] ?? "")")
        }
    }

    func testMergesExposuresOnTheSharedVectors() throws {
        for test in try cases("merge") {
            let name = "\(test["name"] ?? "")"
            let expected = try XCTUnwrap(test["rows"] as? [Json])
            let actual = try rows(XCTUnwrap(test["local"] as? [Json]), XCTUnwrap(test["shared"] as? [Json]))
            XCTAssertEqual(actual.map(\.title), expected.compactMap { $0["title"] as? String }, name)
            XCTAssertEqual(Set(actual.map(\.id)).count, actual.count, name)
            for (row, want) in zip(actual, expected) {
                XCTAssertEqual(row.alsoRecordedAs, want["also"] as? [String] ?? [], name)
                XCTAssertEqual(row.who, want["who"] as? String, name)
                XCTAssertEqual(row.degree, want["degree"] as? Int, name)
                XCTAssertEqual(row.source, want["source"] as? String, name)
                XCTAssertEqual(row.inheritancePattern, want["pattern"] as? String, name)
                XCTAssertEqual(row.body, want["body"] as? String, name)
                XCTAssertEqual(row.dateLabel, dateLabel(want["date"] as? Json), name)
                XCTAssertEqual(row.onsetYears, want["onset_age_years"] as? Int, name)
            }
        }
    }

    func testNamesTheOtherTitles() throws {
        for test in try cases("also_recorded_as") {
            XCTAssertEqual(alsoRecordedAsLabel(test["titles"] as? [String] ?? []), test["label"] as? String)
        }
    }

    func testOrdersTheSharedTimeline() throws {
        let timeline = try XCTUnwrap(try fixture()["timeline"] as? Json)
        let entries = try XCTUnwrap(timeline["entries"] as? [Json]).map(entry)
        XCTAssertEqual(sortSharedTimeline(entries).map(\.shared_id), timeline["order"] as? [String])
    }

    func testNamesAShareDateAsAShareDate() throws {
        for test in try cases("date_labels") {
            let row = try entry(XCTUnwrap(test["entry"] as? Json))
            let label = (test["label"] as? String)?.replacingOccurrences(of: "{shared}", with: fmtDate(row.shared_at))
            XCTAssertEqual(sharedEntryDateLabel(row), label)
        }
    }

    func testNamesTheRelation() throws {
        for test in try cases("relation_labels") {
            XCTAssertEqual(try sharedRelationLabel(entry(XCTUnwrap(test["entry"] as? Json))), test["label"] as? String)
        }
    }

    /// A shared condition whose inheritance nobody recorded used to be left out on iOS.
    func testASharedConditionWithNoInheritancePatternIsListed() throws {
        let shared: Json = ["source_member_name": "Maya", "degree": 2, "relatedness_known": true, "inheritance_pattern": NSNull()]
        XCTAssertEqual(try rows([], [shared]).map(\.title), ["Gout"])
    }

    func testAShareDateIsNeverARowsDate() throws {
        let row = try entry(["source_member_name": "Maya", "relatedness_known": false, "shared_at": "2024-02-03T10:00:00Z"])
        let shared = fmtDate(row.shared_at)
        XCTAssertFalse(row.toHereditaryRow().rowSubtitle().contains(shared))
        XCTAssertNil(timelineYear(row))
        let timeline = row.toTimelineRow(subjectLabel: "You")
        XCTAssertNil(timeline.dateLabel)
        XCTAssertTrue(timeline.rowSubtitle().contains("Relationship unknown · shared by another family · Date unknown · shared \(shared)"), timeline.rowSubtitle())
    }

    func testAConditionSharedAboutTheSubjectNamesThem() throws {
        let row = try entry(["source_member_name": "Me elsewhere", "degree": 0, "occurred_on": "2019-03-12"])
        XCTAssertEqual(row.toTimelineRow(subjectLabel: "You").rowSubtitle(),
                       "You · shared by another family · \(fmtDate("2019-03-12")) · Onset age unknown")
    }
}
