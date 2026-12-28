import CryptoKit
import XCTest
@testable import DossierMD

/// A person DossierMD itself refused to show must not come back from the phone's saved copy when the
/// connection drops, after a restart included, until DossierMD answers for them again.
/// TWIN: Android RefusedPeopleTest.
final class RefusedPeopleTests: XCTestCase {
    private var directory: URL!
    private var vault: OfflineVault!
    private var tokens: TokenStore!
    private let key = SymmetricKey(size: .bits256)
    private var phoneLocked = false

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        restart()
        vault.setActiveScope("u", "f")
        vault.write("u", "f", VaultDatasets.MEMBERS, "[\(member("m1")),\(member("m2"))]")
        vault.write("u", "f", VaultDatasets.RECORDS, #"{"complete":true,"rows":[\#(record("m1")),\#(record("m2"))]}"#)
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        tokens.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        try? FileManager.default.removeItem(at: directory)
    }

    private func member(_ id: String) -> String { #"{"id":"\#(id)","display_name":"Person \#(id)","is_self":false,"journal_visibility":"private"}"# }
    private func record(_ id: String) -> String { #"{"id":"r-\#(id)","member_id":"\#(id)","record_type":"allergy","title":"Peanuts"}"# }
    private func restart() { vault = OfflineVault(baseDir: directory) { [weak self, key] in self?.phoneLocked == true ? nil : key } }

    /// The server's answers for one person and for the roster; nil is a proxy that can't reach it.
    private func serve(person: (Int, String)? = nil, roster: String? = nil, type: String = "application/json") {
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            if path.hasSuffix("/members/m1"), let person { return .init(status: person.0, contentType: type, body: person.1) }
            if path.hasSuffix("/members"), let roster { return .init(status: 200, contentType: "application/json", body: roster) }
            return .init(status: 502, contentType: "text/html", body: "<html></html>")
        }
    }

    private func read<T>(_ call: (ApiService) async throws -> T) async -> Result<T, Error> {
        await MainActor.run { OfflineState.shared.markOnline() }
        let api = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        do { return .success(try await call(api)) } catch { return .failure(error) }
    }

    /// The status of DossierMD's own answer, or nil for anything else.
    private func status<T>(_ call: (ApiService) async throws -> T) async -> Int? {
        guard case .failure(let error) = await read(call), OfflinePolicy.isApiRejection(error, statusCodes: [403, 404]) else { return nil }
        return (error as? ApiError)?.status
    }
    private func seen() async -> Int? { await status { try await $0.records("f", memberId: "m1") } }
    private func refuse(_ code: Int = 404, _ body: String = #"{"detail":"Member not found"}"#, type: String = "application/json") async {
        serve(person: (code, body), type: type)
        _ = await read { try await $0.member("f", "m1") }
        serve()
    }

    func testARefusedPersonStaysHiddenWithoutAConnectionAndAfterARestart() async throws {
        serve()
        let before = await seen()
        XCTAssertNil(before)
        for code in [404, 403] {
            await refuse(code, #"{"detail":"Not a member of this family"}"#)
            for again in [false, true] {
                if again { restart() }
                let records = await seen()
                XCTAssertEqual(records, code)
                let person = await status { try await $0.member("f", "m1") }
                XCTAssertEqual(person, code)
                let people = try await read { try await $0.members("f") }.get()
                XCTAssertEqual(people.map(\.id), ["m2"])
                let rows = try await read { try await $0.records("f") }.get()
                XCTAssertEqual(rows.map(\.id), ["r-m2"])
                // Without their rows, the copy no longer holds every record of the family.
                do {
                    _ = try await read { try await $0.allRecords("f") }.get()
                    XCTFail("a copy without someone's rows answered for the whole family")
                } catch { XCTAssertTrue(error is IncompleteSavedCopyError) }
            }
        }
    }

    func testEverySavedReadAboutARefusedPersonIsRefusedNeverEmpty() async {
        await refuse()
        func check<T>(_ name: String, _ call: (ApiService, String) async throws -> T) async {
            let refused = await status { try await call($0, "m1") }
            XCTAssertEqual(refused, 404, name)
            let other = await status { try await call($0, "m2") }
            XCTAssertNil(other, "\(name) of someone else")
        }
        await check("records") { try await $0.records("f", memberId: $1) }
        await check("all records") { try await $0.allRecords("f", memberId: $1) }
        await check("care team") { try await $0.careProviders("f", memberId: $1, limit: 500, cursor: nil) }
        await check("supplements") { try await $0.supplements("f", memberId: $1) }
        await check("doses taken") { try await $0.supplementIntakes("f", memberId: $1) }
        await check("measurements") { try await $0.measurements("f", memberId: $1) }
        await check("measurement index") { try await $0.measurementIndex("f", memberId: $1) }
        await check("events") { try await $0.events("f", memberId: $1) }
        await check("injections") { try await $0.doses("f", memberId: $1) }
        await check("sleep") { try await $0.sleepEntries("f", memberId: $1) }
        await check("food") { try await $0.foodEntries("f", memberId: $1, start: nil, end: nil, limit: 500, cursor: nil) }
        await check("food history") { try await ($0 as! OfflineFallbackApi).foodHistory("f", memberId: $1, start: "2026-01-01", end: "2026-01-02") }
        await check("hubs") { try await $0.memberHubs("f", $1) }
    }

    func testOnlyAnAnswerAskedForAfterTheRefusalBringsAPersonBack() async {
        let early = vault.refusedPeople.epoch
        await refuse()
        vault.refusedPeople.answered("u", "f", ["m1"], asked: early)
        var status = await seen()
        XCTAssertEqual(status, 404)

        // A roster without them changes nothing; one with them does.
        serve(roster: "[\(member("m2"))]")
        _ = await read { try await $0.members("f") }
        serve()
        status = await seen()
        XCTAssertEqual(status, 404)
        serve(roster: "[\(member("m1"))]")
        _ = await read { try await $0.members("f") }
        serve()
        restart()
        status = await seen()
        XCTAssertNil(status)

        await refuse()
        serve(person: (200, member("m1")))
        _ = await read { try await $0.member("f", "m1") }
        serve()
        status = await seen()
        XCTAssertNil(status)
    }

    func testAnAnswerThatIsNotAboutThePersonSetsNothing() async {
        for (code, body, type) in [
            (403, "<html>Sign in to Guest Wi-Fi</html>", "text/html"),
            (404, "<html>Not found</html>", "text/html"),
            (401, #"{"detail":"Not authenticated"}"#, "application/json"),
            (403, #"{"detail":{"code":"security_hold","message":"Not yet"}}"#, "application/json"),
            (500, #"{"detail":"Internal error"}"#, "application/json"),
        ] {
            await refuse(code, body, type: type)
            let status = await seen()
            XCTAssertNil(status, "\(code) \(body)")
        }
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.REFUSED_PEOPLE))
    }

    private func file(_ dataset: String) -> URL {
        directory.appendingPathComponent("u").appendingPathComponent("f").appendingPathComponent("\(dataset).bin")
    }

    func testARefusalThatCannotBeSavedLeavesNothingToShowAfterARestart() async throws {
        // A directory in its place: the file can't be written.
        try FileManager.default.createDirectory(at: file(VaultDatasets.REFUSED_PEOPLE).appendingPathComponent("x"), withIntermediateDirectories: true)
        await refuse()
        let status = await seen()
        XCTAssertEqual(status, 404)
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.MEMBERS))
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.RECORDS))
    }

    func testAListOfRefusalsThatDoesNotOpenShowsNobodyUntilDossierMDAnswers() async throws {
        await refuse()
        try Data(repeating: 0, count: 40).write(to: file(VaultDatasets.REFUSED_PEOPLE))
        restart()
        guard case .failure(let error) = await read({ try await $0.members("f") }) else { return XCTFail("a saved person was shown") }
        XCTAssertTrue(error is SavedCopyUnreadableError)
        serve(roster: "[\(member("m2"))]")
        _ = await read { try await $0.members("f") }
        // Whoever was on the list is unknown, so the older copies are gone.
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.RECORDS))
    }

    func testAListThatCannotBeOpenedWhileThePhoneIsLockedIsNotDamage() async {
        await refuse()
        restart()
        phoneLocked = true
        serve(roster: "[\(member("m1"))]")
        _ = await read { try await $0.members("f") }
        serve()
        phoneLocked = false
        let status = await seen()
        XCTAssertEqual(status, 404)
        XCTAssertTrue(vault.hasSnapshot("u", "f", VaultDatasets.RECORDS))
    }

    func testAHubAskedForBeforeTheRefusalIsNotShownFromTheCopyAfterIt() async {
        vault.write("u", "f", VaultDatasets.hubData("h", "90d"), #"{"window":{"start":"2026-08-01T00:00:00Z","end":"2026-09-28T23:59:59Z","preset":"90d"},"tz":"UTC","generated_at":"2026-09-28T12:00:00Z","tiles":[]}"#)
        let body = HubDataRequest(hub_id: "h", window: HubWindow(preset: "90d"))
        serve()
        guard case .success = await read({ try await $0.hubData("f", "m1", body) }) else { return XCTFail("the saved hub was not shown") }
        RepoStubURLProtocol.respond { [vault] _ in
            vault!.refusedPeople.refuse("u", "f", "m1", 403)
            return .init(status: 502, contentType: "text/html", body: "")
        }
        guard case .failure = await read({ try await $0.hubData("f", "m1", body) }) else { return XCTFail("a refused person's hub was shown") }
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.hubAccess("m1")))
    }

    func testAnExplanationOnTheWireIsNotSavedAfterTheRefusal() async throws {
        let cache = RecordExplanationCache(vault)
        let stamp = vault.scopeStamp()
        let asked = try cache.revision(stamp)
        await refuse()
        XCTAssertThrowsError(try cache.withRevision(stamp, asked) {}) { XCTAssertTrue($0 is ExplanationFenceMoved) }
    }

    func testARefusalForAnotherFamilyOrAfterSignOutWritesNothing() {
        vault.refusedPeople.refuse("u", "other", "m1", 404)
        vault.wipeAll()
        vault.refusedPeople.refuse("u", "f", "m1", 404)
        XCTAssertNil(vault.refusedPeople.known("u", "f"))
        XCTAssertFalse(FileManager.default.fileExists(atPath: file(VaultDatasets.REFUSED_PEOPLE).path))
    }

    func testRowsAreLeftOutWhereverTheyStandInASavedAnswer() throws {
        let refused: Set<String> = ["m1"]
        XCTAssertEqual(try withoutPeople(#"[{"id":"m1"},{"id":"m2"}]"#, refused, VaultDatasets.MEMBERS), #"[{"id":"m2"}]"#)
        XCTAssertEqual(try withoutPeople(#"{"rows":[{"member_id":"m1"},{"member_id":"m2"}]}"#, refused, VaultDatasets.RECORDS)?.contains(#""people_left_out":true"#), true)
        XCTAssertEqual(try withoutPeople(#"[{"member_id":null}]"#, refused, VaultDatasets.NOTIFICATIONS), #"[{"member_id":null}]"#)
        XCTAssertNil(try withoutPeople(#"{"id":"h","member_id":"m1"}"#, refused, VaultDatasets.hubLayout("h")))
        XCTAssertNotNil(try withoutPeople(#"{"id":"h","member_id":"m2"}"#, refused, VaultDatasets.hubLayout("h")))
    }
}
