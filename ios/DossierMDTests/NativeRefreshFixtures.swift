import Foundation
import XCTest
@testable import DossierMD

// TWIN: android data/NativeRefreshFixtures.kt. Fictional, fixed; never clock-derived.
enum NativeRefreshFixtures {
    static let SID = "00000000-0000-4000-8000-000000000002"
    static let OTHER_SID = "00000000-0000-4000-8000-000000000003"
    static let BASE = "https://app.example.com/"
    static let ABSOLUTE = "2027-01-16T12:00:00Z"
    static let IDLE = "2026-11-17T12:00:00Z"
    static let R0 = "dmr1.eu.user.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    static let R1 = "dmr1.eu.user.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAE"
    static let RID = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    static let PIN = "246813"

    // Use the production setup/unlock handover so a refresh has a real held sealer.
    static func armPinSession(_ tokens: TokenStore, pair: TokenPair = legacyPair(), pin: String = PIN,
                              duressSeal: String = PinLock.sealFillerDuress()) throws {
        try tokens.save(pair)
        guard let owner = tokens.refreshOwner(), let plaintext = tokens.credentialsToSeal(owner) else {
            throw CredentialStorageError()
        }
        try tokens.enablePinLock(PinLock.seal(pin, Data(plaintext.utf8)), duressSeal, realPin: pin,
                                 expectedOwner: owner, expectedPlaintext: plaintext)
    }

    static func unlockPinSession(_ tokens: TokenStore, pin: String = PIN) async throws {
        tokens.clearMemory()
        let proof = try tokens.beginUnlock()
        guard let plaintext = PinLock.open(pin, proof.payload) else { throw CredentialStorageError() }
        try await tokens.unlockCredentials(String(decoding: plaintext, as: UTF8.self), proof: proof, pin: pin)
    }

    // Model a process restart with a valid canonical refresh-only record, not an empty-access login.
    static func saveRefreshOnly(_ tokens: TokenStore, pair: TokenPair = legacyPair()) throws {
        try tokens.save(pair)
        guard let owner = tokens.refreshOwner(), let plaintext = tokens.credentialsToSeal(owner),
              KeychainStore.putCredential(value: try StoredCredentials(mode: "none", payload: plaintext).encode()) else {
            throw CredentialStorageError()
        }
        guard case .refreshOnly = tokens.loadCredentials() else { throw CredentialStorageError() }
    }

    // Literal byte boundaries, independent of the production constants; identical Kotlin fixtures.
    static let ITEM_LIMIT = 262144
    static let FIELD_LIMIT = 131072
    static let MALFORMED_TOKEN_TYPES = ["{}", "[]", "true", "7"]

    static func paddedItem(_ json: String, bytes: Int) -> String {
        json + String(repeating: " ", count: bytes - json.utf8.count)
    }

    static func storedJson(mode: String, payload: String, seal: String = "x") -> String {
        #"{"version":1,"mode":"\#(mode)","payload":"\#(payload)","duress_seal":"\#(seal)"}"#
    }

    static func tokenTypeJson(_ value: String?) -> Data {
        let field = value.map { ",\"token_type\":\($0)" } ?? ""
        return Data(#"{"access_token":"fixture-access-0","refresh_token":"\#(Self.R0)"\#(field)}"#.utf8)
    }

    static func pair(generation: Int64 = 7, sid: String = SID) -> TokenPair {
        TokenPair(
            access_token: generation == 8 || generation == 0 ? "fixture-access-1" : "fixture-access-0",
            refresh_token: generation == 8 || generation == 0 ? R1 : R0,
            session_id: sid, refresh_generation: generation,
            session_expires_at: ABSOLUTE, idle_expires_at: IDLE
        )
    }

    static func legacyPair() -> TokenPair {
        TokenPair(access_token: "fixture-access-0", refresh_token: "fictional.legacy.refresh")
    }

    static func record(pendingRequestId: String? = nil) throws -> CredentialRecord {
        var record = try CredentialRecord.fromPair(pair(), apiBase: BASE)
        record.pending_request_id = pendingRequestId
        return record
    }

    static func pairJson(generation: String = "7") -> Data {
        Data("""
        {"access_token":"fixture-access-0","refresh_token":"\(Self.R0)",
         "session_id":"\(SID)","refresh_generation":\(generation),
         "session_expires_at":"\(ABSOLUTE)","idle_expires_at":"\(IDLE)"}
        """.utf8)
    }
}

final class ManualDeadlineScheduler: DeadlineScheduler, @unchecked Sendable {
    private struct Slot { let due: TimeInterval; let fire: @Sendable () -> Void; var active = true }
    private let lock = NSLock()
    private var now: TimeInterval = 0
    private var slots: [UUID: Slot] = [:]
    private var observed: [TimeInterval: XCTestExpectation] = [:]
    func observe(_ seconds: TimeInterval, _ expectation: XCTestExpectation) {
        lock.lock(); observed[seconds] = expectation; lock.unlock()
    }
    func schedule(after seconds: TimeInterval, fire: @escaping @Sendable () -> Void) -> DeadlineCancellation {
        lock.lock()
        let id = UUID()
        slots[id] = Slot(due: now + seconds, fire: fire)
        let expectation = observed.removeValue(forKey: seconds)
        lock.unlock()
        expectation?.fulfill()
        return DeadlineCancellation { [weak self] in self?.cancel(id) }
    }
    private func cancel(_ id: UUID) {
        lock.lock(); slots[id]?.active = false; lock.unlock()
    }
    func advance(to value: TimeInterval) {
        lock.lock()
        precondition(value >= now)
        now = value
        let ready = slots.filter { $0.value.active && $0.value.due <= now }
        for id in ready.keys { slots[id]?.active = false }
        lock.unlock()
        for slot in ready.values { slot.fire() }
    }
}

final class CompletionFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var value = false
    var isSet: Bool { lock.lock(); defer { lock.unlock() }; return value }
    func set() { lock.lock(); value = true; lock.unlock() }
}

actor AsyncEvent {
    private var opened = false
    private var waiters: [CheckedContinuation<Void, Never>] = []
    func wait() async {
        if opened { return }
        await withCheckedContinuation { waiters.append($0) }
    }
    func open() {
        opened = true
        let pending = waiters
        waiters = []
        for waiter in pending { waiter.resume() }
    }
}

