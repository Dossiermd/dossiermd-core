import CryptoKit
import Foundation
import Security

/// The device-local key the offline vault is sealed under: a random
/// AES-256 key held in the **Keychain** (`kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`,
/// non-synced — never migrated to another device via backup) — mirroring [CgmCrypto].
///
/// Deliberately NOT user-auth-gated: background work (vault refresh, queue replay) must
/// seal/open unattended; the UI-level App-Lock/PIN still gates the screens. The ciphertext on
/// disk is useless without this device's Keychain entry — an OS backup or a copied file can
/// never be opened elsewhere, which is also why the vault dir is excluded from cloud backup.
///
/// Port of data/offline/VaultKey.kt (Android Keystore, StrongBox/TEE → iOS Keychain; the
/// Android key is non-exportable hardware-backed, the iOS key rides the platform's data
/// protection — the platform substitution).
/// What reading the stored vault key found. "Cannot open" is NOT "absent": only a key the Keychain
/// says does not exist may be created, or a transient read failure (a device not yet unlocked
/// since boot, interaction not allowed, a damaged item) would mint a new key over the one the
/// vault and the offline write queue are sealed under, orphaning both.
/// TWIN: Android data/offline/VaultKey.kt `VaultKeyRead`.
enum VaultKeyRead {
    case key(SymmetricKey)
    case absent
    case cannotOpen
}

enum VaultKey {
    private static let KEY_ALIAS = "mm-offline-vault"

    private static func keyQuery() -> [String: Any] {
        [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: KeychainStore.service,
            kSecAttrAccount as String: KEY_ALIAS,
        ]
    }

    /// The pure verdict on one Keychain read: a 32-byte item is the key, `errSecItemNotFound` is
    /// absent, and EVERYTHING else (any other status, an item of the wrong size) is cannot-open.
    static func keyRead(status: OSStatus, data: Data?) -> VaultKeyRead {
        if status == errSecItemNotFound { return .absent }
        guard status == errSecSuccess, let data, data.count == 32 else { return .cannotOpen }
        return .key(SymmetricKey(data: data))
    }

    static func read() -> VaultKeyRead {
        var query = keyQuery()
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        return keyRead(status: status, data: result as? Data)
    }

    /// The key for a read verdict: the stored key, a NEW key only when the store says there is
    /// none, and nil with nothing created and nothing overwritten when it could not be read.
    static func resolve(_ read: VaultKeyRead, create: () -> SymmetricKey?) -> SymmetricKey? {
        switch read {
        case .key(let key): return key
        case .absent: return create()
        case .cannotOpen: return nil
        }
    }

    /// Adds a new key. Called only when the Keychain said none exists; it never deletes or
    /// replaces an item (an add that collides fails, and the caller gets nil).
    private static func createKey() -> SymmetricKey? {
        var keyBytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, keyBytes.count, &keyBytes) == errSecSuccess else {
            return nil
        }
        var attrs = keyQuery()
        attrs[kSecValueData as String] = Data(keyBytes)
        // Explicit: headless sync/replay must use the key with no live biometric prompt.
        // Device-only + after-first-unlock; kSecAttrSynchronizable defaults to false (non-synced).
        attrs[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        guard SecItemAdd(attrs as CFDictionary, nil) == errSecSuccess else { return nil }
        let key = SymmetricKey(data: Data(keyBytes))
        keyBytes = [UInt8](repeating: 0, count: keyBytes.count)
        return key
    }

    /// The vault key, created on first use ONLY when the Keychain says none exists. Nil when the
    /// stored key cannot be read right now (the vault then doesn't seal or open, and the queue
    /// reports cannot-open) or when the Keychain refuses the add.
    static func get() -> SymmetricKey? {
        resolve(read(), create: createKey)
    }

    /// Destroy the key (logout / account close / duress wipe) — every vault blob on disk
    /// becomes permanently unreadable even before the files themselves are deleted.
    static func delete() {
        SecItemDelete(keyQuery() as CFDictionary)
    }
}
