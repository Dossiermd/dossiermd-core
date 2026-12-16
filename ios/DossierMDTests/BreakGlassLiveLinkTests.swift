import Foundation
import XCTest
@testable import DossierMD

/// The grant dialog's "this ends the released link" rule and copy, read from the ONE
/// fixture shared with web `breakGlass.test.ts`, Android `BreakGlassLiveLinkTest.kt` and the
/// server's `tests/test_break_glass_live_link_fixture.py`: tests/fixtures/break_glass_live_link_v1.json.
final class BreakGlassLiveLinkTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "break_glass_live_link_v1", withExtension: "json"),
                                "break_glass_live_link_v1.json is missing from the test bundle")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        XCTAssertEqual(1, json["version"] as? Int)
        return json
    }

    private func terms(_ raw: Any?) throws -> BreakGlassTerms {
        let object = try XCTUnwrap(raw as? [String: Any])
        return BreakGlassTerms(sections: try XCTUnwrap(object["sections"] as? [String]),
                               includePrivate: try XCTUnwrap(object["include_private"] as? Bool))
    }

    func testFixtureCopy() throws {
        let copy = try XCTUnwrap(try fixture()["copy"] as? [String: Any])
        XCTAssertEqual(copy["title"] as? String, BREAK_GLASS_END_LINK_TITLE)
        XCTAssertEqual(copy["confirm"] as? String, BREAK_GLASS_END_LINK_CONFIRM)
        XCTAssertEqual(copy["cancel"] as? String, BREAK_GLASS_END_LINK_CANCEL)
        let examples = try XCTUnwrap(copy["body_examples"] as? [[String: Any]])
        XCTAssertFalse(examples.isEmpty)
        for example in examples {
            XCTAssertEqual(breakGlassEndLinkBody(example["family"] as? String), example["expected"] as? String)
        }
    }

    func testEveryCaseDecidesAsTheServerDoes() throws {
        let cases = try XCTUnwrap(try fixture()["cases"] as? [[String: Any]])
        XCTAssertFalse(cases.isEmpty)
        for item in cases {
            let name = item["name"] as? String ?? "?"
            var live: BreakGlassLiveReleaseOut?
            if let raw = item["live"] as? [String: Any] {
                live = BreakGlassLiveReleaseOut(sections: try XCTUnwrap(raw["sections"] as? [String]),
                                                include_private: try XCTUnwrap(raw["include_private"] as? Bool))
            }
            XCTAssertEqual(
                editEndsReleasedLink(live, current: try terms(item["current"]), next: try terms(item["next"])),
                try XCTUnwrap(item["ends"] as? Bool),
                name
            )
        }
    }

    // Review finding: the dialog decides from a read taken when it opened, not the panel's list.
    private func grant(_ connection: String, _ member: String, _ live: BreakGlassLiveReleaseOut?) -> BreakGlassGrantOut {
        BreakGlassGrantOut(id: "g-\(member)", member_id: member, member_name: nil, connection_id: connection,
                           other_family_name: nil, sections: [], delay_hours: 24, include_private: true,
                           link_expires_days: 7, active: true, created_at: nil, live_release: live)
    }

    func testTheGrantDecisionWaitsForTheDialogsOwnRead() {
        let next = BreakGlassTerms(sections: [], includePrivate: false)
        XCTAssertNil(grantEndsReleasedLink(nil, connectionId: "conn-1", memberId: "mem_self", next: next))
        XCTAssertEqual(grantEndsReleasedLink([], connectionId: "conn-1", memberId: "mem_self", next: next), false)
        // A link released since the panel loaded: only the fresh read knows it.
        let released = grant("conn-1", "mem_self", BreakGlassLiveReleaseOut(sections: ["conditions"], include_private: true))
        XCTAssertEqual(grantEndsReleasedLink([released], connectionId: "conn-1", memberId: "mem_self", next: next), true)
        // Another connection's or another person's grant is not this save's.
        XCTAssertEqual(grantEndsReleasedLink([released], connectionId: "conn-2", memberId: "mem_self", next: next), false)
        XCTAssertEqual(grantEndsReleasedLink([released], connectionId: "conn-1", memberId: "mem_other", next: next), false)
    }
}
