import XCTest
@testable import DossierMD

// Twin: Android ui/HouseholdRailSelectionTest.kt. nil roster = loading or failed.
final class PersonSelectionTests: XCTestCase {
    private let scope = PersonSelectionScope(userId: "user", familyId: "family")

    func testOnlyASuccessfulRosterCanReplaceTheSelection() {
        for route: String? in [nil, "route-person"] {
            XCTAssertEqual(resolvedActivePerson(routeMemberId: route, currentMemberId: "child", selfMemberId: "self", validMemberIds: nil, selectionScope: scope, sessionScope: scope, selfUnknown: false), "child")
        }
        XCTAssertEqual(resolvedActivePerson(routeMemberId: nil, currentMemberId: nil, selfMemberId: "self", validMemberIds: nil, selectionScope: scope, sessionScope: scope, selfUnknown: false), "self")
        let ids = ["self", "child", "route-person"]
        XCTAssertEqual(resolvedActivePerson(routeMemberId: nil, currentMemberId: "child", selfMemberId: "self", validMemberIds: ids, selectionScope: scope, sessionScope: scope, selfUnknown: false), "child")
        XCTAssertEqual(resolvedActivePerson(routeMemberId: "route-person", currentMemberId: "child", selfMemberId: "self", validMemberIds: ids, selectionScope: scope, sessionScope: scope, selfUnknown: false), "route-person")
        XCTAssertEqual(resolvedActivePerson(routeMemberId: "outsider", currentMemberId: "child", selfMemberId: "self", validMemberIds: ids, selectionScope: scope, sessionScope: scope, selfUnknown: false), "child")
        XCTAssertEqual(resolvedActivePerson(routeMemberId: nil, currentMemberId: "removed", selfMemberId: "self", validMemberIds: ids, selectionScope: scope, sessionScope: scope, selfUnknown: false), "self")
        XCTAssertEqual(resolvedActivePerson(routeMemberId: nil, currentMemberId: "removed", selfMemberId: "missing", validMemberIds: ["child"], selectionScope: scope, sessionScope: scope, selfUnknown: false), "child")
        XCTAssertNil(resolvedActivePerson(routeMemberId: nil, currentMemberId: "removed", selfMemberId: "self", validMemberIds: [], selectionScope: scope, sessionScope: scope, selfUnknown: false))
        // While the login's own person isn't known, only a choice counts: the first person never stands in.
        for (current, route, expected): (String?, String?, String?) in [
            (nil, nil, nil), ("removed", nil, nil), ("child", nil, "child"), (nil, "route-person", "route-person"),
        ] {
            XCTAssertEqual(resolvedActivePerson(routeMemberId: route, currentMemberId: current, selfMemberId: nil, validMemberIds: ids, selectionScope: scope, sessionScope: scope, selfUnknown: true), expected)
        }
    }
    /// Twin: Android QuickAddTargetRedesignTest.
    func testAnEntryNeverStartsOnSomeoneSharedFromAnotherFamily() {
        let people = [MemberDto(id: "mem-1", display_name: "Maya"), MemberDto(id: "mem-2", display_name: "Robert"),
                      MemberDto(id: "shared", display_name: "Ana", linked_unit_name: "Silva family")]
        XCTAssertEqual(quickAddPerson(people, activeId: "mem-2", selfId: "mem-1")?.id, "mem-2")
        XCTAssertEqual(quickAddPerson(people, activeId: "shared", selfId: "mem-2")?.id, "mem-2")
        XCTAssertEqual(quickAddPerson(people, activeId: "shared", selfId: nil)?.id, "mem-1")
        XCTAssertNil(quickAddPerson([people[2]], activeId: "shared", selfId: nil))
    }

    func testAnotherLoginOrFamilyCannotKeepTheSelectionWhileTheRosterIsUnknown() {
        for previous: PersonSelectionScope? in [PersonSelectionScope(userId: "another-user", familyId: "family"), PersonSelectionScope(userId: "user", familyId: "another-family"), nil] {
            for ids: [String]? in [nil, ["self", "child"]] {
                XCTAssertEqual(resolvedActivePerson(routeMemberId: nil, currentMemberId: "child", selfMemberId: "self", validMemberIds: ids, selectionScope: previous, sessionScope: scope, selfUnknown: false), "self")
            }
        }
    }

}
