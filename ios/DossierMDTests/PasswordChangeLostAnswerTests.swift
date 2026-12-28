import CryptoKit
import XCTest
@testable import DossierMD

/// A password, two-factor or Secret Key change commits before it answers. When the answer is lost, the next refresh asks the
/// server what became of the change: the phone gets the session the change issued, or learns that
/// nothing changed. Neither may cost the session, the offline vault or the entries not yet sent.
/// TWIN: Android data/PasswordChangeLostAnswerTest.kt.
final class PasswordChangeLostAnswerTests: XCTestCase {
    private typealias Reply = AuthStubURLProtocol.Reply

    /// What the server saw, and how it answers.
    private final class Server: @unchecked Sendable {
        private let lock = NSLock()
        private var changes: [String?] = []
        private var refreshes: [String?] = []
        private var signedOut: [String?] = []
        private var refused = 0
        private var change: (String?) -> Reply = { _ in PasswordChangeLostAnswerTests.lost }
        private var refresh: (String?) -> Reply = { _ in PasswordChangeLostAnswerTests.lost }

        private func locked<T>(_ body: () -> T) -> T { lock.lock(); defer { lock.unlock() }; return body() }
        var changeIds: [String?] { locked { changes } }
        var refreshIds: [String?] { locked { refreshes } }
        var signOuts: [String?] { locked { signedOut } }
        var refusals: Int { locked { refused } }
        func refuse() { locked { refused += 1 } }
        func onChange(_ reply: @escaping (String?) -> Reply) { locked { change = reply } }
        func onRefresh(_ reply: @escaping (String?) -> Reply) { locked { refresh = reply } }
        func forget() { locked { changes = []; refreshes = [] } }

        func answer(_ request: URLRequest) -> Reply {
            let path = request.url?.path ?? ""
            let id = PasswordChangeLostAnswerTests.changeId(request)
            if ["/auth/change-password", "/auth/2fa/enable", "/auth/2fa/disable", "/auth/strict-tno"].contains(where: { path.hasSuffix($0) }) {
                return locked { () -> (String?) -> Reply in changes.append(id); return change }(id)
            }
            if path.hasSuffix("/auth/refresh") {
                return locked { () -> (String?) -> Reply in refreshes.append(id); return refresh }(id)
            }
            if path.hasSuffix("/auth/logout") {
                locked { signedOut.append(request.value(forHTTPHeaderField: "Authorization")) }
                return Reply(status: 204, contentType: nil, body: "")
            }
            return Reply(status: 404, contentType: "application/json", body: #"{"detail":"Not Found"}"#)
        }
    }

    private static let lost = Reply(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost))
    private static let revoked = Reply(status: 401, contentType: "application/json",
                                       body: #"{"detail":{"code":"revoked","message":"Please sign in again."}}"#)
    private static let issued = answer(0, sid: NativeRefreshFixtures.OTHER_SID)

    private static func answer(_ generation: Int64, sid: String = NativeRefreshFixtures.SID) -> Reply {
        let data = try! JSONEncoder().encode(NativeRefreshFixtures.pair(generation: generation, sid: sid))
        return Reply(status: 200, contentType: "application/json", body: String(decoding: data, as: UTF8.self))
    }

    private static func changeId(_ request: URLRequest) -> String? {
        var data = request.httpBody ?? Data()
        if data.isEmpty, let stream = request.httpBodyStream {
            stream.open()
            defer { stream.close() }
            var buffer = [UInt8](repeating: 0, count: 4096)
            while true {
                let count = stream.read(&buffer, maxLength: buffer.count)
                if count <= 0 { break }
                data.append(buffer, count: count)
            }
        }
        return ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["change_id"] as? String
    }

    private var tokens: TokenStore!
    private var repo: DossierMDRepository!
    private var server: Server!
    private var directory: URL!
    private let body = ChangePasswordRequest(current_password: "the-current-one", new_password: "a-new-password-123")

    override func setUp() async throws {
        AuthStubURLProtocol.reset()
        let server = Server()
        self.server = server
        AuthStubURLProtocol.respond { server.answer($0) }
        directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory) { key }
        vault.setActiveScope("user-1", "family-1")
        tokens = TokenStore()
        tokens.clear()
        try tokens.save(NativeRefreshFixtures.pair())
        repo = repository(tokens, vault)
        tokens.setSessionRejectionHandler { _ in server.refuse() }
        try await XCTUnwrap(repo.offlineQueue()).enqueue(.init(
            idempotencyKey: "unsent", kind: "measurement", familyId: "family-1",
            pathSuffix: "measurements", bodyJson: "{}", capturedAtEpochMs: 1_788_851_100_000))
    }

    override func tearDown() async throws {
        tokens.setSessionRejectionHandler(nil)
        tokens.clear()
        AuthStubURLProtocol.reset()
        try? FileManager.default.removeItem(at: directory)
    }

    private func repository(_ tokens: TokenStore, _ vault: OfflineVault? = nil) -> DossierMDRepository {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        let api = ApiService(tokens: tokens, session: URLSession(configuration: config))
        return DossierMDRepository(api: api, tokens: tokens, vault: vault)
    }

    private func change() async -> Error? {
        do { try await repo.changePassword(body); return nil } catch { return error }
    }

    private func assertNothingLost(line: UInt = #line) async throws {
        XCTAssertEqual(0, server.refusals, "the phone signed out", line: line)
        XCTAssertNotNil(tokens.refreshOwner(), line: line)
        let queued = try await XCTUnwrap(repo.offlineQueue()).snapshot()
        XCTAssertEqual(["unsent"], queued.map { $0.idempotencyKey }, line: line)
    }

    func testALostAnswerEndsSignedInWithTheIssuedSession() async throws {
        let shapes = [Self.lost, Self.revoked,
                      Reply(status: 500, contentType: "application/json", body: #"{"detail":"Internal Server Error"}"#),
                      Reply(status: 200, contentType: "text/html", body: "<html></html>")]
        for shape in shapes {
            server.forget()
            try tokens.save(NativeRefreshFixtures.pair())
            let server = self.server!
            server.onChange { _ in shape }
            // Like the server: without the ID, the replaced session is refused.
            server.onRefresh { id in id != nil && id == server.changeIds.last ? Self.issued : Self.revoked }
            let error = await change()
            XCTAssertNil(error)
            XCTAssertNotNil(server.changeIds.last ?? nil)
            XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
            XCTAssertNil(tokens.pendingChange())
            XCTAssertFalse(tokens.hasPendingRefresh())
            try await assertNothingLost()
        }
    }

    func testAChangeThatNeverArrivedSaysSo() async throws {
        server.onRefresh { _ in Self.answer(8) }
        let failure = await change()
        let error = try XCTUnwrap(failure)
        XCTAssertTrue(error is ChangeNotSaved, "\(error)")
        XCTAssertFalse(outcomeUnknown(error))
        XCTAssertEqual("Your password wasn't changed. Check your connection and try again.", changePasswordFailureMessage(error))
        XCTAssertEqual(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)
        XCTAssertNil(tokens.pendingChange())
        try await assertNothingLost()
    }

    func testAnUnreachableServerIsAskedAgainAfterARestart() async throws {
        let failure = await change()
        XCTAssertTrue(outcomeUnknown(try XCTUnwrap(failure)))
        let id = try XCTUnwrap(server.changeIds.last ?? nil)
        XCTAssertEqual(id, tokens.pendingChange())
        try await assertNothingLost()

        let reopened = TokenStore()
        guard case .present = reopened.loadCredentials() else { return XCTFail("session lost") }
        XCTAssertEqual(id, reopened.pendingChange())
        let owner = try XCTUnwrap(reopened.refreshOwner())
        let prepared = try await reopened.prepareRefresh(owner)
        XCTAssertEqual(id, prepared?.request.change_id)
        let saved = try await reopened.saveRefreshed(
            owner, NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID), changeId: id)
        XCTAssertTrue(saved)
        XCTAssertNil(reopened.pendingChange())
    }

    func testAPinLockedPhoneRecoversAfterTheNextUnlock() async throws {
        try NativeRefreshFixtures.armPinSession(tokens, pair: NativeRefreshFixtures.pair())
        let failure = await change()
        XCTAssertNotNil(failure)
        try await NativeRefreshFixtures.unlockPinSession(tokens)
        let id = try XCTUnwrap(server.changeIds.last ?? nil)
        XCTAssertEqual(id, tokens.pendingChange())
        server.onRefresh { $0 == id ? Self.issued : Self.revoked }
        let owner = try XCTUnwrap(tokens.refreshOwner())
        let refreshed = try await repo.rawApi.refreshOwned(owner)
        guard case .refreshed = refreshed else { return XCTFail("not recovered") }
        XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        try await assertNothingLost()
    }

    /// The app lock drops the session from memory while the change is on the wire, so its answer can't
    /// be stored. The refresh after the unlock settles it, whichever lands first and whether or not the
    /// change went through.
    func testALockWhileTheAnswerIsOnItsWayLosesNothing() async throws {
        for (committed, unlockFirst) in [(true, true), (true, false), (false, true), (false, false)] {
            let name = "committed=\(committed) unlockFirst=\(unlockFirst)"
            server.forget()
            try NativeRefreshFixtures.armPinSession(tokens, pair: NativeRefreshFixtures.pair())
            var late = committed ? Self.issued : Self.lost
            late.delay = 1
            let answer = late, server = self.server!
            server.onChange { _ in answer }
            server.onRefresh { id in
                if !committed { return Self.answer(8) }
                return id != nil && id == server.changeIds.last ? Self.issued : Self.revoked
            }
            let changing = Task { await change() }
            let end = Date().addingTimeInterval(30)
            while server.changeIds.isEmpty, Date() < end { try await Task.sleep(nanoseconds: 10_000_000) }
            tokens.clearMemory()
            if unlockFirst { try await NativeRefreshFixtures.unlockPinSession(tokens) }
            _ = await changing.value
            if !unlockFirst {
                XCTAssertTrue(server.refreshIds.isEmpty, "\(name): asked while locked")
                try await NativeRefreshFixtures.unlockPinSession(tokens)
            }
            if tokens.pendingChange() != nil {
                let refreshed = try await repo.rawApi.refreshOwned(XCTUnwrap(tokens.refreshOwner()))
                guard case .refreshed = refreshed else { return XCTFail("\(name): not recovered") }
            }
            XCTAssertEqual(server.refreshIds.last, server.changeIds.last, name)
            XCTAssertEqual(committed ? NativeRefreshFixtures.OTHER_SID : NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId, name)
            XCTAssertNil(tokens.pendingChange(), name)
            try await assertNothingLost()
        }
    }

    /// A refresh during the change goes without the ID (asking would rule the change out), and its
    /// refusal says nothing: the change may have gone through.
    func testARefreshDuringTheChangeNeverAsksAndNeverSignsOut() async throws {
        let late = Reply(status: 0, contentType: nil, body: "", error: URLError(.networkConnectionLost), delay: 1)
        server.onChange { _ in late }
        server.onRefresh { $0 != nil ? Self.issued : Self.revoked }
        let changing = Task { await change() }
        let end = Date().addingTimeInterval(30)
        while server.changeIds.isEmpty, Date() < end { try await Task.sleep(nanoseconds: 10_000_000) }
        let during = try await repo.rawApi.refreshOwned(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertEqual(.unreachable, during)
        XCTAssertEqual([nil], server.refreshIds)
        let failure = await changing.value
        XCTAssertNil(failure)
        XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
        try await assertNothingLost()
    }

    /// An ordinary rotation that lands during the change keeps the change pending.
    func testARotationDuringTheChangeKeepsTheChangePending() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        tokens.beginCredentialChange(owner)
        let id = try await tokens.beginChange(owner)
        XCTAssertNotNil(id)
        let during = try await tokens.prepareRefresh(owner)
        XCTAssertNotNil(during)
        XCTAssertNil(during?.request.change_id)
        let saved = try await tokens.saveRefreshed(owner, NativeRefreshFixtures.pair(generation: 8))
        XCTAssertTrue(saved)
        XCTAssertEqual(id, tokens.pendingChange())
        tokens.endCredentialChange(owner, published: false)
        let after = try await tokens.prepareRefresh(XCTUnwrap(tokens.refreshOwner()))
        XCTAssertEqual(id, after?.request.change_id)
    }

    /// Only a refresh that asked about the change may bring another session.
    func testAnotherSessionIsRefusedWithoutAPendingChange() async throws {
        let owner = try XCTUnwrap(tokens.refreshOwner())
        for changeId in [nil, NativeRefreshFixtures.RID] {
            do {
                _ = try await tokens.saveRefreshed(
                    owner, NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID), changeId: changeId)
                XCTFail("another session was accepted")
            } catch { XCTAssertTrue(error is CredentialStorageError, "\(error)") }
        }
        XCTAssertEqual(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId)
    }

    func testARefusedChangeAsksNothing() async throws {
        server.onChange { _ in
            Reply(status: 403, contentType: "application/json", body: #"{"detail":"current password is incorrect"}"#)
        }
        let failure = await change()
        XCTAssertEqual(403, (failure as? ApiError)?.status)
        XCTAssertNil(tokens.pendingChange())
        XCTAssertEqual([], server.refreshIds)
        try await assertNothingLost()
    }

    func testAnEarlierChangeIsSettledBeforeTheNextOne() async throws {
        let first = await change()
        XCTAssertNotNil(first)
        // Still unreachable: a second change would replace the ID the first one needs.
        let refused = await change()
        XCTAssertTrue(outcomeUnknown(try XCTUnwrap(refused)))
        XCTAssertEqual(1, server.changeIds.count)
        XCTAssertEqual(server.changeIds.first, tokens.pendingChange())
        try await assertNothingLost()
        server.onRefresh { _ in Self.answer(8) }
        server.onChange { _ in Self.issued }
        let second = await change()
        XCTAssertNil(second)
        XCTAssertEqual(server.changeIds.first, server.refreshIds.last)
        XCTAssertNotEqual(server.changeIds.first, server.changeIds.last)
        XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId)
    }

    /// The replaced session is already over: only its replacement can still be revoked.
    func testSigningOutEndsTheSessionALostChangeIssued() async throws {
        let failure = await change()
        XCTAssertNotNil(failure)
        let id = try XCTUnwrap(server.changeIds.last ?? nil)
        server.onRefresh { $0 == id ? Self.issued : Self.revoked }
        try await repo.revokeSession()
        let issued = NativeRefreshFixtures.pair(generation: 0, sid: NativeRefreshFixtures.OTHER_SID)
        XCTAssertEqual(["Bearer \(issued.access_token)"], server.signOuts)
    }

    private var otherChanges: [(name: String, send: () async throws -> Any?, answer: (String) -> String)] {
        let repo = self.repo!
        return [
            ("enable", { try await repo.twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw")) },
             { #"{"recovery_codes":["rc-one"],"recovery_generation":"g2","session":\#($0)}"# }),
            ("disable", { try await repo.twofaDisable(TwoFACodeRequest(code: "123456", current_password: "pw")); return true },
             { #"{"session":\#($0)}"# }),
            ("secret key", { try await repo.activateSecretKey(StrictTnoIn(family_id: "family-1", opaque_record: "record")); return true },
             { #"{"family_id":"family-1","strict_tno":false,"recovery_escrow_active":true,"has_secret_key":true,"tokens":\#($0)}"# }),
        ]
    }

    func testEveryOtherChangeRecoversOrSaysItWasNotSaved() async throws {
        let server = self.server!
        for (name, send, answer) in otherChanges {
            server.forget()
            try tokens.save(NativeRefreshFixtures.pair())
            server.onChange { _ in Self.lost }
            server.onRefresh { id in id != nil && id == server.changeIds.last ? Self.issued : Self.revoked }
            let recovered = try await send()
            if name == "enable" { XCTAssertNil(recovered, "the codes went with the answer") }
            XCTAssertNotNil(server.changeIds.last ?? nil, name)
            XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId, name)
            XCTAssertNil(tokens.pendingChange(), name)

            try tokens.save(NativeRefreshFixtures.pair())
            server.onRefresh { _ in Self.answer(8) }
            var failure: Error?
            do { _ = try await send() } catch { failure = error }
            let error = try XCTUnwrap(failure, name)
            XCTAssertTrue(error is ChangeNotSaved, "\(name) got \(error)")
            XCTAssertFalse(outcomeUnknown(error))
            XCTAssertEqual(CHANGE_NOT_SAVED, twofaEnableError(error))
            XCTAssertEqual(CHANGE_NOT_SAVED, twofaDisableError(error))
            XCTAssertEqual(CHANGE_NOT_SAVED, secretKeyFailureMessage(error, sent: true))
            XCTAssertEqual(NativeRefreshFixtures.SID, tokens.refreshOwner()?.sessionId, name)

            server.forget()
            server.onChange { _ in Reply(status: 200, contentType: "application/json", body: answer(Self.issued.body)) }
            _ = try await send()
            XCTAssertEqual([], server.refreshIds, "\(name) asked after an answer")
            XCTAssertEqual(NativeRefreshFixtures.OTHER_SID, tokens.refreshOwner()?.sessionId, name)
            XCTAssertNil(tokens.pendingChange(), name)
            try await assertNothingLost()
        }
    }

    /// Signed out while the change was on the wire. TWIN: Android FactorSessionTest.
    func testALoginThatEndsDuringAChangeIsNeverToldItSucceeded() async throws {
        let server = self.server!
        let tokens = self.tokens!
        for (name, send, answer) in otherChanges {
            try tokens.save(NativeRefreshFixtures.pair())
            server.onChange { _ in
                tokens.clear()
                return Reply(status: 200, contentType: "application/json", body: answer(Self.issued.body))
            }
            var failure: Error?
            do { _ = try await send() } catch { failure = error }
            XCTAssertTrue(failure is URLError, "\(name) got \(String(describing: failure))")
            XCTAssertNil(tokens.refreshOwner(), "\(name) stored the ended login's replacement")
        }
    }

    /// The session a committed change replaced answers 401: never "check your password".
    func testAnUnsettled401IsUnconfirmedNotARefusal() async throws {
        server.onChange { _ in Self.revoked }
        do {
            try await repo.activateSecretKey(StrictTnoIn(family_id: "family-1", opaque_record: "record"))
            XCTFail("expected an unknown outcome")
        } catch { XCTAssertEqual(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(error, sent: true)) }
        XCTAssertNotNil(tokens.pendingChange())
        try await assertNothingLost()
    }

    func testAnUnsettledPasswordChangeIsSettledBeforeAFactorChange() async throws {
        let first = await change()
        XCTAssertNotNil(first)
        let id = tokens.pendingChange()
        do {
            _ = try await repo.twofaEnable(TwoFAEnableRequest(code: "123456", current_password: "pw"))
            XCTFail("sent before the password change was settled")
        } catch {}
        let lost = URLError(.networkConnectionLost)
        XCTAssertEqual(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(lost, sent: true))
        XCTAssertNotEqual(SECRET_KEY_UNCONFIRMED, secretKeyFailureMessage(lost, sent: false))
        XCTAssertEqual([id], server.changeIds, "nothing else was sent")
        XCTAssertEqual(id, tokens.pendingChange())
        try await assertNothingLost()
    }

    /// A record that cannot be written sends nothing: a lost answer could not be settled.
    func testAFailedWriteSendsNothing() async throws {
        let failWrites = CompletionFlag()
        let failing = TokenStore(beforeCredentialWrite: { if failWrites.isSet { throw CredentialStorageError() } })
        try failing.save(NativeRefreshFixtures.pair())
        let other = repository(failing)
        failWrites.set()
        do {
            try await other.changePassword(body)
            XCTFail("expected a storage failure")
        } catch { XCTAssertTrue(error is CredentialStorageError, "\(error)") }
        XCTAssertEqual([], server.changeIds)
    }
}
