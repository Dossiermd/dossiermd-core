import XCTest
@testable import DossierMD

// Twins: Android AccountFormatPreferencesTest ↔ web SettingsPage.test.tsx.
// Merge regressions.
@MainActor final class SettingsFeaturePolicyTests: XCTestCase {
    private func profile(_ hidden: [String], family: String = "family-1") throws -> String {
        var me = try JSONDecoder().decode(Me.self, from: Data(RecoveryURLProtocol.me("Policy fixture")
            .replacingOccurrences(of: "family-1", with: family).utf8))
        me.hidden_features = hidden
        return String(decoding: try JSONEncoder().encode(me), as: UTF8.self)
    }

    func testFeatureQueueKeepsBothReceiptsAndUnknownKeysWithLiveTargetPolicy() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["cycle", "journal", "future_key"])
        defer { h.close() }
        h.vm.onAppBackgrounded()
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        // The app can read the profile in the background too, so each change follows its PATCH, not a
        // count of reads.
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal", "future_key"])))
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile(["journal", "future_key"]), gate: gate))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"cycle":true,"journal":true}"#))
        let first = Task { try await h.vm.setFeatureVisibility("cycle", visible: true) }
        try await waitUntil { gate.isPending }
        var queued = false
        let second = Task { queued = true; return try await h.vm.setFeatureVisibility("journal", visible: true) }
        try await waitUntil { queued }
        XCTAssertEqual(h.requests.filter { $0.httpMethod == "PATCH" }.count, 1)
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile(["future_key"])))
        gate.release()
        let firstSaved = try await first.value, secondSaved = try await second.value
        XCTAssertTrue(firstSaved); XCTAssertTrue(secondSaved)
        XCTAssertEqual(h.confirmedHidden, ["future_key"])
        let patches = try h.requests.filter { $0.httpMethod == "PATCH" }.map {
            try JSONSerialization.jsonObject(with: h.body($0)) as? [String: [String]]
        }
        XCTAssertEqual(patches, [["hidden_features": ["journal", "future_key"]], ["hidden_features": ["future_key"]]])
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
        XCTAssertTrue(session.featureFlagsLive)
        XCTAssertTrue(session.flag("cycle")); XCTAssertTrue(session.flag("journal"))
        for request in h.requests where request.url?.path.hasSuffix("/feature-flags") == true {
            XCTAssertEqual(URLComponents(url: try XCTUnwrap(request.url), resolvingAgainstBaseURL: false)?.queryItems,
                           [URLQueryItem(name: "family_id", value: "family-1")])
        }
    }

    func testFreshDeniedOrFailedPolicyCannotDispatchAFeaturePatch() async throws {
        for status in [200, 503] {
            let h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["cycle"])
            defer { h.close() }
            h.vm.onAppBackgrounded()
            RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle"])))
            RecoveryURLProtocol.route("/feature-flags", .init(status: status, body: #"{"cycle":false}"#))
            do { _ = try await h.vm.setFeatureVisibility("cycle", visible: true); XCTFail("Unavailable policy accepted") }
            catch {}
            XCTAssertFalse(h.recordedMethods.contains("PATCH"))
            guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
            XCTAssertFalse(session.flag("cycle"))
            if status == 503 {
                XCTAssertTrue(session.featureFlagsError)
                XCTAssertEqual(session.featureFlags["cycle"], true)
                let reads = RecoveryURLProtocol.count("/me")
                do { _ = try await h.vm.setFeatureVisibility("cycle", visible: true); XCTFail("Failed recheck accepted a new write") }
                catch {}
                XCTAssertEqual(RecoveryURLProtocol.count("/me"), reads)
            }
            else { XCTAssertEqual(session.featureFlags["cycle"], false) }
        }
    }

    func testPolicyFailureAfterFeaturePatchCannotReportSavedOrKeepLiveAuthority() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["cycle"])
        defer { h.close() }
        h.vm.onAppBackgrounded()
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle"])))
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile([])))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"cycle":true}"#))
        RecoveryURLProtocol.routeOncePatched("/feature-flags", patching: "/me", .init(status: 503, body: "{}"))
        do { _ = try await h.vm.setFeatureVisibility("cycle", visible: true); XCTFail("Unconfirmed policy reported saved") }
        catch {}
        XCTAssertEqual(h.requests.filter { $0.httpMethod == "PATCH" }.count, 1)
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
        XCTAssertTrue(session.me.hidden_features.isEmpty)
        XCTAssertTrue(session.featureFlags.isEmpty)
        XCTAssertFalse(session.featureFlagsLive)
    }

    func testScratchRoundTripUnderLoad() async throws {
        let busy = (0..<6).map { _ in Task.detached(priority: .high) { while !Task.isCancelled { _ = (0..<20_000).reduce(0, &+); await Task.yield() } } }
        defer { busy.forEach { $0.cancel() } }
        try await testHeldFeaturePolicyAndQueuedIntentRetireAcrossFamilyRoundTrip()
    }

    private func scratchStep(_ name: String, _ h: SettingsShellHarness, _ work: () async throws -> Void) async throws {
        do { try await work() } catch {
            let sent = h.requests.map { "\($0.httpMethod ?? "") \($0.url?.path ?? "")" }.joined(separator: ",")
            print("SCRATCH stuck step=\(name) type=\(type(of: error)) error=\(String(reflecting: error)) cancelled=\(Task.isCancelled) offline=\(OfflineState.shared.offline) sent=\(sent)")
            throw error
        }
    }

    func testHeldFeaturePolicyAndQueuedIntentRetireAcrossFamilyRoundTrip() async throws {
        let h: SettingsShellHarness
        do { h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["cycle", "journal"]) }
        catch { print("SCRATCH stuck step=open type=\(type(of: error)) error=\(String(reflecting: error))"); throw error }
        defer { h.close() }
        h.vm.onAppBackgrounded()
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal"])))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"cycle":true,"journal":true}"#, gate: gate))
        let first = Task { try await h.vm.setFeatureVisibility("cycle", visible: true) }
        try await waitUntil { gate.isPending }
        var queued = false
        let second = Task { queued = true; return try await h.vm.setFeatureVisibility("journal", visible: true) }
        try await waitUntil { queued }
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"cycle":false,"journal":false}"#))
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal"], family: "family-B")))
        try await scratchStep("adopt1", h) { try await h.vm.adoptErasedFamilySession() }
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal"])))
        try await scratchStep("adopt2", h) { try await h.vm.adoptErasedFamilySession() }
        gate.release()
        do { _ = try await first.value; XCTFail("Retired policy request accepted") } catch {}
        do { _ = try await second.value; XCTFail("Retired queued intent accepted") } catch {}
        XCTAssertFalse(h.recordedMethods.contains("PATCH"))
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
        XCTAssertEqual(session.activeFamilyId, "family-1")
        XCTAssertTrue(session.featureFlagsLive)
        XCTAssertEqual(session.featureFlags["cycle"], false); XCTAssertEqual(session.featureFlags["journal"], false)
        XCTAssertEqual(session.me.hidden_features, ["cycle", "journal"])
    }

    func testNewFamilyWaitsForCancelledCallersDispatchedWholeListPatchBeforeReading() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["cycle", "journal", "future_key"])
        defer { h.close() }
        h.vm.onAppBackgrounded()
        let gate = RecoveryResponseGate()
        defer { gate.release() }
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal", "future_key"])))
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile(["journal", "future_key"]), gate: gate))
        RecoveryURLProtocol.route("/feature-flags", .init(body: #"{"cycle":true,"journal":true}"#))
        let first = Task { try await h.vm.setFeatureVisibility("cycle", visible: true) }
        try await waitUntil { gate.isPending && h.recordedMethods.contains("PATCH") }
        first.cancel()
        RecoveryURLProtocol.route("/me", .init(body: try profile(["cycle", "journal", "future_key"], family: "family-B")))
        try await h.vm.adoptErasedFamilySession()
        var queued = false
        let second = Task { queued = true; return try await h.vm.setFeatureVisibility("journal", visible: true) }
        try await waitUntil { queued }
        try await Task.sleep(nanoseconds: 300_000_000)
        XCTAssertEqual(h.requests.filter { $0.httpMethod == "PATCH" }.count, 1)
        // The app can read the profile in the background too, so reads aren't counted. The saved list
        // changes only now: a second change that read before this would send "cycle" back below.
        RecoveryURLProtocol.route("/me", .init(body: try profile(["journal", "future_key"], family: "family-B")))
        RecoveryURLProtocol.routeOncePatched("/me", .init(body: try profile(["future_key"], family: "family-B")))
        gate.release()
        do { _ = try await first.value; XCTFail("Retired family receipt accepted") } catch {}
        let saved = try await second.value
        XCTAssertTrue(saved)
        let patches = try h.requests.filter { $0.httpMethod == "PATCH" }.map {
            try JSONSerialization.jsonObject(with: h.body($0)) as? [String: [String]]
        }
        XCTAssertEqual(patches, [["hidden_features": ["journal", "future_key"]], ["hidden_features": ["future_key"]]])
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing session") }
        XCTAssertEqual(session.activeFamilyId, "family-B")
        XCTAssertEqual(session.me.hidden_features, ["future_key"])
        XCTAssertTrue(session.featureFlagsLive)
    }
}
