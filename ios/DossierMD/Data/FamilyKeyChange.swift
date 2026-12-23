import Combine
import Foundation

/// An owner changes the family's keys, usually after somebody who held them has left.
///
/// This phone makes the new keys, the new recovery phrase and one sealed copy for every member who
/// holds the current keys; the server re-encrypts in a background job (`app/services/key_change.py`).
/// All or nothing: until the attempt is `done`, the old keys and the old phrase are the family's. So
/// the new phrase is held in memory and shown only then. The network half is
/// `DossierMDRepository.requestFamilyKeyChange`.
/// TWIN: web lib/familyKeyChange.ts ↔ Android data/FamilyKeyChange.kt.
final class FamilyKeyChange: ObservableObject, @unchecked Sendable {
    static let shared = FamilyKeyChange()

    static let FLAG = "family_key_change"
    static let pollSeconds: TimeInterval = 3
    /// A request whose answer was lost may still arrive at the server.
    static let lostAnswerGraceSeconds: TimeInterval = 60
    /// The server refuses the status read (the role or the feature is gone), but the change may
    /// still be running.
    static let refusedReadsSeconds: TimeInterval = 60 * 60

    /// What only this phone knows until the attempt has ended. Compared by identity.
    final class Pending: CustomStringConvertible, CustomReflectable, Sendable {
        let familyId: String
        let attemptId: String
        let recoveryPhrase: String
        /// From then on the phrase is the family's.
        let done: Bool
        let userId: String
        let bundle: TnoCrypto.VaultKeyBundle

        init(familyId: String, attemptId: String, recoveryPhrase: String, done: Bool, userId: String,
             bundle: TnoCrypto.VaultKeyBundle) {
            self.familyId = familyId
            self.attemptId = attemptId
            self.recoveryPhrase = recoveryPhrase
            self.done = done
            self.userId = userId
            self.bundle = bundle
        }

        func finished() -> Pending {
            Pending(familyId: familyId, attemptId: attemptId, recoveryPhrase: recoveryPhrase, done: true,
                    userId: userId, bundle: bundle)
        }

        /// Whether the family's keys in `keys` are the ones this phone made.
        func isUsed(_ keys: VaultKeysOut) throws -> Bool {
            guard let seed = bundle.privVaultSeed,
                  let family = keys.family_keys?.first(where: { $0.family_id == familyId }) else { return false }
            return family.pub_vault == TnoCrypto.b64uEncode(try TnoCrypto.xwingKeygenDerand(seed).publicKey)
        }

        var description: String { "Pending([redacted])" }
        var customMirror: Mirror { Mirror(self, children: [:]) }
    }

    /// Another owner changed the keys: this phone has to open the current ones first.
    struct OldKeysError: LocalizedError {
        var errorDescription: String? { KeyChangeCopy.PROMPT_BANNER }
    }

    /// This phone's last attempt ended without a change, and why.
    struct Ended: Equatable {
        let familyId: String
        let message: String
    }

    private let lock = NSLock()
    private var current: (pending: Pending?, ended: Ended?) = (nil, nil)
    var pending: Pending? { lock.withLock { current.pending } }
    var ended: Ended? { lock.withLock { current.ended } }

    func publish(_ next: Pending?, _ why: Ended? = nil) {
        lock.withLock { current = (next, why) }
        announceChange(objectWillChange)
    }

    /// Moves on only from `from`: a sign-out in between has already dropped it.
    @discardableResult
    func advance(_ from: Pending, _ next: Pending?, _ why: Ended? = nil) -> Bool {
        let moved = lock.withLock {
            guard current.pending === from else { return false }
            current = (next, why)
            return true
        }
        if moved { announceChange(objectWillChange) }
        return moved
    }

    /// The phrase was saved, or the login is over.
    func forget() { publish(nil) }

    /// Everything the request carries besides the proof and `FamilyKeyChangeIn.new_keys`.
    struct Made: CustomStringConvertible, CustomReflectable {
        let copies: [KeyChangeMemberCopy]
        let pubVaultSig: String
        let pubVaultPrivateSig: String
        let recoveryWrapped: String
        let recoveryHsmWrapped: String?
        let bundle: TnoCrypto.VaultKeyBundle
        let recoveryPhrase: String
        var description: String { "Made([redacted])" }
        var customMirror: Mirror { Mirror(self, children: [:]) }
    }

    /// New keys for `familyId`, made from the signed-in owner's own keys. Checked before they are
    /// returned: the owner's copy and the recovery phrase both open them, because after the change
    /// nothing else does. `pubRecovery` is where the 72-hour copy is sealed to; nil for a family
    /// without one.
    static func build(
        familyId: String, userId: String, email: String, keyEpoch: Int, roster: [MemberPublicKeyOut],
        xwingSeed: Data, edSeed: Data, pubRecovery: Data?
    ) throws -> Made {
        let vaultSeed = TnoCrypto.randomBytes(32)
        let vaultPrivateSeed = TnoCrypto.randomBytes(32)
        let dkStandard = TnoCrypto.randomBytes(32)
        let dkPrivate = TnoCrypto.randomBytes(32)
        let raw = dkStandard + vaultSeed + dkPrivate + vaultPrivateSeed
        let own = try TnoCrypto.xwingKeygenDerand(xwingSeed)

        func signVault(_ seed: Data, _ slot: Int) throws -> String {
            let message = Data("dm-pv-sig-v3|\(familyId)|\(keyEpoch)|\(slot)|".utf8) + (try TnoCrypto.xwingKeygenDerand(seed).publicKey)
            return TnoCrypto.b64uEncode(try TnoCrypto.ed25519Sign(edSeed, message))
        }
        func aad(_ user: String) -> Data { Data("fmk:v3:\(familyId):\(user):\(keyEpoch)".utf8) }

        var ownWrap: Data?
        var copies: [KeyChangeMemberCopy] = []
        for member in roster where member.has_family_key == true {
            guard let pub = member.pub_user_kem, !pub.isEmpty else { continue }
            let recipient = try TnoCrypto.b64uDecode(pub)
            let mine = member.user_id == userId
            guard !mine || TnoCrypto.constantTimeEqual(recipient, own.publicKey) else {
                throw TnoCryptoError.invalidInput("own public key mismatch")
            }
            let memberAad = aad(member.user_id)
            let wrapped = try TnoCrypto.wrapKeyToXwing(recipientPubKey: recipient, secretBytes: raw, aad: memberAad)
            if mine { ownWrap = wrapped }
            let signed = Data("dm-fmk-sig-v3|".utf8) + memberAad + Data("|".utf8) + wrapped
            copies.append(KeyChangeMemberCopy(
                user_id: member.user_id,
                sealed_to: TnoCrypto.b64uEncode(TnoCrypto.sha256(recipient)),
                wrapped_vk: TnoCrypto.b64uEncode(wrapped),
                signature: TnoCrypto.b64uEncode(try TnoCrypto.ed25519Sign(edSeed, signed))
            ))
        }
        guard let ownWrap else { throw TnoCryptoError.invalidInput("the owner does not hold the family's keys") }

        let phrase = VaultCustody.generateRecoveryPhrase24()
        let recoveryWrapped = try TnoCrypto.wrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, vkBundle: raw)
        let byCopy = try TnoCrypto.unwrapKeyFromXwing(recipientKeypair: own, wrapped: ownWrap, aad: aad(userId))
        let byPhrase = try TnoCrypto.unwrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, blob: recoveryWrapped)
        guard TnoCrypto.constantTimeEqual(byCopy, raw), TnoCrypto.constantTimeEqual(byPhrase, raw) else {
            throw TnoCryptoError.invalidInput("the new keys did not open again")
        }

        return Made(
            copies: copies,
            pubVaultSig: try signVault(vaultSeed, 1),
            pubVaultPrivateSig: try signVault(vaultPrivateSeed, 2),
            recoveryWrapped: TnoCrypto.b64uEncode(recoveryWrapped),
            recoveryHsmWrapped: try pubRecovery.map {
                TnoCrypto.b64uEncode(try TnoCrypto.sealTier1ToRecovery(
                    pubRecovery: $0, familyId: familyId, ownerUserId: userId, ownerEmail: email,
                    dkStandard: dkStandard, privVaultSeed: vaultSeed
                ))
            },
            bundle: TnoCrypto.VaultKeyBundle(
                familyId: familyId, keyEpoch: keyEpoch, dkStandard: dkStandard, dkPrivate: dkPrivate,
                privVaultSeed: vaultSeed, privVaultPrivateSeed: vaultPrivateSeed
            ),
            recoveryPhrase: phrase
        )
    }
}
