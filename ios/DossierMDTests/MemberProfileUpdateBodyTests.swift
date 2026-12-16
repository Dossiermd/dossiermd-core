import Foundation
import XCTest
@testable import DossierMD

final class MemberProfileUpdateBodyTests: XCTestCase {
    func testYearOnlyExplicitlyClearsPreviousExactDateWithoutOtherNulls() throws {
        var member = FamilyMemberCreate(display_name: "Maya")
        member.birth_year = 1994
        let data = try JSONEncoder().encode(MemberProfileUpdateBody(member: member, previousBirthDate: "1994-05-12"))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertTrue(json["birth_date"] is NSNull)
        XCTAssertEqual(json["birth_year"] as? Int, 1994)
        XCTAssertNil(json["sex"])
        XCTAssertNil(json["deceased_on"])
    }

    func testUnrelatedEditRetainsExactDateAndUnknownOriginalDoesNotInventClear() throws {
        var member = FamilyMemberCreate(display_name: "Maya Updated")
        member.birth_date = "1994-05-12"
        let data = try JSONEncoder().encode(MemberProfileUpdateBody(member: member, previousBirthDate: "1994-05-12"))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(json["birth_date"] as? String, "1994-05-12")
        member.birth_date = nil
        let absent = try JSONEncoder().encode(MemberProfileUpdateBody(member: member, previousBirthDate: nil))
        let absentJson = try XCTUnwrap(JSONSerialization.jsonObject(with: absent) as? [String: Any])
        XCTAssertNil(absentJson["birth_date"])
    }
}
