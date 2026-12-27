import XCTest
@testable import DossierMD

/// ADR-0062 on iOS: the client signal on every request, the 426 `client_upgrade_required` answer
/// and the "Update required" state. The binding rule under test: raising the state ends no
/// session and clears nothing (tokens, vault, queue), and a 426 is never a verdict on a write.
/// TWIN: Android `ClientSignalTest.kt` / the update-required tests beside it.
final class UpdateRequiredTests: XCTestCase {
    private var endings = 0

    private func upgrade(_ contentType: String? = "application/json",
                         _ body: String = #"{"detail":{"code":"client_upgrade_required","message":"x","minimum_version":"9.0"}}"#) -> ApiError {
        .http(status: 426, body: body, contentType: contentType, requestId: nil, retryAfterSeconds: nil)
    }

    // MARK: - The signal on a request

    func testStampSetsExactlyTheThreeHeaders() {
        var request = URLRequest(url: URL(string: "https://example.invalid/me")!)
        stampClientSignal(&request, version: "1.4.2")
        XCTAssertEqual(request.allHTTPHeaderFields, [
            "X-Client": "ios", "X-Client-Version": "1.4.2",
            "X-Client-Capabilities": "upgrade_required,vault_key_epoch",
        ])
    }

    // MARK: - What a 426 means for the session, the vault and the queue

    func testTheUpgradeAnswerIsNeverASessionRejectionAndNeverAVerdictOnAWrite() {
        // What `ApiService` throws in place of DossierMD's own JSON 426 `client_upgrade_required`.
        let error: Error = ClientUpgradeRequiredError()
        XCTAssertTrue(OfflinePolicy.isTransportFailure(error))
        XCTAssertTrue(OfflinePolicy.isUnreachable(error), "captured, or served from the vault")
        XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        XCTAssertFalse(OfflinePolicy.isApiRejection(error, statusCodes: Set(400 ..< 500)))
        XCTAssertFalse(OfflinePolicy.isSessionRejected(error))
        XCTAssertFalse(OfflinePolicy.isSecurityHold(error))
        XCTAssertFalse(isDefiniteRefusal(error))
        XCTAssertFalse(error is KnownOfflineError, "it was dispatched")
        // It never reaches the refresh-refusal classification that wipes, and carries no auth wait.
        XCTAssertNil(authRetry(error))
        // Any other 426 stays an ordinary answer: never a session rejection either.
        for other in [upgrade("application/json", #"{"detail":{"code":"something_else"}}"#),
                      upgrade("text/html", "Upgrade Required"), upgrade()] {
            XCTAssertFalse(OfflinePolicy.isApiRejection(other))
            XCTAssertFalse(OfflinePolicy.isSessionRejected(other))
        }
    }

    /// Through the real repository transport: the answer raises the state, the call fails as
    /// "could not ask", and tokens, the vault scope, a stored dataset and a queued write are
    /// untouched. Then "Check again" reads the public policy with no Authorization and clears it.
    @MainActor func testA426RaisesTheStateAndKeepsTheSessionVaultAndQueue() async throws {
        let fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        try fixture.vault.queue("user-1").enqueueNow(.init(idempotencyKey: "upgrade-unrelated", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1))
        let state = ClientUpgradeState.shared
        state.reset()
        defer { fixture.tokens.onSessionEnding = nil; fixture.tearDown(); RecoveryURLProtocol.reset(); state.reset() }
        endings = 0
        fixture.tokens.onSessionEnding = { [weak self] in self?.endings += 1 }
        let queued = await fixture.vault.queue("user-1").snapshot()
        let repo0 = fixture.repository

        func assertNothingCleared(_ what: String) async {
            XCTAssertEqual(fixture.tokens.accessToken(), "access", what)
            XCTAssertEqual(fixture.tokens.refreshToken(), "refresh", what)
            XCTAssertEqual(endings, 0, what)
            XCTAssertEqual(RecoveryURLProtocol.count("/auth/refresh"), 0, what)
            XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1", what)
            XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME), what)
            let after = await fixture.vault.queue("user-1").snapshot()
            XCTAssertEqual(after.map(\.idempotencyKey), queued.map(\.idempotencyKey), what)
            XCTAssertTrue(after.allSatisfy { $0.willReplay && $0.failureStatus == nil }, what)
        }

        RecoveryURLProtocol.route("/families/family-1/members", .init(status: 426, body: upgrade().body))
        do {
            _ = try await fixture.repository.rawApi.createMember("family-1", idempotencyKey: "upgrade-key-0001",
                                                                 bodyJson: #"{"display_name":"Rose"}"#)
            XCTFail("expected the 426")
        } catch {
            XCTAssertTrue(error is ClientUpgradeRequiredError, "\(error)")
            XCTAssertTrue(OfflinePolicy.isUnreachable(error))
            XCTAssertFalse(OfflinePolicy.isApiRejection(error))
        }
        try await waitUntil(timeout: 30) { state.required }
        await assertNothingCleared("after the 426")

        // Any other 426 is an ordinary answer and raises nothing.
        state.reset()
        for (type, body) in [("text/html", upgrade().body), ("application/json", #"{"detail":{"code":"something_else"}}"#)] {
            RecoveryURLProtocol.route("/families/family-1/members", .init(status: 426, contentType: type, body: body))
            do {
                _ = try await repo0.rawApi.createMember("family-1", idempotencyKey: "upgrade-key-0002",
                                                        bodyJson: #"{"display_name":"Rose"}"#)
                XCTFail("expected the 426")
            } catch { XCTAssertEqual((error as? ApiError)?.status, 426, type) }
        }
        try await Task.sleep(nanoseconds: 100_000_000)
        XCTAssertFalse(state.required)
        state.raise()

        // Every request carried the three headers.
        let sent = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/members") == true })
        XCTAssertEqual(sent.value(forHTTPHeaderField: "X-Client"), "ios")
        XCTAssertEqual(sent.value(forHTTPHeaderField: "X-Client-Version"), CLIENT_VERSION)
        XCTAssertEqual(sent.value(forHTTPHeaderField: "X-Client-Capabilities"), "upgrade_required,vault_key_epoch")

        // Check again, still below the floor.
        let repo = fixture.repository
        XCTAssertNotNil(parseClientVersion(CLIENT_VERSION), "the test host's bundle version must be readable")
        RecoveryURLProtocol.route("/client-policy", .init(body: #"{"minimum_versions":{"web":null,"android":null,"ios":"999999.0"}}"#))
        await state.checkAgain { await repo.checkClientPolicy() }
        XCTAssertTrue(state.required)
        XCTAssertEqual(state.message, UPDATE_REQUIRED_STILL)
        let read = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.url?.path.hasSuffix("/client-policy") == true })
        XCTAssertNil(read.value(forHTTPHeaderField: "Authorization"), "the policy is public")
        XCTAssertEqual(read.value(forHTTPHeaderField: "X-Client"), "ios")

        // The read fails.
        RecoveryURLProtocol.route("/client-policy", .init(status: 503, contentType: "text/html", body: "<h1>503</h1>"))
        await state.checkAgain { await repo.checkClientPolicy() }
        XCTAssertTrue(state.required)
        XCTAssertEqual(state.message, UPDATE_REQUIRED_CHECK_FAILED)

        // No floor any more.
        RecoveryURLProtocol.route("/client-policy", .init(body: #"{"minimum_versions":{"web":null,"android":null,"ios":null}}"#))
        await state.checkAgain { await repo.checkClientPolicy() }
        XCTAssertFalse(state.required)
        XCTAssertNil(state.message)
        await assertNothingCleared("after Check again")
    }

    // MARK: - The state holder

    @MainActor func testCheckAgainHasThreeOutcomes() async {
        let state = ClientUpgradeState.shared
        state.reset()
        defer { state.reset() }
        state.raise()

        await state.checkAgain { true }
        XCTAssertTrue(state.required)
        XCTAssertEqual(state.message, UPDATE_REQUIRED_STILL)
        XCTAssertFalse(state.checking)

        await state.checkAgain { nil }
        XCTAssertTrue(state.required)
        XCTAssertEqual(state.message, UPDATE_REQUIRED_CHECK_FAILED)

        await state.checkAgain { false }
        XCTAssertFalse(state.required)
        XCTAssertNil(state.message)
    }

    @MainActor func testTheStartCheckRaisesOnlyBelowTheFloorAndIgnoresFailure() async {
        let state = ClientUpgradeState.shared
        state.reset()
        defer { state.reset() }

        await state.checkAtStart { nil }
        XCTAssertFalse(state.required)
        await state.checkAtStart { false }
        XCTAssertFalse(state.required)
        await state.checkAtStart { true }
        XCTAssertTrue(state.required)
        XCTAssertNil(state.message)
        // A later start check that finds no floor does not clear it: only Check again does.
        await state.checkAtStart { false }
        XCTAssertTrue(state.required)
    }

    // MARK: - Viewing the offline copy behind "Update required"

    @MainActor func testViewingOfflineIsAMemoryFlagThatOnlyClearAndLeaveReset() async {
        let state = ClientUpgradeState.shared
        state.reset()
        defer { state.reset(); OfflineState.shared.markOnline() }

        // Not while no update is required.
        state.viewOffline()
        XCTAssertFalse(state.viewingOffline)
        XCTAssertFalse(ClientUpgradeState.offlineOnly)
        XCTAssertFalse(state.blocksApp, "no update required: the app")

        state.raise()
        XCTAssertTrue(state.blocksApp, "required: the blocking screen")
        state.viewOffline()
        XCTAssertTrue(state.viewingOffline)
        XCTAssertTrue(ClientUpgradeState.offlineOnly)
        XCTAssertTrue(state.required)
        XCTAssertFalse(state.blocksApp, "required and viewing: the app, offline")
        XCTAssertTrue(OfflineState.shared.offline, "the app's own known-offline mode")
        state.raise()
        XCTAssertTrue(state.viewingOffline, "another 426 leaves the choice as it is")

        // The banner's "Update": back to the screen, still required.
        state.leaveOffline()
        XCTAssertFalse(state.viewingOffline)
        XCTAssertFalse(ClientUpgradeState.offlineOnly)
        XCTAssertTrue(state.blocksApp)

        // A successful "Check again" clears everything.
        state.viewOffline()
        state.clear()
        XCTAssertFalse(state.required)
        XCTAssertFalse(state.viewingOffline)
        XCTAssertFalse(ClientUpgradeState.offlineOnly)
        XCTAssertFalse(state.blocksApp)
    }

    func testTheOfflineCopyButtonNeedsASignedInSessionAndASavedSnapshot() {
        XCTAssertTrue(offlineCopyAvailable(signedIn: true, hasSnapshot: true))
        XCTAssertFalse(offlineCopyAvailable(signedIn: false, hasSnapshot: true), "signed out")
        XCTAssertFalse(offlineCopyAvailable(signedIn: true, hasSnapshot: false), "no vault")
        XCTAssertFalse(offlineCopyAvailable(signedIn: false, hasSnapshot: false))
    }

    /// Through the real repository: signed out and "no snapshot" hide the button; a signed-in
    /// session with a snapshot shows it, and so does the same session behind the PIN lock (the
    /// lock screen then comes first).
    @MainActor func testCanViewOfflineCopyOverTheRealVaultAndTokenStore() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset() }
        XCTAssertFalse(fixture.repository.canViewOfflineCopy(), "signed out, nothing saved")
        fixture.seedVault()
        XCTAssertFalse(fixture.repository.canViewOfflineCopy(), "a snapshot but signed out")
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        XCTAssertTrue(fixture.repository.canViewOfflineCopy(), "signed in with a snapshot")
        fixture.vault.remove("user-1", "family-1", VaultDatasets.ME)
        XCTAssertFalse(fixture.repository.canViewOfflineCopy(), "signed in, no snapshot")
        fixture.seedVault()
        fixture.armPinLock(VMFixture.pin, refresh: VMFixture.sealedRefresh)
        XCTAssertTrue(fixture.repository.canViewOfflineCopy(), "locked: offered, the lock screen comes first")
        XCTAssertEqual(RecoveryURLProtocol.requests().count, 0, "the check sends nothing")
    }

    /// While viewing: nothing is sent but the public policy read (no bearer anywhere), a read is
    /// answered from the vault, a refresh is not attempted, the replay drain sends nothing and
    /// keeps every entry, and a new capture is queued. Tokens, vault and queue are untouched.
    @MainActor func testNoAuthenticatedRequestLeavesTheDeviceWhileViewingOffline() async throws {
        let fixture = VMFixture.make()
        fixture.seedVault()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh"))
        let queue = fixture.vault.queue("user-1")
        try queue.enqueueNow(.init(idempotencyKey: "viewing-queued-1", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: queue.retryClock.wallMs()))
        let state = ClientUpgradeState.shared
        state.reset()
        defer {
            fixture.tokens.onSessionEnding = nil; fixture.tearDown(); RecoveryURLProtocol.reset()
            state.reset(); OfflineState.shared.markOnline()
        }
        endings = 0
        fixture.tokens.onSessionEnding = { [weak self] in self?.endings += 1 }
        state.raise()
        state.viewOffline()
        let repo = fixture.repository

        // A raw (no-fallback) call is refused before dispatch; the vault-backed one is answered.
        do { _ = try await repo.rawApi.me(); XCTFail("nothing may be sent") }
        catch { XCTAssertTrue(error is KnownOfflineError, "\(error)") }
        let saved = try await repo.api.me()
        XCTAssertEqual(saved.display_name, "Saved account")
        // No refresh, and the drain sends nothing.
        let owner = try XCTUnwrap(fixture.tokens.refreshOwner())
        let refresh = try await repo.rawApi.refreshSession(owner)
        XCTAssertEqual(refresh, .unreachable)
        XCTAssertNil(fixture.tokens.pendingRefreshRequestId(), "no refresh was prepared")
        await ReplayWorker.drain(repo)
        // A write made now is refused before dispatch as "could not ask": the capture path queues it.
        do {
            _ = try await repo.rawApi.createMember("family-1", idempotencyKey: "viewing-key-0001", bodyJson: "{}")
            XCTFail("nothing may be sent")
        } catch { XCTAssertTrue(OfflinePolicy.isUnreachable(error), "\(error)") }
        try queue.enqueueNow(.init(idempotencyKey: "viewing-queued-2", kind: "measurement",
            familyId: "family-1", pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: queue.retryClock.wallMs()))

        XCTAssertEqual(RecoveryURLProtocol.requests().count, 0, "no request of any kind was sent")

        // The one call allowed: the public policy read, with no Authorization.
        RecoveryURLProtocol.route("/client-policy", .init(body: #"{"minimum_versions":{"ios":"999999.0"}}"#))
        await state.checkAgain { await repo.checkClientPolicy() }
        XCTAssertEqual(state.message, UPDATE_REQUIRED_STILL)
        XCTAssertTrue(state.viewingOffline, "still required: the choice stands")
        let sent = RecoveryURLProtocol.requests()
        XCTAssertEqual(sent.map { $0.url?.path ?? "" }, ["/client-policy"])
        XCTAssertTrue(sent.allSatisfy { $0.value(forHTTPHeaderField: "Authorization") == nil })

        // Nothing ended, wiped or lost.
        XCTAssertEqual(fixture.tokens.accessToken(), "access")
        XCTAssertEqual(fixture.tokens.refreshToken(), "refresh")
        XCTAssertEqual(endings, 0)
        XCTAssertEqual(fixture.vault.activeScope()?.user, "user-1")
        XCTAssertNotNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        let rows = await queue.snapshot()
        XCTAssertEqual(rows.map(\.idempotencyKey), ["viewing-queued-1", "viewing-queued-2"])
        XCTAssertTrue(rows.allSatisfy { $0.willReplay && $0.failureStatus == nil })

        // Leaving the mode lifts the gate again.
        state.leaveOffline()
        _ = try await repo.rawApi.me()
        XCTAssertEqual(RecoveryURLProtocol.count("/me"), 1)
    }

    func testThePolicyFloorsAreReadLeniently() {
        func below(_ version: String, _ floor: String?) -> Bool {
            let policy = ClientPolicyOut(minimum_versions: ClientMinimumVersions(web: "9", android: "9", ios: floor))
            return clientBelowFloor(kind: CLIENT_KIND, version: version, minimumVersions: policy.floors)
        }
        XCTAssertTrue(below("1.3.9", "1.4.0"))
        XCTAssertFalse(below("1.4.0", "1.4.0"))
        XCTAssertFalse(below("1.0", nil))
        XCTAssertFalse(below("1.0", "soon"))
        XCTAssertFalse(below("", "9.0"))
        XCTAssertFalse(clientBelowFloor(kind: CLIENT_KIND, version: "1.0", minimumVersions: ClientPolicyOut().floors))
    }

    func testThePolicyDecodesLeniently() throws {
        func decode(_ json: String) throws -> ClientPolicyOut {
            try JSONDecoder().decode(ClientPolicyOut.self, from: Data(json.utf8))
        }
        XCTAssertEqual(try decode(#"{"minimum_versions":{"web":null,"android":"1.4.0","ios":"2.0"}}"#).minimum_versions?.ios, "2.0")
        XCTAssertNil(try decode(#"{"minimum_versions":{"ios":7}}"#).minimum_versions?.ios)
        XCTAssertNil(try decode("{}").minimum_versions)
        XCTAssertThrowsError(try decode("<html>"))
    }

    // MARK: - A sign-in mode this build does not know

    @MainActor func testAnUnknownSignInModeRefusesTheKeyCheckAndRaisesTheState() async throws {
        let fixture = VMFixture.make()
        let state = ClientUpgradeState.shared
        state.reset()
        defer { fixture.tearDown(); RecoveryURLProtocol.reset(); state.reset() }
        // The stub server's own (verifying) epoch, with only the mode changed.
        let known = #""tno_mode":"compat""#
        XCTAssertTrue(OpaqueLoginStub.vaultEpochBody.contains("," + known))
        for mode in [#""tno_mode":"strict""#, #""tno_mode":"ENFORCE""#, #""tno_mode":"""#, #""tno_mode":null"#, nil] {
            let body = OpaqueLoginStub.vaultEpochBody.replacingOccurrences(
                of: mode == nil ? "," + known : known, with: mode ?? "")
            state.reset()
            RecoveryURLProtocol.route("/auth/vault-epoch", .init(body: body))
            do {
                _ = try await fixture.repository.checkServerKeyPin()
                XCTFail("expected a refusal for \(mode ?? "a missing mode")")
            } catch {
                XCTAssertTrue(error is ServerNeedsNewerAppError, "\(mode ?? "missing"): \(error)")
            }
            try await waitUntil(timeout: 30) { state.required }
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/login/start"), 0, "no credential was sent")
        // "compat" and "enforce" are not refused for their mode.
        for mode in [known, #""tno_mode":"enforce""#] {
            state.reset()
            RecoveryURLProtocol.route("/auth/vault-epoch", .init(
                body: OpaqueLoginStub.vaultEpochBody.replacingOccurrences(of: known, with: mode)))
            do { _ = try await fixture.repository.checkServerKeyPin() }
            catch { XCTAssertFalse(error is ServerNeedsNewerAppError, "\(error)") }
            try await Task.sleep(nanoseconds: 100_000_000)
            XCTAssertFalse(state.required, mode)
        }
        XCTAssertNoThrow(try requireKnownTnoMode("compat"))
        XCTAssertNoThrow(try requireKnownTnoMode("enforce"))
    }
}
