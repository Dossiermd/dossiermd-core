import Foundation

// The device half of the 72-hour recovery escrow (rules and copy: `UI/RecoveryEscrow.swift`).
//
// TWIN: web `web/src/lib/recoveryEscrowDevice.ts` ↔ Android `ui/RecoveryEscrow.kt` + its
// Keystore record. The device that STARTS a hold keeps, for the whole wait, exactly five fields:
//  - the X-Wing key seed whose public key went to `POST /auth/recovery-escrow/start`
//    (`pub_client_rec`) — everything a release returns is sealed to it;
//  - the email, the login's id (the grant is bound to it) and the hold id — to ask for the
//    release and open its answer;
//  - the release time — to say when, without asking.
// (Plus the local start time, as on web.) No password, no reset token, no family key is stored.
// The record is ONE Keychain item (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`, never in
// a backup, never synced). Unlike the session it must outlive a sign-out (the wait is 72 hours and
// this phone may be signed in to another account meanwhile), so `TokenStore.clear()` does NOT
// remove it: its account is not in that list. It is removed when the recovery finishes, when the
// server says the request has ended, or when the person forgets it here.

/// What the screens may read: everything but the seed.
struct RecoveryRequest: Equatable {
    let email: String
    let userId: String
    let holdId: String
    /// Epoch seconds, from the recovery service.
    let releaseAt: Int
    /// Epoch milliseconds, this device's clock.
    let startedAt: Int64
}

/// The stored record (`v: 1`). Codable keys are the record's own, not a wire contract.
struct StoredRecoveryRecord: Codable, Equatable {
    var v: Int = 1
    var email: String
    var user_id: String
    var hold_id: String
    var release_at: Int
    var started_at: Int64
    /// The 32-byte device seed, base64url.
    var seed: String

    var request: RecoveryRequest {
        RecoveryRequest(email: email, userId: user_id, holdId: hold_id, releaseAt: release_at, startedAt: started_at)
    }
}

/// The two records: `.active`, a request the server confirmed (it has a hold id), and `.draft`,
/// the device key of a start whose answer has not come back. A start never writes over `.active`
/// until the server confirms the new hold, so a request already waiting survives a start that
/// fails. TWIN: web `RecoveryRecordSlot` ↔ Android `RecoveryRecordSlot`.
enum RecoveryRecordSlot: String, CaseIterable {
    case active, draft
}

/// Where the record lives: the Keychain on a device; tests inject a memory store.
protocol RecoveryRequestStore: AnyObject {
    func read(_ slot: RecoveryRecordSlot) -> StoredRecoveryRecord?
    /// False when the record could not be kept.
    func write(_ record: StoredRecoveryRecord, _ slot: RecoveryRecordSlot) -> Bool
    func remove(_ slot: RecoveryRecordSlot)
}

extension RecoveryRequestStore {
    func read() -> StoredRecoveryRecord? { read(.active) }
    func write(_ record: StoredRecoveryRecord) -> Bool { write(record, .active) }
    func remove() { remove(.active) }
}

final class KeychainRecoveryRequestStore: RecoveryRequestStore {
    static let account = "recovery_escrow_v1"
    static let draftAccount = "recovery_escrow_draft_v1"

    static func account(_ slot: RecoveryRecordSlot) -> String {
        slot == .active ? account : draftAccount
    }

    func read(_ slot: RecoveryRecordSlot) -> StoredRecoveryRecord? {
        guard let data = KeychainStore.data(Self.account(slot)),
              let record = try? JSONDecoder().decode(StoredRecoveryRecord.self, from: data),
              record.v == 1 else { return nil }
        return record
    }

    /// Written in place (`putData`: update, else add), never delete-then-add: a failed write
    /// keeps the record that was there, seed included.
    func write(_ record: StoredRecoveryRecord, _ slot: RecoveryRecordSlot) -> Bool {
        guard let data = try? JSONEncoder().encode(record) else { return false }
        guard KeychainStore.putData(data, for: Self.account(slot)) else { return false }
        return KeychainStore.data(Self.account(slot)) == data
    }

    func remove(_ slot: RecoveryRecordSlot) { KeychainStore.remove(Self.account(slot)) }
}

final class MemoryRecoveryRequestStore: RecoveryRequestStore {
    private var kept: [RecoveryRecordSlot: StoredRecoveryRecord] = [:]
    var failWrites = false
    func read(_ slot: RecoveryRecordSlot) -> StoredRecoveryRecord? { kept[slot] }
    func write(_ record: StoredRecoveryRecord, _ slot: RecoveryRecordSlot) -> Bool {
        guard !failWrites else { return false }
        kept[slot] = record
        return true
    }
    func remove(_ slot: RecoveryRecordSlot) { kept[slot] = nil }
}

/// This device can't keep the request: nothing is started. TWIN: web `RecoveryStorageUnavailable`.
struct RecoveryStorageUnavailable: Error, LocalizedError {
    var errorDescription: String? { RECOVERY_ESCROW_COPY.error_storage }
}

/// A start whose outcome is unknown (no answer, a timeout, or anything but DossierMD's own JSON 4xx
/// refusal): the server may have opened a hold. Its device key stays as the draft, so a retry
/// (with this link or a new one) starts with the same key. TWIN: web/Android `RecoveryStartUnconfirmed`.
struct RecoveryStartUnconfirmed: Error, LocalizedError {
    let underlying: Error
    var errorDescription: String? { RECOVERY_ESCROW_COPY.start_unconfirmed }
}

/// The answer of asking whether the request can be released yet. TWIN: web `RecoveryCheck`.
enum RecoveryCheck: Equatable {
    case waiting(releaseAt: Int)
    case ready
    case closed
}

enum RecoveryEscrowDevice {
    /// Swapped only by tests.
    static var store: RecoveryRequestStore = KeychainRecoveryRequestStore()

    /// The request waiting on this device, if any. Never throws.
    static func loadRecoveryRequest() -> RecoveryRequest? {
        guard let record = store.read(), !record.hold_id.isEmpty else { return nil }
        return record.request
    }

    /// Whether a start's answer never came back (its device key is kept as the draft).
    static func hasUnconfirmedStart() -> Bool { store.read(.draft) != nil }

    /// Remove the request from this device. It does NOT cancel it on the server.
    static func forgetRecoveryRequest() { store.remove() }

    private static func openSeed(_ record: StoredRecoveryRecord) throws -> Data {
        guard let seed = try? TnoCrypto.b64uDecode(record.seed), seed.count == RECOVERY_DEVICE_SEED_BYTES else {
            throw OpaqueResetRefusal(message: RECOVERY_ESCROW_COPY.error_device_key)
        }
        return seed
    }

    /// Start a 72-hour recovery from an opened reset link: make a device key (or reuse the
    /// draft's, when an earlier start for this address got no answer), keep it here as the DRAFT,
    /// and ask the server to open a hold for its public half. The draft is written BEFORE the
    /// request (so a device that can't keep it starts nothing); a request already waiting here is
    /// replaced only once the server confirms the new hold (201), as the server replaces the
    /// earlier hold then too. DossierMD's own refusal (a JSON 4xx) drops the draft; any other
    /// failure, cancellation included, keeps it and throws `RecoveryStartUnconfirmed`. The reset
    /// link is spent by a successful start.
    static func startRecoveryEscrow(api: ApiService, email: String, resetToken: String,
                                    now: () -> Int64 = { Int64(Date().timeIntervalSince1970 * 1000) }) async throws -> RecoveryRequest {
        let clean = email.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let draft: StoredRecoveryRecord
        let seed: Data
        if let kept = store.read(.draft), kept.email == clean, let keptSeed = try? openSeed(kept) {
            draft = kept
            seed = keptSeed
        } else {
            seed = TnoCrypto.randomBytes(RECOVERY_DEVICE_SEED_BYTES)
            draft = StoredRecoveryRecord(email: clean, user_id: "", hold_id: "", release_at: 0,
                                         started_at: now(), seed: TnoCrypto.b64uEncode(seed))
            guard store.write(draft, .draft) else { throw RecoveryStorageUnavailable() }
        }
        let keypair = try TnoCrypto.xwingKeygenDerand(seed)
        let out: RecoveryEscrowStartOut
        do {
            out = try await api.recoveryEscrowStart(RecoveryEscrowStartIn(
                email: clean,
                pub_client_rec: TnoCrypto.b64uEncode(keypair.publicKey),
                reset_token: resetToken
            ))
        } catch {
            if OfflinePolicy.isApiRejection(error, statusCodes: Set(400..<500)) {
                store.remove(.draft)
                throw error
            }
            throw RecoveryStartUnconfirmed(underlying: error)
        }
        var record = draft
        record.user_id = out.user_id
        record.hold_id = out.hold_id
        record.release_at = out.release_at
        record.started_at = now()
        // The hold exists but this device can't keep its key: it can never finish here. Say so;
        // the owner's notice carries the cancel link.
        guard store.write(record, .active) else { throw RecoveryStorageUnavailable() }
        store.remove(.draft)
        return record.request
    }

    /// Ask the server about the request without finishing it. Before the release time this
    /// answers 425 and changes nothing; a request that ended answers `closed` and is forgotten
    /// here. Called only while this device's clock says the wait is still running: once it has
    /// run out, the release is asked for only by `finishRecoveryEscrow`, because a release starts
    /// the grant's one-hour clock. Other failures throw (the caller shows them).
    static func checkRecoveryEscrow(api: ApiService, _ request: RecoveryRequest) async throws -> RecoveryCheck {
        do {
            _ = try await api.recoveryEscrowRelease(RecoveryEscrowReleaseIn(email: request.email, hold_id: request.holdId))
            // Released already (this device's clock was behind). Its grant now runs for an hour.
            return .ready
        } catch {
            if let httpError = error as? ApiError, let refusal = recoveryEscrowRefusal(error) {
                if refusal.outcome == .wait {
                    let at = pendingReleaseAt(httpError.structuredDetail) ?? request.releaseAt
                    if at != request.releaseAt, var record = store.read() {
                        record.release_at = at
                        _ = store.write(record)
                    }
                    return .waiting(releaseAt: at)
                }
                if refusal.outcome == .closed {
                    store.remove()
                    return .closed
                }
            }
            throw error
        }
    }

    /// Finish: ask for the release, open the grant and each family's keys with this device's key,
    /// build a new credential for `newPassword` here (`startOpaqueReset`, which sends no password)
    /// and install it with the released keys. The new password applies at once: every device is
    /// signed out and passkeys are removed. On success the request is forgotten here; on a refusal
    /// that ends the request (`closed`) too. Anything else keeps it, so a retry within the grant's
    /// hour gets the same grant back.
    static func finishRecoveryEscrow(api: ApiService, newPassword: String) async throws -> OpaqueResetOut {
        guard let record = store.read(), !record.hold_id.isEmpty else {
            throw OpaqueResetRefusal(message: RECOVERY_ESCROW_COPY.none_title)
        }
        let seed = try openSeed(record)
        let keypair: TnoCrypto.XWingKeyPair
        do { keypair = try TnoCrypto.xwingKeygenDerand(seed) } catch {
            throw OpaqueResetRefusal(message: RECOVERY_ESCROW_COPY.error_device_key)
        }
        let released: RecoveryEscrowReleaseOut
        do {
            released = try await api.recoveryEscrowRelease(RecoveryEscrowReleaseIn(email: record.email, hold_id: record.hold_id))
        } catch {
            forgetIfClosed(error)
            throw error
        }
        var grant = ""
        var bundles: [String: Data] = [:]
        do {
            guard let sealedGrant = released.sealed_recovery_grant else { throw TnoCryptoError.authenticationFailed }
            grant = try TnoCrypto.unsealRecoveryGrant(
                clientRecKeypair: keypair,
                userId: record.user_id,
                holdId: record.hold_id,
                sealedGrant: try TnoCrypto.b64uDecode(sealedGrant)
            )
            for family in released.families {
                let opened = try TnoCrypto.unsealTier1FromRecoveryRelease(
                    clientRecKeypair: keypair,
                    familyId: family.family_id,
                    holdId: record.hold_id,
                    sealedBundle: try TnoCrypto.b64uDecode(family.sealed_bundle)
                )
                bundles[family.family_id] = opened.dkStandard + opened.privVaultSeed
            }
        } catch {
            throw OpaqueResetRefusal(message: RECOVERY_ESCROW_COPY.error_device_key)
        }
        let ceremony: OpaqueResetCeremony
        do {
            ceremony = try await startOpaqueReset(api: api, email: record.email,
                                                  authority: .recoveryGrant(grant), newPassword: newPassword)
        } catch {
            forgetIfClosed(error)
            throw error
        }
        do {
            let out = try await ceremony.finish(bundles)
            store.remove()
            return out
        } catch {
            ceremony.discard()
            forgetIfClosed(error)
            throw error
        }
    }

    private static func forgetIfClosed(_ error: Error) {
        if recoveryEscrowRefusal(error)?.outcome == .closed { store.remove() }
    }
}
