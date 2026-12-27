import CryptoKit
import XCTest
@testable import DossierMD

/// Hub reads through the ONE offline fallback, the vault, and the online-only writes.
/// A URLProtocol stub stands in for the server (the RecordExplanationTests pattern).
/// TWIN: android HubDataLayerTest.kt — same cases, same names.
final class HubDataLayerTests: XCTestCase {
    private var tmp: URL!
    private let key = SymmetricKey(data: Data(repeating: 7, count: 32))
    private let virtualId = "r:rec:0"
    private let window = #"{"start":"2026-06-30T00:00:00Z","end":"2026-09-28T00:00:00Z","preset":"90d"}"#

    override func setUpWithError() throws {
        tmp = FileManager.default.temporaryDirectory.appendingPathComponent("hub-data-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: tmp, withIntermediateDirectories: true)
        HubURLProtocol.respond = nil
        HubURLProtocol.requests = []
        HubURLProtocol.delay = 0
    }

    override func tearDown() async throws {
        try? FileManager.default.removeItem(at: tmp)
        HubURLProtocol.respond = nil
        HubURLProtocol.delay = 0
        await MainActor.run { OfflineState.shared.markOnline() }
    }

    private func vault() -> OfflineVault {
        let v = OfflineVault(baseDir: tmp, key: { self.key })
        v.setActiveScope("u1", "f1")
        return v
    }

    private func stubSession() -> URLSession {
        let c = URLSessionConfiguration.ephemeral
        c.protocolClasses = [HubURLProtocol.self]
        return URLSession(configuration: c)
    }

    private func raw() -> ApiService {
        ApiService(tokens: TokenStore(), session: stubSession(), baseURL: { URL(string: "https://fixture.invalid/")! })
    }

    private func fallback(_ v: OfflineVault) -> OfflineFallbackApi {
        OfflineFallbackApi(tokens: TokenStore(), session: stubSession(), vault: v)
    }

    private func ok(_ json: String) -> (Int, Data) { (200, Data(json.utf8)) }

    private func dataJson(_ tileId: String = "t1") -> String {
        #"{"window":\#(window),"tz":"Europe/London","generated_at":"2026-09-28T09:00:00Z","tiles":[{"tile_id":"\#(tileId)","kind":"note","status":"ok","window":\#(window)}]}"#
    }

    private func hubJson(_ version: Int) -> String {
        #"{"id":"\#(virtualId)","member_id":"m1","title":"Diabetes","version":\#(version),"default_window":{"preset":"90d"},"tiles":[{"id":"n1","kind":"note","text":"hi"}]}"#
    }


    func test_summary_request_serializes_bands_and_declared_unit() async throws {
        HubURLProtocol.respond = { request in
            let query = URLComponents(url: request.url!, resolvingAgainstBaseURL: false)?.queryItems ?? []
            XCTAssertEqual(query.first { $0.name == "bands" }?.value, "3,3.9,10,13.9")
            XCTAssertEqual(query.first { $0.name == "threshold_unit" }?.value, "mmol/L")
            XCTAssertFalse(query.contains { $0.name == "thresholds" })
            return self.ok("[]")
        }
        _ = try await raw().measurementsSummary("f1", memberId: "m1", metricType: "blood_glucose", start: "2026-10-02T23:00:00Z", end: "2026-10-16T23:00:00Z", bands: "3,3.9,10,13.9", threshold_unit: "mmol/L")
    }

    private var byHubId: HubDataRequest {
        var r = HubDataRequest(hub_id: virtualId)
        r.window = HubWindow(preset: "90d")
        return r
    }

    private func offline() async -> Bool { await MainActor.run { OfflineState.shared.offline } }

    func test_a_live_hub_data_read_is_written_through_and_served_offline() async throws {
        let v = vault()
        let api = fallback(v)
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        let live = try await api.hubData("f1", "m1", byHubId)
        XCTAssertEqual("t1", live.tiles.first?.tile_id)
        XCTAssertNotNil(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let cached = try await api.hubData("f1", "m1", byHubId)
        XCTAssertEqual("t1", cached.tiles.first?.tile_id)
        let isOffline = await offline()
        XCTAssertTrue(isOffline)
        var year = byHubId
        year.window = HubWindow(preset: "1y")
        do {
            _ = try await api.hubData("f1", "m1", year)
            XCTFail("a 90d snapshot must not answer a 1y read")
        } catch { XCTAssertTrue(error is URLError) }
        let stillCached = try await api.hubData("f1", "m1", byHubId)
        XCTAssertEqual("t1", stillCached.tiles.first?.tile_id)
    }

    func test_different_preset_windows_keep_separate_snapshots() async throws {
        let v = vault()
        let api = fallback(v)
        let yearJson = dataJson("year").replacingOccurrences(of: window, with: #"{"start":"2025-09-28T00:00:00Z","end":"2026-09-28T00:00:00Z","preset":"1y"}"#)
        var year = byHubId
        year.window = HubWindow(preset: "1y")
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        let live = try await api.hubData("f1", "m1", byHubId)
        HubURLProtocol.respond = { _ in self.ok(yearJson) }
        let yearLive = try await api.hubData("f1", "m1", year)
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let cached = try await api.hubData("f1", "m1", byHubId)
        let yearCached = try await api.hubData("f1", "m1", year)
        XCTAssertEqual(live, cached)
        XCTAssertEqual(yearLive, yearCached)
    }

    func test_a_custom_window_is_never_vaulted_or_served_from_another_window() async throws {
        let v = vault()
        let api = fallback(v)
        let customWindow = ResolvedWindow(start: "2026-09-01T00:00:00Z", end: "2026-09-14T23:59:59Z")
        let custom = HubDataRequest(hub_id: virtualId, window: HubWindow(start: customWindow.start, end: customWindow.end))
        let customJson = #"{"window":{"start":"2026-09-01T00:00:00Z","end":"2026-09-14T23:59:59Z"},"tz":"Europe/London","generated_at":"2026-09-28T09:00:00Z","tiles":[]}"#
        HubURLProtocol.respond = { _ in self.ok(customJson) }
        let live = try await api.hubData("f1", "m1", custom)
        XCTAssertEqual(customWindow, live.window)
        let names = FileManager.default.enumerator(atPath: tmp.path)?.allObjects as? [String] ?? []
        XCTAssertFalse(names.contains { ($0 as NSString).lastPathComponent.hasPrefix("hub_data_") })
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        _ = try await api.hubData("f1", "m1", byHubId)
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let cached = try await api.hubData("f1", "m1", byHubId)
        XCTAssertEqual("t1", cached.tiles.first?.tile_id)
        do {
            _ = try await api.hubData("f1", "m1", custom)
            XCTFail("a custom window must never be served from the vault")
        } catch {
            // The cached read above marked the app offline, so this one may stop before dispatch.
            XCTAssertTrue(error is URLError || error is KnownOfflineError, "\(error)")
        }
    }

    func test_a_legacy_single_window_snapshot_is_never_served_offline() async throws {
        let v = vault()
        v.write("u1", "f1", "hub_data_r_rec_0", dataJson())
        let api = fallback(v)
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        await MainActor.run { OfflineState.shared.markOffline(1) }
        do {
            _ = try await api.hubData("f1", "m1", byHubId)
            XCTFail("the legacy snapshot has no request window")
        } catch { XCTAssertTrue(error is URLError) }
    }

    func test_a_draft_preview_is_never_vaulted() async throws {
        let v = vault()
        let api = fallback(v)
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        var t = HubTile(id: "n1", kind: "note")
        t.text = "x"
        let draft = HubDataRequest(tiles: [t])
        _ = try await api.hubData("f1", "m1", draft)
        let names = FileManager.default.enumerator(atPath: tmp.path)?.allObjects as? [String] ?? []
        XCTAssertFalse(names.contains { ($0 as NSString).lastPathComponent.hasPrefix("hub_data_") })
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        do {
            _ = try await api.hubData("f1", "m1", draft)
            XCTFail("a draft must never be served from the vault")
        } catch {
            XCTAssertTrue(error is URLError)
        }
    }

    func test_an_http_error_is_never_masked_by_the_vault() async throws {
        let api = fallback(vault())
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        _ = try await api.hubData("f1", "m1", byHubId)
        HubURLProtocol.respond = { _ in (422, Data(#"{"detail":"bad"}"#.utf8)) }
        do {
            _ = try await api.hubData("f1", "m1", byHubId)
            XCTFail("a 422 must surface")
        } catch {
            XCTAssertTrue(error is ApiError)
        }
    }

    // TWIN: HubDataLayerTest.kt; web useHubs.test.tsx scope quarantine vectors.
    func test_denial_quarantines_all_windows_until_fresh_authorized_success() async throws {
        for status in [401, 403] {
            await MainActor.run { OfflineState.shared.markOnline() }
            let v = vault()
            var thirty = byHubId; thirty.window = HubWindow(preset: "30d")
            var year = byHubId; year.window = HubWindow(preset: "1y")
            let first = fallback(v)
            HubURLProtocol.respond = { _ in self.ok(self.dataJson("old30")) }
            let old = try await first.hubData("f1", "m1", thirty)
            XCTAssertEqual("old30", old.tiles.first?.tile_id)
            HubURLProtocol.respond = { _ in self.ok(self.dataJson("oldYear")) }
            _ = try await first.hubData("f1", "m1", year)
            var other = thirty; other.hub_id = "other-hub"
            HubURLProtocol.respond = { _ in self.ok(self.dataJson("otherPerson")) }
            _ = try await first.hubData("f1", "m2", other)
            HubURLProtocol.respond = { _ in (status, Data(#"{"detail":"denied"}"#.utf8)) }
            do { _ = try await first.hubData("f1", "m1", byHubId); XCTFail("Denial must surface") }
            catch { XCTAssertEqual(status, (error as? ApiError)?.status) }
            let second = fallback(v)
            for _ in 0..<2 {
                await MainActor.run { OfflineState.shared.markOnline() }
                HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
                do { _ = try await second.hubData("f1", "m1", thirty); XCTFail("Old window must stay denied") }
                catch { XCTAssertEqual(status, (error as? ApiError)?.status) }
            }
            HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
            let otherPerson = try await second.hubData("f1", "m2", other)
            XCTAssertEqual("otherPerson", otherPerson.tiles.first?.tile_id)
            await MainActor.run { OfflineState.shared.markOnline() }
            HubURLProtocol.respond = { _ in self.ok(self.dataJson("fresh30")) }
            let fresh = try await second.hubData("f1", "m1", thirty)
            XCTAssertEqual("fresh30", fresh.tiles.first?.tile_id)
            HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
            let saved = try await second.hubData("f1", "m1", thirty)
            XCTAssertEqual("fresh30", saved.tiles.first?.tile_id)
            await MainActor.run { OfflineState.shared.markOnline() }
            do { _ = try await second.hubData("f1", "m1", year); XCTFail("Old year must stay quarantined") }
            catch { XCTAssertTrue(error is ApiError) }
        }
    }

    // TWIN: HubDataLayerTest.a_failed_denial_marker_write_keeps_recreated_api_reads_denied.
    func test_a_failed_denial_marker_write_keeps_recreated_api_reads_denied() async throws {
        let v = vault()
        let first = fallback(v)
        var thirty = byHubId; thirty.window = HubWindow(preset: "30d")
        HubURLProtocol.respond = { _ in self.ok(self.dataJson("old30")) }
        _ = try await first.hubData("f1", "m1", thirty)
        let directory = tmp.appendingPathComponent("u1/f1")
        try FileManager.default.setAttributes([.posixPermissions: 0o500], ofItemAtPath: directory.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path) }
        HubURLProtocol.respond = { _ in (403, Data(#"{"detail":"denied"}"#.utf8)) }
        do { _ = try await first.hubData("f1", "m1", byHubId); XCTFail("Denial must surface") }
        catch { XCTAssertEqual(403, (error as? ApiError)?.status) }
        XCTAssertEqual(403, v.hubAccessState("u1", "f1", "m1")?.denied)
        XCTAssertFalse(v.hasActiveSnapshot(VaultDatasets.hubAccess("m1")))
        let deniedEpoch = v.hubAccessState("u1", "f1", "m1")?.epoch
        let second = fallback(v)
        HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
        do { _ = try await second.hubData("f1", "m1", thirty); XCTFail("Failed persistence must not permit fallback") }
        catch { XCTAssertEqual(403, (error as? ApiError)?.status) }

        // A fresh authorized response survives failure of BOTH snapshot and marker writes.
        let dataset = VaultDatasets.hubData(virtualId, "30d")
        HubURLProtocol.respond = { _ in self.ok(self.dataJson("fresh30")) }
        let recovered = try await second.hubDataRead("f1", "m1", thirty)
        XCTAssertEqual("fresh30", recovered.data.tiles.first?.tile_id)
        XCTAssertEqual(deniedEpoch, recovered.epoch)
        XCTAssertNil(v.hubAccessState("u1", "f1", "m1")?.denied)
        XCTAssertEqual(Set<String>(), v.hubAccessState("u1", "f1", "m1")?.authorized)
        XCTAssertTrue(v.read("u1", "f1", dataset)?.json.contains("old30") == true)
        HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
        do { _ = try await second.hubData("f1", "m1", thirty); XCTFail("Unsaved response must not permit fallback") }
        catch { XCTAssertEqual(503, (error as? ApiError)?.status) }

        // A saved snapshot alone is insufficient while its authorization marker cannot persist.
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: directory.path)
        let blocked = directory.appendingPathComponent("\(VaultDatasets.hubAccess("m1")).bin")
        try FileManager.default.createDirectory(at: blocked, withIntermediateDirectories: false)
        HubURLProtocol.respond = { _ in self.ok(self.dataJson("unmarked30")) }
        let unmarked = try await second.hubData("f1", "m1", thirty)
        XCTAssertEqual("unmarked30", unmarked.tiles.first?.tile_id)
        XCTAssertTrue(v.read("u1", "f1", dataset)?.json.contains("unmarked30") == true)
        XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubAccess("m1")))
        XCTAssertEqual(Set<String>(), v.hubAccessState("u1", "f1", "m1")?.authorized)
        let third = fallback(v)
        HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
        do { _ = try await third.hubData("f1", "m1", thirty); XCTFail("Unmarked snapshot must not permit fallback") }
        catch { XCTAssertEqual(503, (error as? ApiError)?.status) }

        // Only a fresh read with both durable writes makes this window available offline.
        try FileManager.default.removeItem(at: blocked)
        HubURLProtocol.respond = { _ in self.ok(self.dataJson("saved30")) }
        let saved = try await third.hubData("f1", "m1", thirty)
        XCTAssertEqual("saved30", saved.tiles.first?.tile_id)
        let reopened = fallback(vault())
        HubURLProtocol.respond = { _ in (503, Data(#"{"detail":"unavailable"}"#.utf8)) }
        let cached = try await reopened.hubData("f1", "m1", thirty)
        XCTAssertEqual("saved30", cached.tiles.first?.tile_id)
    }

    func test_a_pre_denial_success_cannot_publish_after_scope_recovery() async throws {
        let v = vault()
        let publication = VaultRefreshGuard()
        let api = OfflineFallbackApi(tokens: TokenStore(), session: stubSession(), vault: v, publication: { publication })
        let entered = expectation(description: "Old window in flight")
        var year = byHubId; year.window = HubWindow(preset: "1y")
        HubURLProtocol.delay = 1
        HubURLProtocol.respond = { _ in
            entered.fulfill()
            return self.ok(self.dataJson("staleYear"))
        }
        let late = Task { try await api.hubData("f1", "m1", year) }
        await fulfillment(of: [entered], timeout: 30)
        HubURLProtocol.delay = 0
        HubURLProtocol.respond = { _ in (403, Data(#"{"detail":"denied"}"#.utf8)) }
        do { _ = try await api.hubData("f1", "m1", byHubId); XCTFail("Denial must surface") }
        catch { XCTAssertEqual(403, (error as? ApiError)?.status) }
        var thirty = byHubId; thirty.window = HubWindow(preset: "30d")
        HubURLProtocol.respond = { _ in self.ok(self.dataJson("fresh30")) }
        _ = try await api.hubData("f1", "m1", thirty)
        publication.cancel()
        do { _ = try await late.value; XCTFail("Pre-denial success must be cancelled") }
        catch { XCTAssertTrue(error is CancellationError) }
        XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "1y")))
        XCTAssertTrue(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "30d"))?.json.contains("fresh30") == true)
    }

    func test_an_oversized_hub_data_response_is_not_vaulted() async throws {
        let v = vault()
        let points = Array(repeating: #"{"entry_date":"2026-01-01","mood":3,"tags":["walk"]}"#, count: 20_000)
            .joined(separator: ",")
        let big = #"{"window":\#(window),"tz":"Europe/London","generated_at":"2026-09-28T09:00:00Z","tiles":[{"tile_id":"m","kind":"mood","status":"ok","window":\#(window),"mood_points":[\#(points)]}]}"#
        HubURLProtocol.respond = { _ in self.ok(big) }
        let out = try await fallback(v).hubData("f1", "m1", byHubId)
        XCTAssertEqual(20_000, out.tiles.first?.mood_points?.count)
        XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
    }

    func test_a_virtual_hub_id_reaches_the_server_as_one_path_segment() async throws {
        HubURLProtocol.respond = { _ in self.ok(self.hubJson(1)) }
        _ = try await raw().hub("f1", virtualId)
        XCTAssertTrue(HubURLProtocol.requests.last?.path.hasSuffix("/families/f1/hubs/\(virtualId)") == true)
    }

    func test_the_hub_list_and_layout_fall_back_to_the_vault() async throws {
        let v = vault()
        v.write("u1", "f1", VaultDatasets.hubList("m1"), #"[{"id":"\#(virtualId)","member_id":"m1","title":"Diabetes"}]"#)
        v.write("u1", "f1", VaultDatasets.hubLayout(virtualId), hubJson(4))
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let api = fallback(v)
        let list = try await api.memberHubs("f1", "m1")
        XCTAssertEqual([virtualId], list.map(\.id))
        let layout = try await api.hub("f1", virtualId)
        XCTAssertEqual(4, layout.version)
    }

    func test_vault_sync_stores_each_persons_hub_list_and_visible_layouts() async throws {
        let v = vault()
        HubURLProtocol.respond = { request in
            let path = request.url!.path
            if path.hasSuffix("/families/f1/members") {
                return self.ok(#"[{"id":"m1","display_name":"Ann","is_self":true,"journal_visibility":"private"}]"#)
            }
            if path.hasSuffix("/families/f1/members/m1/hubs") {
                return self.ok(#"[{"id":"\#(self.virtualId)","member_id":"m1","title":"Diabetes","is_virtual":true},{"id":"h-hidden","member_id":"m1","title":"Old","hidden":true}]"#)
            }
            if path.hasSuffix("/families/f1/hubs/\(self.virtualId)") { return self.ok(self.hubJson(1)) }
            return (404, Data("{}".utf8))
        }
        let session = Session(
            me: try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"a@example.com","display_name":"A"}"#.utf8)),
            activeFamilyId: "f1",
            selfMemberId: "m1", featureFlags: ["condition_hubs": true], flagResolution: .resolved
        )
        await VaultSync.refresh(api: raw(), vault: v, session: session)
        XCTAssertNotNil(v.read("u1", "f1", VaultDatasets.hubList("m1")))
        XCTAssertNotNil(v.read("u1", "f1", VaultDatasets.hubLayout(virtualId)))
        XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubLayout("h-hidden")))
    }

    private func update(_ version: Int, _ tiles: [HubTile] = []) -> HubUpdate {
        HubUpdate(version: version, title: "Diabetes", default_window: HubWindow(preset: "90d"), tiles: tiles)
    }

    func test_a_409_on_save_returns_theirs_from_a_fresh_read() async throws {
        HubURLProtocol.respond = { request in
            request.httpMethod == "PUT" ? (409, Data(#"{"detail":"hub_version_conflict"}"#.utf8)) : self.ok(self.hubJson(5))
        }
        let r = try await saveHubLayout(raw(), "f1", virtualId, update(3))
        guard case .Conflict(let theirs) = r else { return XCTFail("expected a conflict, got \(r)") }
        XCTAssertEqual(5, theirs.version)
    }

    func test_keep_mine_re_puts_my_tiles_on_the_fresh_version() async throws {
        var puts = 0
        HubURLProtocol.respond = { request in
            guard request.httpMethod == "PUT" else { return self.ok(self.hubJson(5)) }
            puts += 1
            return puts == 1 ? (409, Data("{}".utf8)) : self.ok(self.hubJson(6))
        }
        let api = raw()
        var mineTile = HubTile(id: "mine", kind: "note")
        mineTile.text = "mine"
        var mine = draftFrom(try JSONDecoder().decode(HubOut.self, from: Data(hubJson(3).utf8)))
        mine.tiles = [mineTile]
        guard case .Conflict(let theirs) = try await saveHubLayout(api, "f1", virtualId, mine.toUpdate()) else {
            return XCTFail("expected a conflict")
        }
        guard case .Saved = try await saveHubLayout(api, "f1", virtualId, keepMine(mine, theirs).toUpdate()) else {
            return XCTFail("expected the re-PUT to save")
        }
        let rePut = try JSONDecoder().decode(
            HubUpdate.self, from: Data(HubURLProtocol.requests.filter { $0.method == "PUT" }.last!.body.utf8)
        )
        XCTAssertEqual(5, rePut.version)
        XCTAssertEqual(["mine"], rePut.tiles.map(\.id))
    }

    func test_saving_offline_is_reported_not_queued() async throws {
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let r = try await saveHubLayout(raw(), "f1", virtualId, update(1))
        XCTAssertEqual(.Offline, r)
    }

    func test_a_hub_share_link_carries_hub_ref_and_window_and_a_private_condition_is_blocked() async throws {
        var posts = 0
        HubURLProtocol.respond = { _ in
            posts += 1
            return posts == 1
                ? self.ok(#"{"id":"l1","url":"https://x/r/t","expires_at":"2026-10-12T00:00:00Z","created_at":"2026-09-28T00:00:00Z"}"#)
                : (409, Data(#"{"detail":"hub_private_condition"}"#.utf8))
        }
        let api = raw()
        let created = try await mintHubShare(api, "f1", "m1", virtualId, windowDays: 90, expiresInDays: 14, passwordProtect: true, recipientEmail: nil, reviewToken: "fixture-review")
        guard case .Created = created else { return XCTFail("expected a link") }
        let body = HubURLProtocol.requests[0].body
        XCTAssertTrue(body.contains(#""hub_ref":"\#(virtualId)""#), body)
        XCTAssertTrue(body.contains(#""window_days":90"#), body)
        // Hub links send sections = [] (the server makes them hub-only).
        XCTAssertTrue(body.contains(#""sections":[]"#), body)
        // Window_days nil = the hub's own default window — omitted from the body.
        let blocked = try await mintHubShare(api, "f1", "m1", virtualId, windowDays: nil, expiresInDays: 14, passwordProtect: true, recipientEmail: nil, reviewToken: "fixture-review")
        XCTAssertEqual(.Blocked, blocked)
        XCTAssertFalse(HubURLProtocol.requests[1].body.contains("window_days"))
    }
    func test_a_late_response_cannot_resurrect_a_wiped_or_switched_vault() async throws {
        for switchFamily in [false, true] {
            await MainActor.run { OfflineState.shared.markOnline() }
            let v = vault()
            HubURLProtocol.respond = { _ in
                if switchFamily { v.setActiveScope("u1", "f2") } else { v.wipe("u1") }
                v.setActiveScope("u1", "f1")
                return self.ok(self.dataJson())
            }
            _ = try await fallback(v).hubData("f1", "m1", byHubId)
            XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
        }
    }

    func test_a_retired_repository_publication_cannot_write_a_live_response() async throws {
        let v = vault()
        let epoch = VaultRefreshGuard(); epoch.cancel()
        HubURLProtocol.respond = { _ in self.ok(self.dataJson()) }
        let api = OfflineFallbackApi(tokens: TokenStore(), session: stubSession(), vault: v, publication: { epoch })
        _ = try await api.hubData("f1", "m1", byHubId)
        XCTAssertNil(v.read("u1", "f1", VaultDatasets.hubData(virtualId, "90d")))
    }

    func test_unreachable_writes_are_offline_but_validation_and_auth_still_throw() async throws {
        let api = raw()
        HubURLProtocol.respond = { _ in (503, Data("Down".utf8)) }
        let saved = try await saveHubLayout(api, "f1", virtualId, update(1))
        let shared = try await mintHubShare(api, "f1", "m1", virtualId, windowDays: nil, expiresInDays: 14, passwordProtect: true, recipientEmail: nil, reviewToken: "fixture-review")
        XCTAssertEqual(.Offline, saved)
        XCTAssertEqual(.Offline, shared)
        for code in [401, 403, 422] {
            HubURLProtocol.respond = { _ in (code, Data(#"{"detail":"denied"}"#.utf8)) }
            do {
                _ = try await saveHubLayout(api, "f1", virtualId, update(1))
                XCTFail("\(code) must surface")
            } catch { XCTAssertTrue(error is ApiError) }
        }
    }

    func test_a_live_pack_catalog_is_vaulted_for_cold_offline_attack_capture() async throws {
        let v = vault()
        let api = fallback(v)
        HubURLProtocol.respond = { _ in self.ok(#"{"packs":[{"key":"pots","label":"POTS","symptom_kinds":["pots_flare"]}]}"#) }
        _ = try await api.conditionPackCatalog("f1")
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let saved = try await api.conditionPackCatalog("f1")
        XCTAssertEqual(["pots_flare"], saved.packs.first?.symptom_kinds)
    }

    func test_an_online_visit_saves_the_list_and_layout_without_a_vault_sweep() async throws {
        let v = vault()
        let api = fallback(v)
        HubURLProtocol.respond = { request in
            self.ok(request.url!.path.hasSuffix("/members/m1/hubs") ? #"[{"id":"r:rec:0","member_id":"m1","title":"Diabetes"}]"# : self.hubJson(4))
        }
        _ = try await api.memberHubs("f1", "m1")
        _ = try await api.hub("f1", virtualId)
        XCTAssertNotNil(v.read("u1", "f1", VaultDatasets.hubList("m1")))
        XCTAssertNotNil(v.read("u1", "f1", VaultDatasets.hubLayout(virtualId)))
        HubURLProtocol.respond = { _ in throw URLError(.notConnectedToInternet) }
        let list = try await api.memberHubs("f1", "m1")
        let hub = try await api.hub("f1", virtualId)
        XCTAssertEqual([virtualId], list.map(\.id))
        XCTAssertEqual(4, hub.version)
    }

    @MainActor
    func test_hub_create_retry_resends_the_forms_key() async throws {
        let api = raw()
        var submit = CreateSubmit()
        let body = HubCreate(mode: "blank", title: "Energy")
        let first = try XCTUnwrap(submit.begin())
        HubURLProtocol.respond = { request in
            XCTAssertEqual(first, request.value(forHTTPHeaderField: "Idempotency-Key"))
            return (503, Data(#"{"detail":"unavailable"}"#.utf8))
        }
        let failure = await runFormWrite(key: first, failure: "Couldn't create this hub.") { key in
            _ = try await api.createHub("f1", "m1", body, idempotencyKey: key)
        }
        XCTAssertNotNil(failure)
        submit.end(failure)
        let retry = try XCTUnwrap(submit.begin())
        XCTAssertEqual(first, retry)
        HubURLProtocol.respond = { request in
            XCTAssertEqual(first, request.value(forHTTPHeaderField: "Idempotency-Key"))
            return self.ok(self.hubJson(1))
        }
        let success = await runFormWrite(key: retry, failure: "Couldn't create this hub.") { key in
            _ = try await api.createHub("f1", "m1", body, idempotencyKey: key)
        }
        submit.end(success)
        XCTAssertNil(success)
        XCTAssertEqual(2, HubURLProtocol.requests.filter { $0.method == "POST" && $0.path.hasSuffix("/members/m1/hubs") }.count)
        XCTAssertNotEqual(first, CreateSubmit().key)
    }

    func test_hub_create_form_owns_the_keyed_submit() throws {
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens/HubsScreen.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        let dialog = try XCTUnwrap(source.components(separatedBy: "struct NewHubDialog: View {").dropFirst().first)
            .components(separatedBy: "struct PersonHubsSection:")[0]
        // The attempt is frozen (body + key) in the session-wide store, so a retry resends it.
        XCTAssertTrue(dialog.contains("submitStore[writeOwner, row: submitRow]"))
        XCTAssertTrue(dialog.contains("let frozen = submit.begin(snapshot: proposal)"))
        XCTAssertTrue(dialog.contains("runFormWrite(snapshot: frozen)"))
        XCTAssertTrue(dialog.contains("bodyJson: snapshot.bodyJson, idempotencyKey: snapshot.key"))
        XCTAssertTrue(dialog.contains("submitStore.settle(frozen, row: submitRow, attempt: attempt, result)"))
    }

    func test_hub_data_post_is_a_read_without_a_write_key() async throws {
        HubURLProtocol.respond = { request in
            XCTAssertEqual("POST", request.httpMethod)
            XCTAssertNil(request.value(forHTTPHeaderField: "Idempotency-Key"))
            return self.ok(self.dataJson())
        }
        _ = try await raw().hubData("f1", "m1", byHubId)
        XCTAssertEqual("POST", HubURLProtocol.requests.last?.method)
    }

    // MARK: The hub mint's review receipt (TWIN: Android HubDataLayerTest)

    private let linkCreated = #"{"id":"l1","url":"https://x/r/t","expires_at":"2026-10-12T00:00:00Z","created_at":"2026-09-28T00:00:00Z"}"#

    private func sent(_ index: Int) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: Data(HubURLProtocol.requests[index].body.utf8)) as? [String: Any])
    }

    private func mint(_ api: ApiService, token: String? = "fixture-review", windowDays: Int? = nil) async throws -> HubShareResult {
        try await mintHubShare(api, "f1", "m1", virtualId, windowDays: windowDays, expiresInDays: 14, passwordProtect: true,
            recipientEmail: nil, reviewToken: token)
    }

    func testHub409CodesRemainDistinctAndNeverRetry() async throws {
        let api = raw()
        for (detail, expected) in [
            (#"{"code":"report_review_required"}"#, HubShareResult.ReviewRequired),
            (#"{"code":"report_changed"}"#, HubShareResult.ReportChanged),
            (#""hub_private_condition""#, HubShareResult.Blocked),
        ] {
            let before = HubURLProtocol.requests.count
            HubURLProtocol.respond = { _ in (409, Data(#"{"detail":\#(detail)}"#.utf8)) }
            let result = try await mint(api)
            XCTAssertEqual(expected, result)
            let body = try sent(before)
            XCTAssertEqual("fixture-review", body["review_token"] as? String)
            XCTAssertEqual([], body["sections"] as? [String])
            XCTAssertEqual(virtualId, body["hub_ref"] as? String)
            XCTAssertEqual(before + 1, HubURLProtocol.requests.count, "one request, never a retry")
        }
        let before = HubURLProtocol.requests.count
        let missing = try await mint(api, token: nil)
        XCTAssertEqual(.ReviewRequired, missing)
        XCTAssertEqual(before, HubURLProtocol.requests.count)
    }

    func testHubResultsMatchTheFixture() async throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "report_review_v1", withExtension: "json"))
        let root = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let vectors = try XCTUnwrap(root["hub_results"] as? [[String: Any]])
        let api = raw()
        for vector in vectors {
            let status = try XCTUnwrap(vector["status"] as? Int)
            let payload = try JSONSerialization.data(withJSONObject: ["detail": vector["detail"] ?? NSNull()])
            HubURLProtocol.respond = { _ in (status, payload) }
            let expected = try XCTUnwrap(vector["result"] as? String)
            do {
                let result = try await mint(api)
                switch expected {
                case "ReviewRequired": XCTAssertEqual(.ReviewRequired, result)
                case "ReportChanged": XCTAssertEqual(.ReportChanged, result)
                case "Blocked": XCTAssertEqual(.Blocked, result)
                default: XCTFail("\(vector) must propagate, not \(result)")
                }
            } catch let error as ApiError {
                XCTAssertEqual("error", expected, "\(vector)")
                XCTAssertEqual(409, error.status)
            }
        }
    }

    func testHubReviewRequiredIsNotPrivateCondition() async throws {
        HubURLProtocol.respond = { _ in (409, Data(#"{"detail":{"code":"report_review_required","message":"x"}}"#.utf8)) }
        let result = try await mint(raw())
        XCTAssertEqual(.ReviewRequired, result)
        XCTAssertNotEqual(.Blocked, result)
        XCTAssertNotEqual(reviewRefusalMessage(.reviewRequired), HubCopy.SHARE_BLOCKED)
    }

    func testHubChangedReportIsNotPrivateCondition() async throws {
        HubURLProtocol.respond = { _ in (409, Data(#"{"detail":{"code":"report_changed","message":"x"}}"#.utf8)) }
        let result = try await mint(raw())
        XCTAssertEqual(.ReportChanged, result)
        XCTAssertNotEqual(.Blocked, result)
        XCTAssertNotEqual(reviewRefusalMessage(.reportChanged), HubCopy.SHARE_BLOCKED)
    }

    func testHubPrivateConditionRemainsBlocked() async throws {
        let api = raw()
        for body in [#"{"detail":{"code":"private_source","message":"x"}}"#, #"{"detail":"hub_private_condition"}"#] {
            HubURLProtocol.respond = { _ in (409, Data(body.utf8)) }
            let result = try await mint(api)
            XCTAssertEqual(.Blocked, result, body)
        }
    }

    func testHubUnknownOrMalformed409Propagates() async throws {
        let api = raw()
        for body in [#"{"detail":{"code":"something_else"}}"#, #"{"detail":"not json"}"#,
                     #"{"detail":{"code":"hub_private_condition"}}"#, #"{"detail":{"code":7}}"#, "not json"] {
            HubURLProtocol.respond = { _ in (409, Data(body.utf8)) }
            do {
                let result = try await mint(api)
                XCTFail("\(body) must propagate, not \(result)")
            } catch let error as ApiError {
                XCTAssertEqual(409, error.status)
            }
        }
    }

    func testHubMissingReceiptWritesNothing() async throws {
        HubURLProtocol.respond = { _ in self.ok(self.linkCreated) }
        let api = raw()
        for token in [nil, "", "   "] as [String?] {
            let result = try await mint(api, token: token)
            XCTAssertEqual(.ReviewRequired, result)
        }
        XCTAssertTrue(HubURLProtocol.requests.isEmpty)
    }

    func testHubReceiptPreservesOnlyHubScope() async throws {
        HubURLProtocol.respond = { _ in self.ok(self.linkCreated) }
        let created = try await mint(raw(), windowDays: 90)
        guard case .Created(let link) = created else { return XCTFail("expected a link") }
        XCTAssertEqual("l1", link.id)
        let body = try sent(0)
        XCTAssertEqual("fixture-review", body["review_token"] as? String)
        XCTAssertEqual([], body["sections"] as? [String])
        XCTAssertEqual(virtualId, body["hub_ref"] as? String)
        XCTAssertEqual(90, body["window_days"] as? Int)
        XCTAssertEqual(14, body["expires_in_days"] as? Int)
        XCTAssertEqual([], (body["condition_ids"] as? [String]) ?? [])
        XCTAssertTrue(HubURLProtocol.requests[0].path.hasSuffix("/families/f1/members/m1/report-links"))
    }

    func testHubPartialRendererCannotMint() throws {
        // A valid receipt in delivery still cannot finish on the partial native renderer.
        let scope = ReviewScope(owner: "1|u1", familyId: "f1", memberId: "m1", sections: [], windowDays: 90,
            conditionIds: [], hubRef: virtualId, expiresInDays: 14, format: "GB|dmy|h24|Europe/London")
        let started = startReview(ReportReviewState(), scope)
        let state = continueReview(applyPreview(started, scope, started.generation, try reviewFixturePreview(hereditary: false)))
        XCTAssertEqual("fixture-review", currentReviewToken(state))
        XCTAssertFalse(canFinishReview(state, NATIVE_RENDERER_COMPLETE))
        // The hub share is a preset of the one doctor-sharing flow, which mints only behind that
        // same predicate.
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/UI/DoctorSharingFlow.swift")
        let source = try String(contentsOf: path, encoding: .utf8)
        XCTAssertTrue(source.contains("guard canFinishReview(review.state, NATIVE_RENDERER_COMPLETE), let token = review.token,"))
        XCTAssertTrue(source.contains("reviewToken: token"))
        XCTAssertTrue(source.contains("case .ReviewRequired: review.refuse(.reviewRequired)"))
        XCTAssertTrue(source.contains("case .ReportChanged: review.refuse(.reportChanged)"))
    }

    func testHubScopeOrOwnerChangeClearsReview() throws {
        func scope(owner: String = "1|u1", hubRef: String = "r:rec:0", windowDays: Int? = 90, expiry: Int = 14,
                   format: String = "GB|dmy|h24|Europe/London") -> ReviewScope {
            ReviewScope(owner: owner, familyId: "f1", memberId: "m1", sections: [], windowDays: windowDays,
                conditionIds: [], hubRef: hubRef, expiresInDays: expiry, format: format)
        }
        let base = scope()
        let started = startReview(ReportReviewState(), base)
        let state = continueReview(applyPreview(started, base, started.generation, try reviewFixturePreview(hereditary: false)))
        for next in [scope(owner: "2|u1"), scope(owner: "1|u2"), scope(hubRef: "r:rec:1"), scope(windowDays: nil),
                     scope(windowDays: 30), scope(expiry: 7), scope(format: "US|mdy|h12|America/New_York")] {
            let changed = changeReviewScope(state, next)
            XCTAssertNil(currentReviewToken(changed), "\(next)")
            XCTAssertEqual(.selection, changed.phase)
        }
        // A hub version change edits the review in the dialog itself.
        let path = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/UI/DoctorSharingFlow.swift")
        XCTAssertTrue(try String(contentsOf: path, encoding: .utf8).contains(".onChange(of: hub?.version) { old, _ in if old != nil { review.edit() } }"))
    }

}

/// The server stand-in: `respond` answers every request; `requests` records method, path and body.
private final class HubURLProtocol: URLProtocol {
    static var respond: ((URLRequest) throws -> (Int, Data))?
    static var requests: [(method: String, path: String, body: String)] = []
    static var delay: TimeInterval = 0

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.requests.append((request.httpMethod ?? "GET", request.url?.path ?? "", Self.bodyOf(request)))
        do {
            guard let respond = Self.respond else { throw URLError(.unsupportedURL) }
            let delay = Self.delay
            let (status, data) = try respond(request)
            let response = HTTPURLResponse(
                url: request.url!, statusCode: status, httpVersion: "HTTP/1.1",
                headerFields: ["Content-Type": "application/json"]
            )!
            let deliver = { [self] in
                client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
                client?.urlProtocol(self, didLoad: data)
                client?.urlProtocolDidFinishLoading(self)
            }
            if delay > 0 { DispatchQueue.global().asyncAfter(deadline: .now() + delay, execute: deliver) }
            else { deliver() }
        } catch {
            client?.urlProtocol(self, didFailWithError: error)
        }
    }

    override func stopLoading() {}

    /// URLSession hands a protocol the body as a stream, not `httpBody`.
    private static func bodyOf(_ r: URLRequest) -> String {
        if let b = r.httpBody { return String(decoding: b, as: UTF8.self) }
        guard let s = r.httpBodyStream else { return "" }
        s.open()
        defer { s.close() }
        var data = Data()
        var buf = [UInt8](repeating: 0, count: 4096)
        while s.hasBytesAvailable {
            let n = s.read(&buf, maxLength: buf.count)
            if n <= 0 { break }
            data.append(buf, count: n)
        }
        return String(decoding: data, as: UTF8.self)
    }
}
