import CryptoKit
import Foundation

/// PIN app-lock with a **duress PIN** that opens an empty / logged-out decoy state.
///
/// Unlike [AppLock] (biometric, hardware-gated key), this derives an AES-256-GCM key from a
/// *typed PIN* via PBKDF2-HMAC-SHA256. A typed secret is what makes a duress mode possible at
/// all — a fingerprint can't encode "which" of two secrets was given, and a coercer can hold a
/// finger to a sensor. So PIN-lock mode is deliberately PIN-only (no biometric shortcut).
///
/// ### Threat model / indistinguishability
/// - **No "duress configured" flag is ever stored.** Two sealed blobs always exist at rest — the
///   real one and a duress one. When the user sets NO duress PIN, the duress blob is sealed under
///   a random, unrecoverable PIN ([sealFillerDuress]), so the at-rest artifact set is *identical*
///   whether or not duress is armed. A forensic examiner can't tell duress is configured.
/// - **Verification is trial decryption only** (the GCM auth tag), never a stored hash of either
///   PIN — so there is no verifier to compare against. Real PIN → the real payload (the refresh
///   token); duress PIN → the fixed sentinel; anything else → WRONG. Real is checked first.
/// - **Duress never touches the real secret.** The real refresh token stays sealed and intact when
///   duress fires, so the real PIN still recovers the account later (relaunch → PIN screen).
///
/// Pure Foundation + CryptoKit (no platform key stores) — the algorithm is **byte-for-byte** the
/// Kotlin one (PBKDF2-HMAC-SHA256, 210k iterations, AES-256-GCM, unpadded Base64 "salt:iv:ct"
/// blobs), so blobs sealed on Android open on iOS and vice versa, and the whole security core is
/// exercised in `PinLockTests` without a device.
enum PinLock {
    // OWASP-2023 floor for PBKDF2-HMAC-SHA256. It's a one-off cost per unlock (~100-300ms on a
    // phone) that also slows brute force against the at-rest blob.
    private static let ITERATIONS = 210_000
    private static let KEY_BITS = 256
    private static let GCM_TAG_BITS = 128
    private static let SALT_LEN = 16
    private static let IV_LEN = 12
    // Fixed marker sealed under the duress PIN; decrypting it back proves "this is the duress PIN".
    private static let DURESS_SENTINEL = Data("dm.duress.sentinel.v1".utf8)

    /// Which of the two configured PINs a typed PIN matched (or neither).
    enum Result {
        case REAL
        case DURESS
        case WRONG
    }

    // SystemRandomNumberGenerator is documented cryptographically secure on Apple
    // platforms — the SecureRandom parity for salts/IVs/filler PINs.
    private static func randomBytes(_ count: Int) -> Data {
        Data((0 ..< count).map { _ in UInt8.random(in: .min ... .max) })
    }

    private static func deriveKey(_ pin: String, _ salt: Data) -> SymmetricKey {
        // JCA's PBKDF2WithHmacSHA256 encodes the char[] password as UTF-8 — Data(pin.utf8) matches.
        SymmetricKey(data: pbkdf2HmacSha256(password: Data(pin.utf8), salt: salt,
                                            iterations: ITERATIONS, keyLength: KEY_BITS / 8))
    }

    /// PBKDF2-HMAC-SHA256 (RFC 8018) over CryptoKit's HMAC — CryptoKit has no PBKDF2 of its
    /// own and CommonCrypto is off-limits by the porting rules. One 32-byte block covers the
    /// 256-bit key, so the loop is a single block computation.
    private static func pbkdf2HmacSha256(password: Data, salt: Data, iterations: Int, keyLength: Int) -> Data {
        let key = SymmetricKey(data: password)
        var derived = Data()
        var blockIndex: UInt32 = 1
        while derived.count < keyLength {
            var block = Data(salt)
            withUnsafeBytes(of: blockIndex.bigEndian) { block.append(contentsOf: $0) }
            var u = [UInt8](HMAC<SHA256>.authenticationCode(for: block, using: key))
            var t = u
            for _ in 1 ..< iterations {
                u = [UInt8](HMAC<SHA256>.authenticationCode(for: u, using: key))
                for i in 0 ..< t.count { t[i] ^= u[i] }
            }
            derived.append(contentsOf: t)
            blockIndex += 1
        }
        return derived.prefix(keyLength)
    }

    /// Seal [plaintext] under a key derived from [pin]. Self-contained: "b64(salt):b64(iv):b64(ct)"
    /// (each blob carries its own random salt + IV, so no separate salt storage is needed).
    static func seal(_ pin: String, _ plaintext: Data) -> String {
        let salt = randomBytes(SALT_LEN)
        let iv = randomBytes(IV_LEN)
        // AES-256-GCM with a 128-bit tag; ct = ciphertext||tag, matching javax.crypto's doFinal.
        let sealed = try! AES.GCM.seal(plaintext, using: deriveKey(pin, salt),
                                       nonce: AES.GCM.Nonce(data: iv))
        let ct = sealed.ciphertext + sealed.tag
        return "\(b64(salt)):\(b64(iv)):\(b64(ct))"
    }

    /// Trial-decrypt [blob] with [pin]; nil if the PIN is wrong (GCM auth fails) or the blob is
    /// malformed. This is the ONLY verification path — there is no stored PIN hash.
    static func open(_ pin: String, _ blob: String) -> Data? {
        let p = blob.split(separator: ":", omittingEmptySubsequences: false).map(String.init)
        guard p.count == 3,
              let salt = b64d(p[0]),
              let iv = b64d(p[1]), iv.count == IV_LEN,
              let ct = b64d(p[2]),
              ct.count >= GCM_TAG_BITS / 8 else { return nil }
        let ciphertext = ct.prefix(ct.count - GCM_TAG_BITS / 8)
        let tag = ct.suffix(GCM_TAG_BITS / 8)
        guard let nonce = try? AES.GCM.Nonce(data: iv),
              let box = try? AES.GCM.SealedBox(nonce: nonce, ciphertext: ciphertext, tag: tag) else {
            return nil
        }
        return try? AES.GCM.open(box, using: deriveKey(pin, salt))
    }

    /// Seal the duress sentinel under [pin] (the user's chosen duress PIN).
    static func sealDuress(_ pin: String) -> String {
        seal(pin, DURESS_SENTINEL)
    }

    /// A filler duress blob for when NO duress PIN is set — sealed under a random 24-byte PIN
    /// nobody can type, so it can never open, yet the at-rest artifact is indistinguishable from a
    /// real duress blob.
    static func sealFillerDuress() -> String {
        sealDuress(b64(randomBytes(24)))
    }

    /// Classify a typed [pin] against the real + duress sealed blobs. Returns REAL + the decrypted
    /// real payload (the refresh token bytes), DURESS (open the decoy), or WRONG. **Real is checked
    /// first** so a PIN that (astronomically improbably) opened both still logs the user in for real.
    static func classify(_ pin: String, _ realBlob: String, _ duressBlob: String) -> (Result, Data?) {
        if let real = open(pin, realBlob) {
            return (.REAL, real)
        }
        if let sentinel = open(pin, duressBlob), sentinel == DURESS_SENTINEL {
            return (.DURESS, nil)
        }
        return (.WRONG, nil)
    }

    // Base64 WITHOUT padding on encode (java.util.Base64 withoutPadding parity); decode is
    // padding-tolerant (Java's decoder accepts unpadded input, Swift's does not — re-pad first).
    private static func b64(_ b: Data) -> String {
        b.base64EncodedString().replacingOccurrences(of: "=", with: "")
    }

    private static func b64d(_ s: String) -> Data? {
        let padded = s.padding(toLength: ((s.count + 3) / 4) * 4, withPad: "=", startingAt: 0)
        return Data(base64Encoded: padded)
    }
}
