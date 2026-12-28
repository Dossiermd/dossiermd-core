import CryptoKit
import XCTest
@testable import DossierMD

/// `UI/PrivateOmitted.swift` on `tests/fixtures/private_omitted_v1.json`. TWINS: web
/// `privateOmitted.test.ts`, Android `PrivateOmittedTest.kt`.
@MainActor final class PrivateOmittedTests: XCTestCase {
    private struct Fixture: Decodable {
        struct Read: Decodable { let path: String; let resource: String; let member_id: String? }
        struct Page: Decodable { let resources: [String]; let family: Bool? }
        struct Pair: Decodable { let before: String; let after: String; let same: Bool }
        let header: String
        let message: String
        let reads: [Read]
        let same_question: [Pair]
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
        omitted.clear()
        XCTAssertFalse(omitted.has(["hub-data/hub-1"], nil))
    }

    func testTheSameQuestionIsKnownWhateverItsDates() throws {
        for pair in try fixture().same_question {
            XCTAssertEqual(
                omittedReadShape(pair.before) == omittedReadShape(pair.after), pair.same, "\(pair.before) and \(pair.after)"
            )
        }
    }

    func testTheNoteStaysWhenTheKeyArrivesUntilTheListIsReadAgain() async throws {
        let events = "\(family)/events?member_id=\(ana)"
        let recovery = OfflineState.shared.recoveryVersion
        omitted.note("\(events)&start=2026-12-01", omitted: true)
        omitted.note("\(family)/records?member_id=\(ana)", omitted: true)
        // Before the key, a whole answer to another month says nothing about this one.
        omitted.note("\(events)&start=2026-11-01", omitted: false)
        XCTAssertTrue(omitted.has(["events"], ana))
        omitted.keyArrived(fid.uppercased())
        for _ in 0..<200 where OfflineState.shared.recoveryVersion == recovery {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(OfflineState.shared.recoveryVersion, recovery + 1, "the open lists are read again")
        XCTAssertTrue(omitted.has(["events"], ana))
        omitted.note("\(events)&start=2027-01-01", omitted: false)
        XCTAssertFalse(omitted.has(["events"], ana))
        XCTAssertTrue(omitted.has(["records"], ana))
        // The next page reads its own lists.
        omitted.pageOpened()
        XCTAssertFalse(omitted.has(["records"], ana))
    }

    func testAReadSentBeforeTheKeyArrivedIsAskedForAgain() async throws {
        let sentAt = omitted.arrivals
        omitted.keyArrived(fid)
        let recovery = OfflineState.shared.recoveryVersion
        omitted.note("\(family)/records?member_id=\(ana)", omitted: true, sentAt: sentAt)
        XCTAssertTrue(omitted.has(["records"], ana))
        for _ in 0..<200 where OfflineState.shared.recoveryVersion == recovery {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(OfflineState.shared.recoveryVersion, recovery + 1)
        omitted.note("\(family)/records?member_id=\(ana)", omitted: false)
        XCTAssertFalse(omitted.has(["records"], ana))
    }

    func testRowsFromAnOfflineCopyKeepTheirNoteOnlineUntilTheListIsRead() {
        omitted.show(fid, ["supplements": "supplements", "events": "events"])
        XCTAssertFalse(omitted.has(["supplements"], ana))
        OfflineState.shared.markOffline(1)
        OfflineState.shared.markOnline()
        XCTAssertTrue(omitted.has(["supplements"], ana))
        // Another person's list, one part of this one and the background copy of the whole family
        // say nothing about these rows.
        omitted.note("\(family)/supplements?member_id=\(ben)", omitted: false)
        omitted.note("\(family)/supplements?member_id=\(ana)&kind=medication", omitted: false)
        omitted.note("\(family)/supplements?member_id=\(ana)&limit=1", omitted: false)
        omitted.note("\(family)/supplements", omitted: true)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        omitted.note("\(family)/supplements?member_id=\(ana)", omitted: false)
        XCTAssertFalse(omitted.has(["supplements"], ana))
        XCTAssertTrue(omitted.has(["events"], ana))
        omitted.pageOpened()
        XCTAssertFalse(omitted.has(["events"], ana), "the next page reads its own lists")
        OfflineState.shared.markOffline(1)
        OfflineState.shared.markOnline()
        XCTAssertTrue(omitted.has(["events"], ana))
        omitted.show("22222222-2222-3333-4444-555555555555", [:])
        XCTAssertFalse(omitted.has(["events"], ana))
    }

    func testAWholeFamilysReadCountsForTheFamilyOnScreenOnly() {
        omitted.note("\(family)/events", omitted: true)
        omitted.show(fid, [:])
        XCTAssertTrue(omitted.has(["events"], nil))
        omitted.show("22222222-2222-3333-4444-555555555555", [:])
        XCTAssertFalse(omitted.has(["events"], nil))
    }

    func testAPageThatLeftEntriesOutIsKnownByItsOffset() {
        omitted.note("\(family)/records?limit=500&offset=500", omitted: true)
        XCTAssertTrue(omitted.pageLeftOut(fid, "records", offset: 500))
        XCTAssertFalse(omitted.pageLeftOut(fid, "records", offset: 0))
        XCTAssertFalse(omitted.pageLeftOut(fid, "documents", offset: 500))
    }

    func testTheNoteStaysWithTheRowsWhenTheKeyArrives() async {
        let path = "\(family)/records?member_id=\(ana)"
        let read = await withReadObservation("records", ana) { PrivateOmitted.shared.note(path, omitted: true) }
        PrivateOmitted.shared.keyArrived(fid)
        XCTAssertTrue(read.observation.privateLeftOut)
        let other = await withReadObservation("supplements", ana) { PrivateOmitted.shared.note(path, omitted: true) }
        XCTAssertFalse(other.observation.privateLeftOut)
        PrivateOmitted.shared.clear()
    }

    func testAnOfflineCopyKeepsItsNoteUntilThatCopyIsWrittenAgain() {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("omitted-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: dir) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: dir, key: { key })
        vault.setActiveScope("user", fid)
        XCTAssertTrue(VaultSync.writeCopy(vault, "user", fid, VaultDatasets.SUPPLEMENTS, "[]", omitted: true))
        XCTAssertTrue(VaultSync.writeCopy(vault, "user", fid, VaultDatasets.EVENTS, "[]", omitted: true))
        XCTAssertFalse(omitted.has(["supplements"], ana))
        OfflineState.shared.markOffline(1)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        // The private key arriving doesn't change what the copy holds, and neither does a restart.
        omitted.keyArrived(fid)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        omitted.clear()
        XCTAssertFalse(omitted.has(["supplements"], ana))
        VaultSync.showPrivateOmitted(vault, "user", fid)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        VaultSync.writeCopy(vault, "user", fid, VaultDatasets.SUPPLEMENTS, "[]", omitted: false)
        XCTAssertFalse(omitted.has(["supplements"], ana))
        XCTAssertTrue(omitted.has(["events"], ana))
    }
}
