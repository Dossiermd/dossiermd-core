import XCTest
@testable import DossierMD

/// A family's keys change: the owner's phone makes the new ones, every other phone asks for the
/// password. TWIN: web familyKeyChange.test.ts ↔ Android FamilyKeyChangeTest.kt.
final class FamilyKeyChangeTests: XCTestCase {
    private let family = "00000000-0000-4000-8000-0000000000a1"
    private let left = "00000000-0000-4000-8000-0000000000a9"
    private let second = "00000000-0000-4000-8000-0000000000a2"
    private let relative = "00000000-0000-4000-8000-0000000000b2"
    private let xwingSeed = Data((1...32).map { UInt8($0) })
    private let edSeed = Data((33...64).map { UInt8($0) })
    private let otherSeed = Data(repeating: 0x55, count: 32)
    private var fixture: VMFixture!

    override func setUp() {
        super.setUp()
        RecoveryURLProtocol.reset()
        FamilyKeyChange.shared.forget()
        VaultUnlockPrompt.shared.clear()
        UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        fixture = VMFixture.make()
    }

    override func tearDown() {
        FamilyKeyChange.shared.forget()
        VaultUnlockPrompt.shared.clear()
        fixture.tearDown()
        fixture = nil
        RecoveryURLProtocol.reset()
        UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        super.tearDown()
    }

    // MARK: - Helpers

    /// The unlock key the recorded OPAQUE exchange gives.
    private func unlockKey() throws -> Data {
        let state = try OpaqueAccount.startLogin(
            email: OpaqueLoginStub.email, password: OpaqueLoginStub.password, secretKey: OpaqueLoginStub.secretKey)
        let started = try JSONDecoder().decode(OpaqueProofStartOut.self, from: Data(OpaqueLoginStub.loginStartBody.utf8))
        return try TnoCrypto.opaqueClientFinishLogin(state, ke2: try TnoCrypto.b64uDecode(started.ke2)).muk
    }

    private func raw(_ epoch: Int) -> Data { Data((0..<128).map { UInt8($0 + epoch) }) }

    /// The keys the server would send for `epoch`, as this login's own copy.
    private func vaultKeys(_ epoch: Int) throws -> VaultKeysOut {
        var keys = try JSONDecoder().decode(VaultKeysOut.self, from: Data(OpaqueLoginStub.vaultKeysBody.utf8))
        let own = try TnoCrypto.xwingKeygenDerand(xwingSeed)
        let aad = Data("fmk:v3:\(family):\(keys.user_id):\(epoch)".utf8)
        let wrapped = try TnoCrypto.wrapKeyToXwing(recipientPubKey: own.publicKey, secretBytes: raw(epoch), aad: aad)
        keys.pub_user_kem = TnoCrypto.b64uEncode(own.publicKey)
        keys.pub_user_sign = TnoCrypto.b64uEncode(try TnoCrypto.ed25519PublicKeyFromSeed(edSeed))
        keys.wrapped_user_keys = TnoCrypto.b64uEncode(try TnoCrypto.wrapUserPrivateBundle(
            muk: try unlockKey(), xwingSeed: xwingSeed, ed25519Seed: edSeed, userId: keys.user_id))
        keys.family_keys = [FamilyMemberKeyOut(
            family_id: family, key_epoch: epoch, strict_tno: false, recovery_escrow_active: false,
            wrapped_vk: TnoCrypto.b64uEncode(wrapped), signer_user_id: keys.user_id,
            signature: TnoCrypto.b64uEncode(try TnoCrypto.ed25519Sign(
                edSeed, Data("dm-fmk-sig-v3|".utf8) + aad + Data("|".utf8) + wrapped)))]
        return keys
    }

    /// `vaultKeys(epoch)` plus a second family's copy, whose signature does not match.
    private func withUnreadableFamily(_ epoch: Int) throws -> VaultKeysOut {
        var keys = try vaultKeys(epoch)
        var bad = try XCTUnwrap(keys.family_keys?.first)
        bad.family_id = second
        keys.family_keys?.insert(bad, at: 0)
        return keys
    }

    private func waiting(_ families: String...) throws -> VaultKeysOut {
        var keys = try vaultKeys(1)
        keys.family_keys = []
        keys.pending_family_keys = families.map { PendingFamilyKeyOut(family_id: $0, key_epoch: 1, code: "awaiting_family_key") }
        return keys
    }

    private func json<T: Encodable>(_ value: T) throws -> String {
        String(decoding: try JSONEncoder().encode(value), as: UTF8.self)
    }

    /// A signed-in phone holding the family's keys of epoch 1.
    @discardableResult
    private func signIn() throws -> VaultKeysOut {
        try fixture.tokens.save(TokenPair(access_token: "access-1", refresh_token: "refresh-1", token_type: "bearer"))
        let keys = try vaultKeys(1)
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(keys, muk: try unlockKey(), baseURL: Network.baseURL), 1)
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(keys)))
        RecoveryURLProtocol.route("/auth/opaque/reauth/start", .init(body: OpaqueLoginStub.loginStartBody))
        RecoveryURLProtocol.route("/auth/opaque/reauth/finish", .init(status: 204, body: ""))
        RecoveryURLProtocol.route("/member-keys/public", .init(body: try json(try roster(keys.user_id))))
        return keys
    }

    private func roster(_ owner: String) throws -> [MemberPublicKeyOut] {
        let own = TnoCrypto.b64uEncode(try TnoCrypto.xwingKeygenDerand(xwingSeed).publicKey)
        let other = TnoCrypto.b64uEncode(try TnoCrypto.xwingKeygenDerand(otherSeed).publicKey)
        return [
            MemberPublicKeyOut(user_id: owner, has_family_key: true, pub_user_kem: own),
            MemberPublicKeyOut(user_id: relative, has_family_key: true, pub_user_kem: other),
            MemberPublicKeyOut(user_id: "waiting", has_family_key: false, pub_user_kem: other),
        ]
    }

    private func status(_ attempt: String?, _ status: String = "pending", error: String? = nil) throws -> RecoveryURLProtocol.Reply {
        .init(body: try json(FamilyKeyChangeOut(recommended: false, attempt: attempt.map {
            FamilyKeyChangeAttempt(attempt_id: $0, status: status, status_at: "2026-01-01T00:00:00Z", error: error)
        })))
    }

    private func change() async throws {
        try await fixture.repository.requestFamilyKeyChange(
            familyId: family, email: OpaqueLoginStub.email, password: OpaqueLoginStub.password,
            secretKey: OpaqueLoginStub.secretKey
        ) { SecondFactor(totpCode: "123456", passkey: nil) }
    }

    private func wait(_ what: String, seconds: TimeInterval = 20, _ condition: () -> Bool) async throws {
        let end = Date().addingTimeInterval(seconds)
        while !condition() {
            guard Date() < end else { return XCTFail("timed out: \(what)") }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
    }

    private func body(_ request: URLRequest) -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { return Data() }
        stream.open(); defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while stream.hasBytesAvailable {
            let count = stream.read(&buffer, maxLength: buffer.count)
            guard count > 0 else { break }
            data.append(contentsOf: buffer.prefix(count))
        }
        return data
    }

    // MARK: - Copy

    func testCopyMatchesTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "family_key_change_v1", withExtension: "json"))
        let all = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        XCTAssertEqual(Set(all.keys), ["copy", "failed", "notices", "prompt"])
        var copy = try XCTUnwrap(all["copy"] as? [String: Any])
        XCTAssertEqual(copy.removeValue(forKey: "effects") as? [String], KeyChangeCopy.EFFECTS)
        XCTAssertEqual(copy as? [String: String], [
            "title": KeyChangeCopy.TITLE, "intro": KeyChangeCopy.INTRO, "recommended": KeyChangeCopy.RECOMMENDED,
            "effects_heading": KeyChangeCopy.EFFECTS_HEADING, "start": KeyChangeCopy.START,
            "confirm_title": KeyChangeCopy.CONFIRM_TITLE, "confirm_body": KeyChangeCopy.CONFIRM_BODY,
            "preparing": KeyChangeCopy.PREPARING, "running": KeyChangeCopy.RUNNING,
            "running_elsewhere": KeyChangeCopy.RUNNING_ELSEWHERE, "done": KeyChangeCopy.DONE,
            "done_elsewhere": KeyChangeCopy.DONE_ELSEWHERE, "not_received": KeyChangeCopy.NOT_RECEIVED,
            "not_prepared": KeyChangeCopy.NOT_PREPARED, "phrase_ready": KeyChangeCopy.PHRASE_READY,
            "offer_action": KeyChangeCopy.OFFER_ACTION,
            "sign_out": KeyChangeCopy.SIGN_OUT,
            "unreadable_day": KeyChangeCopy.UNREADABLE_DAY, "unreadable_days": KeyChangeCopy.UNREADABLE_DAYS,
        ])
        let done = FamilyKeyChangeAttempt(attempt_id: "a", status: "done", status_at: "2026-01-01T00:00:00Z", unreadable_days: 1)
        XCTAssertEqual(KeyChangeCopy.unreadable(done), KeyChangeCopy.UNREADABLE_DAY)
        var other = done; other.unreadable_days = 2
        XCTAssertEqual(KeyChangeCopy.unreadable(other), KeyChangeCopy.UNREADABLE_DAYS.replacingOccurrences(of: "{count}", with: "2"))
        other.status = "failed"
        XCTAssertNil(KeyChangeCopy.unreadable(other))
        XCTAssertNil(KeyChangeCopy.unreadable(FamilyKeyChangeAttempt(attempt_id: "a", status: "done", status_at: "x")))
        XCTAssertEqual(all["failed"] as? [String: String], KeyChangeCopy.FAILED)
        XCTAssertEqual(KeyChangeCopy.failure("a later server's reason"), KeyChangeCopy.FAILED["failed"])
        XCTAssertEqual(all["prompt"] as? [String: String], [
            "title": KeyChangeCopy.PROMPT_TITLE, "body": KeyChangeCopy.PROMPT_BODY,
            "password": KeyChangeCopy.PROMPT_PASSWORD, "secret_key": KeyChangeCopy.PROMPT_SECRET_KEY,
            "action": KeyChangeCopy.PROMPT_ACTION, "later": KeyChangeCopy.PROMPT_LATER,
            "banner": KeyChangeCopy.PROMPT_BANNER, "banner_action": KeyChangeCopy.PROMPT_BANNER_ACTION,
            "wrong": KeyChangeCopy.PROMPT_WRONG, "failed": KeyChangeCopy.PROMPT_FAILED,
            "no_copy": KeyChangeCopy.PROMPT_NO_COPY,
        ])
        let notices = try XCTUnwrap(all["notices"] as? [String: [String: String]])
        XCTAssertEqual(Set(notices.keys), ["key_change", "emergency_key_change"])
        for (kind, destination) in [("key_change", "security"), ("emergency_key_change", "connections")] {
            let title = try XCTUnwrap(notices[kind]?["title"]), text = try XCTUnwrap(notices[kind]?["body"])
            let note = NotificationOut(id: "n", kind: kind, member_name: "Alex")
            XCTAssertEqual(Reminders.title(for: note), title)
            XCTAssertEqual(Reminders.body(for: note), text)
            XCTAssertEqual(reminderDeliveryText(lockArmed: true, kind: kind, title: title, body: text).body, text)
            XCTAssertEqual(notificationActionRoute(note), destination)
            XCTAssertTrue(isAllowedPendingRoute(destination))
        }
    }

    func testGateCopyMatchesTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "family_key_gate_v1", withExtension: "json"))
        let all = try XCTUnwrap(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        XCTAssertEqual(Set(all.keys), ["copy"])
        XCTAssertEqual(all["copy"] as? [String: String], [
            "waiting_title": FamilyKeyGateCopy.WAITING_TITLE, "waiting_body": FamilyKeyGateCopy.WAITING_BODY,
            "waiting_still": FamilyKeyGateCopy.WAITING_STILL, "check_failed": FamilyKeyGateCopy.CHECK_FAILED,
            "check_again": FamilyKeyGateCopy.CHECK_AGAIN, "unreadable_title": FamilyKeyGateCopy.UNREADABLE_TITLE,
            "unreadable_body": FamilyKeyGateCopy.UNREADABLE_BODY, "try_again": FamilyKeyGateCopy.TRY_AGAIN,
            "choose_title": FamilyKeyGateCopy.CHOOSE_TITLE, "choose_body": FamilyKeyGateCopy.CHOOSE_BODY,
            "choose_empty": FamilyKeyGateCopy.CHOOSE_EMPTY,
        ])
    }

    // MARK: - The owner's phone

    func testEveryCopyAndThePhraseOpenTheNewKeysAndNoneGoesToAnOldMember() async throws {
        let owner = try signIn().user_id
        RecoveryURLProtocol.route("/key-change", try status(nil))
        try await change()

        let sent = try XCTUnwrap(RecoveryURLProtocol.requests().first { $0.httpMethod == "POST" && $0.url!.path.hasSuffix("/key-change") })
        XCTAssertEqual(sent.value(forHTTPHeaderField: "Authorization"), "Bearer new-access", "the access token was not renewed first")
        XCTAssertNotNil(sent.value(forHTTPHeaderField: "X-Vault-Grant"))
        let request = try JSONDecoder().decode(FamilyKeyChangeIn.self, from: body(sent))
        let pending = try XCTUnwrap(FamilyKeyChange.shared.pending)
        XCTAssertEqual(request.attempt_id, pending.attemptId)
        XCTAssertFalse(request.new_keys.isEmpty)
        XCTAssertEqual(request.password, "")
        XCTAssertEqual(request.opaque_ceremony_id, "ceremony-login-1")
        XCTAssertEqual(request.totp_code, "123456")
        XCTAssertNil(request.recovery_hsm_wrapped, "a family without a 72-hour copy gained one")

        let opened = try TnoCrypto.unwrapRecoveryKeyV4(
            recoveryKey: pending.recoveryPhrase, familyId: family, blob: try TnoCrypto.b64uDecode(request.recovery_wrapped))
        XCTAssertEqual(opened.count, 128)
        XCTAssertNotEqual(opened, raw(1))
        let signer = try TnoCrypto.ed25519PublicKeyFromSeed(edSeed)
        XCTAssertEqual(request.member_copies.map(\.user_id), [owner, relative])
        for (copy, seed) in zip(request.member_copies, [xwingSeed, otherSeed]) {
            let key = try TnoCrypto.xwingKeygenDerand(seed)
            let aad = Data("fmk:v3:\(family):\(copy.user_id):2".utf8)
            let wrapped = try TnoCrypto.b64uDecode(copy.wrapped_vk)
            XCTAssertEqual(try TnoCrypto.unwrapKeyFromXwing(recipientKeypair: key, wrapped: wrapped, aad: aad), opened)
            XCTAssertEqual(copy.sealed_to, TnoCrypto.b64uEncode(TnoCrypto.sha256(key.publicKey)))
            XCTAssertTrue(TnoCrypto.ed25519Verify(
                signer, Data("dm-fmk-sig-v3|".utf8) + aad + Data("|".utf8) + wrapped, try TnoCrypto.b64uDecode(copy.signature)))
        }
        for (slot, range, signature) in [(1, 32..<64, request.new_pub_vault_sig), (2, 96..<128, request.new_pub_vault_private_sig)] {
            let pub = try TnoCrypto.xwingKeygenDerand(Data(Array(opened)[range])).publicKey
            XCTAssertTrue(TnoCrypto.ed25519Verify(
                signer, Data("dm-pv-sig-v3|\(family)|2|\(slot)|".utf8) + pub, try TnoCrypto.b64uDecode(signature)))
        }
        for text in RecoveryURLProtocol.requests().map({ String(decoding: body($0), as: UTF8.self) }) {
            XCTAssertFalse(text.contains(OpaqueLoginStub.password), "the password reached the server")
            XCTAssertFalse(text.contains(pending.recoveryPhrase), "the phrase reached the server")
        }
        XCTAssertFalse(pending.done, "the phrase is offered before the family uses it")
        XCTAssertFalse("\(pending)".contains(pending.recoveryPhrase))
    }

    func testThePhraseIsReadyAndTheNewKeysAreHeldOnceTheServerSaysDone() async throws {
        try signIn()
        RecoveryURLProtocol.route("/key-change", try status(nil))
        try await change()
        let pending = try XCTUnwrap(FamilyKeyChange.shared.pending)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 1)
        RecoveryURLProtocol.route("/key-change", try status(pending.attemptId, "done"))
        try await wait("done") { FamilyKeyChange.shared.pending?.done == true }
        XCTAssertEqual(FamilyKeyChange.shared.pending?.recoveryPhrase, pending.recoveryPhrase)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 2)
        XCTAssertNil(VaultUnlockPrompt.shared.familyId)
    }

    func testAFailedAttemptDropsThePhraseAndSaysWhy() async throws {
        try signIn()
        RecoveryURLProtocol.route("/key-change", try status(nil))
        try await change()
        let pending = try XCTUnwrap(FamilyKeyChange.shared.pending)
        RecoveryURLProtocol.route("/key-change", try status(pending.attemptId, "failed", error: "members_changed"))
        try await wait("ended") { FamilyKeyChange.shared.ended != nil }
        XCTAssertNil(FamilyKeyChange.shared.pending)
        XCTAssertEqual(FamilyKeyChange.shared.ended?.message, KeyChangeCopy.FAILED["members_changed"])
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 1)
    }

    func testALostAnswerKeepsThePhraseUntilTheServerIsKnownNotToHaveIt() async throws {
        try signIn()
        RecoveryURLProtocol.route("/key-change", .init(status: 504, contentType: "text/html", body: "gateway"), try status(nil))
        try await change()
        // The request may still arrive: one read that doesn't know it proves nothing yet.
        try await wait("a status read") { RecoveryURLProtocol.count("/key-change") >= 2 }
        try await Task.sleep(nanoseconds: 200_000_000)
        XCTAssertNotNil(FamilyKeyChange.shared.pending)
        XCTAssertNil(FamilyKeyChange.shared.ended)
    }

    /// Another owner's later attempt, or a refused status read, says nothing about this one: the
    /// family's keys do.
    func testTheFamilysKeysDecideWhenTheServerNoLongerTellsOfTheAttempt() async throws {
        let replies: [RecoveryURLProtocol.Reply] = [
            try status("another-attempt", "failed"), .init(status: 403, body: #"{"detail":"owners only"}"#),
        ]
        for reply in replies {
            var keys = try signIn()
            RecoveryURLProtocol.route("/key-change", try status(nil))
            try await change()
            let seed = try XCTUnwrap(FamilyKeyChange.shared.pending?.bundle.privVaultSeed)
            keys.family_keys?[0].pub_vault = TnoCrypto.b64uEncode(try TnoCrypto.xwingKeygenDerand(seed).publicKey)
            RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(keys)))
            RecoveryURLProtocol.route("/key-change", reply)
            try await wait("done") { FamilyKeyChange.shared.pending?.done == true }
            FamilyKeyChange.shared.forget()
            VaultCustody.clearAll()
            UserDefaults.standard.removeObject(forKey: VaultCustody.keyEpochFloorKey)
        }
        // Accepted, replaced by another attempt, and the family does not use the new keys.
        try signIn()
        RecoveryURLProtocol.route("/key-change", try status(nil))
        try await change()
        RecoveryURLProtocol.route("/key-change", try status("another-attempt"))
        try await wait("ended") { FamilyKeyChange.shared.ended != nil }
        XCTAssertEqual(FamilyKeyChange.shared.ended?.message, KeyChangeCopy.FAILED["failed"])
    }

    func testARefusalOrAWrongPasswordLeavesNothingBehind() async throws {
        try signIn()
        do {
            try await fixture.repository.requestFamilyKeyChange(
                familyId: family, email: OpaqueLoginStub.email, password: "wrong horse", secretKey: OpaqueLoginStub.secretKey
            ) { SecondFactor(totpCode: nil, passkey: nil) }
            XCTFail("a wrong password was accepted")
        } catch {
            XCTAssertEqual(keyChangeRequestFailure(error), "That password didn't match.")
            XCTAssertEqual(vaultUnlockFailure(error), KeyChangeCopy.PROMPT_WRONG)
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/key-change"), 0)
        XCTAssertNil(FamilyKeyChange.shared.pending)

        RecoveryURLProtocol.route("/key-change", .init(status: 409, body: #"{"detail":{"code":"key_change_members_changed","message":"The people in your family changed."}}"#))
        do { try await change(); XCTFail("the refusal was swallowed") } catch { XCTAssertEqual((error as? ApiError)?.status, 409) }
        XCTAssertNil(FamilyKeyChange.shared.pending)
        XCTAssertNil(FamilyKeyChange.shared.ended)
    }

    /// Neither is charged as a password attempt.
    func testOldKeysOrAMissingSecretKeyAreRefusedBeforeThePassword() async throws {
        var keys = try signIn()
        keys.has_secret_key = true
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(keys)))
        do {
            try await fixture.repository.requestFamilyKeyChange(
                familyId: family, email: OpaqueLoginStub.email, password: OpaqueLoginStub.password, secretKey: nil
            ) { SecondFactor(totpCode: nil, passkey: nil) }
            XCTFail("sent without the Secret Key")
        } catch {
            XCTAssertEqual(keyChangeRequestFailure(error), "This account also needs its Secret Key to confirm your password.")
        }
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try vaultKeys(2))))
        do { try await change(); XCTFail("sent with old keys") } catch {
            XCTAssertTrue(error is FamilyKeyChange.OldKeysError)
        }
        XCTAssertEqual(VaultUnlockPrompt.shared.familyId, family)

        // The owner asked, so it can be asked for even for a copy that didn't open before.
        VaultUnlockPrompt.shared.unreadable(family, epoch: 2)
        VaultUnlockPrompt.shared.later()
        do { try await change(); XCTFail("sent with old keys") } catch {
            XCTAssertTrue(error is FamilyKeyChange.OldKeysError)
        }
        // One sheet at a time: the change sheet opens it once it has closed.
        XCTAssertFalse(VaultUnlockPrompt.shared.open)
        VaultUnlockPrompt.shared.show()
        XCTAssertTrue(VaultUnlockPrompt.shared.open)
        XCTAssertEqual(VaultUnlockPrompt.shared.familyId, family)
        XCTAssertNil(FamilyKeyChange.shared.pending)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/reauth/start"), 0)
    }

    func testSigningOutDropsThePhraseButAnEndingThatIsCalledOffKeepsIt() async throws {
        try signIn()
        RecoveryURLProtocol.route("/key-change", try status(nil))
        try await change()
        fixture.tokens.notifySessionEnding()
        XCTAssertNotNil(FamilyKeyChange.shared.pending)
        fixture.tokens.clear()
        XCTAssertNil(FamilyKeyChange.shared.pending)
    }

    func testAPublicKeyThatIsNotTheOwnersIsRefusedAndTheRecoveryCopyIsOnlyMadeWhenAsked() throws {
        let owner = "00000000-0000-4000-8000-0000000000b1"
        func build(_ roster: [MemberPublicKeyOut], _ pubRecovery: Data?) throws -> FamilyKeyChange.Made {
            try FamilyKeyChange.build(familyId: family, userId: owner, email: "robert@example.test", keyEpoch: 2, roster: roster,
                                      xwingSeed: xwingSeed, edSeed: edSeed, pubRecovery: pubRecovery)
        }
        var swapped = try roster(owner)
        swapped[0].pub_user_kem = swapped[1].pub_user_kem
        XCTAssertThrowsError(try build(swapped, nil))
        XCTAssertThrowsError(try build(Array(try roster(owner).dropFirst()), nil), "the owner got no copy")
        XCTAssertNil(try build(try roster(owner), nil).recoveryHsmWrapped)
        XCTAssertNotNil(try build(try roster(owner), try TnoCrypto.xwingKeygenDerand(Data(repeating: 0x51, count: 32)).publicKey).recoveryHsmWrapped)
    }

    /// A sign-out in between has already dropped the phrase; nothing brings it back.
    func testAnAttemptMovesOnOnlyFromItself() {
        let bundle = TnoCrypto.VaultKeyBundle(familyId: family, keyEpoch: 2, dkStandard: Data(repeating: 1, count: 32),
                                              dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil)
        let state = FamilyKeyChange.shared
        let mine = FamilyKeyChange.Pending(familyId: family, attemptId: "a", recoveryPhrase: "words", done: false,
                                           userId: "u", bundle: bundle)
        state.publish(mine)
        XCTAssertTrue(state.advance(mine, mine.finished()))
        XCTAssertFalse(state.advance(mine, nil))
        XCTAssertEqual(state.pending?.done, true)
        state.forget()
        XCTAssertFalse(state.advance(mine, mine.finished()))
        XCTAssertNil(state.pending)
    }

    // MARK: - Everybody else's phone

    func testChangedKeysAskForThePasswordAndKeepTheSession() async throws {
        try signIn()
        RecoveryURLProtocol.route("/families/\(family)/members", .init(status: 428, body:
            #"{"detail":{"code":"vault_key_epoch_mismatch","message":"m","family_id":"\#(family)","expected_key_epoch":2,"actual_key_epoch":1}}"#))
        let prompt = VaultUnlockPrompt.shared
        do { _ = try await fixture.repository.rawApi.members(family); XCTFail("expected a refusal") } catch {}
        XCTAssertEqual(prompt.familyId, family)
        XCTAssertTrue(prompt.open)
        // "Not now": the next refused request doesn't open it again.
        prompt.later()
        do { _ = try await fixture.repository.rawApi.members(family); XCTFail("expected a refusal") } catch {}
        XCTAssertFalse(prompt.open)
        prompt.show()
        XCTAssertTrue(prompt.open)

        let before = fixture.tokens.loginGeneration()
        let reads = await MainActor.run { OfflineState.shared.recoveryVersion }
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try vaultKeys(2))))
        do {
            _ = try await fixture.repository.unlockVaultInPlace(
                familyId: family, email: OpaqueLoginStub.email, password: "wrong horse", secretKey: OpaqueLoginStub.secretKey)
            XCTFail("a wrong password was accepted")
        } catch { XCTAssertEqual(vaultUnlockFailure(error), KeyChangeCopy.PROMPT_WRONG) }
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 1)

        let opened = try await fixture.repository.unlockVaultInPlace(
            familyId: family, email: OpaqueLoginStub.email, password: OpaqueLoginStub.password, secretKey: OpaqueLoginStub.secretKey)
        XCTAssertTrue(opened)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 2)
        XCTAssertNil(prompt.familyId)
        XCTAssertFalse(prompt.open)
        let after = await MainActor.run { OfflineState.shared.recoveryVersion }
        XCTAssertGreaterThan(after, reads, "mounted reads were not asked again")
        XCTAssertEqual(fixture.tokens.loginGeneration(), before, "the session ended")
        XCTAssertEqual(fixture.tokens.refreshToken(), "refresh-1")
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/opaque/reauth/finish"), 1)
    }

    /// One family whose copy doesn't open never locks the login out of the others.
    @MainActor func testOneUnreadableCopyLeavesTheOtherFamiliesOpen() throws {
        try signIn()
        OfflineState.shared.markOnline()
        let prompt = VaultUnlockPrompt.shared
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(try withUnreadableFamily(2), muk: try unlockKey(), baseURL: Network.baseURL), 1)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 2)
        XCTAssertNil(VaultCustody.heldKeyEpoch(second))
        XCTAssertNil(prompt.blockOf(family))
        XCTAssertEqual(prompt.blockOf(second), .unreadable)
        XCTAssertTrue(familyKeyGated(Dest.Home.route, second))
        XCTAssertTrue(familyKeyGated("person/member-1", second))
        XCTAssertFalse(familyKeyGated(Dest.Home.route, family))
        XCTAssertFalse(familyKeyGated(Dest.Security.route, second))
        XCTAssertFalse(familyKeyGated("support/ticket-1", second))
        XCTAssertFalse(familyKeyGated("settings?panel=features", second))

        // A refused read doesn't ask for a password that opens nothing, until its keys change again.
        prompt.raise(second, neededEpoch: 2)
        XCTAssertNil(prompt.familyId)
        prompt.raise(second, neededEpoch: 3)
        XCTAssertEqual(prompt.familyId, second)
        XCTAssertNil(prompt.blockOf(second))
        prompt.later()

        _ = try VaultCustody.unlockFromVaultKeys(try withUnreadableFamily(2), muk: try unlockKey(), baseURL: Network.baseURL)
        XCTAssertEqual(prompt.blockOf(second), .unreadable)
        prompt.keepOnly([family])
        XCTAssertNil(prompt.blockOf(second))
    }

    /// The right password closes the sheet, though another family's copy doesn't open.
    func testTheSheetDoesNotMoveOnToACopyThatDoesNotOpen() throws {
        try signIn()
        let prompt = VaultUnlockPrompt.shared
        prompt.raise(second, neededEpoch: 2)
        prompt.raise(family, neededEpoch: 2)
        _ = try VaultCustody.unlockFromVaultKeys(try withUnreadableFamily(2), muk: try unlockKey(), baseURL: Network.baseURL)
        XCTAssertFalse(prompt.open)
        XCTAssertNil(prompt.familyId)
        XCTAssertEqual(prompt.blockOf(second), .unreadable)
    }

    /// After a restart nothing says that a copy doesn't open, so the page's own check shows the banner only.
    func testAPagesOwnCheckOpensNoSheet() async throws {
        try signIn()
        let prompt = VaultUnlockPrompt.shared
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try withUnreadableFamily(1))))
        try await fixture.repository.checkFamilyKeys(second)
        XCTAssertEqual(prompt.familyId, second)
        XCTAssertFalse(prompt.open)
        prompt.show()
        XCTAssertTrue(prompt.open)
    }

    /// The one check that can ask for the password doesn't give up on a server that didn't answer.
    @MainActor func testACheckWithoutAnAnswerIsAskedAgain() async throws {
        try signIn()
        RecoveryURLProtocol.route("/auth/vault-keys", .init(status: 503, body: "{}"))
        let repo = fixture.repository
        let check = Task { await checkMissingFamilyKeys(repo, second) }
        defer { check.cancel() }
        try await wait("the first check") { RecoveryURLProtocol.count("/auth/vault-keys") > 0 }
        XCTAssertNil(VaultUnlockPrompt.shared.familyId)
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try withUnreadableFamily(1))))
        try await wait("the prompt") { VaultUnlockPrompt.shared.familyId == second }
        await check.value
    }

    /// A refused read whose own key read got no answer asks for the password, though no password may
    /// help: the check then finds out that an owner still has to share the key.
    @MainActor func testAPromptRaisedWithoutAnAnswerIsCheckedAgain() async throws {
        try signIn()
        let prompt = VaultUnlockPrompt.shared, repo = fixture.repository
        prompt.raise(second, neededEpoch: 1)
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try waiting(second))))
        await checkMissingFamilyKeys(repo, second)
        XCTAssertEqual(prompt.blockOf(second), .waiting)
        XCTAssertNil(prompt.familyId)
        XCTAssertFalse(prompt.open)
        // The page says so now: nothing more to ask.
        let asked = RecoveryURLProtocol.count("/auth/vault-keys")
        await checkMissingFamilyKeys(repo, second)
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/vault-keys"), asked)
    }

    /// Held keys of the same age stay in use, whatever the server sends beside them.
    func testABadCopyOfKeysAlreadyHeldChangesNothing() throws {
        var keys = try signIn()
        keys.family_keys?[0].signature = nil
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(keys, muk: try unlockKey(), baseURL: Network.baseURL), 0)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 1)
        XCTAssertNil(VaultUnlockPrompt.shared.blockOf(family))
    }

    @MainActor func testAWaitingFamilyIsToldSoAndOpensOnceItIsShared() async throws {
        try signIn()
        OfflineState.shared.markOnline()
        let prompt = VaultUnlockPrompt.shared, repo = fixture.repository
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try waiting(second))))
        try await repo.checkFamilyKeys(second)
        XCTAssertEqual(prompt.blockOf(second), .waiting)
        XCTAssertNil(prompt.familyId, "no password opens a key nobody shared")

        var settings = 0
        let host = DecimalFormHost(FamilyKeyGate(repo: repo, familyId: second) { settings += 1 })
        defer { host.close() }
        try await host.reveal(FamilyKeyGateCopy.WAITING_BODY)
        try await host.activate(FamilyKeyGateCopy.CHECK_AGAIN)
        try await host.reveal(FamilyKeyGateCopy.WAITING_STILL)
        try await host.activate(Dest.Settings.label)
        XCTAssertEqual(settings, 1)

        RecoveryURLProtocol.route("/auth/vault-keys", .init(status: 503, body: "{}"))
        try await host.activate(FamilyKeyGateCopy.CHECK_AGAIN)
        try await host.reveal(FamilyKeyGateCopy.CHECK_FAILED)

        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try withUnreadableFamily(1))))
        try await host.activate(FamilyKeyGateCopy.CHECK_AGAIN)
        try await wait("the password sheet") { prompt.open }
        XCTAssertEqual(prompt.familyId, second)
        XCTAssertNil(prompt.blockOf(second))
    }

    /// Trying an unreadable copy again asks for the password and leaves no banner behind.
    func testTryingAnUnreadableCopyAgainLeavesNoBanner() async throws {
        try signIn()
        let prompt = VaultUnlockPrompt.shared, keys = try withUnreadableFamily(1)
        _ = try VaultCustody.unlockFromVaultKeys(keys, muk: try unlockKey(), baseURL: Network.baseURL)
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(keys)))
        try await fixture.repository.checkFamilyKeys(second)
        XCTAssertFalse(prompt.open, "the page's own check asked for a password that opens nothing")
        try await fixture.repository.checkFamilyKeys(second, asked: true)
        XCTAssertTrue(prompt.open)
        let opened = try await fixture.repository.unlockVaultInPlace(
            familyId: second, email: OpaqueLoginStub.email, password: OpaqueLoginStub.password, secretKey: OpaqueLoginStub.secretKey)
        XCTAssertFalse(opened)
        XCTAssertTrue(prompt.open, "the sheet closed before it could say so")
        XCTAssertEqual(prompt.blockOf(second), .unreadable)
        prompt.later()
        XCTAssertNil(prompt.familyId)
        XCTAssertEqual(prompt.blockOf(second), .unreadable)
        XCTAssertEqual(VaultCustody.heldKeyEpoch(family), 1)
    }

    private func refusal(_ code: String) -> String {
        #"{"detail":{"code":"\#(code)","message":"m","family_id":"\#(family)","expected_key_epoch":2,"actual_key_epoch":1}}"#
    }

    /// A sign-in or cold start still opens the app when the family's people can't be read without its key.
    @MainActor func testAFamilyWithoutItsKeyStillOpensTheApp() async throws {
        try signIn()
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Robert").replacingOccurrences(of: "family-1", with: second)))
        RecoveryURLProtocol.route("/families/\(second)/members", .init(status: 428, body: refusal("vault_locked")))
        let session = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false)
        XCTAssertTrue(session.selfUnknown)
        XCTAssertNil(session.selfMemberId)
        XCTAssertEqual(session.role, "owner")
        // No page opens before the own person is known, also while the password is still needed.
        XCTAssertTrue(selfPending(Dest.Reports.route, session))
        XCTAssertFalse(selfPending(Dest.Settings.route, session))
        // The saved copy still says which person this login is.
        fixture.seedVault()
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Robert")))
        RecoveryURLProtocol.route("/families/family-1/members", .init(status: 428, body: refusal("vault_locked")))
        let saved = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false)
        XCTAssertTrue(saved.selfLocked)
        XCTAssertFalse(saved.selfUnknown)
        XCTAssertEqual(saved.selfMemberId, "member-1")
        // One that names nobody may be from before this login got its person: nobody stands in.
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEMBERS, #"[{"id":"member-0","display_name":"Ana","journal_visibility":"private"}]"#)
        let older = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false)
        XCTAssertTrue(older.selfUnknown)
        // Nor offline: only the server can say that a login has no person of its own.
        let offline = await fixture.repository.loadSessionOffline()
        XCTAssertEqual(offline?.selfUnknown, true)
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEMBERS, "null")
        let without = await fixture.repository.loadSessionOffline()
        XCTAssertEqual(without?.selfUnknown, true)
        OfflineState.shared.markOnline()
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Robert").replacingOccurrences(of: "family-1", with: second)))
        // A background check has no page to say why: it stops, as before.
        let background = try? await fixture.repository.loadSession(refreshVault: false, applyPreferences: false, background: true)
        XCTAssertNil(background)
        // Any other refusal is still a failed read: new keys would not end it.
        for reply in [RecoveryURLProtocol.Reply(status: 428, body: refusal("vault_grant_stale")), .init(status: 500, body: "{}")] {
            RecoveryURLProtocol.route("/families/\(second)/members", reply)
            let failed = try? await fixture.repository.loadSession(refreshVault: false, applyPreferences: false)
            XCTAssertNil(failed)
        }
    }

    /// An offline start whose saved copy doesn't say who the login is. Twin: Android ChoosePersonTest.
    @MainActor func testNobodyIsOpenedOfflineUntilOneIsChosen() async throws {
        fixture.seedVault()
        fixture.vault.write("user-1", "family-1", VaultDatasets.MEMBERS,
            #"[{"id":"member-0","display_name":"Ana","journal_visibility":"private"},{"id":"member-2","display_name":"Robert","journal_visibility":"private"},{"id":"member-3","display_name":"Zoe","linked_unit_name":"Silva family","journal_visibility":"private"}]"#)
        let chosen = ActivePerson.shared
        chosen.bindScope(PersonSelectionScope(userId: "user-1", familyId: "family-1"))
        defer { chosen.clear(); OfflineState.shared.markOnline() }
        let loaded = await fixture.repository.loadSessionOffline()
        let session = try XCTUnwrap(loaded)
        XCTAssertTrue(selfPending(Dest.Home.route, session))
        OfflineState.shared.markOffline(nil)

        let host = DecimalFormHost(SelfPendingPage(repo: fixture.repository, familyId: "family-1", onRetry: {}))
        defer { host.close() }
        try await host.reveal(FamilyKeyGateCopy.CHOOSE_BODY)
        XCTAssertNil(chosen.memberId)
        // Someone shared from another family can't stand in: nothing can be added for them here.
        XCTAssertFalse(host.accessibleObjects.contains { ($0.accessibilityLabel ?? "").contains("Zoe") })
        try await host.activate("Robert")
        XCTAssertEqual(chosen.memberId, "member-2")
        XCTAssertFalse(selfPending(Dest.Home.route, session))
        // New entries fall back to them, not to the family's first person, also while someone
        // shared from another family is open.
        chosen.memberId = "member-3"
        XCTAssertEqual(session.defaultPersonId, "member-2")
        // Once the server has said that the login has no person of its own, the choice is over.
        var known = session
        known.selfUnknown = false
        XCTAssertNil(known.defaultPersonId)
    }

    /// The keys changed while the app was closed: it opens, and a read with the new keys names the person.
    @MainActor func testThePersonIsReadOnceTheNewKeysAreHere() async throws {
        try signIn()
        OfflineState.shared.markOnline()
        RecoveryURLProtocol.route("/me", .init(body: RecoveryURLProtocol.me("Robert").replacingOccurrences(of: "family-1", with: family)))
        RecoveryURLProtocol.route("/families/\(family)/members", .init(status: 428, body: refusal("vault_key_epoch_mismatch")))
        RecoveryURLProtocol.route("/auth/vault-keys", .init(body: try json(try vaultKeys(2))))
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        defer { vm.onAppBackgrounded() }
        func live() -> Session? {
            if case .LoggedIn(let session) = vm.auth { return session }
            return nil
        }
        try await wait("the app to open") { live() != nil }
        XCTAssertEqual(live()?.selfLocked, true)
        XCTAssertEqual(VaultUnlockPrompt.shared.familyId, family)
        // A changed setting doesn't make the person known.
        let accepted = try await vm.refreshProfile(confirmFeatureFlags: true)
        XCTAssertTrue(accepted)
        XCTAssertEqual(live()?.selfLocked, true)
        XCTAssertEqual(live()?.selfUnknown, true)

        RecoveryURLProtocol.route("/families/\(family)/members", .init(body: #"[{"id":"mem-1","display_name":"Robert","is_self":true,"journal_visibility":"private"}]"#))
        XCTAssertEqual(try VaultCustody.unlockFromVaultKeys(try vaultKeys(2), muk: try unlockKey(), baseURL: Network.baseURL), 1)
        vm.onAppForegrounded(); vm.reloadSession()
        try await wait("the person") { live()?.selfLocked == false }
        XCTAssertEqual(live()?.selfMemberId, "mem-1")

        // Changed again while the app is open: the person it already knows stays.
        RecoveryURLProtocol.route("/families/\(family)/members", .init(status: 428, body: refusal("vault_locked")))
        vm.reloadSession()
        try await wait("the locked read") { live()?.selfLocked == true }
        XCTAssertEqual(live()?.selfMemberId, "mem-1")

        // A login without a person of its own stays known too, so no open page is replaced.
        RecoveryURLProtocol.route("/families/\(family)/members", .init(body: "[]"))
        vm.reloadSession()
        try await wait("the read without a person") { live()?.selfLocked == false && live()?.selfMemberId == nil }
        RecoveryURLProtocol.route("/families/\(family)/members", .init(status: 428, body: refusal("vault_locked")))
        vm.reloadSession()
        try await wait("the second locked read") { live()?.selfLocked == true }
        XCTAssertEqual(live()?.selfUnknown, false)
    }

    /// Once the prompt is up, another refused read doesn't ask the server for the keys again.
    func testARefusedReadAsksForTheKeysOnce() async throws {
        try signIn()
        RecoveryURLProtocol.route("/families/\(family)/members", .init(status: 428, body:
            #"{"detail":{"code":"vault_key_epoch_mismatch","message":"m","family_id":"\#(family)","expected_key_epoch":2,"actual_key_epoch":1}}"#))
        for _ in 0..<3 {
            do { _ = try await fixture.repository.rawApi.members(family); XCTFail("expected a refusal") } catch {
                XCTAssertTrue(error is VaultKeysChangedError)
            }
        }
        XCTAssertEqual(RecoveryURLProtocol.count("/auth/vault-keys"), 1)
        XCTAssertEqual(VaultUnlockPrompt.shared.familyId, family)
    }

    /// Keys that arrive another way settle the prompt too, and a family the person left drops out.
    func testThePromptEndsWithTheNewKeysOrTheMembership() throws {
        try signIn()
        let prompt = VaultUnlockPrompt.shared
        prompt.raise(left, neededEpoch: 2)
        prompt.later()
        prompt.raise(family, neededEpoch: 2)
        XCTAssertTrue(prompt.open, "another family's change did not ask")
        _ = try VaultCustody.unlockFromVaultKeys(try vaultKeys(2), muk: try unlockKey(), baseURL: Network.baseURL)
        XCTAssertEqual(prompt.familyId, left)
        // Raised a moment too late: the keys are already here.
        prompt.raise(family, neededEpoch: 2)
        XCTAssertEqual(prompt.familyId, left)
        prompt.keepOnly([family])
        XCTAssertNil(prompt.familyId)
        XCTAssertFalse(prompt.open)
    }

    func testTheOwnersOwnChangeDoesNotAskForThePassword() {
        let bundle = TnoCrypto.VaultKeyBundle(familyId: family, keyEpoch: 2, dkStandard: Data(repeating: 1, count: 32),
                                              dkPrivate: nil, privVaultSeed: nil, privVaultPrivateSeed: nil)
        FamilyKeyChange.shared.publish(.init(familyId: family, attemptId: "a", recoveryPhrase: "words", done: false,
                                             userId: "u", bundle: bundle))
        VaultUnlockPrompt.shared.raise(family, neededEpoch: 2)
        XCTAssertNil(VaultUnlockPrompt.shared.familyId)
        VaultUnlockPrompt.shared.raise(left, neededEpoch: 2)
        XCTAssertEqual(VaultUnlockPrompt.shared.familyId, left)
    }

    func testOnlyAnOwnerWithTheFlagIsOfferedTheChange() {
        func offered(_ role: String, _ flag: Bool) -> Bool {
            offersKeyChange(Session(me: Me(id: "user-1", email: "fixture@example.com", display_name: "Robert"),
                                    activeFamilyId: family, selfMemberId: nil,
                                    featureFlags: [FamilyKeyChange.FLAG: flag], role: role, flagResolution: .resolved))
        }
        XCTAssertTrue(offered("owner", true))
        XCTAssertFalse(offered("owner", false))
        XCTAssertFalse(offered("admin", true))
    }
}
