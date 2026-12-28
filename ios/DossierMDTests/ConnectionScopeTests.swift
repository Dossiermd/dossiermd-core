import Foundation
import XCTest
@testable import DossierMD

/// The consent copy for connecting families, read from the ONE fixture shared with web
/// `ConnectionScopeNotice.test.tsx` and Android `ConnectionScopeTest.kt`:
/// tests/fixtures/connection_scope_v1.json.
final class ConnectionScopeTests: XCTestCase {
    func testTheCopyMatchesTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "connection_scope_v1", withExtension: "json"),
                                "connection_scope_v1.json is missing from the test bundle")
        let copy = try JSONDecoder().decode([String: String].self, from: Data(contentsOf: url))
        let link = try XCTUnwrap(copy["link"])
        XCTAssertEqual(connectionScopeText(.CONNECT), copy["connect"])
        XCTAssertEqual(connectionScopeText(.LINK, "Smith family"), link.replacingOccurrences(of: "{family}", with: "Smith family"))
        XCTAssertEqual(connectionScopeText(.LINK), link.replacingOccurrences(of: "{family}", with: try XCTUnwrap(copy["link_family_fallback"])))
    }

    func testALinkConfirmationNamesBothPeople() {
        let ours = MemberDto(id: "m1", display_name: "Maya")
        let intent = LinkIntent.confirm(
            MemberLinkOut(id: "l1", connection_id: "c1", status: "pending", a_family_id: "f2", a_member_id: "x1",
                          a_member_name: "Sam", a_member_birth_year: 1980, b_family_id: "f1"), ours, "Smith family")
        XCTAssertEqual(intent.question, "Link “Sam (born 1980)” to “Maya”?")
        XCTAssertEqual(LinkIntent.propose(ours, "Smith family").question, "Ask Smith family to link “Maya”?")
        XCTAssertEqual(intent.confirmLabel, "Confirm link")
    }

    // Same literals: web disconnect.test.ts ↔ Android ConnectionsScreenTest.kt.
    func testTheCopyForAKeptFamilyMatchesTheOtherClients() {
        XCTAssertNil(linksNotKeptMessage(0))
        XCTAssertEqual(linksNotKeptMessage(1), "1 family link couldn't be kept. Check how the people in your tree are related.")
        XCTAssertEqual(linksNotKeptMessage(3), "3 family links couldn't be kept. Check how the people in your tree are related.")
        XCTAssertEqual(keptNamesNote("Smith family"), "A name we can't read becomes \"Relative from Smith family\" until you change it.")
    }
}
