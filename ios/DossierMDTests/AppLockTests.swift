import CryptoKit
import XCTest
@testable import DossierMD

/// The re-seal primitives the biometric lock uses while it is unlocked. Pure
/// CryptoKit: no Keychain item and no Face ID, so the key is injected through the DEBUG Cipher init.
///
/// The unlock's one Face ID releases the lock key, and TokenStore re-seals every rotated refresh
/// token under it. The authed cipher is a DECRYPT cipher carrying the blob's own IV, so sealing with
/// it would reuse a GCM nonce under the same key: a re-seal must draw a fresh nonce every time.
final class AppLockTests: XCTestCase {
    private let key = SymmetricKey(size: .bits256)
    private let token = Data("header.payload.signature".utf8)

    func testResealUsesAFreshNonceAndRoundTrips() throws {
        let source = try AppLock.reseal(key, Data("old.refresh.token".utf8))
        let authed = AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(source), key: key)
        let released = try XCTUnwrap(AppLock.releasedKey(authed))

        let resealed = try AppLock.reseal(released, token)

        let iv = try AppLock.ivOf(resealed)
        XCTAssertEqual(iv.count, 12)
        XCTAssertNotEqual(iv, try AppLock.ivOf(source), "the re-seal reused the blob's nonce")
        XCTAssertNotEqual(try AppLock.ivOf(try AppLock.reseal(released, token)), iv)
        XCTAssertEqual(try AppLock.open(key: key, resealed), token)
    }

    func testSealRefusesADecryptCipher() throws {
        let blob = try AppLock.reseal(key, token)
        let authed = AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(blob), key: key)
        XCTAssertThrowsError(try AppLock.seal(authed, token)) { error in
            guard case AppLock.AppLockError.notAuthenticated = error else { return XCTFail("\(error)") }
        }
        // An encrypt cipher still seals, and the blob opens through the unlock's decrypt path.
        let encrypt = AppLock.Cipher(mode: .encrypt, iv: Data(repeating: 7, count: 12), key: key)
        let sealed = try AppLock.seal(encrypt, token)
        let decrypt = AppLock.Cipher(mode: .decrypt, iv: try AppLock.ivOf(sealed), key: key)
        XCTAssertEqual(try AppLock.open(decrypt, sealed), token)
    }

    func testOpenWithKeyReadsTheIvFromTheBlob() throws {
        let encrypt = AppLock.Cipher(mode: .encrypt, iv: Data(repeating: 3, count: 12), key: key)
        let sealed = try AppLock.seal(encrypt, token)

        XCTAssertEqual(try AppLock.open(key: key, sealed), token)
        XCTAssertThrowsError(try AppLock.open(key: SymmetricKey(size: .bits256), sealed))
    }
}
