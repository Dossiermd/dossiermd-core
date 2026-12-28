import XCTest
@testable import DossierMD

/// Twin: Android TargetFamilyFlagsTest and web UnitProvider.test.tsx.
@MainActor
final class TargetFamilyFlagsTests: XCTestCase {
    func testAllFlagsRequireExplicitTrueAndResolvedSessions() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Pending").utf8))
        for key in ["measurements", "labs", "lab_extraction", "integration_file_import", "hub_builder", "genetics", "email_in", "public_api", "unknown"] {
            XCTAssertFalse(operatorFlagValue([:], key), key)
            XCTAssertFalse(operatorFlagValue([key: false], key), key)
            XCTAssertTrue(operatorFlagValue([key: true], key), key)
            XCTAssertFalse(Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, flagResolution: .resolved).flag(key))
            var enabled = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil,
                                  featureFlags: [key: true], flagResolution: .resolved)
            XCTAssertTrue(enabled.flag(key))
            for state in [FlagResolution.pending, .error] {
                enabled.flagResolution = state
                XCTAssertFalse(enabled.operatorFlag(key))
            }
        }
    }

    /// Twin: Android TwinLogicTest `aFeatureIsKnownOffOnlyWhenHiddenOrReadAsOff`.
    func testAFeatureIsKnownOffOnlyWhenHiddenOrReadAsOff() throws {
        var me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Pending").utf8))
        func session(_ flags: [String: Bool], _ state: FlagResolution) -> Session {
            Session(me: me, activeFamilyId: "family-1", selfMemberId: nil, featureFlags: flags, flagResolution: state)
        }
        XCTAssertTrue(session(["assessments": false], .resolved).knownOff("assessments"))
        XCTAssertTrue(session([:], .resolved).knownOff("assessments"))
        XCTAssertFalse(session(["assessments": true], .resolved).knownOff("assessments"))
        XCTAssertFalse(session([:], .pending).knownOff("assessments"))
        XCTAssertFalse(session([:], .error).knownOff("assessments"))
        me.hidden_features = ["assessments"]
        XCTAssertTrue(session([:], .error).knownOff("assessments"))
    }

    func testSelectedFamilyTravelsInFlagRequest() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Policy account")
            .replacingOccurrences(of: "family-1", with: "family-B")))
        RecoveryURLProtocol.route("/members", .init(body: "[]"))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"public_api":false}"#))
        RecoveryURLProtocol.route("/usage", .init(body: "{}"))
        let session = try await fixture.repository.loadSession(
            refreshVault: false, applyPreferences: false, preferredFamilyId: "family-B")
        XCTAssertEqual(session.activeFamilyId, "family-B")
        XCTAssertFalse(session.flag("public_api"))
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().first { $0.url?.path.hasSuffix("/feature-flags") == true })
        XCTAssertEqual(URLComponents(url: try XCTUnwrap(request.url), resolvingAgainstBaseURL: false)?.queryItems,
                       [URLQueryItem(name: "family_id", value: "family-B")])
    }
    func testLateFamilyAResponseCannotReplaceB() async throws {
        let fixture = VMFixture.make()
        let gate = RecoveryResponseGate()
        defer { gate.release(); fixture.tearDown(); RecoveryURLProtocol.reset() }
        let me = RecoveryURLProtocol.me("Policy account").replacingOccurrences(of: #""role":"owner"}]"#,
            with: #""role":"owner"},{"id":"B","name":"B","is_personal":false,"role":"member"}]"#)
        RecoveryURLProtocol.route("/me", .init(body: me))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"public_api":true}"#, gate: gate),
                                  .init(body: #"{"public_api":false}"#))
        let old = Task { try await fixture.repository.loadSession(
            refreshVault: false, applyPreferences: false, preferredFamilyId: "family-1") }
        let deadline = Date().addingTimeInterval(30)
        while !gate.isPending && Date() < deadline { await Task.yield() }
        XCTAssertTrue(gate.isPending)
        let current = try await fixture.repository.loadSession(
            refreshVault: false, applyPreferences: false, preferredFamilyId: "B")
        gate.release()
        XCTAssertEqual(current.activeFamilyId, "B")
        XCTAssertFalse(current.flag("public_api"))
        do { _ = try await old.value; XCTFail("late family A response was accepted") }
        catch { XCTAssertTrue(error is CancellationError) }
        XCTAssertEqual(RecoveryURLProtocol.count("/measurements"), 0)
    }

    func testSavedFlagsAreDisplayOnly() throws {
        let me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Saved").utf8))
        let saved = Session(me: me, activeFamilyId: "family-1", selfMemberId: nil,
                            featureFlags: ["public_api": true], featureFlagsLive: false, flagResolution: .resolved)
        XCTAssertTrue(saved.flag("public_api"))
        XCTAssertFalse(saved.canCreateApiKey)
    }

    /// Real legacy AAD/dataset, not a Session fixture. Twin: TargetFamilyFlagsTest.kt.
    func testLegacyVaultKeepsHistoricalScreensWithoutAdmittingLiveWork() async throws {
        RecoveryURLProtocol.reset()
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset(); OfflineState.shared.markOnline() }
        let vault = fixture.vault
        vault.setActiveScope("user-1", "family-1")
        var me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Saved").utf8))
        me.hidden_features = ["journal"]
        vault.write(me.id, "family-1", VaultDatasets.ME, String(decoding: try JSONEncoder().encode(me), as: UTF8.self))
        vault.write(me.id, "family-1", VaultDatasets.MEMBERS, "[]")
        let legacy = #"{"cycle":false,"public_api":true}"#
        vault.write(me.id, "family-1", "feature_flags", legacy)
        vault.write(me.id, "family-1", VaultDatasets.SLEEP_ENTRIES,
                    #"[{"id":"saved-night","member_id":"mem-1","night_of":"2026-10-19","duration_min":480}]"#)
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        XCTAssertTrue(saved.flag("sleep"))
        XCTAssertTrue(saved.flag("exercise"))
        XCTAssertFalse(saved.flag("cycle"))
        XCTAssertFalse(saved.flag("journal"))
        XCTAssertFalse(saved.flag("hub_builder"))
        XCTAssertFalse(saved.flag("unknown"))
        XCTAssertFalse(saved.featureFlagsLive)
        XCTAssertFalse(saved.canCreateApiKey)
        let nights = try await fixture.repository.api.sleepEntries("family-1")
        XCTAssertEqual(nights.map(\.id), ["saved-night"])
        fixture.repository.refreshVaultSoon(saved)
        await fixture.repository.refreshVaultNow(saved)
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
        XCTAssertEqual(vault.read(me.id, "family-1", "feature_flags")?.json, legacy)
        XCTAssertNil(vault.read(me.id, "family-1", VaultDatasets.FEATURE_FLAGS))

        // Explicit current denials take precedence over legacy display defaults.
        vault.write(me.id, "family-1", VaultDatasets.FEATURE_FLAGS, #"{"sleep":false,"exercise":false}"#)
        let reloaded = await fixture.repository.loadSessionOffline()
        let current = try XCTUnwrap(reloaded)
        XCTAssertFalse(current.flag("sleep"))
        XCTAssertFalse(current.flag("exercise"))
        XCTAssertFalse(current.flag("public_api"))
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }

    func testAbsentFlagSnapshotsDoNotInventHistoricalAvailability() async throws {
        RecoveryURLProtocol.reset()
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset(); OfflineState.shared.markOnline() }
        fixture.vault.setActiveScope("user-1", "family-1")
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, RecoveryURLProtocol.me("Saved"))
        let loaded = await fixture.repository.loadSessionOffline()
        let saved = try XCTUnwrap(loaded)
        XCTAssertFalse(saved.flag("sleep"))
        XCTAssertFalse(saved.flag("exercise"))
        XCTAssertFalse(saved.canCreateApiKey)
        XCTAssertTrue(RecoveryURLProtocol.requests().isEmpty)
    }
}
