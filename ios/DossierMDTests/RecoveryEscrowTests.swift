import XCTest
@testable import DossierMD

// TWIN: web `web/src/lib/recoveryEscrow.test.ts` ↔ Android `RecoveryEscrowTest.kt`. All read ONE
// fixture, `tests/fixtures/recovery_escrow_v1.json` (bundled as a test resource, project.yml),
// and every table in it must be consumed (`testConsumesEveryTable`).
final class RecoveryEscrowTests: XCTestCase {
    private var consumed: Set<String> = ["version", "about"]
    private var raw: [String: Any] = [:]

    override func setUpWithError() throws {
        let url = try XCTUnwrap(Bundle(for: RecoveryEscrowTests.self).url(forResource: "recovery_escrow_v1", withExtension: "json"))
        raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        consumed = ["version", "about"]
    }

    private func table(_ key: String) throws -> [[String: Any]] {
        consumed.insert(key)
        return try XCTUnwrap(raw[key] as? [[String: Any]], key)
    }

    private func value(_ key: String) -> Any? {
        consumed.insert(key)
        return raw[key]
    }

    /// A fixture's `null` arrives as NSNull.
    private func optional(_ any: Any?) -> Any? { any is NSNull ? nil : any }

    private func readAll() throws {
        try testVersionAndConstants()
        try testEveryStringIsByteIdentical()
        try testTimeRemaining()
        try testPhase()
        try testRefusals()
        try testPendingReleaseAt()
        try testStartOffered()
        try testReleasedNotice()
        try testBanner()
        try testGrantUnseal()
        try testBundleUnseal()
    }

    func testVersionAndConstants() throws {
        XCTAssertEqual(raw["version"] as? Int, 1)
        let constants = try XCTUnwrap(value("constants") as? [String: Any])
        XCTAssertEqual(constants["hold_hours"] as? Int, RECOVERY_ESCROW_HOLD_HOURS)
        XCTAssertEqual(constants["grant_minutes"] as? Int, RECOVERY_GRANT_MINUTES)
        XCTAssertEqual(constants["device_seed_bytes"] as? Int, RECOVERY_DEVICE_SEED_BYTES)
        XCTAssertEqual(Set(constants.keys), ["hold_hours", "grant_minutes", "device_seed_bytes"])
    }

    func testEveryStringIsByteIdentical() throws {
        let copy = try XCTUnwrap(value("copy") as? [String: Any])
        XCTAssertEqual(copy["start_points"] as? [String], RECOVERY_ESCROW_COPY.start_points)
        var strings = copy
        strings["start_points"] = nil
        XCTAssertEqual(Set(strings.keys), Set(RECOVERY_ESCROW_COPY.text.keys))
        for (key, expected) in strings {
            XCTAssertEqual(RECOVERY_ESCROW_COPY.text[key], expected as? String, key)
        }
    }

    func testTimeRemaining() throws {
        for row in try table("time_remaining") {
            let seconds = try XCTUnwrap(row["seconds"] as? Int)
            XCTAssertEqual(timeRemainingLabel(seconds), row["label"] as? String, "\(seconds)")
        }
    }

    func testPhase() throws {
        for row in try table("phase") {
            let releaseAt = try XCTUnwrap(row["release_at"] as? Int)
            let nowMs = try XCTUnwrap((row["now_ms"] as? NSNumber)?.int64Value)
            XCTAssertEqual(recoveryEscrowPhase(releaseAt, nowMs).rawValue, row["phase"] as? String)
            XCTAssertEqual(remainingSeconds(releaseAt, nowMs), row["remaining_seconds"] as? Int)
        }
    }

    func testRefusals() throws {
        for row in try table("refusals") {
            let status = try XCTUnwrap(row["status"] as? Int)
            let got = recoveryEscrowRefusal(status, optional(row["detail"]))
            if let copy = optional(row["copy"]) as? String {
                XCTAssertEqual(got?.copy, copy, "\(row)")
                XCTAssertEqual(got?.message, RECOVERY_ESCROW_COPY.text[copy], "\(row)")
                XCTAssertEqual(got?.outcome.rawValue, row["outcome"] as? String, "\(row)")
            } else {
                XCTAssertNil(got, "\(row)")
                XCTAssertTrue(optional(row["outcome"]) == nil, "\(row)")
            }
        }
    }

    func testPendingReleaseAt() throws {
        for row in try table("pending_release_at") {
            XCTAssertEqual(pendingReleaseAt(optional(row["detail"])), optional(row["release_at"]) as? Int, "\(row)")
        }
    }

    func testStartOffered() throws {
        for row in try table("start_offered") {
            let enabled = try XCTUnwrap(row["server_enabled"] as? Bool)
            let families = try XCTUnwrap(row["families"] as? [[String: Any]])
            let flags: [Bool?] = families.map { $0["recovery_escrow"] as? Bool }
            XCTAssertEqual(recoveryEscrowOffered(enabled, flags), row["offered"] as? Bool, "\(row)")
        }
    }

    func testBanner() throws {
        for row in try table("banner") {
            let got = holdBanner(optional(row["kind"]) as? String, optional(row["release"]) as? String)
            XCTAssertEqual(got?.text, optional(row["text"]) as? String, "\(row)")
            XCTAssertEqual(got?.button, optional(row["button"]) as? String, "\(row)")
        }
    }

    func testReleasedNotice() throws {
        for row in try table("released_notice") {
            XCTAssertEqual(
                keysReleasedNotice(
                    date: try XCTUnwrap(row["date"] as? String), family: try XCTUnwrap(row["family"] as? String),
                    active: try XCTUnwrap(row["active"] as? Bool), canChange: try XCTUnwrap(row["can_change"] as? Bool),
                    changeOff: try XCTUnwrap(row["change_off"] as? Bool)),
                row["text"] as? String)
        }
    }

    func testGrantUnseal() throws {
        let rows = try table("grant_unseal")
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            let seed = try TnoCrypto.b64uDecode(try XCTUnwrap(row["device_seed"] as? String))
            let keypair = try TnoCrypto.xwingKeygenDerand(seed)
            if let publicKey = row["device_public_key"] as? String {
                XCTAssertEqual(TnoCrypto.b64uEncode(keypair.publicKey), publicKey)
            }
            let grant = try TnoCrypto.unsealRecoveryGrant(
                clientRecKeypair: keypair,
                userId: try XCTUnwrap(row["user_id"] as? String),
                holdId: try XCTUnwrap(row["hold_id"] as? String),
                sealedGrant: try TnoCrypto.b64uDecode(try XCTUnwrap(row["sealed_grant"] as? String))
            )
            XCTAssertEqual(grant, row["grant"] as? String)
            // Bound to the login and the hold: another hold id does not open it.
            XCTAssertThrowsError(try TnoCrypto.unsealRecoveryGrant(
                clientRecKeypair: keypair,
                userId: try XCTUnwrap(row["user_id"] as? String),
                holdId: "00000000-0000-4000-8000-000000000000",
                sealedGrant: try TnoCrypto.b64uDecode(try XCTUnwrap(row["sealed_grant"] as? String))
            ))
        }
    }

    func testBundleUnseal() throws {
        let rows = try table("bundle_unseal")
        XCTAssertFalse(rows.isEmpty)
        for row in rows {
            let seed = try TnoCrypto.b64uDecode(try XCTUnwrap(row["device_seed"] as? String))
            let out = try TnoCrypto.unsealTier1FromRecoveryRelease(
                clientRecKeypair: try TnoCrypto.xwingKeygenDerand(seed),
                familyId: try XCTUnwrap(row["family_id"] as? String),
                holdId: try XCTUnwrap(row["hold_id"] as? String),
                sealedBundle: try TnoCrypto.b64uDecode(try XCTUnwrap(row["sealed_bundle"] as? String))
            )
            XCTAssertEqual(TnoCrypto.b64uEncode(out.dkStandard), row["dk_standard"] as? String)
            XCTAssertEqual(TnoCrypto.b64uEncode(out.privVaultSeed), row["priv_vault_seed"] as? String)
        }
    }

    func testConsumesEveryTable() throws {
        try readAll()
        XCTAssertEqual(Set(raw.keys).subtracting(consumed), [])
    }

    func testWithReleaseFillsTheFirstPlaceholder() {
        XCTAssertEqual(withRelease("From {release}.", "5 Jan"), "From 5 Jan.")
        XCTAssertEqual(withRelease("No placeholder", "5 Jan"), "No placeholder")
    }

    // Same cases as Android `RecoveryEscrowTest.readsTheResetTokenFromAPastedLink`.
    func testReadsTheResetTokenFromAPastedLink() {
        XCTAssertEqual(resetTokenFromLink("https://app.example.com/reset#token=abc-123"), "abc-123")
        XCTAssertEqual(resetTokenFromLink("https://app.example.com/reset#token=a%2Fb+c"), "a/b+c")
        XCTAssertNil(resetTokenFromLink("https://app.example.com/reset#token=a%20b"))
        XCTAssertEqual(resetTokenFromLink("https://app.example.com/reset?token=q1"), "q1")
        XCTAssertEqual(resetTokenFromLink("  bare.Token_1 "), "bare.Token_1")
        XCTAssertNil(resetTokenFromLink(""))
        XCTAssertNil(resetTokenFromLink("https://app.example.com/reset"))
        XCTAssertNil(resetTokenFromLink("two words"))
        XCTAssertNil(resetTokenFromLink("path/to"))
        XCTAssertNil(resetTokenFromLink("https://x.test/reset#token="))
    }

    // The device record: a draft with no hold is nothing to continue, and forgetting removes it.
    func testDeviceRecordHidesADraftAndForgets() {
        let previous = RecoveryEscrowDevice.store
        defer { RecoveryEscrowDevice.store = previous }
        let memory = MemoryRecoveryRequestStore()
        RecoveryEscrowDevice.store = memory
        XCTAssertNil(RecoveryEscrowDevice.loadRecoveryRequest())
        let draft = StoredRecoveryRecord(email: "a@example.com", user_id: "", hold_id: "", release_at: 0,
                                         started_at: 1, seed: TnoCrypto.b64uEncode(Data(repeating: 7, count: 32)))
        XCTAssertTrue(memory.write(draft))
        XCTAssertNil(RecoveryEscrowDevice.loadRecoveryRequest())
        var record = draft
        record.user_id = "u"; record.hold_id = "h"; record.release_at = 1_750_259_200
        XCTAssertTrue(memory.write(record))
        XCTAssertEqual(RecoveryEscrowDevice.loadRecoveryRequest(),
                       RecoveryRequest(email: "a@example.com", userId: "u", holdId: "h", releaseAt: 1_750_259_200, startedAt: 1))
        RecoveryEscrowDevice.forgetRecoveryRequest()
        XCTAssertNil(RecoveryEscrowDevice.loadRecoveryRequest())
    }

    // Stored as exactly the five fields plus the local start time: no password, token or family key.
    func testDeviceRecordKeepsOnlyItsFields() throws {
        let record = StoredRecoveryRecord(email: "a@example.com", user_id: "u", hold_id: "h", release_at: 2,
                                          started_at: 1, seed: "s")
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(record)) as? [String: Any])
        XCTAssertEqual(Set(json.keys), ["v", "email", "user_id", "hold_id", "release_at", "started_at", "seed"])
    }

    // --- A start never destroys a request this device already holds -----------------------------
    // TWIN: web `RecoveryEscrowPage.test.tsx` "a lost start answer …" ↔ Android
    // `RecoveryEscrowTest.aStartWithNoAnswerKeepsTheWaitingRequestAndReusesItsKeyOnRetry`.

    private func bodyOf(_ request: URLRequest) throws -> [String: Any] {
        let data = request.httpBody ?? request.httpBodyStream.map { stream -> Data in
            stream.open(); defer { stream.close() }
            var output = Data(), buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable { let count = stream.read(&buffer, maxLength: buffer.count); if count <= 0 { break }; output.append(contentsOf: buffer.prefix(count)) }
            return output
        }
        return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(data)) as? [String: Any])
    }

    private func escrowApi(_ replies: [AuthStubURLProtocol.Reply]) -> ApiService {
        AuthStubURLProtocol.reset()
        let lock = NSLock()
        var left = replies
        AuthStubURLProtocol.respond { _ in
            lock.lock(); defer { lock.unlock() }
            return left.count > 1 ? left.removeFirst() : left[0]
        }
        let tokens = TokenStore()
        tokens.clear()
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [AuthStubURLProtocol.self]
        return ApiService(tokens: tokens, session: URLSession(configuration: config), baseURL: { URL(string: "http://localhost/")! })
    }

    private func startKeys() throws -> [String] {
        try AuthStubURLProtocol.requests
            .filter { $0.url?.path.hasSuffix("/auth/recovery-escrow/start") == true }
            .map { try XCTUnwrap(bodyOf($0)["pub_client_rec"] as? String) }
    }

    private let waiting = StoredRecoveryRecord(email: "a@example.com", user_id: "u-old", hold_id: "h-old",
                                               release_at: 1_750_259_200, started_at: 1,
                                               seed: TnoCrypto.b64uEncode(Data(repeating: 3, count: 32)))

    func testAStartWithNoAnswerKeepsTheWaitingRequestAndReusesItsKeyOnRetry() async throws {
        let previous = RecoveryEscrowDevice.store
        let memory = MemoryRecoveryRequestStore()
        RecoveryEscrowDevice.store = memory
        defer { RecoveryEscrowDevice.store = previous; AuthStubURLProtocol.reset() }
        XCTAssertTrue(memory.write(waiting))
        let api = escrowApi([
            .init(status: 502, contentType: "text/html", body: "<html>Bad gateway</html>"),
            .init(status: 503, contentType: "application/json", body: #"{"detail":"busy"}"#),
            .init(status: 201, contentType: "application/json", body: #"{"hold_id":"h-new","release_at":1750500000,"user_id":"u-1"}"#),
        ])
        for _ in 0..<2 {
            do {
                _ = try await RecoveryEscrowDevice.startRecoveryEscrow(api: api, email: "A@example.com ", resetToken: "t")
                XCTFail("an unanswered start must not succeed")
            } catch {
                XCTAssertTrue(error is RecoveryStartUnconfirmed, "\(error)")
                XCTAssertEqual(recoveryEscrowErrorMessage(error), RECOVERY_ESCROW_COPY.start_unconfirmed)
            }
            XCTAssertEqual(memory.read(.active), waiting)
            XCTAssertNotNil(memory.read(.draft))
            XCTAssertTrue(RecoveryEscrowDevice.hasUnconfirmedStart())
            XCTAssertEqual(RecoveryEscrowDevice.loadRecoveryRequest()?.holdId, "h-old")
        }
        let draftSeed = try XCTUnwrap(memory.read(.draft)?.seed)
        let request = try await RecoveryEscrowDevice.startRecoveryEscrow(api: api, email: "a@example.com", resetToken: "t2")
        XCTAssertEqual(request.holdId, "h-new")
        let keys = try startKeys()
        XCTAssertEqual(keys.count, 3)
        XCTAssertEqual(Set(keys).count, 1, "every attempt must send the same device key")
        XCTAssertEqual(memory.read(.active)?.hold_id, "h-new")
        XCTAssertEqual(memory.read(.active)?.seed, draftSeed, "the confirmed request keeps the draft's key")
        XCTAssertNil(memory.read(.draft))
        XCTAssertFalse(RecoveryEscrowDevice.hasUnconfirmedStart())
    }

    func testARefusedStartDropsOnlyTheDraftAndKeepsAWaitingRequest() async throws {
        let previous = RecoveryEscrowDevice.store
        let memory = MemoryRecoveryRequestStore()
        RecoveryEscrowDevice.store = memory
        defer { RecoveryEscrowDevice.store = previous; AuthStubURLProtocol.reset() }
        XCTAssertTrue(memory.write(waiting))
        let api = escrowApi([
            .init(status: 400, contentType: "application/json", body: #"{"detail":{"code":"recovery_escrow_refused"}}"#),
        ])
        do {
            _ = try await RecoveryEscrowDevice.startRecoveryEscrow(api: api, email: "a@example.com", resetToken: "t")
            XCTFail("a refused start must throw")
        } catch {
            XCTAssertFalse(error is RecoveryStartUnconfirmed)
            XCTAssertEqual(recoveryEscrowErrorMessage(error), RECOVERY_ESCROW_COPY.error_refused)
        }
        XCTAssertEqual(memory.read(.active), waiting)
        XCTAssertNil(memory.read(.draft))
        XCTAssertFalse(RecoveryEscrowDevice.hasUnconfirmedStart())
    }

    func testADraftForAnotherAddressIsNotReused() async throws {
        let previous = RecoveryEscrowDevice.store
        let memory = MemoryRecoveryRequestStore()
        RecoveryEscrowDevice.store = memory
        defer { RecoveryEscrowDevice.store = previous; AuthStubURLProtocol.reset() }
        var other = waiting
        other.email = "b@example.com"; other.user_id = ""; other.hold_id = ""; other.release_at = 0
        XCTAssertTrue(memory.write(other, .draft))
        let api = escrowApi([
            .init(status: 201, contentType: "application/json", body: #"{"hold_id":"h-1","release_at":1750500000,"user_id":"u-1"}"#),
        ])
        _ = try await RecoveryEscrowDevice.startRecoveryEscrow(api: api, email: "a@example.com", resetToken: "t")
        XCTAssertNotEqual(memory.read(.active)?.seed, other.seed)
        XCTAssertEqual(memory.read(.active)?.email, "a@example.com")
        XCTAssertNil(memory.read(.draft))
    }

    func testTheDraftAndTheWaitingRequestAreSeparateSlots() {
        let memory = MemoryRecoveryRequestStore()
        var draft = waiting
        draft.hold_id = ""
        XCTAssertTrue(memory.write(waiting))
        XCTAssertTrue(memory.write(draft, .draft))
        XCTAssertEqual(memory.read(), waiting)
        XCTAssertEqual(memory.read(.draft), draft)
        memory.remove(.draft)
        XCTAssertEqual(memory.read(), waiting)
        XCTAssertEqual(KeychainRecoveryRequestStore.account(.active), "recovery_escrow_v1")
        XCTAssertEqual(KeychainRecoveryRequestStore.account(.draft), "recovery_escrow_draft_v1")
    }

    // --- The Keychain write updates in place; it never deletes first -----------------------------

    func testTheKeychainWriteUpdatesBeforeItAdds() {
        var added = false
        XCTAssertTrue(KeychainStore.putData(Data([1]), for: "unused",
                                            updateStatus: { errSecSuccess }, addStatus: { added = true; return errSecSuccess }))
        XCTAssertFalse(added, "an existing item is updated, not deleted and re-added")
        XCTAssertTrue(KeychainStore.putData(Data([1]), for: "unused",
                                            updateStatus: { errSecItemNotFound }, addStatus: { added = true; return errSecSuccess }))
        XCTAssertTrue(added)
    }

    func testAFailedKeychainWriteReportsFalseAndAddsNothing() {
        var added = false
        XCTAssertFalse(KeychainStore.putData(Data([1]), for: "unused",
                                             updateStatus: { errSecInteractionNotAllowed }, addStatus: { added = true; return errSecSuccess }))
        XCTAssertFalse(added)
        XCTAssertFalse(KeychainStore.putData(Data([1]), for: "unused",
                                             updateStatus: { errSecItemNotFound }, addStatus: { errSecDuplicateItem }))
    }

    // --- The finish names a released key that fails the family check as the key --------------------

    func testAReleasedKeyMismatchIsNamedAsTheKeyNotAPhrase() {
        XCTAssertEqual(recoveryEscrowErrorMessage(OpaqueResetRefusal(message: RECOVERY_PHRASE_MISMATCH)),
                       RECOVERY_ESCROW_COPY.error_key_mismatch)
        XCTAssertEqual(recoveryEscrowErrorMessage(OpaqueResetRefusal(message: RECOVERY_ESCROW_COPY.error_device_key)),
                       RECOVERY_ESCROW_COPY.error_device_key)
        XCTAssertEqual(recoveryEscrowErrorMessage(RecoveryStartUnconfirmed(underlying: URLError(.timedOut))),
                       RECOVERY_ESCROW_COPY.start_unconfirmed)
    }
}
