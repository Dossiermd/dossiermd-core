import Foundation
import XCTest
@testable import DossierMD

/// Relationship choice/copy twins, read from the ONE fixture shared with web
/// `relationships.test.ts` and Android `RelationshipsTest.kt`: tests/fixtures/family_relationships_v1.json.
/// Expected values come from the fixture, never from the production mapper.
final class RelationshipsTests: XCTestCase {
    private func fixture() throws -> [String: Any] {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "family_relationships_v1", withExtension: "json"),
                                "family_relationships_v1.json is missing from the test bundle")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        XCTAssertEqual(1, json["version"] as? Int)
        return json
    }
    private func cases(_ key: String) throws -> [[String: Any]] {
        try XCTUnwrap(try fixture()[key] as? [[String: Any]])
    }

    /// Twins: web relationships.test.ts `sharedParentLinks`, Android RelationshipsTest.kt.
    func testSharedParentLinksAreListedForTheSecondPersonFirst() {
        func edge(_ id: String, _ from: String, _ to: String, _ type: String, biological: Bool = true) -> RelationshipOut {
            RelationshipOut(id: id, from_member_id: from, to_member_id: to, relation_type: type, biological: biological)
        }
        let rels = [
            edge("s", "alex", "sam", "sibling"),
            edge("x1", "jo", "alex", "partner"), edge("x2", "jo", "sam", "partner"),
            edge("p1", "mum", "alex", "parent"), edge("p2", "dad", "alex", "parent"),
            edge("p3", "mum", "sam", "parent", biological: false),
            edge("p5", "mum", "robin", "parent"),
        ]
        // Dad is only Alex's parent, so his link is not what keeps them related.
        XCTAssertEqual(["p3", "p1"], sharedParentLinks(rels, "alex", "sam").map(\.id))
        let both = rels + [edge("p4", "dad", "sam", "parent")]
        XCTAssertEqual(["p3", "p4", "p1", "p2"], sharedParentLinks(both, "alex", "sam").map(\.id))
        XCTAssertEqual(["p1", "p2", "p3", "p4"], sharedParentLinks(both, "sam", "alex").map(\.id))
    }

    func testFixtureCopyAndSentinels() throws {
        let json = try fixture()
        XCTAssertEqual(json["unselected"] as? String, UNSELECTED_RELATIONSHIP)
        XCTAssertEqual(json["no_edge"] as? String, NO_RELATIONSHIP)
        let copy = try XCTUnwrap(json["copy"] as? [String: String])
        XCTAssertEqual(copy["placeholder"], RELATIONSHIP_PLACEHOLDER)
        XCTAssertEqual(copy["anchor_placeholder"], RELATIONSHIP_ANCHOR_PLACEHOLDER)
        XCTAssertEqual(copy["no_edge_label"], NO_RELATIONSHIP_LABEL)
        XCTAssertEqual(copy["empty_name"], RELATIONSHIP_EMPTY_NAME)
    }

    func testTheTwelveChoicesAreOrderedWithTheirEdgeAndSex() throws {
        let choices = try cases("choices")
        XCTAssertEqual(choices.map { $0["label"] as? String }, RELATION_OPTIONS.map { $0.label })
        for (expected, option) in zip(choices, RELATION_OPTIONS) {
            XCTAssertEqual(expected["relation_type"] as? String, option.relation)
            XCTAssertEqual(expected["new_is_parent"] as? Bool, option.newIsParent)
            XCTAssertEqual(expected["sex"] as? String, option.sex)
        }
    }

    func testPayloadsMatchTheHandWrittenVectors() throws {
        for c in try cases("payloads") {
            let payload = try XCTUnwrap(memberRelationship(
                try XCTUnwrap(c["choice"] as? String), try XCTUnwrap(c["target"] as? String),
                shareParents: try XCTUnwrap(c["share_parents"] as? Bool), biological: try XCTUnwrap(c["biological"] as? Bool)))
            let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(payload)) as? NSDictionary)
            XCTAssertEqual(sent, try XCTUnwrap(c["expected"] as? NSDictionary), "\(c)")
        }
    }

    func testNoEdgeAndUnselectedBuildNoRelationship() {
        XCTAssertNil(memberRelationship(NO_RELATIONSHIP, "alex", shareParents: true, biological: true))
        XCTAssertNil(memberRelationship(UNSELECTED_RELATIONSHIP, "alex", shareParents: true, biological: true))
        XCTAssertNil(memberRelationship("Cousin", "alex", shareParents: true, biological: true))
    }

    func testPreviewsUsePossessiveCopy() throws {
        for c in try cases("previews") {
            XCTAssertEqual(c["expected"] as? String, relationshipPreview(
                try XCTUnwrap(c["name"] as? String), try XCTUnwrap(c["term"] as? String),
                try XCTUnwrap(c["anchor"] as? String), try XCTUnwrap(c["anchor_is_you"] as? Bool)), "\(c)")
        }
        XCTAssertEqual(relationshipPreview("Tom", "Father", "Alex", true), "Tom will be added as your father")
        XCTAssertEqual(relationshipPreview("Tom", "Father", "Alex", false), "Tom will be added as Alex's father")
    }

    func testAChoiceIsReadyOnlyWhenIntentionalAndAnchoredInTheRoster() throws {
        for c in try cases("ready") {
            XCTAssertEqual(c["expected"] as? Bool, relationshipChoiceReady(
                try XCTUnwrap(c["choice"] as? String), try XCTUnwrap(c["anchor"] as? String),
                try XCTUnwrap(c["members"] as? [String])), "\(c)")
        }
    }

    /// The one member POST carries the relationship (no follow-up edge request).
    func testFamilyMemberCreateSerialisesTheRelationshipInTheSameBody() throws {
        let body = FamilyMemberCreate(display_name: "Tom", sex: "male",
            relationship: memberRelationship("Father", "alex", shareParents: true, biological: true))
        let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(body)) as? [String: Any])
        let rel = try XCTUnwrap(sent["relationship"] as? [String: Any])
        XCTAssertEqual("alex", rel["other_member_id"] as? String)
        XCTAssertEqual("parent", rel["relation_type"] as? String)
        XCTAssertNil(sent["birth_date"]); XCTAssertNil(sent["birth_year"])
        let none = FamilyMemberCreate(display_name: "Tom", relationship: memberRelationship(NO_RELATIONSHIP, "alex", shareParents: true, biological: true))
        XCTAssertNil(try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(none)) as? [String: Any])["relationship"])
    }

    /// Review: no caller anchor means an EMPTY anchor once there are several people; a
    /// caller-supplied anchor is kept only when it is in the roster. Twin: Android RelationshipsTest.
    func testTheAnchorDefaultsToEmptyAndHonoursOnlyAValidatedCallerAnchor() {
        XCTAssertEqual(UNSELECTED_RELATIONSHIP, initialRelationshipAnchor(nil, ["self", "alex"]))
        XCTAssertEqual(UNSELECTED_RELATIONSHIP, initialRelationshipAnchor("foreign", ["self", "alex"]))
        XCTAssertEqual("alex", initialRelationshipAnchor("alex", ["self", "alex"]))
        XCTAssertFalse(relationshipChoiceReady("Father", initialRelationshipAnchor(nil, ["self", "alex"]), ["self", "alex"]))
        XCTAssertEqual("self", initialRelationshipAnchor(nil, ["self"]), "The only person is the only possible answer")
        XCTAssertTrue(relationshipChoiceReady(NO_RELATIONSHIP, initialRelationshipAnchor(nil, ["self"]), ["self"]))
    }
}
