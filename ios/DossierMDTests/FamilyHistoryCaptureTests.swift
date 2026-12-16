import Foundation
import XCTest
@testable import DossierMD

/// Family-history capture and subject rules. Twins: Android `FamilyHistoryCaptureTest.kt` /
/// `FamilyHistorySubjectTest.kt`, web `FamilyHistoryCapture.test.tsx`. The screen-level journey
/// (one atomic member POST, condition 503 → Retry under the same key) is pinned on Android and web
/// and owed here as a Mac UI test.
@MainActor
final class FamilyHistoryCaptureTests: XCTestCase {
    func testCaptureCopyIsTheFrozenContract() {
        XCTAssertEqual("Add a relative", FamilyHistoryCopy.addRelative)
        XCTAssertEqual("Save relative", FamilyHistoryCopy.saveRelative)
        XCTAssertEqual("Relative saved. The condition wasn't saved. Try again.", FamilyHistoryCopy.conditionFailed)
    }

    func testSubjectResolutionValidatesAgainstTheRoster() {
        XCTAssertEqual(.resolved("self"), familyHistorySubject(nil, selfMemberId: "self", rosterIds: nil))
        XCTAssertEqual(.resolved("self"), familyHistorySubject("self", selfMemberId: "self", rosterIds: nil))
        XCTAssertEqual(.pending, familyHistorySubject("mem-2", selfMemberId: "self", rosterIds: nil))
        XCTAssertEqual(.resolved("mem-2"), familyHistorySubject("mem-2", selfMemberId: "self", rosterIds: ["self", "mem-2"]))
        // A foreign or deleted subject (or an unreadable roster) never roots a read.
        XCTAssertEqual(.resolved("self"), familyHistorySubject("foreign", selfMemberId: "self", rosterIds: ["self", "mem-2"]))
        XCTAssertEqual(.resolved("self"), familyHistorySubject("mem-2", selfMemberId: "self", rosterIds: []))
    }

    func testTheCaptureBodyIsOnePersonWithTheRelationshipToTheSubject() throws {
        let body = FamilyMemberCreate(display_name: "Tom", sex: "male", birth_year: nil, birth_date: nil,
            relationship: memberRelationship("Father", "mem-2", shareParents: true, biological: true))
        let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        XCTAssertEqual("mem-2", (sent["relationship"] as? [String: Any])?["other_member_id"] as? String)
        XCTAssertNil(sent["birth_date"], "an unknown birth invents no date")
    }

    func testRowsKeepIdentityNotNames() throws {
        let a = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r1","member_id":"m1","record_type":"condition","title":"Asthma","is_hereditary":true}"#.utf8))
        let b = try JSONDecoder().decode(RecordOut.self, from: Data(#"{"id":"r2","member_id":"m2","record_type":"condition","title":"Asthma","is_hereditary":true}"#.utf8))
        XCTAssertNotEqual(recordHereditaryRow(a, who: "Alex", degree: 1).id, recordHereditaryRow(b, who: "Alex", degree: 1).id)
    }
}
