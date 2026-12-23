import XCTest
@testable import DossierMD

/// Security-core tests for the PIN app-lock + duress.
/// PinLock is pure crypto (PBKDF2 + AES-GCM), so the whole classification path — the
/// part that must never be wrong — is exercised here without a device. Twin of
/// android PinLockTest.kt; the algorithm (and these behaviours) must match exactly.
final class PinLockTests: XCTestCase {
    private let realRefresh = Data("header.payload.signature".utf8)

    func testRealPinRoundTrips() throws {
        let blob = try PinLock.seal("1234", realRefresh)
        XCTAssertEqual(realRefresh, PinLock.open("1234", blob))
    }

    /// Sealed outside the app (Python hashlib and cryptography): PBKDF2-HMAC-SHA256, 210,000 rounds.
    func testABlobSealedElsewhereOpens() throws {
        let blob = "AAECAwQFBgcICQoLDA0ODw:ZGVmZ2hpamtsbW5v:XQ3eThT3pTVnxaTdrVahpJhPqcw8rpoddaWsNDg"
        XCTAssertEqual(Data("refresh-token".utf8), PinLock.open("482913", blob))
        XCTAssertNil(PinLock.open("482914", blob))
    }

    func testWrongPinReturnsNil() throws {
        let blob = try PinLock.seal("1234", realRefresh)
        XCTAssertNil(PinLock.open("0000", blob))
        XCTAssertNil(PinLock.open("12345", blob))
        XCTAssertNil(PinLock.open("", blob))
    }

    func testClassifyDistinguishesRealDuressAndWrong() throws {
        let realBlob = try PinLock.seal("2468", realRefresh)
        let duressBlob = PinLock.sealDuress("1379")

        let (real, payload) = PinLock.classify("2468", realBlob, duressBlob)
        XCTAssertEqual(PinLock.Result.REAL, real)
        XCTAssertEqual(realRefresh, payload)

        let (duress, dpayload) = PinLock.classify("1379", realBlob, duressBlob)
        XCTAssertEqual(PinLock.Result.DURESS, duress)
        XCTAssertNil(dpayload) // the decoy path never yields the real secret

        let (wrong, _) = PinLock.classify("0000", realBlob, duressBlob)
        XCTAssertEqual(PinLock.Result.WRONG, wrong)
    }

    func testFillerDuressNeverMatchesAnyRealisticPin() throws {
        // When no duress PIN is set we still store a filler blob so the artifact set is
        // identical. No user-typable PIN may ever classify as DURESS against it.
        let realBlob = try PinLock.seal("2468", realRefresh)
        let filler = PinLock.sealFillerDuress()
        for pin in ["2468", "0000", "1234", "9999", "000000", "picket-fence"] {
            let (result, _) = PinLock.classify(pin, realBlob, filler)
            XCTAssertNotEqual(PinLock.Result.DURESS, result, "PIN \(pin) must not open the filler duress blob")
        }
        // The real PIN still wins.
        XCTAssertEqual(PinLock.Result.REAL, PinLock.classify("2468", realBlob, filler).0)
    }

    func testSealsAreSaltedSoIdenticalInputsDiffer() throws {
        // Random salt+IV per seal → two seals of the same PIN+plaintext are different
        // ciphertext (no equality oracle), yet both still open.
        let a = try PinLock.seal("1234", realRefresh)
        let b = try PinLock.seal("1234", realRefresh)
        XCTAssertNotEqual(a, b)
        XCTAssertEqual(realRefresh, PinLock.open("1234", a))
        XCTAssertEqual(realRefresh, PinLock.open("1234", b))
    }

    func testMalformedBlobOpensToNilNotCrash() {
        XCTAssertNil(PinLock.open("1234", "garbage"))
        XCTAssertNil(PinLock.open("1234", "a:b"))
        XCTAssertNil(PinLock.open("1234", "a:b:c"))
        XCTAssertEqual(PinLock.Result.WRONG, PinLock.classify("1234", "nonsense", "also:bad:blob").0)
    }
}
