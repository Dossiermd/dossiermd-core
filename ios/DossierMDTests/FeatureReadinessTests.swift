import CryptoKit
import XCTest
@testable import DossierMD

/// Twin: Android FeatureReadinessTest. Real repository, barrier transport and encrypted vault.
@MainActor
final class FeatureReadinessTests: XCTestCase {
    nonisolated override func tearDown() async throws {
        await MainActor.run {
            RecoveryURLProtocol.reset()
            OfflineState.shared.markOnline()
        }
        try await super.tearDown()
    }

    private func assertReadinessVectors(_ base: Session) {
        var pending = base
        pending.featureFlags = ["genetics": true]
        for state in [FlagResolution.pending, .error] {
            pending.flagResolution = state
            XCTAssertFalse(pending.flag("genetics"))
            XCTAssertFalse(pending.operatorFlag("genetics"))
        }
        pending.flagResolution = .resolved
        XCTAssertTrue(pending.operatorFlag("genetics"))
        XCTAssertTrue(pending.flag("genetics"))
        pending.featureFlags = [:]
        XCTAssertFalse(pending.flag("genetics"))
        var hiddenMe = pending.me
        hiddenMe.hidden_features = ["genetics"]
        let hidden = Session(me: hiddenMe, activeFamilyId: pending.activeFamilyId,
            selfMemberId: pending.selfMemberId, featureFlags: ["genetics": true],
            role: pending.role, usage: pending.usage, flagResolution: .resolved)
        XCTAssertFalse(hidden.flag("genetics"))
        XCTAssertEqual(Session(me: base.me, activeFamilyId: base.activeFamilyId, selfMemberId: nil).flagResolution, .pending)
    }

    private func twoFamilyMe() throws -> Me {
        let json = RecoveryURLProtocol.me("Readiness account").replacingOccurrences(of: #""role":"owner"}]"#,
            with: #""role":"owner"},{"id":"B","name":"B","is_personal":false,"role":"member"}]"#)
        return try JSONDecoder().decode(Me.self, from: Data(json.utf8))
    }
    private func json<T: Encodable>(_ value: T) throws -> String {
        String(decoding: try JSONEncoder().encode(value), as: UTF8.self)
    }
    private func seed(_ fixture: VMFixture, flags: String? = #"{"genetics":true}"#) throws {
        let v = fixture.vault
        v.setActiveScope("user-1", "B")
        v.write("user-1", "B", VaultDatasets.ME, try json(twoFamilyMe()))
        v.write("user-1", "B", VaultDatasets.MEMBERS, #"[{"id":"B-self","display_name":"Saved B","is_self":true,"journal_visibility":"private"}]"#)
        if let flags { v.write("user-1", "B", VaultDatasets.FEATURE_FLAGS, flags) }
        v.write("user-1", "B", VaultDatasets.RECORDS, #"{"rows":[],"complete":true}"#)
        try v.queue("user-1").enqueueNow(.init(idempotencyKey: "queued-flag-test", kind: "measurement",
            familyId: "B", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
    }
    private func bytes(_ fixture: VMFixture) throws -> [String: String] {
        let files = FileManager.default.enumerator(at: fixture.directory, includingPropertiesForKeys: [.isRegularFileKey])!
        var result: [String: String] = [:]
        for case let url as URL in files where (try url.resourceValues(forKeys: [.isRegularFileKey])).isRegularFile == true {
            result[url.path] = SHA256.hash(data: try Data(contentsOf: url)).map { String(format: "%02x", $0) }.joined()
        }
        return result
    }
    private func waitForGate(_ gate: RecoveryResponseGate) async {
        let deadline = Date().addingTimeInterval(30)
        while !gate.isPending && Date() < deadline { await Task.yield() }
        XCTAssertTrue(gate.isPending)
    }

    func testResolvedPublicationAndOfflineReadiness() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture)
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        assertReadinessVectors(saved)
        XCTAssertEqual(saved.flagResolution, .resolved)
        XCTAssertEqual(saved.activeFamilyId, "B")
        XCTAssertEqual(saved.selfMemberId, "B-self")
        XCTAssertFalse(saved.featureFlagsLive)
    }

    func testOnlinePublicationAwaitsSelectedFamilyFlags() async throws {
        let fixture = VMFixture.make(), gate = RecoveryResponseGate()
        defer { gate.release(); fixture.tearDown() }
        RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe())))
        RecoveryURLProtocol.route("/feature-flags", .init(body: "{}", gate: gate))
        RecoveryURLProtocol.route("/usage", .init(status: 503, body: "{}"))
        var published: Session?
        let loading = Task {
            published = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
        }
        await waitForGate(gate)
        XCTAssertNil(published)
        XCTAssertEqual(RecoveryURLProtocol.count("/usage"), 0)
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().first { $0.url?.path.hasSuffix("/feature-flags") == true })
        XCTAssertEqual(URLComponents(url: try XCTUnwrap(request.url), resolvingAgainstBaseURL: false)?.queryItems,
            [URLQueryItem(name: "family_id", value: "B")])
        gate.release()
        try await loading.value
        let session = try XCTUnwrap(published)
        XCTAssertEqual(session.flagResolution, .resolved)
        XCTAssertEqual(session.activeFamilyId, "B")
        XCTAssertFalse(session.flag("genetics"))
        XCTAssertNil(session.usage)
    }

    func testAbsentOrdinaryFlagsDenyAfterResolvedPublication() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        let me = try twoFamilyMe()
        var pending = Session(me: me, activeFamilyId: "B", selfMemberId: nil)
        for state in [FlagResolution.pending, .error] {
            pending.flagResolution = state
            XCTAssertFalse(pending.flag("labs"))
            XCTAssertFalse(pending.flag("integration_file_import"))
        }
        RecoveryURLProtocol.route("/me", .init(body: try json(me)))
        RecoveryURLProtocol.route("/feature-flags", .init(body: "{}"))
        let session = try await fixture.repository.loadSession(
            refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
        XCTAssertEqual(session.flagResolution, .resolved)
        for key in ["measurements", "sleep", "journal", "condition_hubs", "documents", "labs", "integration_file_import"] {
            XCTAssertFalse(session.flag(key), key)
            var enabled = session
            enabled.featureFlags = [key: true]
            XCTAssertTrue(enabled.flag(key), key)
            var denied = session
            denied.featureFlags = [key: false]
            XCTAssertFalse(denied.flag(key))
            var hiddenMe = me
            hiddenMe.hidden_features = [key]
            let hidden = Session(me: hiddenMe, activeFamilyId: session.activeFamilyId,
                selfMemberId: session.selfMemberId, featureFlags: enabled.featureFlags, flagResolution: .resolved)
            XCTAssertFalse(hidden.flag(key))
            for state in [FlagResolution.pending, .error] {
                enabled.flagResolution = state
                XCTAssertFalse(enabled.flag(key))
            }
        }
        for key in ["hub_builder", "genetics", "email_in", "public_api", "unknown"] {
            XCTAssertFalse(session.flag(key), key)
        }
    }

    func testOfflineResolvedHistoryRequiresExplicitTrue() async throws {
        for (flags, enabled) in [("{}", false), (#"{"sleep":true,"labs":true}"#, true)] {
            let fixture = VMFixture.make()
            defer { fixture.tearDown() }
            try seed(fixture, flags: flags)
            let loaded = await fixture.repository.loadSessionOffline()
            let saved = try XCTUnwrap(loaded)
            XCTAssertEqual(saved.flagResolution, .resolved)
            XCTAssertEqual(saved.flag("sleep"), enabled)
            XCTAssertEqual(saved.flag("labs"), enabled)
            XCTAssertFalse(saved.flag("hub_builder"))
            XCTAssertFalse(saved.featureFlagsLive)
            fixture.repository.refreshVaultSoon(saved)
            await fixture.repository.refreshVaultNow(saved)
            XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
        }
    }

    func testLateFamilyAOrLoginReplyCannotPublish() async throws {
        for change in ["family", "same-login", "different-login"] {
            RecoveryURLProtocol.reset()
            let fixture = VMFixture.make(), gate = RecoveryResponseGate()
            defer { gate.release(); fixture.tearDown() }
            RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe())))
            RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"genetics":true}"#, gate: gate), .init(body: #"{"genetics":false}"#))
            let old = Task { try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false) }
            await waitForGate(gate)
            if change != "family" {
                try fixture.tokens.save(TokenPair(access_token: "next-access", refresh_token: "next-refresh"))
                if change == "different-login" {
                    RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe()).replacingOccurrences(of: "user-1", with: "other-user")))
                }
            }
            let current = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
            gate.release()
            do { _ = try await old.value; XCTFail("Retired response published") }
            catch { XCTAssertTrue(error is CancellationError) }
            XCTAssertEqual(current.activeFamilyId, "B")
            XCTAssertEqual(current.flagResolution, .resolved)
            XCTAssertEqual(current.me.id, change == "different-login" ? "other-user" : "user-1")
        }
    }

    // TWIN: Android FeatureReadinessTest.aBackgroundReadAndAnAdoptedOneLeaveEachOtherAlone.
    func testABackgroundReadAndAnAdoptedOneLeaveEachOtherAlone() async throws {
        for backgroundFirst in [true, false] {
            RecoveryURLProtocol.reset()
            let fixture = VMFixture.make(), gate = RecoveryResponseGate()
            defer { gate.release(); fixture.tearDown() }
            RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe())))
            RecoveryURLProtocol.route("/feature-flags", .init(body: "{}", gate: gate), .init(body: "{}"))
            let first = Task { try await fixture.repository.loadSession(refreshVault: false, background: backgroundFirst) }
            await waitForGate(gate)
            _ = try await fixture.repository.loadSession(refreshVault: false, background: !backgroundFirst)
            gate.release()
            let session = try await first.value
            XCTAssertEqual(session.flagResolution, .resolved)
        }
    }

    // TWIN: Android FeatureReadinessTest.anOvertakenBackgroundReadLeavesTheVaultAndFormatAlone.
    @MainActor func testAnOvertakenBackgroundReadLeavesTheVaultAndFormatAlone() async throws {
        let fixture = VMFixture.make(), gate = RecoveryResponseGate()
        defer { gate.release(); fixture.tearDown(); DateFormatPrefs.clear() }
        try seed(fixture)
        // The held answer is from before the person joined family B.
        let old = String(RecoveryURLProtocol.me("Old").dropLast()) + #", "date_style":"mdy"}"#
        let new = String(try json(twoFamilyMe()).dropLast()) + #", "date_style":"ymd"}"#
        RecoveryURLProtocol.route("/me", .init(body: old, gate: gate), .init(body: new))
        let background = Task { try await fixture.repository.loadSession(background: true) }
        await waitForGate(gate)
        _ = try await fixture.repository.loadSession(refreshVault: false, preferredFamilyId: "B")
        XCTAssertEqual(DateFormatPrefs.dateStyle, "ymd")
        gate.release()
        let session = try await background.value
        XCTAssertNotEqual(session.activeFamilyId, "B")
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertEqual(DateFormatPrefs.dateStyle, "ymd")
        XCTAssertEqual(fixture.vault.activeScope()?.family, "B")
        XCTAssertNotNil(fixture.vault.read("user-1", "B", VaultDatasets.RECORDS), "an old answer wiped the vault")
    }

    // TWIN: Android FeatureReadinessTest.theBackgroundReadThatStartedLastDecidesTheFormat.
    @MainActor func testTheBackgroundReadThatStartedLastDecidesTheFormat() async throws {
        let fixture = VMFixture.make(), gate = RecoveryResponseGate()
        defer { gate.release(); fixture.tearDown(); DateFormatPrefs.clear() }
        let me = String(RecoveryURLProtocol.me("Me").dropLast())
        RecoveryURLProtocol.route("/me", .init(body: me + #", "date_style":"mdy"}"#, gate: gate), .init(body: me + #", "date_style":"ymd"}"#))
        let older = Task { try await fixture.repository.loadSession(refreshVault: false, background: true) }
        await waitForGate(gate)
        _ = try await fixture.repository.loadSession(refreshVault: false, background: true)
        XCTAssertEqual(DateFormatPrefs.dateStyle, "ymd")
        gate.release()
        _ = try await older.value
        XCTAssertEqual(DateFormatPrefs.dateStyle, "ymd")
    }

    func testOfflineUsesVaultFamilyRatherThanPersonalFirst() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture)
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        XCTAssertEqual(saved.activeFamilyId, "B")
        XCTAssertEqual(saved.selfMemberId, "B-self")
        XCTAssertTrue(saved.flag("genetics"))
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }

    func testOfflineMissingFlagsIsUnavailable() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture, flags: nil)
        let before = try bytes(fixture)
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        XCTAssertEqual(saved.flagResolution, .error)
        XCTAssertFalse(saved.flag("genetics"))
        XCTAssertEqual(try bytes(fixture), before)
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }

    func testOfflineCorruptOrUnboundFlagsIsUnavailable() async throws {
        for flags in ["broken", "[]", "null", #"{"genetics":null}"#, #"{"genetics":"true"}"#] {
            let fixture = VMFixture.make()
            defer { fixture.tearDown() }
            try seed(fixture, flags: flags)
            fixture.vault.write("user-1", "B", "feature_flags", #"{"genetics":true}"#)
            let loaded = await fixture.repository.loadSessionOffline()
            let saved = try XCTUnwrap(loaded)
            XCTAssertEqual(saved.flagResolution, .error)
            XCTAssertFalse(saved.flag("genetics"))
        }
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture, flags: nil)
        fixture.vault.write("user-1", "family-1", VaultDatasets.FEATURE_FLAGS, #"{"genetics":true}"#)
        let loaded = await fixture.repository.loadSessionOffline()
        XCTAssertEqual(try XCTUnwrap(loaded).flagResolution, .error)
        fixture.vault.write("user-1", "B", VaultDatasets.ME, RecoveryURLProtocol.me("No B membership"))
        let unavailable = await fixture.repository.loadSessionOffline()
        XCTAssertNil(unavailable)
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }

    func testOfflineResolvedFalseRemainsFalse() async throws {
        for flags in ["{}", #"{"genetics":false}"#] {
            let fixture = VMFixture.make()
            defer { fixture.tearDown() }
            try seed(fixture, flags: flags)
            let loaded = await fixture.repository.loadSessionOffline()
            let saved = try XCTUnwrap(loaded)
            XCTAssertEqual(saved.flagResolution, .resolved)
            XCTAssertFalse(saved.flag("genetics"))
        }
    }

    func testOfflineHistoryStartsNoSyncOrExtraction() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture, flags: #"{"genetics":true,"lab_extraction":true}"#)
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        fixture.repository.refreshVaultSoon(saved)
        await fixture.repository.refreshVaultNow(saved)
        XCTAssertTrue(saved.flag("genetics"))
        XCTAssertFalse(saved.featureFlagsLive)
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }

    func testLive404CannotUseStaleTrue() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture)
        RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe())))
        RecoveryURLProtocol.route("/feature-flags", .init(status: 404, body: #"{"detail":"feature not available"}"#))
        do {
            _ = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
            XCTFail("Policy refusal used saved true")
        } catch { XCTAssertEqual((error as? ApiError)?.status, 404) }
    }

    func testFlagFailurePreservesTokensVaultQueue() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown() }
        try seed(fixture)
        try fixture.tokens.save(TokenPair(access_token: "saved-access", refresh_token: "saved-refresh"))
        let before = try bytes(fixture)
        RecoveryURLProtocol.route("/me", .init(body: try json(twoFamilyMe())))
        RecoveryURLProtocol.route("/feature-flags", .init(status: 503, body: "{}"))
        do {
            _ = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
            XCTFail("Failed flags published")
        } catch { XCTAssertEqual((error as? ApiError)?.status, 503) }
        XCTAssertTrue(fixture.repository.hasSession())
        XCTAssertEqual(try bytes(fixture), before)
    }
}
