import CryptoKit
import XCTest
@testable import DossierMD

/// Each vault-sweep dataset is bounded at LONG (`OfflinePolicy.longRequestDeadline`), so one read
/// the server never answers cannot hold the whole sweep for URLSession's 600 s resource timeout.
/// Twin of Android VaultSync.refresh's per-dataset LONG_REQUEST_DEADLINE_MS.
final class VaultSyncTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data((0 ..< 32).map { UInt8($0) }))
    private var savedDeadline: TimeInterval = 0

    override func setUpWithError() throws {
        savedDeadline = VaultSync.fetchDeadline
        tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("vault-sync-test-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        VaultSync.fetchDeadline = savedDeadline
        try? FileManager.default.removeItem(at: tmp)
    }

    /// `records` never answers. The sweep gives up on it at the deadline, keeps the copy it already
    /// had, and goes on to write the datasets after it.
    func testAStalledDatasetDoesNotHoldTheSweep() async throws {
        VaultSync.fetchDeadline = 0.2
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        XCTAssertTrue(v.write("user-1", "family-1", VaultDatasets.RECORDS, "[\"seeded\"]"))

        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [StallRecordsURLProtocol.self]
        let api = ApiService(tokens: TokenStore(), session: URLSession(configuration: configuration))
        let me = try JSONDecoder().decode(Me.self, from: Data(StallRecordsURLProtocol.me.utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, flagResolution: .resolved)

        let start = Date()
        await VaultSync.refresh(api: api, vault: v, session: session)
        XCTAssertLessThan(Date().timeIntervalSince(start), 15, "the stalled read held the sweep")
        XCTAssertEqual(v.read("user-1", "family-1", VaultDatasets.RECORDS)?.json, "[\"seeded\"]",
                       "an expired read replaced the previous copy")
        XCTAssertEqual(v.read("user-1", "family-1", VaultDatasets.SUPPLEMENTS)?.json, "[]",
                       "the sweep stopped at the stalled dataset")
    }

    private func sweep(_ v: OfflineVault, careTeam: Bool = true) async throws {
        let api = ApiService(tokens: TokenStore(), session: RepoStubURLProtocol.session())
        let me = try JSONDecoder().decode(Me.self, from: Data(StallRecordsURLProtocol.me.utf8))
        await VaultSync.refresh(api: api, vault: v, session: Session(
            me: me, activeFamilyId: "family-1", selfMemberId: nil, featureFlags: ["care_team": careTeam], flagResolution: .resolved))
    }

    /// Answers a sweep: one person, one contact, and `records` records of which those from `failFrom` on fail.
    private func serve(records: Int = 0, failFrom: Int = .max) {
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            var body = path.hasSuffix("/me") ? StallRecordsURLProtocol.me : path.hasSuffix("/feature-flags") ? "{}" : "[]"
            if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Person","is_self":true,"journal_visibility":"private"}]"# }
            if path.hasSuffix("/care-providers") { body = #"[{"id":"cp-1","member_id":"m1","name":"Rosa Whitaker","roles":["emergency_contact"],"record_ids":[]}]"# }
            if path.hasSuffix("/records") {
                let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
                func value(_ name: String) -> Int { query.first { $0.name == name }?.value.flatMap(Int.init) ?? 0 }
                let from = value("offset")
                guard from < failFrom else { return .init(status: 502, contentType: "text/html", body: "") }
                let rows = (from..<max(from, min(from + value("limit"), records))).map { #"{"id":"r\#($0)","member_id":"m1","record_type":"note","title":"Note"}"# }
                body = "[\(rows.joined(separator: ","))]"
            }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }

    // TWIN: Android VaultSyncDatasetsTest.theCareTeamIsSavedOnlyWhileTheFeatureIsOn.
    func testTheCareTeamIsSavedOnlyWhileTheFeatureIsOn() async throws {
        defer { RepoStubURLProtocol.reset() }
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        serve()
        try await sweep(v)
        let saved = try XCTUnwrap(v.read("user-1", "family-1", VaultDatasets.CARE_PROVIDERS)?.json)
        XCTAssertEqual(try JSONDecoder().decode([CareProviderOut].self, from: Data(saved.utf8)).map(\.id), ["cp-1"])
        try await sweep(v, careTeam: false)
        XCTAssertFalse(v.hasSnapshot("user-1", "family-1", VaultDatasets.CARE_PROVIDERS))
    }

    // TWIN: Android VaultSyncDatasetsTest.aRosterWithAPersonLiftsTheirRefusal.
    func testARosterWithAPersonLiftsTheirRefusal() async throws {
        defer { RepoStubURLProtocol.reset() }
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        for person in ["m1", "gone"] { v.refusedPeople.refuse("user-1", "family-1", person, 404) }
        serve()
        try await sweep(v)
        XCTAssertEqual(try v.refusedPeople.of("user-1", "family-1"), ["gone": 404])
    }

    // TWIN: Android VaultSyncDatasetsTest.thePerPersonCopiesOfSomeoneWhoLeftAreDeleted.
    func testThePerPersonCopiesOfSomeoneWhoLeftAreDeleted() async throws {
        defer { RepoStubURLProtocol.reset() }
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", VaultDatasets.MEMBERS, #"[{"id":"m1"},{"id":"gone"}]"#)
        func copies(_ person: String) -> [String] {
            [VaultDatasets.hubList(person), VaultDatasets.hubLayout("\(person)-hub"), VaultDatasets.hubData("\(person)-hub", "90d"),
             VaultDatasets.hubLayout("\(person)-old"), VaultDatasets.hubData("\(person)-old", "30d"), VaultDatasets.hubAccess(person), SUMMARY_SNAPSHOT_PREFIX + person]
        }
        for person in ["m1", "gone", "earlier"] {
            for name in copies(person) { v.write("user-1", "family-1", name, #"{"member_id":"\#(person)"}"#) }
            v.write("user-1", "family-1", VaultDatasets.hubList(person), #"[{"id":"\#(person)-hub","member_id":"\#(person)"}]"#)
        }
        v.write("user-1", "family-1", VaultDatasets.journalDraft("gone", "2026-12-01"), "{}")
        serve()
        // While the saved copies can't be opened, nothing tells whose they are: none is deleted.
        let files = try XCTUnwrap(FileManager.default.enumerator(at: tmp, includingPropertiesForKeys: nil)).compactMap { $0 as? URL }
        try Data("x".utf8).write(to: XCTUnwrap(files.first { $0.lastPathComponent == VaultDatasets.MEMBERS + ".bin" }))
        try await sweep(v)
        for name in copies("gone") { XCTAssertTrue(v.hasSnapshot("user-1", "family-1", name), name) }
        try await sweep(v)
        // "earlier" is in neither roster: they left before the last sweep.
        for name in copies("gone") + copies("earlier") { XCTAssertFalse(v.hasSnapshot("user-1", "family-1", name), name) }
        for name in copies("m1") { XCTAssertTrue(v.hasSnapshot("user-1", "family-1", name), name) }
        XCTAssertTrue(v.hasSnapshot("user-1", "family-1", VaultDatasets.journalDraft("gone", "2026-12-01")))
    }

    // TWIN: Android VaultSyncDatasetsTest.aDamagedListOfRefusalsKeepsTheRosterJustRead.
    func testADamagedListOfRefusalsKeepsTheRosterJustRead() async throws {
        defer { RepoStubURLProtocol.reset() }
        let before = OfflineVault(baseDir: tmp) { [key] in key }
        before.setActiveScope("user-1", "family-1")
        before.refusedPeople.refuse("user-1", "family-1", "gone", 404)
        let list = tmp.appendingPathComponent("user-1").appendingPathComponent("family-1").appendingPathComponent("\(VaultDatasets.REFUSED_PEOPLE).bin")
        try Data(repeating: 0, count: 40).write(to: list)
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        serve()
        try await sweep(v)
        XCTAssertTrue(v.hasSnapshot("user-1", "family-1", VaultDatasets.MEMBERS))
        XCTAssertEqual(try v.refusedPeople.of("user-1", "family-1"), [:])
    }

    // TWIN: Android VaultSyncDatasetsTest.aContactChangedDuringASweepKeepsItsNewNumber.
    func testAContactChangedDuringASweepKeepsItsNewNumber() async throws {
        defer { RepoStubURLProtocol.reset() }
        func contact(_ phone: String) -> String {
            #"{"id":"cp-1","member_id":"m1","name":"Rosa Whitaker","phone":"\#(phone)","roles":["emergency_contact"],"record_ids":[]}"#
        }
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        v.setActiveScope("user-1", "family-1")
        v.write("user-1", "family-1", VaultDatasets.CARE_PROVIDERS, "[\(contact("555-0123"))]")
        let changed = try JSONDecoder().decode(CareProviderOut.self, from: Data(contact("555-0199").utf8))
        let old = "[\(contact("555-0123"))]"
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            var body = path.hasSuffix("/me") ? StallRecordsURLProtocol.me : path.hasSuffix("/feature-flags") ? "{}" : "[]"
            if path.hasSuffix("/care-providers") {
                v.editRows("user-1", "family-1", VaultDatasets.CARE_PROVIDERS, "cp-1", changed)
                body = old
            }
            return .init(status: 200, contentType: "application/json", body: body)
        }
        try await sweep(v)
        let saved = try XCTUnwrap(v.read("user-1", "family-1", VaultDatasets.CARE_PROVIDERS)?.json)
        XCTAssertEqual(try JSONDecoder().decode([CareProviderOut].self, from: Data(saved.utf8)).map(\.phone), ["555-0199"])
    }

    // TWIN: Android VaultSyncDatasetsTest.everyPageOfTheRecordsIsSavedOrTheCopySaysItStops.
    func testEveryPageOfTheRecordsIsSavedOrTheCopySaysItStops() async throws {
        defer { RepoStubURLProtocol.reset() }
        let v = OfflineVault(baseDir: tmp) { [key] in key }
        func copy() throws -> RecordsSnapshot {
            try JSONDecoder().decode(RecordsSnapshot.self, from: Data(XCTUnwrap(v.read("user-1", "family-1", VaultDatasets.RECORDS)).json.utf8))
        }
        serve(records: 4_500)
        try await sweep(v)
        XCTAssertEqual(try copy().rows.count, 4_500)
        XCTAssertTrue(try copy().complete)
        serve(records: 4_600, failFrom: ALL_RECORDS_PAGE - 1)
        try await sweep(v)
        XCTAssertEqual(try copy().rows.count, 4_500, "a page that fails keeps the copy before")
        serve(records: 30_000)
        try await sweep(v)
        XCTAssertFalse(try copy().complete)
        XCTAssertTrue((10_000...12_000).contains(try copy().rows.count))
    }
}

/// Answers every sweep GET from memory except `records`, which it never answers.
private final class StallRecordsURLProtocol: URLProtocol {
    static let me = #"{"id":"user-1","email":"test@example.com","display_name":"Person","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let path = request.url?.path ?? ""
        if path.hasSuffix("/records") { return }
        let body = path.hasSuffix("/me") ? Self.me : path.hasSuffix("/feature-flags") ? "{}" : "[]"
        let response = HTTPURLResponse(url: request.url!, statusCode: 200, httpVersion: "HTTP/1.1",
                                       headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}
