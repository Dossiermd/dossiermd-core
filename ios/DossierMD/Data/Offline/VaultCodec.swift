import CryptoKit
import Foundation

/// Pure crypto for the offline vault: seal/open a byte blob with
/// AES-256-GCM, framed `version(1) || nonce(12) || ct`.
///
/// The GCM AAD binds every blob to `"offline:<userId>:<familyId>:<dataset>"` — the server-side
/// AAD convention applied client-side — so a file copied between accounts, families, or datasets
/// fails decryption by design. The key is a *parameter* (the Keychain-held device key
/// [VaultKey] in the app, a plain software key in tests), so the whole framing + AAD path is
/// exercised in `OfflineVaultCodecTests` without a device — the [PinLock] pattern.
///
/// Port of data/offline/VaultCodec.kt (framing byte-for-byte: ct = ciphertext||tag, matching
/// javax.crypto's doFinal output — the same convention as [CgmCrypto] and [PinLock]).
enum VaultCodec {
    /// Framing version (first byte of every blob). A future scheme change bumps this and
    /// dual-reads — the crypto-agility rule from app/security/envelope.py, applied here.
    static let VERSION: UInt8 = 1
    private static let IV_LEN = 12
    private static let GCM_TAG_BITS = 128

    /// The context string a blob is bound to. [familyId] is empty for user-scoped blobs
    /// (the write queue), giving AAD `"offline:<userId>::queue"`.
    static func aad(_ userId: String, _ familyId: String, _ dataset: String) -> Data {
        Data("offline:\(userId):\(familyId):\(dataset)".utf8)
    }

    /// Whether a newer build framed [blob]: not damaged, so never offered for deletion
    /// (`OfflineQueue.discardUnreadable`).
    static func isNewer(_ blob: Data) -> Bool { (blob.first ?? 0) > VERSION }

    /// Seal [plaintext] under [key], bound to [aad]. Returns `version || nonce || ct`.
    static func seal(_ key: SymmetricKey, _ plaintext: Data, _ aad: Data) -> Data {
        // Fresh random 12-byte nonce per call (AES.GCM.Nonce() draws from the system CSPRNG).
        // Android reads the provider-minted nonce back off the Keystore cipher; here the raw
        // key is ours, so we mint the nonce ourselves — same freshness guarantee.
        let nonce = AES.GCM.Nonce()
        // CryptoKit only throws here on parameter errors that can't occur with a fixed-size
        // key + nonce — the [PinLock.seal] try! precedent.
        let sealed = try! AES.GCM.seal(plaintext, using: key, nonce: nonce, authenticating: aad)
        // ct = ciphertext||tag, matching javax.crypto AES/GCM doFinal (Android framing parity).
        return Data([VERSION]) + Data(nonce) + sealed.ciphertext + sealed.tag
    }

    /// Open a sealed blob; nil when the version byte is unknown, the AAD doesn't match, or
    /// the blob was tampered with (GCM auth failure). Never throws — like [PinLock.open],
    /// trial decryption is the only verification path.
    static func open(_ key: SymmetricKey, _ blob: Data, _ aad: Data) -> Data? {
        guard blob.count > 1 + IV_LEN, blob.first == VERSION else { return nil }
        let body = blob.dropFirst()
        let iv = body.prefix(IV_LEN)
        let ct = body.dropFirst(IV_LEN)
        guard ct.count >= GCM_TAG_BITS / 8 else { return nil }
        let ciphertext = ct.prefix(ct.count - GCM_TAG_BITS / 8)
        let tag = ct.suffix(GCM_TAG_BITS / 8)
        guard let nonce = try? AES.GCM.Nonce(data: iv),
              let box = try? AES.GCM.SealedBox(nonce: nonce, ciphertext: ciphertext, tag: tag) else {
            return nil
        }
        return try? AES.GCM.open(box, using: key, authenticating: aad)
    }
}
