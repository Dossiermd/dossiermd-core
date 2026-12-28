import CryptoKit
import XCTest
@testable import DossierMD

/// Twins: web readFailure.test.ts ↔ Android ui/ReadFailureTest.kt.
final class ReadFailureTests: XCTestCase {
    private let id = "c2959ed8-d071-45dd-970b-ad3570aeeae6"
    private let otherId = "e5cd389b-1ab0-475b-b2c9-7100b9a2fa88"
    private var directory: URL!
    private var vault: OfflineVault!
    private var tokens: TokenStore!

    override func setUp() async throws {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        try! tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("u", "f")
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    override func tearDown() async throws {
        tokens.clear()
        RepoStubURLProtocol.reset()
        await MainActor.run { OfflineState.shared.markOnline() }
        try? FileManager.default.removeItem(at: directory)
    }

    func testOnlyCanonicalUUID4IsAccepted() {
        XCTAssertEqual(sanitizeRequestId(id), id)
        for bad in [nil, "", "patient-name", id.uppercased(), "\(id),\(id)", "\(id)\nAuthorization: secret", "\(id)\n", String(repeating: "a", count: 4096), "c2959ed8-d071-15dd-970b-ad3570aeeae6", "c2959ed8-d071-45dd-770b-ad3570aeeae6"] {
            XCTAssertNil(sanitizeRequestId(bad))
        }
    }

    func testJSONClassifiesBeforeVaultEligibility() {
        for (status, kind) in [(500, ReadFailureKind.server), (503, .server), (401, .denied), (403, .denied), (404, .removed), (410, .removed), (422, .unavailable)] {
            XCTAssertEqual(readFailure(ApiError.http(status: status, body: "PRIVATE NOTE", contentType: "application/json", requestId: id, retryAfterSeconds: nil)), ReadFailure(kind: kind, requestId: id))
        }
        for status in [403, 502] {
            XCTAssertEqual(readFailure(ApiError.http(status: status, body: "PRIVATE", contentType: "text/html", requestId: id, retryAfterSeconds: nil)), ReadFailure(kind: .connection))
        }
        for reference in [nil, "bad", "\(id),\(id)"] {
            XCTAssertEqual(readFailure(ApiError.http(status: 503, body: "PRIVATE", contentType: "application/json", requestId: reference, retryAfterSeconds: nil)), ReadFailure(kind: .server))
        }
        XCTAssertEqual(readFailure(URLError(.timedOut)), ReadFailure(kind: .connection))
        XCTAssertEqual(readFailure(NSError(domain: "PRIVATE", code: 1)), ReadFailure(kind: .unavailable))
        XCTAssertEqual(readFailure(DecodingError.dataCorrupted(.init(codingPath: [], debugDescription: "PRIVATE"))), ReadFailure(kind: .unavailable))
    }

    /// Only the server's own key-epoch refusal says the keys changed.
    func testChangedKeysHaveTheirOwnSentence() {
        let changed = readFailure(VaultKeysChangedError())
        XCTAssertEqual(changed.kind, .keysChanged)
        XCTAssertEqual(readFailureMessage(changed), VAULT_KEYS_CHANGED)
        XCTAssertEqual(readFailure(ApiError.http(status: 428, body: "{}", contentType: "application/json", requestId: id, retryAfterSeconds: nil)).kind, .unavailable)
    }

    /// A saved copy that does not open is said to be unreadable, never "nothing saved" and never an
    /// empty list, after a failed attempt and while known offline alike. TWIN: Android ReadFailureTest.
    func testASavedCopyThatCannotBeOpenedIsReportedAsUnreadable() async throws {
        let unreadable = ReadFailure(kind: .savedCopy)
        let copy = "Couldn't reach DossierMD, and the copy saved on this device can't be opened. Try again when you're online."
        XCTAssertEqual(readFailureMessage(unreadable), copy)
        XCTAssertEqual(friendlyError(SavedCopyUnreadableError()), copy)
        XCTAssertTrue(OfflinePolicy.isUnreachable(SavedCopyUnreadableError()))
        let api = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}", headers: [:]) }

        func failure() async -> ReadFailure? {
            do { _ = try await api.notifications("f"); return nil } catch { return readFailure(error) }
        }
        XCTAssertFalse(vault.hasSnapshot("u", "f", VaultDatasets.NOTIFICATIONS))
        let absent = await failure()
        XCTAssertEqual(absent?.kind, .server, "no saved copy: the failed attempt's own answer")
        for damage in ["bytes", "json"] {
            vault.write("u", "f", VaultDatasets.NOTIFICATIONS, damage == "json" ? "not json" : "[]")
            if damage == "bytes" {
                try Data([2, 0]).write(to: directory.appendingPathComponent("u/f/\(VaultDatasets.NOTIFICATIONS).bin"))
            }
            XCTAssertTrue(vault.hasSnapshot("u", "f", VaultDatasets.NOTIFICATIONS))
            await MainActor.run { OfflineState.shared.markOnline() }
            // DossierMD's own answer is the cause; anything else was not reached.
            RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}", headers: [:]) }
            let answered = await failure()
            XCTAssertEqual(answered?.kind, .server, damage)
            await MainActor.run { OfflineState.shared.markOnline() }
            RepoStubURLProtocol.respond { _ in .init(status: 502, contentType: "text/html", body: "proxy", headers: [:]) }
            let attempted = await failure()
            XCTAssertEqual(attempted, unreadable, damage)
            await MainActor.run { OfflineState.shared.markOffline(nil) }
            let offline = await failure()
            XCTAssertEqual(offline, unreadable, damage)
        }
    }

    func testFullyReceivedMalformedJSONIsUnavailableWithoutAReference() async throws {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let reference = id
        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json", body: "[}", headers: ["X-Request-ID": reference])
        }
        do {
            _ = try await api.notifications("f")
            XCTFail("The real JSON decoder must reject the canned body")
        } catch {
            XCTAssertTrue(error is DecodingError)
            XCTAssertEqual(readFailure(error), ReadFailure(kind: .unavailable))
        }
        XCTAssertNotNil(tokens.accessBlocking())
    }

    func testExecuteAndBytesHandshakeCaptureOnlySanitizedJSONHeaders() async throws {
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        for (status, contentType, reference, expected) in [
            (500, "application/json", id, ReadFailure(kind: .server, requestId: id)),
            (503, "application/json", nil, ReadFailure(kind: .server)),
            (500, "application/json", "malformed", ReadFailure(kind: .server)),
            (403, "text/html", id, ReadFailure(kind: .connection)),
            (502, "text/html", id, ReadFailure(kind: .connection))
        ] {
            RepoStubURLProtocol.respond { _ in
                .init(status: status, contentType: contentType, body: "{}", headers: reference.map { ["X-Request-ID": $0] } ?? [:])
            }
            for streaming in [false, true] {
                do {
                    if streaming { _ = try await api.assistantChatStream("f", AssistantChatRequest(question: "q")) }
                    else { _ = try await api.notifications("f") }
                    XCTFail("HTTP error must propagate")
                } catch {
                    XCTAssertEqual(readFailure(error), expected)
                    XCTAssertEqual((error as? ApiError)?.requestId, contentType == "application/json" ? expected.requestId : nil)
                }
            }
            XCTAssertNotNil(tokens.accessBlocking())
        }
    }

    func testNestedAndInterleavedObservationsAreAttemptLocal() async {
        XCTAssertNil(ReadObservation.current)
        let firstId = id
        let secondId = otherId
        let outer = await withReadObservation {
            ReadObservation.current?.record(failure: ReadFailure(kind: .server, requestId: firstId), syncedAt: 123)
            async let child = withReadObservation {
                await Task.yield()
                ReadObservation.current?.record(failure: ReadFailure(kind: .server, requestId: secondId), syncedAt: 456)
                return "child"
            }
            return await child
        }
        XCTAssertEqual(outer.observation.failure?.requestId, id)
        XCTAssertEqual(outer.observation.syncedAt, 123)
        XCTAssertEqual(outer.value.observation.failure?.requestId, otherId)
        XCTAssertEqual(outer.value.observation.syncedAt, 456)
        let fresh = await withReadObservation { "fresh" }
        XCTAssertNil(fresh.observation.failure)
        XCTAssertNil(ReadObservation.current)
    }

    func testSavedJSONFailureKnownOfflineNoSnapshotAndLiveSuccess() async throws {
        vault.write("u", "f", VaultDatasets.NOTIFICATIONS, #"[{"id":"saved-notification","kind":"reminder","read":false,"shared":false}]"#)
        let fallback = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        let repo = DossierMDRepository(api: fallback, rawApi: ApiService(tokens: tokens, session: RepoStubURLProtocol.session()), tokens: tokens, vault: vault)
        let api = repo.api
        let reference = id
        RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}", headers: ["X-Request-ID": reference]) }
        let saved = try await withReadObservation { try await api.notifications("f") }
        XCTAssertEqual(saved.value.map(\.id), ["saved-notification"])
        XCTAssertEqual(saved.observation.failure, ReadFailure(kind: .server, requestId: id))
        XCTAssertEqual(saved.observation.syncedAt, vault.read("u", "f", VaultDatasets.NOTIFICATIONS)?.syncedAt)
        let offline = try await withReadObservation { try await api.notifications("f") }
        XCTAssertEqual(offline.observation.failure, ReadFailure(kind: .connection))
        await MainActor.run { OfflineState.shared.markOnline() }
        do {
            _ = try await withReadObservation { try await api.measurements("f") }
            XCTFail("No saved measurements: preserve HTTP failure")
        } catch { XCTAssertEqual(readFailure(error), ReadFailure(kind: .server, requestId: id)) }
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let live = try await withReadObservation { try await api.notifications("f") }
        XCTAssertNil(live.observation.failure)
        XCTAssertNil(live.observation.syncedAt)
        XCTAssertEqual(saved.observation.failure?.requestId, id)
        RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}") }
        let unobserved = try await api.notifications("f")
        XCTAssertEqual(unobserved.map(\.id), ["saved-notification"])
        XCTAssertNil(ReadObservation.current)
    }

    /// Rows shown from a copy keep saying that private entries are missing. TWIN: Android `OfflineVaultDomainReadTest`.
    func testACopyThatLacksPrivateEntriesSaysSoWithItsRows() async throws {
        defer { PrivateOmitted.shared.clear() }
        let api: ApiService = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}") }
        for omitted in [true, false] {
            XCTAssertTrue(VaultSync.writeCopy(vault, "u", "f", VaultDatasets.RECORDS, #"{"rows":[],"complete":true}"#, omitted: omitted))
            let read = try await readRecordsOrSaved(api, "f", memberId: "m1")
            XCTAssertEqual(read.observation.privateLeftOut, omitted)
        }
    }

    /// TWIN: Android `OfflineVaultDomainReadTest`.
    func testASavedCopyThatStopsAtItsLimitNeverAnswersAReadThatNeedsEveryRecord() async throws {
        let api: ApiService = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        let count = 2 * ALL_RECORDS_PAGE
        func save(complete: Bool) {
            let rows = (0..<count).map { #"{"id":"r\#($0)","member_id":"m1","record_type":"allergy","title":"Peanuts"}"# }
            vault.write("u", "f", VaultDatasets.RECORDS, #"{"complete":\#(complete),"rows":[\#(rows.joined(separator: ","))]}"#)
        }
        RepoStubURLProtocol.respond { _ in .init(status: 500, contentType: "application/json", body: "{}") }
        save(complete: false)
        for _ in 0..<2 { // the first read fails over from the network; the second is known to be offline
            do {
                _ = try await api.allRecords("f", memberId: "m1")
                XCTFail("a copy that may be incomplete answered a read that needs every record")
            } catch { XCTAssertTrue(error is IncompleteSavedCopyError) }
            let plain = try await api.records("f", memberId: "m1")
            XCTAssertEqual(plain.count, count)
        }
        save(complete: true)
        let whole = try await api.allRecords("f", memberId: "m1")
        XCTAssertEqual(whole.count, count)
        let family = try await api.allRecords("f")
        XCTAssertEqual(family.count, count)
        do {
            _ = try await api.records("f", memberId: "m1", limit: 500, offset: 500)
            XCTFail("a later page was answered from the saved copy")
        } catch { XCTAssertTrue(OfflinePolicy.isUnreachable(error)) }
    }

    func testOverlappingEndpointFallbackReferencesStaySeparate() async throws {
        vault.write("u", "f", VaultDatasets.NOTIFICATIONS, "[]")
        vault.write("u", "f", VaultDatasets.MEASUREMENTS, "[]")
        let fallback = OfflineFallbackApi(tokens: tokens, session: RepoStubURLProtocol.session(), vault: vault)
        let repo = DossierMDRepository(api: fallback, rawApi: ApiService(tokens: tokens, session: RepoStubURLProtocol.session()), tokens: tokens, vault: vault)
        let api = repo.api
        let firstId = id
        let secondId = otherId
        let bothArrived = DispatchGroup()
        bothArrived.enter()
        bothArrived.enter()
        RepoStubURLProtocol.respond { request in
            .init(status: 500, contentType: "application/json", body: "{}",
                  headers: ["X-Request-ID": request.url!.path.contains("notifications") ? firstId : secondId],
                  beforeResponse: {
                      bothArrived.leave()
                      XCTAssertEqual(bothArrived.wait(timeout: .now() + 30), .success)
                  })
        }
        async let notifications = withReadObservation { try await api.notifications("f") }
        async let measurements = withReadObservation { try await api.measurements("f") }
        let (first, second) = try await (notifications, measurements)
        XCTAssertEqual(first.observation.failure?.requestId, id)
        XCTAssertEqual(second.observation.failure?.requestId, otherId)
        await MainActor.run { OfflineState.shared.markOnline() }
        RepoStubURLProtocol.respond { _ in .init(status: 200, contentType: "application/json", body: "[]") }
        let fresh = try await withReadObservation { try await api.notifications("f") }
        XCTAssertNil(fresh.observation.failure)
        XCTAssertEqual(second.observation.failure?.requestId, otherId)
    }
}
