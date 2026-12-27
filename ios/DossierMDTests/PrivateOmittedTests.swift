import XCTest
@testable import DossierMD

/// `UI/PrivateOmitted.swift` on `tests/fixtures/private_omitted_v1.json`. TWINS: web
/// `privateOmitted.test.ts`, Android `PrivateOmittedTest.kt`.
@MainActor final class PrivateOmittedTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Read: Decodable { let path: String; let resource: String; let member_id: String? }
        struct Page: Decodable { let resources: [String]; let family: Bool? }
        let header: String
        let message: String
        let reads: [Read]
        let phone_pages: [String: Page]
        let phone_pages_without: [String]
    }

    private let fid = "11111111-2222-3333-4444-555555555555"
    private let ana = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    private let ben = "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee"
    private var family: String { "/families/\(fid)" }
    private let omitted = PrivateOmitted.shared

    override func setUp() async throws {
        omitted.clear()
        OfflineState.shared.markOnline()
    }

    override func tearDown() async throws {
        omitted.clear()
        OfflineState.shared.markOnline()
    }

    private func fixture() throws -> Fixture {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "private_omitted_v1", withExtension: "json"))
        return try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
    }

    func testTheHeaderTheCopyThePathRuleAndThePagesAreShared() throws {
        let fixture = try fixture()
        XCTAssertEqual(fixture.header, PRIVATE_OMITTED_HEADER)
        XCTAssertEqual(fixture.message, PRIVATE_OMITTED_MESSAGE)
        for read in fixture.reads {
            XCTAssertEqual(omittedRead(read.path), OmittedRead(resource: read.resource, memberId: read.member_id), read.path)
        }
        XCTAssertEqual(
            fixture.phone_pages.mapValues { PageReads(resources: $0.resources, family: $0.family == true) },
            PAGES_WITH_PRIVATE_ENTRIES
        )
    }

    func testEveryPageIsOnOneOfTheTwoLists() throws {
        let app = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: app.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        let pages = source.split(separator: "\n").filter { $0.hasPrefix("        case \"") }
            .flatMap { $0.split(separator: "\"").enumerated().filter { $0.offset % 2 == 1 }.map { String($0.element) } }
        XCTAssertGreaterThan(pages.count, 40)
        let fixture = try fixture()
        let known = Set(fixture.phone_pages.keys).union(fixture.phone_pages_without)
        XCTAssertEqual(pages.filter { !known.contains($0) }, [])
    }

    func testAReadCountsForItsListAndItsPersonUntilItComesBackWhole() {
        omitted.note("/api\(family)/lab-panels?member_id=\(ana)", omitted: true)
        XCTAssertTrue(omitted.has(["lab-panels"], ana))
        XCTAssertFalse(omitted.has(["lab-panels"], ben))
        XCTAssertFalse(omitted.has(["records"], ana))
        omitted.note("/api\(family)/lab-panels?member_id=\(ana)", omitted: false)
        XCTAssertFalse(omitted.has(["lab-panels"], ana))
        omitted.note("\(family)/members/\(ana)/hub-data", omitted: true, hubId: "hub-1")
        XCTAssertTrue(omitted.has(["hub-data/hub-1"], nil))
        XCTAssertFalse(omitted.has(["hub-data/hub-2"], nil))
        omitted.clear(fid.uppercased())
        XCTAssertFalse(omitted.has(["hub-data/hub-1"], nil))
    }

    func testOfflineTheSavedCopyOfTheWholeFamilyCountsAfterARestart() {
        omitted.restore(fid, ["\(family)/supplements"])
        XCTAssertFalse(omitted.has(["supplements"], ana))
        OfflineState.shared.markOffline(1)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        OfflineState.shared.markOnline()
        // This run's own answer is newer than the saved one.
        omitted.note("\(family)/supplements", omitted: false)
        omitted.restore(fid, ["\(family)/supplements"])
        XCTAssertFalse(omitted.has(["supplements"], nil))
    }
}
