import XCTest
@testable import DossierMD

final class LoginDestinationTests: XCTestCase {
    private struct ReturnVectors: Decodable {
        struct Row: Decodable { let input: String; let ios: String }
        let version: Int
        let origin: String
        let cases: [Row]
    }

    func testReturnDestinationVectors() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "return_destinations_v1", withExtension: "json"))
        // JSONDecoder, not JSONSerialization: the NSString bridge drops a leading U+FEFF, and one
        // vector is a byte-order mark in front of a valid path.
        let data = try JSONDecoder().decode(ReturnVectors.self, from: Data(contentsOf: url))
        let origin = data.origin
        XCTAssertEqual(data.version, 1)
        XCTAssertEqual(safeAppPath(nil, origin: origin), "/")
        let rows = data.cases
        XCTAssertGreaterThan(rows.count, 200)
        for row in rows {
            let input = row.input
            let safe = safeAppPath(input, origin: origin)
            XCTAssertEqual(safe, row.ios, input)
            XCTAssertLessThanOrEqual(safe.utf8.count, 2048)
            XCTAssertEqual(safeAppPath(safe, origin: origin), safe)
        }
    }

    func testPendingNavigationUsesCanonicalFieldsOnly() {
        let cases = [
            ("inbox/item-1?x=1", "inbox/item-1"),
            ("inbox/item-1?next=settings", "inbox/item-1"),
            ("inbox/item-1?", "inbox/item-1"),
            ("document/doc-9?share=true", "document/doc-9"),
            ("person/member-a?admin=true", "person/member-a"),
            ("sleep/member-2?log=true&next=settings", "sleep/member-2?log=true"),
            ("assessments/mem-2?take=phq9&save=true", "assessments/mem-2?take=phq9"),
            ("api-keys?create=true", "api-keys"),
            ("condition/record-1?do=delete", "condition/record-1"),
            ("condition/condition-42?do=admin", "condition/condition-42"),
            ("condition/record-1?do=checkin&next=settings", "condition/record-1?do=checkin"),
            ("condition/a?do=evil", "condition/a"),
            ("condition/a?", "condition/a"),
            ("condition/a#fragment", "condition/a"),
            ("condition/a?do=checkin&x=1", "condition/a?do=checkin"),
        ]
        for (input, expected) in cases {
            XCTAssertEqual(pendingNavDestination(input), expected)
            XCTAssertTrue(isAllowedPendingRoute(input))
        }
        XCTAssertNil(pendingNavDestination("sleep/member-2?log=false"))
        XCTAssertNil(pendingNavDestination("assessments/member-2?take=gad7&take=phq9"))
        XCTAssertNil(pendingNavDestination("inbox/..%2Fsettings"))
        XCTAssertNil(pendingNavDestination("/measurements"))
        XCTAssertNil(pendingNavDestination("//evil.test"))
        XCTAssertNil(pendingNavDestination("https://example.test"))
        XCTAssertEqual(pendingNavDestination("measurements/member-a?metric=glucose"), "measurements/member-a?metric=glucose")
    }

    @MainActor func testPendingSignalStoresOnlyCanonicalDestinations() {
        let pending = PendingNav()
        pending.route = "assessments/member-a?take=phq9&save=true"
        XCTAssertEqual(pending.route, "assessments/member-a?take=phq9")
        pending.route = "person/member-a?admin=true"
        XCTAssertEqual(pending.route, "person/member-a")
        pending.route = "//evil.test"
        XCTAssertNil(pending.route)
        pending.route = "sleep/member-a?log=false"
        XCTAssertNil(pending.route)
    }

    // TWIN: Android ui/PendingMeasurementNavigationTest exercises the real MainShell screen.
    @MainActor func testPendingMeasurementSelectorsReachRouteBuilder() throws {
        for (input, member) in [
            ("measurements?metric=blood_glucose&next=settings", nil as String?),
            ("measurements/member-a?metric=blood_glucose&next=settings", "member-a"),
        ] {
            let pending = PendingNav()
            pending.route = input
            let route = parseRoute(try XCTUnwrap(pending.route))
            XCTAssertEqual(route.base, "measurements")
            XCTAssertEqual(route.args.first, member)
            XCTAssertEqual(route.query, ["metric": "blood_glucose"])
        }
    }
}
