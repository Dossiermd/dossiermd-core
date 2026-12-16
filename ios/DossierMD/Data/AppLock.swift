import CryptoKit
import Foundation
import LocalAuthentication
import Security

/// Biometric app-lock crypto — Face ID / Touch ID unlock that is genuinely secure, not
/// just a screen over the data.
///
/// The session's long-lived **refresh token** is encrypted at rest under an AES-256-GCM
/// key held as a Keychain item gated on **`.biometryCurrentSet`** — so the key can only
/// be read after a successful biometric, and it is invalidated if the device's biometrics
/// are re-enrolled (the iOS analogue of Android's `setUserAuthenticationRequired(true)` +
/// `setInvalidatedByBiometricEnrollment(true)`), forcing a fresh password sign-in. No
/// plaintext token is ever written to storage while the lock is on.
///
/// This mirrors the server's own envelope model (a wrapping key gates a data secret),
/// just on-device. See [TokenStore] for how the in-memory plaintext is held for the live
/// process and wiped on lock.
///
/// Port of data/AppLock.kt. Platform substitutions (ios/PORTING.md):
/// - Android Keystore key → Keychain item with `SecAccessControl(.biometryCurrentSet)`
///   (`kSecAttrAccessibleWhenUnlockedThisDeviceOnly` — the key is only ever read in the
///   foreground unlock flow). There is no StrongBox tier on iOS; the Keychain item is
///   protected by the Secure Enclave-backed data protection classes.
/// - BiometricPrompt → `LAContext.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics)`;
///   the "Use password" negative button becomes the `localizedFallbackTitle`, surfaced to
///   the caller as `onError(ERROR_NEGATIVE_BUTTON, …)` so the Kotlin call sites port 1:1.
/// - The Keystore `Cipher` handed through the prompt → the [Cipher] seam below: created
///   unauthenticated (mode + IV), the key attached by [authenticate] after the biometric.
enum AppLock {
    private static let KEY_ALIAS = "mm_app_lock_v1"
    private static let GCM_TAG_BITS = 128
    private static let IV_LEN = 12

    /// Parity constant with androidx BiometricPrompt.ERROR_NEGATIVE_BUTTON — the code
    /// `onError` reports when the user taps the fallback ("Use password") button.
    static let ERROR_NEGATIVE_BUTTON = 13

    /// Whether this device can do biometric auth. Class-2/3 nuance doesn't exist on iOS —
    /// Face ID / Touch ID are always cryptographically bindable via the Keychain ACL.
    enum Capability {
        case AVAILABLE
        case NONE_ENROLLED
        case NO_HARDWARE
    }

    enum AppLockError: Error {
        /// The lock key is gone (Kotlin IllegalStateException "app-lock key missing").
        case keyMissing
        /// Biometrics were re-enrolled — the `.biometryCurrentSet` item is permanently
        /// inaccessible (Kotlin KeyPermanentlyInvalidatedException). Fall back to password.
        case keyInvalidated
        /// The cipher was used before [authenticate] attached the key.
        case notAuthenticated
    }

    static func capability() -> Capability {
        let context = LAContext()
        var error: NSError?
        if context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error) {
            return .AVAILABLE
        }
        switch (error as? LAError)?.code {
        case .biometryNotEnrolled:
            return .NONE_ENROLLED
        default:
            return .NO_HARDWARE
        }
    }

    static func isAvailable() -> Bool { capability() == .AVAILABLE }

    /// The stand-in for the Android Keystore `Cipher` handed through BiometricPrompt:
    /// carries the mode + IV from creation; [authenticate] attaches the (biometric-gated)
    /// key on success, after which [seal]/[open] can run exactly one crypto op's worth.
    final class Cipher {
        enum Mode {
            case encrypt
            case decrypt
        }

        let mode: Mode
        /// Random at encrypt-time (Android reads it back off the Keystore cipher); the
        /// blob's own IV at decrypt-time.
        let iv: Data
        fileprivate var key: SymmetricKey?

        fileprivate init(mode: Mode, iv: Data) {
            self.mode = mode
            self.iv = iv
        }

        #if DEBUG
        /// Tests only: a cipher as [authenticate] hands it back, key attached. There is no Face ID
        /// in a test run, and the real init is fileprivate so that only a biometric attaches a key.
        init(mode: Mode, iv: Data, key: SymmetricKey) {
            self.mode = mode
            self.iv = iv
            self.key = key
        }
        #endif
    }

    // --- Keychain key lifecycle ---

    private static func keyQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: KeychainStore.service,
            kSecAttrAccount as String: KEY_ALIAS,
        ]
    }

    static func keyExists() -> Bool {
        // kSecUseAuthenticationUIFail: probe without triggering the biometric sheet —
        // errSecInteractionNotAllowed means "present but auth-gated", i.e. it exists.
        var query = keyQuery()
        query[kSecUseAuthenticationUI as String] = kSecUseAuthenticationUIFail
        let status = SecItemCopyMatching(query as CFDictionary, nil)
        return status == errSecSuccess || status == errSecInteractionNotAllowed
    }

    // TWIN: Android keyExistsChecked. Probe the ACL without reading or creating a key.
    static func keyExistsChecked() throws -> Bool {
        var query = keyQuery()
        query[kSecUseAuthenticationUI as String] = kSecUseAuthenticationUIFail
        let status = SecItemCopyMatching(query as CFDictionary, nil)
        if status == errSecSuccess || status == errSecInteractionNotAllowed { return true }
        if status == errSecItemNotFound { return false }
        throw CredentialStorageError()
    }

    @discardableResult
    private static func createKey() -> Bool {
        deleteKey()
        var acError: Unmanaged<CFError>?
        guard let access = SecAccessControlCreateWithFlags(
            kCFAllocatorDefault,
            kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
            .biometryCurrentSet, // invalidated on biometric re-enrolment — the intended property
            &acError
        ) else { return false }
        var keyBytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, keyBytes.count, &keyBytes) == errSecSuccess else {
            return false
        }
        var attrs = keyQuery()
        attrs[kSecValueData as String] = Data(keyBytes)
        attrs[kSecAttrAccessControl as String] = access
        let status = SecItemAdd(attrs as CFDictionary, nil)
        keyBytes = [UInt8](repeating: 0, count: keyBytes.count) // wipe the local copy
        return status == errSecSuccess
    }

    static func deleteKey() {
        SecItemDelete(keyQuery() as CFDictionary)
    }

    /// Read the key with an already-evaluated LAContext (no second prompt). A
    /// `.biometryCurrentSet` item that biometric re-enrolment invalidated reads as
    /// not-found — surfaced as [AppLockError.keyInvalidated].
    private static func readKey(context: LAContext) throws -> SymmetricKey {
        var query = keyQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        query[kSecUseAuthenticationContext as String] = context
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        switch status {
        case errSecSuccess:
            guard let data = result as? Data else { throw AppLockError.keyMissing }
            return SymmetricKey(data: data)
        case errSecItemNotFound:
            throw AppLockError.keyInvalidated
        default:
            throw AppLockError.keyMissing
        }
    }

    /// A cipher ready to ENCRYPT (creates the key if needed). Pass to [authenticate];
    /// the IV is generated here and rides the sealed blob (Android reads it back from
    /// the authed Keystore cipher).
    static func encryptCipher() -> Cipher {
        if !keyExists() { createKey() }
        var iv = [UInt8](repeating: 0, count: IV_LEN)
        _ = SecRandomCopyBytes(kSecRandomDefault, iv.count, &iv)
        return Cipher(mode: .encrypt, iv: Data(iv))
    }

    /// A cipher ready to DECRYPT the blob with [iv]. Throws [AppLockError.keyMissing]
    /// if the key is gone (caller must re-auth via password) — the invalidated-by-
    /// re-enrolment case surfaces from [authenticate] as [AppLockError.keyInvalidated].
    static func decryptCipher(iv: Data) throws -> Cipher {
        guard keyExists() else { throw AppLockError.keyMissing }
        return Cipher(mode: .decrypt, iv: iv)
    }

    static func isKeyInvalidated(_ e: Error) -> Bool {
        if case AppLockError.keyInvalidated = e { return true }
        return false
    }

    // --- Blob (IV + ciphertext) encoding for storage ---

    /// Encode the authed encrypt-cipher's IV with its ciphertext into one "iv:ct" string.
    /// Base64 (no line wraps) never emits ':', so it's a safe delimiter.
    ///
    /// ENCRYPT ciphers only. An authed decrypt cipher carries the blob's own IV, and sealing with it
    /// would reuse a GCM nonce under the same key; a re-seal while unlocked goes through [reseal].
    static func seal(_ cipher: Cipher, _ plaintext: Data) throws -> String {
        guard cipher.mode == .encrypt, let key = cipher.key else { throw AppLockError.notAuthenticated }
        let sealed = try AES.GCM.seal(plaintext, using: key, nonce: AES.GCM.Nonce(data: cipher.iv))
        // ct = ciphertext||tag — matches javax.crypto AES/GCM doFinal output.
        let ct = sealed.ciphertext + sealed.tag
        return cipher.iv.base64EncodedString() + ":" + ct.base64EncodedString()
    }

    private static func parts(_ blob: String) throws -> (String, String) {
        let p = blob.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).map(String.init)
        guard p.count == 2, !p[0].isEmpty, !p[1].isEmpty else {
            throw AppLockError.notAuthenticated
        }
        return (p[0], p[1])
    }

    static func ivOf(_ blob: String) throws -> Data {
        let (ivPart, _) = try parts(blob)
        guard let iv = Data(base64Encoded: ivPart) else { throw AppLockError.notAuthenticated }
        return iv
    }

    /// Decrypt with an already-authenticated decrypt cipher.
    static func open(_ cipher: Cipher, _ blob: String) throws -> Data {
        guard let key = cipher.key else { throw AppLockError.notAuthenticated }
        return try openBox(key, cipher.iv, blob)
    }

    /// Decrypt with a key already released by an unlock ([releasedKey]); the IV is the blob's own.
    static func open(key: SymmetricKey, _ blob: String) throws -> Data {
        try openBox(key, ivOf(blob), blob)
    }

    private static func openBox(_ key: SymmetricKey, _ iv: Data, _ blob: String) throws -> Data {
        let (_, ctPart) = try parts(blob)
        guard let ct = Data(base64Encoded: ctPart), ct.count >= GCM_TAG_BITS / 8 else {
            throw AppLockError.notAuthenticated
        }
        let ciphertext = ct.prefix(ct.count - GCM_TAG_BITS / 8)
        let tag = ct.suffix(GCM_TAG_BITS / 8)
        let box = try AES.GCM.SealedBox(nonce: AES.GCM.Nonce(data: iv), ciphertext: ciphertext, tag: tag)
        return try AES.GCM.open(box, using: key)
    }

    // --- Re-seal while unlocked ---
    //
    // A refresh JWT carries its own 30-day `exp`, and with the lock on the sealed token is the only
    // one at rest, so it must be re-sealed at every rotation or the unlock 30 days on is refused and
    // wipes the vault and the queue. The unlock's one Face ID / Touch ID already read the key out of
    // the Keychain, so the re-seal needs no second prompt. Twin: Android `AppLock.resealV2` (Android
    // wraps a data key under the Keystore key instead, because its key never leaves the Keystore).

    /// The key the unlock's one biometric released into [authed] (nil before [authenticate]).
    /// TokenStore holds it for that unlocked session only.
    static func releasedKey(_ authed: Cipher) -> SymmetricKey? { authed.key }

    /// Seal [plaintext] under [key] with a FRESH random nonce, in the same "iv:ct" format as [seal].
    static func reseal(_ key: SymmetricKey, _ plaintext: Data) throws -> String {
        let sealed = try AES.GCM.seal(plaintext, using: key) // CryptoKit draws a random 12-byte nonce
        let iv = sealed.nonce.withUnsafeBytes { Data($0) }
        let ct = sealed.ciphertext + sealed.tag
        return iv.base64EncodedString() + ":" + ct.base64EncodedString()
    }

    // --- Biometric prompt ---

    /// Show the system Face ID / Touch ID prompt bound to [cipher]. On success the *authed*
    /// cipher (key attached, usable for one crypto op) comes back via [onSuccess]. [onError]
    /// fires for terminal outcomes — incl. the "Use password" fallback button, reported with
    /// code [ERROR_NEGATIVE_BUTTON] — and for an invalidated/missing key. [onFailed] mirrors
    /// the Android non-terminal bad-read callback; iOS handles per-scan retries inside the
    /// system sheet, so it is kept for signature parity but never fires.
    static func authenticate(
        cipher: Cipher,
        title: String,
        subtitle: String,
        negativeText: String,
        onSuccess: @escaping (Cipher) -> Void,
        onError: @escaping (Int, String) -> Void,
        onFailed: @escaping () -> Void
    ) {
        _ = onFailed // see doc note above
        let context = LAContext()
        context.localizedFallbackTitle = negativeText
        let reason = subtitle.isEmpty ? title : subtitle
        context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: reason) { ok, error in
            DispatchQueue.main.async {
                if ok {
                    do {
                        cipher.key = try readKey(context: context)
                        onSuccess(cipher)
                    } catch AppLockError.keyInvalidated {
                        onError(-2, "Biometric enrolment changed")
                    } catch {
                        onError(-1, "No secure cipher")
                    }
                    return
                }
                if let laError = error as? LAError {
                    switch laError.code {
                    case .userFallback:
                        onError(ERROR_NEGATIVE_BUTTON, negativeText)
                    default:
                        onError(laError.code.rawValue, laError.localizedDescription)
                    }
                } else {
                    onError(-1, error?.localizedDescription ?? "Authentication failed")
                }
            }
        }
    }
}
