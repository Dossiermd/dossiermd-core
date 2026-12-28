import Combine
import CryptoKit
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
        omitted.clear()
        XCTAssertFalse(omitted.has(["hub-data/hub-1"], nil))
    }

    private func read(_ list: OpenList?) throws {
        let list = try XCTUnwrap(list)
        omitted.answered(list, omitted.begin(list))
    }

    /// A render makes spare lists that never read anything; they must not cause another render.
    func testAListThatNeverReadAnnouncesNothing() async throws {
        let list = OpenList()
        omitted.show(fid, ["supplements": "supplements"])
        _ = omitted.begin(list)
        omitted.backOnline()
        try await Task.sleep(nanoseconds: 50_000_000)
        var announced = 0
        let watch = omitted.objectWillChange.sink { announced += 1 }
        for _ in 0..<3 { _ = OpenList() }
        try await Task.sleep(nanoseconds: 50_000_000)
        XCTAssertEqual(announced, 0)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        watch.cancel()
        withExtendedLifetime(list) {}
    }

    private func waitForSweep(after recovery: Int) async throws {
        for _ in 0..<200 where OfflineState.shared.recoveryVersion == recovery {
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        XCTAssertEqual(OfflineState.shared.recoveryVersion, recovery + 1, "the open lists are read again")
    }

    func testTheNoteStaysWhenTheKeyArrivesUntilEveryOpenListIsReadAgain() async throws {
        let recovery = OfflineState.shared.recoveryVersion
        let records = OpenList()
        var events: OpenList? = OpenList()
        omitted.note("\(family)/records?member_id=\(ana)", omitted: true)
        omitted.answered(records, omitted.begin(records))
        try read(events)
        omitted.keyArrived(fid.uppercased())
        try await waitForSweep(after: recovery)
        // A read beside the page's own, such as the background copy, says nothing about its rows.
        omitted.note("\(family)/records?member_id=\(ana)", omitted: false)
        XCTAssertTrue(omitted.has(["records"], ana))
        // Under another page the short rows don't count, and on the way back they do.
        try read(events)
        omitted.cover(records, true)
        XCTAssertFalse(omitted.has(["records"], ana))
        // Nor when the connection comes back and the page on top is read again.
        OfflineState.shared.markOffline(1)
        OfflineState.shared.markOnline()
        XCTAssertFalse(omitted.has(["records"], ana))
        omitted.cover(records, false)
        XCTAssertTrue(omitted.has(["records"], ana))
        events = nil
        omitted.answered(records, omitted.begin(records))
        XCTAssertFalse(omitted.has(["records"], ana))
    }

    func testAReadSentBeforeTheKeyArrivedIsAskedForAgainOnce() async throws {
        let sentAt = omitted.arrivals
        let list = OpenList()
        _ = omitted.begin(list) // the page's first read, still on its way
        omitted.keyArrived(fid)
        let recovery = OfflineState.shared.recoveryVersion
        omitted.note("\(family)/records?member_id=\(ana)", omitted: true, sentAt: sentAt)
        omitted.note("\(family)/events?member_id=\(ana)", omitted: true, sentAt: sentAt)
        try await waitForSweep(after: recovery)
        XCTAssertTrue(omitted.pageLeftOut(fid, "events", offset: 0), "paging still knows the page was short")
        XCTAssertTrue(omitted.has(["records"], ana))
        XCTAssertTrue(omitted.has(["events"], ana))
        omitted.answered(list, omitted.begin(list))
        XCTAssertFalse(omitted.has(["records", "events"], ana))
    }

    func testRowsFromAnOfflineCopyKeepTheirNoteOnlineUntilTheListIsRead() {
        let list = OpenList()
        omitted.show(fid, ["supplements": "supplements"])
        XCTAssertFalse(omitted.has(["supplements"], ana))
        OfflineState.shared.markOffline(1)
        let offline = omitted.begin(list) // its first read, which can fail over to the copy
        OfflineState.shared.markOnline()
        XCTAssertTrue(omitted.has(["supplements"], ana))
        // An answer asked for while offline is still the copy.
        omitted.answered(list, offline)
        XCTAssertTrue(omitted.has(["supplements"], ana))
        omitted.answered(list, omitted.begin(list))
        XCTAssertFalse(omitted.has(["supplements"], ana))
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
