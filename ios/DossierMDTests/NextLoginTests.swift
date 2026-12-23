import XCTest
@testable import DossierMD

/// Nothing of one login reaches the next one on the same phone: not what a duress unlock leaves
/// stored, and not a sign-in or sign-up answer that lands after another login began. The late
/// sign-up is in `TnoCryptoTwinTests`, beside the sign-up fixtures it needs.
/// TWIN: Android `NextLoginTest.kt`.
final class NextLoginTests: XCTestCase {
    private var tokens: TokenStore!
    private var repo: DossierMDRepository!

    override func setUp() {
        RepoStubURLProtocol.reset()
        tokens = TokenStore()
        tokens.clear()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        repo = DossierMDRepository(api: api, rawApi: api, tokens: tokens)
    }

    override func tearDown() async throws {
        tokens?.setBgWifiOnly(false)
        tokens?.clear()
        await RepoStubURLProtocol.cancelAll()
        RepoStubURLProtocol.reset()
    }

    private static func pair(_ name: String) -> TokenPair {
        TokenPair(access_token: "\(name)-access", refresh_token: "\(name)-refresh", token_type: "bearer")
    }

    private static func connectEverything(_ tokens: TokenStore, _ member: String) {
        tokens.saveCgmConnection("sealed-\(member)", "eu", member, "patient-\(member)")
        tokens.setCgmSourceId("cgm-source-\(member)")
        tokens.setHealthSourceId("health-source-\(member)")
        tokens.setLastSync("2026-01-01T00:00:00Z")
        tokens.setHealthGranted(true)
        UserDefaults.standard.set(true, forKey: "health_first_sync_started")
    }

    private static func anotherLoginBegins(_ tokens: TokenStore) {
        do { try tokens.save(pair("next")) } catch { XCTFail("the next sign-in could not be saved: \(error)") }
        connectEverything(tokens, "next")
    }

    private func assertTheNextLoginIsUntouched(line: UInt = #line) {
        XCTAssertEqual(tokens.accessToken(), "next-access", line: line)
        XCTAssertEqual(tokens.refreshToken(), "next-refresh", line: line)
        XCTAssertEqual(tokens.cgmSealedCreds(), "sealed-next", line: line)
        XCTAssertEqual(tokens.healthSourceId(), "health-source-next", line: line)
    }

    /// The passkey step's answer. `during` runs while the request for `path` is under way.
    private func answer(during path: String, _ during: @escaping @Sendable () -> Void = {}) {
        RepoStubURLProtocol.respond { request in
            let sent = request.url?.path ?? ""
            var reply: RepoStubURLProtocol.Reply
            if sent.hasSuffix("/auth/passkey-factor/complete") {
                reply = .init(status: 200, contentType: "application/json",
                              body: #"{"access_token":"late-access","refresh_token":"late-refresh","token_type":"bearer"}"#)
            } else {
                reply = .init(status: 503, contentType: "application/json", body: #"{"detail":"unavailable"}"#)
            }
            if sent.hasSuffix(path) { reply.beforeResponse = during }
            return reply
        }
        VaultCustody.stashPendingTwofaMuk(Data(repeating: 1, count: 32), challenge: "challenge")
    }

    func testASignInAfterADuressUnlockInheritsNothing() throws {
        try tokens.save(Self.pair("first"))
        Self.connectEverything(tokens, "first")
        tokens.setBgWifiOnly(true)
        try tokens.enablePinLock("sealed", "duress")
        tokens.clearMemory(sessionEnding: true)
        // The real PIN must still find the account until someone signs in.
        XCTAssertEqual(tokens.pinSealedRefresh(), "sealed")
        XCTAssertTrue(tokens.cgmConnected())

        try tokens.save(Self.pair("next"))

        XCTAssertEqual(tokens.accessToken(), "next-access")
        XCTAssertFalse(tokens.cgmConnected())
        XCTAssertNil(tokens.cgmSealedCreds())
        XCTAssertNil(tokens.cgmMemberId())
        XCTAssertNil(tokens.cgmPatientId())
        XCTAssertNil(tokens.cgmSourceId())
        XCTAssertNil(tokens.healthSourceId())
        XCTAssertNil(tokens.lastSync())
        XCTAssertFalse(tokens.healthGranted())
        XCTAssertFalse(UserDefaults.standard.bool(forKey: "health_first_sync_started"))
        // What describes the phone, not the person, stays.
        XCTAssertTrue(tokens.bgWifiOnly())
    }

    func testASignInAnswerForAnEarlierLoginIsRefused() {
        let login = tokens.loginGeneration()
        Self.anotherLoginBegins(tokens)

        XCTAssertThrowsError(try tokens.save(Self.pair("late"), login: login)) { XCTAssertTrue($0 is CancellationError) }

        assertTheNextLoginIsUntouched()
    }

    func testALateSecondStepIsRefused() async {
        let store = tokens!
        answer(during: "/auth/passkey-factor/complete") {
            Self.anotherLoginBegins(store)
            VaultCustody.stashPendingTwofaMuk(Data(repeating: 1, count: 32), challenge: "challenge")
        }

        do {
            _ = try await repo.passkeyFactorComplete(challenge: "challenge", handle: "handle", credential: [:])
            XCTFail("a late second step opened a session")
        } catch { XCTAssertTrue(error is CancellationError, "\(error)") }

        assertTheNextLoginIsUntouched()
    }

    func testAFailedUnlockGivesUpOnlyItsOwnLogin() async throws {
        let store = tokens!
        answer(during: "/auth/vault-keys") { Self.anotherLoginBegins(store) }

        do {
            _ = try await repo.passkeyFactorComplete(challenge: "challenge", handle: "handle", credential: [:])
            XCTFail("a failed unlock opened a session")
        } catch is DossierMDRepository.VaultUnlockError {}

        assertTheNextLoginIsUntouched()
    }

    func testASecondStepStillReachesTheUnlockAfterItsSaveClearedTheKeys() async throws {
        nonisolated(unsafe) var marked = false
        answer(during: "/auth/vault-keys") { marked = VaultCustody.isZeroKnowledgeSession() }

        do {
            _ = try await repo.passkeyFactorComplete(challenge: "challenge", handle: "handle", credential: [:])
            XCTFail("a failed unlock opened a session")
        } catch is DossierMDRepository.VaultUnlockError {
            XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/auth/vault-keys").count, 1)
            XCTAssertTrue(marked, "a session was saved before its password was marked never to be sent")
        }

        XCTAssertFalse(tokens.hasSession())
    }

    func testASaveThatFailsAfterItsWriteLeavesNoSession() {
        let failing = TokenStore(afterCredentialWrite: { throw CredentialStorageError() })

        XCTAssertThrowsError(try failing.save(Self.pair("next")))

        XCTAssertFalse(failing.hasSession())
        XCTAssertEqual(TokenStore().loadCredentials(), .absent)
    }

    /// The Keychain item of a sign-in that was given up could not be removed: the session stays closed,
    /// and the next read of the store finishes the removal instead of opening it.
    /// TWIN: Android aGivenUpSignInThatCannotBeRemovedNeverOpens.
    func testAGivenUpSignInThatCannotBeRemovedNeverOpens() throws {
        for failedSave in [false, true] {
            nonisolated(unsafe) var stuck = false
            let store = TokenStore(afterCredentialWrite: {
                guard failedSave else { return }
                stuck = true
                throw CredentialStorageError()
            }, credentialRemover: { stuck ? false : KeychainStore.removeCredential(account: $0) })

            if failedSave {
                XCTAssertThrowsError(try store.save(Self.pair("next")))
            } else {
                let login = try store.save(Self.pair("next"))
                stuck = true
                XCTAssertTrue(store.clearLogin(login))
            }
            XCTAssertEqual(store.credentialState(), .unavailable)
            XCTAssertEqual(store.loadCredentials(), .unavailable)
            XCTAssertFalse(store.hasSession())
            XCTAssertEqual(TokenStore(credentialRemover: { _ in false }).loadCredentials(), .unavailable, "a restart opened it")

            stuck = false
            XCTAssertEqual(store.credentialState(), .absent)
            XCTAssertEqual(TokenStore().loadCredentials(), .absent)
        }
    }

    func testANewSignInReplacesOneThatCouldNotBeRemoved() throws {
        nonisolated(unsafe) var stuck = false
        let store = TokenStore(credentialRemover: { stuck ? false : KeychainStore.removeCredential(account: $0) })
        try store.save(Self.pair("first"))
        stuck = true
        store.clear()
        stuck = false

        try store.save(Self.pair("next"))

        guard case .present = store.credentialState() else { return XCTFail("the new session was removed") }
        XCTAssertEqual(store.accessToken(), "next-access")
    }

    /// The app stopped after the new session was stored and before the note about the old one went.
    func testANoteAboutAnEarlierSessionNeverRemovesTheNextOne() throws {
        let note = "session_removal_pending"
        nonisolated(unsafe) var stuck = false
        let store = TokenStore(credentialRemover: { stuck ? false : KeychainStore.removeCredential(account: $0) })
        try store.save(Self.pair("first"))
        stuck = true
        store.clear()
        stuck = false
        let left = try XCTUnwrap(UserDefaults.standard.string(forKey: note))
        try store.save(Self.pair("next"))
        UserDefaults.standard.set(left, forKey: note)

        guard case .present = TokenStore().loadCredentials() else { return XCTFail("the new session was removed") }
        XCTAssertNil(UserDefaults.standard.string(forKey: note))
    }

    /// The note names no session: storing the next one renames it. TWIN: Android aNoteThatNamesNoSessionNeverRemovesTheNextOne.
    func testANoteThatNamesNoSessionNeverRemovesTheNextOne() throws {
        let note = "session_removal_pending"
        nonisolated(unsafe) var duringWrite: String?
        let store = TokenStore(beforeCredentialWrite: { duringWrite = UserDefaults.standard.string(forKey: note) })
        try store.save(Self.pair("first"))
        UserDefaults.standard.set("any", forKey: note)

        try store.save(Self.pair("next"))

        XCTAssertNotNil(duringWrite)
        XCTAssertNotEqual(duringWrite, "any")
        XCTAssertNil(UserDefaults.standard.string(forKey: note))
    }

    func testKeysAreStoredOnlyWhileTheirLoginLasts() throws {
        let login = try tokens.save(Self.pair("first"))
        var stored = 0
        try tokens.withLogin(login) { stored += 1 }
        tokens.clear()

        XCTAssertThrowsError(try tokens.withLogin(login) { stored += 1 }) { XCTAssertTrue($0 is CancellationError) }
        XCTAssertEqual(stored, 1)
    }

    /// A phone whose clock is wrong learns the server's time in the check before a sign-in; the save
    /// between that and storing the keys must not forget it.
    func testANewSignInKeepsWhatTheServerCheckLearnt() throws {
        defer { VaultCustody.resetPinsForTest() }
        let seed = Data(repeating: 31, count: 32)
        let issuer = try TnoCrypto.ed25519PublicKeyFromSeed(seed)
        let server = URL(string: "https://next-login.example.test/")!
        try VaultCustody.confirmServerKeyPin(origin: VaultCustody.canonicalOrigin(server), issuerPublicKey: issuer, pubRecovery: nil)
        let epochKey = try TnoCrypto.xwingKeygenDerand(seed).publicKey
        let now = UInt64(Date().timeIntervalSince1970)
        let (issued, expires) = (now - 1000, now + 2600)
        let signed = Data("dm-grant-epoch-v1|next0001".utf8)
            + withUnsafeBytes(of: issued.bigEndian) { Data($0) } + withUnsafeBytes(of: expires.bigEndian) { Data($0) } + epochKey
        let epoch = TnoCrypto.SignedGrantEpochWire(
            kid: "next0001", issuedAt: issued, expiresAt: expires, publicKeyB64u: TnoCrypto.b64uEncode(epochKey),
            issuerPublicKeyB64u: TnoCrypto.b64uEncode(issuer), signatureB64u: TnoCrypto.b64uEncode(try TnoCrypto.ed25519Sign(seed, signed)))
        VaultCustody.markZeroKnowledgeSession()
        VaultCustody.cacheEpoch(epoch, dateHeader: "Sun, 06 Nov 1994 08:49:37 GMT", baseURL: server)
        XCTAssertEqual(VaultCustody.currentClockSkewSecForTest(), -900)

        try tokens.save(Self.pair("next"))

        XCTAssertTrue(VaultCustody.isZeroKnowledgeSession())
        XCTAssertEqual(VaultCustody.currentEpochForTest(), epoch)
        XCTAssertEqual(VaultCustody.currentClockSkewSecForTest(), -900)
        tokens.clear()
        XCTAssertEqual(VaultCustody.currentClockSkewSecForTest(), 0)
        XCTAssertFalse(VaultCustody.isZeroKnowledgeSession())
    }
}
