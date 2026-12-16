import CryptoKit
import Foundation
import Security

/// At-rest encryption for the on-device LibreView credentials.
///
/// The whole point of the on-device CGM path is that the LibreView password never touches our
/// server. To make "never leaves the device" also mean "not readable off the device", the
/// `{email, password}` blob is sealed under an AES-256-GCM key held in the Keychain
/// (device-only, non-exportable off this device's data protection) — mirroring [AppLock].
///
/// Unlike [AppLock] (whose key is gated on a live biometric), this key is **not**
/// user-auth-gated, because the periodic background sync must decrypt the credentials
/// *unattended* — the same trade-off as Android's non-user-auth Keystore key. It uses
/// `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`: readable by a background refresh
/// task after first unlock, never migrated to another device via backup.
///
/// Port of data/CgmCredentialStore.kt.
enum CgmCrypto {
    private static let KEY_ALIAS = "mm_cgm_key_v1"
    private static let GCM_TAG_BITS = 128
    private static let IV_LEN = 12

    private static func keyQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: KeychainStore.service,
            kSecAttrAccount as String: KEY_ALIAS,
        ]
    }

    private static func existingKey() -> SymmetricKey? {
        var query = keyQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return nil }
        return SymmetricKey(data: data)
    }

    private static func createKey() -> SymmetricKey? {
        deleteKey()
        var keyBytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, keyBytes.count, &keyBytes) == errSecSuccess else {
            return nil
        }
        var attrs = keyQuery()
        attrs[kSecValueData as String] = Data(keyBytes)
        // Deliberately NOT biometry-gated: the headless CGM sync must decrypt without a
        // live prompt (see type doc). Still device-only + after-first-unlock.
        attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        guard SecItemAdd(attrs as CFDictionary, nil) == errSecSuccess else { return nil }
        let key = SymmetricKey(data: Data(keyBytes))
        keyBytes = [UInt8](repeating: 0, count: keyBytes.count)
        return key
    }

    static func deleteKey() {
        SecItemDelete(keyQuery() as CFDictionary)
    }

    /// Seal [plaintext] into one "iv:ciphertext" string (Base64 never emits ':').
    /// Returns nil when the Keychain key can't be created/read (Kotlin's variant
    /// threw a runtime exception here; nil keeps the call sites explicit).
    static func seal(_ plaintext: Data) -> String? {
        guard let key = existingKey() ?? createKey() else { return nil }
        var iv = [UInt8](repeating: 0, count: IV_LEN)
        guard SecRandomCopyBytes(kSecRandomDefault, iv.count, &iv) == errSecSuccess else { return nil }
        guard let sealed = try? AES.GCM.seal(plaintext, using: key, nonce: AES.GCM.Nonce(data: Data(iv))) else {
            return nil
        }
        // ct = ciphertext||tag — matches javax.crypto AES/GCM doFinal output.
        let ct = sealed.ciphertext + sealed.tag
        return Data(iv).base64EncodedString() + ":" + ct.base64EncodedString()
    }

    /// Reverse [seal]; returns nil if the key is gone or the blob is malformed.
    static func open(_ blob: String) -> Data? {
        guard let key = existingKey() else { return nil }
        let parts = blob.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard parts.count == 2, !parts[0].isEmpty, !parts[1].isEmpty,
              let iv = Data(base64Encoded: parts[0]),
              let ct = Data(base64Encoded: parts[1]),
              ct.count >= GCM_TAG_BITS / 8 else { return nil }
        let ciphertext = ct.prefix(ct.count - GCM_TAG_BITS / 8)
        let tag = ct.suffix(GCM_TAG_BITS / 8)
        guard let nonce = try? AES.GCM.Nonce(data: iv),
              let box = try? AES.GCM.SealedBox(nonce: nonce, ciphertext: ciphertext, tag: tag) else {
            return nil
        }
        return try? AES.GCM.open(box, using: key)
    }
}

/// The LibreView credentials held on-device (never sent to this server).
struct CgmCredentials {
    let email: String
    let password: String
}

/// Seals/opens [CgmCredentials] as a JSON blob under [CgmCrypto]. The sealed string is what
/// [TokenStore] persists; only this device's Keychain key can reopen it.
final class CgmCredentialStore {
    init() {}

    func seal(_ creds: CgmCredentials) -> String? {
        let json: [String: String] = ["email": creds.email, "password": creds.password]
        guard let bytes = try? JSONSerialization.data(withJSONObject: json) else { return nil }
        return CgmCrypto.seal(bytes)
    }

    func open(_ blob: String) -> CgmCredentials? {
        guard let bytes = CgmCrypto.open(blob),
              let json = try? JSONSerialization.jsonObject(with: bytes) as? [String: Any],
              let email = json["email"] as? String,
              let password = json["password"] as? String else { return nil }
        return CgmCredentials(email: email, password: password)
    }

    func clear() {
        CgmCrypto.deleteKey()
    }
}
