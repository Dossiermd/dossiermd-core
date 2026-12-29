import XCTest
@testable import DossierMD

// Twin: android/app/src/test/java/com/dossiermd/ui/HubShortcutsTest.kt.
final class HubShortcutsTests: XCTestCase {
    private func record(_ id: String, title: String = "Asthma", privateRecord: Bool = false) throws -> RecordOut {
        let data = try JSONSerialization.data(withJSONObject: [
            "id": id, "member_id": "m1", "record_type": "condition", "title": title,
            "exclude_from_processing": privateRecord,
        ])
        return try JSONDecoder().decode(RecordOut.self, from: data)
    }

    private func hub(_ record: RecordOut) -> HubSummaryOut {
        var result = HubSummaryOut(id: record.id, member_id: record.member_id, record_id: record.id, title: record.title)
        result.inherited_private = record.exclude_from_processing
        return result
    }

    func testInheritedPrivacyHidesOnlyLauncherPublication() {
        var saved = HubSummaryOut(id: "private", member_id: "m", title: "Private")
        XCTAssertEqual([saved], pinnedHubs(["private"], [saved]))
        XCTAssertTrue(launcherHubs(["private"], [saved], [], 4).isEmpty)
        saved.inherited_private = false
        XCTAssertEqual([saved], launcherHubs(["private"], [saved], [], 4))
    }

    func testServerHubPinsAcceptLegacyRecordIdsAndLauncherPrivacyFailsClosed() throws {
        let custom = HubSummaryOut(id: "my-hub", member_id: "m", record_id: "old-record", title: "Mine")
        XCTAssertEqual([custom], pinnedHubs(["old-record", "my-hub"], [custom]))
        var hidden = custom; hidden.hidden = true
        XCTAssertTrue(pinnedHubs(["my-hub"], [hidden]).isEmpty)
        XCTAssertTrue(launcherHubs(["my-hub"], [custom], [], 4).isEmpty)
        XCTAssertTrue(isAllowedPendingRoute(hubRoute("r:rec:0")))
        XCTAssertTrue(isAllowedPendingRoute(hubRoute("r:rec:0", checkin: true)))
        XCTAssertFalse(isAllowedPendingRoute("hubs/%2e%2e"))
        XCTAssertEqual(hubRoute("r:rec:0"), hubShortcutRoute("hub", hubRoute("r:rec:0")))
    }

    func testRemovingAServerHubAlsoRemovesItsLegacyAndRedirectedPins() {
        let ids = ["other", "record", "r:record:0", "uuid", "record"]
        XCTAssertEqual(["other"], toggledFavoriteHubs(ids, "uuid", aliases: ["record", "r:record:0"]))
        XCTAssertEqual(["other"], toggledFavoriteHubs(["other", "record"], "uuid", aliases: ["record"]))
        XCTAssertEqual(["other", "uuid"], toggledFavoriteHubs(["other"], "uuid", aliases: ["record"]))
    }

    func testVirtualFavouriteResolvesToItsCustomisedServerId() async throws {
        let current = HubSummaryOut(id: "uuid", member_id: "m", record_id: "record", title: "Mine")
        let api = HubFavoriteRedirectApi()
        let snapshot = try await resolveHubFavorites(api, "f", ["r:record:0", "record", "uuid"], [current])
        XCTAssertEqual(["r:record:0": "uuid", "record": "uuid", "uuid": "uuid"], snapshot.aliases)
        XCTAssertEqual([current], pinnedHubs(["r:record:0", "record", "uuid"], snapshot.hubs, aliases: snapshot.aliases))
        XCTAssertEqual(["r:record:0"], api.requestedIds)
    }

    func testRevertingToAVirtualHubReplacesItsOlderFavouriteRedirect() async throws {
        let virtual = HubSummaryOut(id: "r:record:0", member_id: "m", record_id: "record", title: "Mine")
        let api = HubFavoriteRedirectApi()
        let snapshot = try await resolveHubFavorites(api, "f", [virtual.id], [virtual])
        var aliases = [virtual.id: "old-uuid"]
        aliases.merge(snapshot.aliases, uniquingKeysWith: { _, new in new })
        XCTAssertEqual([virtual], pinnedHubs([virtual.id], [virtual], aliases: aliases))
        XCTAssertTrue(api.requestedIds.isEmpty)
    }

    func testAPrivateHubWithoutItsKeyLeavesTheOtherPinsWorking() async throws {
        let current = HubSummaryOut(id: "uuid", member_id: "m", record_id: "record", title: "Mine")
        let api = HubFavoriteRedirectApi()
        api.refusals["r:private:0"] = .http(status: 428, body: #"{"detail":{"code":"vault_private_key_required"}}"#, contentType: "application/json")
        let ids = ["r:private:0", "r:record:0"]
        let snapshot = try await resolveHubFavorites(api, "f", ids, [current])
        XCTAssertEqual(["r:record:0": "uuid"], snapshot.aliases)
        XCTAssertEqual(["r:private:0"], snapshot.needKey)
        XCTAssertEqual([current], pinnedHubs(ids, snapshot.hubs, aliases: snapshot.aliases))
        // Its star stays in the list that the next star writes.
        XCTAssertEqual(["r:private:0"], toggledFavoriteHubs(ids, "uuid", aliases: ["r:record:0"]))
    }

    func testAStarMayStandOnlyForAHubOfItsCondition() {
        let ids = ["r:record:1", "record", "r:record-2:0", "uuid"]
        XCTAssertEqual(["r:record:1", "record"], starsOfCondition(ids, "record"))
        XCTAssertEqual([], starsOfCondition(ids, nil))
    }

    @MainActor func testStarsThatNeedTheKeyAreForgottenOnceAnswered() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"u@example.com","display_name":"Test","units":[],"favorite_hubs":["r:record:0"]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "f", selfMemberId: nil, flagResolution: .resolved)
        let favorites = HubShortcutFavorites()
        _ = favorites.sync(session)
        let epoch = HubLauncherShortcuts.sessionEpoch()
        favorites.rememberAliases(["r:record:0": "uuid"], session, epoch: epoch)
        favorites.rememberAliases([:], session, epoch: epoch, needKey: ["r:record:0"])
        XCTAssertEqual(["r:record:0"], favorites.needKey(session))
        XCTAssertTrue(favorites.aliases(session).isEmpty)
        // A read that didn't ask for the star leaves it as it is.
        favorites.rememberAliases(["other": "uuid"], session, epoch: epoch)
        XCTAssertEqual(["r:record:0"], favorites.needKey(session))
        favorites.rememberAliases([:], session, epoch: epoch, removed: ["r:record:0"])
        XCTAssertTrue(favorites.needKey(session).isEmpty)
    }

    func testAnyOtherRefusalOfAPinStillFailsTheWholeResolution() async throws {
        for (status, body) in [(428, #"{"detail":{"code":"vault_locked"}}"#), (403, #"{"detail":"Refused"}"#)] {
            let api = HubFavoriteRedirectApi()
            api.refusals["r:private:0"] = .http(status: status, body: body, contentType: "application/json")
            do {
                _ = try await resolveHubFavorites(api, "f", ["r:private:0"], [])
                XCTFail("Expected the refusal to be thrown")
            } catch let error as ApiError {
                XCTAssertEqual(status, error.status)
            }
        }
    }

    func testAConditionPinTheListLeavesOutIsAskedFor() async throws {
        let record = "0a0b0101-0000-4000-8000-000000000202"
        let api = HubFavoriteRedirectApi()
        let snapshot = try await resolveHubFavorites(api, "f", [record, "0a0b0101-0000-4000-8000-000000000303"], [], condition: record)
        XCTAssertEqual([record: "uuid"], snapshot.aliases)
        XCTAssertEqual([record], api.requestedIds)
    }

    func testMalformedVirtualPinsNeverBecomeHubRequests() async throws {
        let api = HubFavoriteRedirectApi()
        let snapshot = try await resolveHubFavorites(api, "f", ["opaque", "r:../outside:0", "r:record:bad"], [])
        XCTAssertTrue(snapshot.aliases.isEmpty)
        XCTAssertTrue(api.requestedIds.isEmpty)
    }

    func testToggleAddsAtTheEndAndDeduplicates() {
        XCTAssertEqual(toggledFavoriteHubs(["d", "d"], "a"), ["d", "a"])
    }

    func testToggleRemovesEveryCopyWithoutReorderingOtherPins() {
        XCTAssertEqual(toggledFavoriteHubs(["d", "a", "a", "opaque", "d"], "a"), ["d", "opaque"])
    }

    func testToggleCapsTheWholeReplacementAtFifty() {
        let ids = (1...50).map { "id-\($0)" }
        XCTAssertEqual(toggledFavoriteHubs(ids, "extra"), ids)
        XCTAssertEqual(toggledFavoriteHubs(ids + ["extra"], "new"), ids)
    }

    func testRemovingFromAFullListMakesRoomForTheNextPin() {
        let ids = (1...50).map { "id-\($0)" }
        XCTAssertEqual(toggledFavoriteHubs(toggledFavoriteHubs(ids, "id-1"), "new"), Array(ids.dropFirst()) + ["new"])
    }

    func testResolutionDropsStaleAndUnsupportedIdsAndKeepsPinOrder() throws {
        let asthma = try record("a")
        let diabetes = try record("d", title: "Type 2 diabetes")
        XCTAssertEqual(pinnedHubs(["gone", "d", "note", "unknown", "a", "d"], [asthma, diabetes].map(hub)).map(\.id), ["d", "a"])
    }

    func testResolutionDoesNotDropEndedOrPrivateConditionsOrOtherPeople() throws {
        var ended = try record("a", privateRecord: true); ended.ended_on = "2026-09-01"
        var diabetes = try record("d", title: "Type 2 diabetes"); diabetes.member_id = "m2"
        XCTAssertEqual(pinnedHubs(["a", "d"], [ended, diabetes].map(hub)), [ended, diabetes].map(hub))
    }

    func testLauncherExcludesPrivateBeforeApplyingTheLimit() throws {
        let privateRecord = try record("a", privateRecord: true)
        let diabetes = try record("d", title: "Type 2 diabetes")
        XCTAssertEqual(launcherHubs(["a", "d"], [privateRecord, diabetes].map(hub), [privateRecord, diabetes], 1), [hub(diabetes)])
        XCTAssertEqual(pinnedHubs(["a", "d"], [privateRecord, diabetes].map(hub)), [privateRecord, diabetes].map(hub))
    }

    func testLauncherKeepsOrderAndCapsAtFourOrTheActivityLimit() throws {
        let records = try (1...6).map { try record("id-\($0)") }
        let ids = records.reversed().map(\.id)
        XCTAssertEqual(launcherHubs(ids, records.map(hub), records, 10).map(\.id), ["id-6", "id-5", "id-4", "id-3"])
        XCTAssertEqual(launcherHubs(ids, records.map(hub), records, 2).map(\.id), ["id-6", "id-5"])
        XCTAssertTrue(launcherHubs(ids, records.map(hub), records, 0).isEmpty)
    }

    func testPlainHubAndExistingCheckinAreAcceptedPendingRoutes() {
        XCTAssertTrue(isAllowedPendingRoute("condition/a-123"))
        XCTAssertTrue(isAllowedPendingRoute("condition/a-123?do=checkin"))
    }

    func testPendingRoutesStripUnknownFieldsButRejectTraversalAndExtraSegments() {
        for (input, expected) in [("condition/a?do=evil", "condition/a"), ("condition/a?", "condition/a"),
                                  ("condition/a#fragment", "condition/a"), ("condition/a?do=checkin&x=1", "condition/a?do=checkin")] {
            XCTAssertEqual(pendingNavDestination(input), expected)
            XCTAssertTrue(isAllowedPendingRoute(input))
        }
        for route in ["condition/../x", "condition/a/extra", "condition/", "condition/%2e%2e"] {
            XCTAssertFalse(isAllowedPendingRoute(route), route)
        }
    }

    func testLauncherActionAcceptsOnlyAHubWithAPlainConditionRoute() {
        XCTAssertEqual(hubShortcutRoute("hub", "condition/a-123"), "condition/a-123")
        XCTAssertNil(hubShortcutRoute("other", "condition/a-123"))
        XCTAssertNil(hubShortcutRoute("hub", nil))
        for route in ["condition/../x", "condition/a?do=evil", "condition/a?do=checkin", "condition/a\n", "condition/a/extra"] {
            XCTAssertNil(hubShortcutRoute("hub", route), route)
        }
    }

    @MainActor func testAliasPublicationCannotCrossFamilyOrSessionTeardown() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"u@example.com","display_name":"Test","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "f", selfMemberId: nil, flagResolution: .resolved)
        let favorites = HubShortcutFavorites()
        _ = favorites.sync(session)
        let epoch = HubLauncherShortcuts.sessionEpoch()
        favorites.rememberAliases(["r:record:0": "uuid"], session, epoch: epoch)
        XCTAssertEqual(["r:record:0": "uuid"], favorites.aliases(session))
        let otherFamily = Session(me: me, activeFamilyId: "other", selfMemberId: nil, flagResolution: .resolved)
        _ = favorites.sync(otherFamily)
        favorites.rememberAliases(["record": "old"], session, epoch: epoch)
        XCTAssertTrue(favorites.aliases(otherFamily).isEmpty)
        _ = favorites.sync(session)
        HubLauncherShortcuts.clear()
        favorites.rememberAliases(["record": "late"], session, epoch: epoch)
        XCTAssertTrue(favorites.aliases(session).isEmpty)
    }

    @MainActor func testStaleSessionCannotReplaceAConfirmedPinReceipt() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"u@example.com","display_name":"Test","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "f", selfMemberId: nil, flagResolution: .resolved)
        let favorites = HubShortcutFavorites()
        XCTAssertFalse(favorites.sync(session))
        let ticket = try XCTUnwrap(favorites.begin(session))
        XCTAssertNil(favorites.begin(session))
        var receipt = me; receipt.favorite_hubs = ["a"]
        XCTAssertTrue(favorites.confirm(ticket, receipt))
        favorites.finish(ticket)
        // The caller must re-read /me AFTER this stale publication, retaining the receipt meanwhile.
        XCTAssertTrue(favorites.sync(session))
        XCTAssertEqual(favorites.favorites(session), ["a"])
    }

    @MainActor func testTeardownRejectsAnInFlightProfileReceipt() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u","email":"u@example.com","display_name":"Test","units":[]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "f", selfMemberId: nil, flagResolution: .resolved)
        let favorites = HubShortcutFavorites()
        _ = favorites.sync(session)
        let ticket = try XCTUnwrap(favorites.begin(session))
        var receipt = me; receipt.favorite_hubs = ["a"]
        HubLauncherShortcuts.clear()
        XCTAssertFalse(favorites.confirm(ticket, receipt))
    }

    @MainActor func testLauncherReadFallsBackWhenConnectivityDropsWhileOnline() async throws {
        OfflineState.shared.markOnline()
        let saved = try record("saved")
        let raw = HubRecordsApi([.failure(URLError(.networkConnectionLost))])
        let fallback = HubRecordsApi([.success([saved])])
        let repo = DossierMDRepository(api: fallback, rawApi: raw, tokens: TokenStore())
        let records = try await readHubShortcutRecords(repo, "f")
        XCTAssertEqual(records, [saved])
        XCTAssertEqual(raw.offsets, [0])
        XCTAssertEqual(fallback.offsets, [nil])
    }

    @MainActor func testLauncherReadDiscardsPartialPagesWhenTheNetworkFails() async throws {
        OfflineState.shared.markOnline()
        let page = try (0..<500).map { try record("live-\($0)") }
        let saved = try record("saved")
        let raw = HubRecordsApi([.success(page), .failure(URLError(.timedOut))])
        let fallback = HubRecordsApi([.success([saved])])
        let repo = DossierMDRepository(api: fallback, rawApi: raw, tokens: TokenStore())
        let records = try await readHubShortcutRecords(repo, "f")
        XCTAssertEqual(records, [saved])
        XCTAssertEqual(raw.offsets, [0, 499])
        XCTAssertEqual(fallback.offsets, [nil])
    }

    @MainActor func testLauncherReadFallsBackOnAServerOutage() async throws {
        OfflineState.shared.markOnline()
        let saved = try record("saved")
        let raw = HubRecordsApi([.failure(ApiError.http(status: 503, body: "unavailable", contentType: nil, requestId: nil, retryAfterSeconds: nil))])
        let fallback = HubRecordsApi([.success([saved])])
        let repo = DossierMDRepository(api: fallback, rawApi: raw, tokens: TokenStore())
        let records = try await readHubShortcutRecords(repo, "f")
        XCTAssertEqual(records, [saved])
    }

    @MainActor func testLauncherReadNeverFallsBackOnAnExplicitAuthOrClientRefusal() async throws {
        OfflineState.shared.markOnline()
        for status in [400, 401, 403, 404, 422] {
            for contentType in ["application/json", "text/html"] {
                let raw = HubRecordsApi([.failure(ApiError.http(status: status, body: "refused", contentType: contentType, requestId: nil, retryAfterSeconds: nil))])
                let fallback = HubRecordsApi([.success([try record("saved")])])
                let repo = DossierMDRepository(api: fallback, rawApi: raw, tokens: TokenStore())
                do {
                    _ = try await readHubShortcutRecords(repo, "f")
                    XCTFail("refusal was hidden by saved records: \(status)")
                } catch let error as ApiError {
                    XCTAssertEqual(error.status, status)
                } catch { XCTFail("unexpected error: \(error)") }
                XCTAssertTrue(fallback.offsets.isEmpty)
            }
        }
    }

    @MainActor func testLauncherReadNeverFallsBackOnCancellation() async throws {
        OfflineState.shared.markOnline()
        let failures: [Error] = [CancellationError(), URLError(.cancelled)]
        for failure in failures {
            let raw = HubRecordsApi([.failure(failure)])
            let fallback = HubRecordsApi([.success([try record("saved")])])
            let repo = DossierMDRepository(api: fallback, rawApi: raw, tokens: TokenStore())
            do {
                _ = try await readHubShortcutRecords(repo, "f")
                XCTFail("cancelled read returned saved records")
            } catch {
                XCTAssertTrue(error is CancellationError || (error as? URLError)?.code == .cancelled)
            }
            XCTAssertTrue(fallback.offsets.isEmpty)
        }
    }
}

private final class HubRecordsApi: ApiService, @unchecked Sendable {
    private let lock = NSLock()
    private var replies: [Result<[RecordOut], Error>]
    private var requestedOffsets: [Int?] = []

    init(_ replies: [Result<[RecordOut], Error>]) {
        self.replies = replies
        super.init(tokens: TokenStore())
    }

    var offsets: [Int?] {
        lock.lock(); defer { lock.unlock() }
        return requestedOffsets
    }

    private func next(_ offset: Int?) throws -> [RecordOut] {
        lock.lock(); defer { lock.unlock() }
        requestedOffsets.append(offset)
        return try replies.removeFirst().get()
    }

    override func records(_ familyId: String, memberId: String?, limit: Int?, offset: Int?) async throws -> [RecordOut] {
        try next(offset)
    }
}

private final class HubFavoriteRedirectApi: ApiService, @unchecked Sendable {
    private(set) var requestedIds: [String] = []
    var refusals: [String: ApiError] = [:]
    init() { super.init(tokens: TokenStore()) }
    override func hub(_ familyId: String, _ hubId: String) async throws -> HubOut {
        requestedIds.append(hubId)
        if let refusal = refusals[hubId] { throw refusal }
        return try JSONDecoder().decode(HubOut.self, from: Data(#"{"id":"uuid","member_id":"m","record_id":"record","title":"Mine","default_window":{"preset":"90d"}}"#.utf8))
    }
}
