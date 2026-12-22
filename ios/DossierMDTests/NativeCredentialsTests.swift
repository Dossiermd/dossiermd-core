import Foundation
import XCTest
@testable import DossierMD

// TWIN: android data/NativeCredentialsTest.kt. No storage or network involved.
final class NativeCredentialsTests: XCTestCase {
    private let base = NativeRefreshFixtures.BASE

    func testWholeItemByteLimitAppliesBeforeCanonicalAndUnlockedParsing() throws {
        let record = try NativeRefreshFixtures.record().encode(includeAccess: true)
        let stored = NativeRefreshFixtures.storedJson(mode: "pin", payload: "x")
        for bytes in [NativeRefreshFixtures.ITEM_LIMIT, NativeRefreshFixtures.ITEM_LIMIT + 1] {
            let recordItem = NativeRefreshFixtures.paddedItem(record, bytes: bytes)
            let storedItem = NativeRefreshFixtures.paddedItem(stored, bytes: bytes)
            if bytes == NativeRefreshFixtures.ITEM_LIMIT {
                XCTAssertTrue(try CredentialRecord.decode(recordItem, apiBase: base).refresh_token == NativeRefreshFixtures.R0)
                XCTAssertTrue(try CredentialRecord.decodeUnlocked(recordItem, apiBase: base).refresh_token == NativeRefreshFixtures.R0)
                XCTAssertTrue(try StoredCredentials.decode(storedItem).payload == "x")
            } else {
                assertUnavailable { _ = try CredentialRecord.decode(recordItem, apiBase: self.base) }
                assertUnavailable { _ = try CredentialRecord.decodeUnlocked(recordItem, apiBase: self.base) }
                assertUnavailable { _ = try StoredCredentials.decode(storedItem) }
            }
        }
        // Same character count, different UTF-8 size: padding is in an ignored JSON string.
        let prefix = String(record.dropLast()) + ",\"padding\":\""
        let atLimit = prefix + String(repeating: "é", count: (NativeRefreshFixtures.ITEM_LIMIT - prefix.utf8.count - 2) / 2) + "\"}"
        let exact = atLimit + String(repeating: " ", count: NativeRefreshFixtures.ITEM_LIMIT - atLimit.utf8.count)
        XCTAssertNoThrow(try CredentialRecord.decode(exact, apiBase: base))
        assertUnavailable { _ = try CredentialRecord.decode(exact + " ", apiBase: self.base) }

        let overhead = NativeRefreshFixtures.storedJson(mode: "pin", payload: "", seal: "").utf8.count
        let combined = StoredCredentials(mode: "pin", payload: String(repeating: "x", count: NativeRefreshFixtures.FIELD_LIMIT),
                                         duress_seal: String(repeating: "x", count: NativeRefreshFixtures.ITEM_LIMIT - NativeRefreshFixtures.FIELD_LIMIT - overhead))
        XCTAssertEqual(try combined.encode().utf8.count, NativeRefreshFixtures.ITEM_LIMIT)
        var oversized = combined
        oversized.duress_seal = try XCTUnwrap(combined.duress_seal) + "x"
        assertUnavailable { _ = try oversized.encode() }
    }

    func testNestedPayloadAndEverySealHaveUtf8ByteLimitsOnReadAndWrite() throws {
        for mode in ["none", "pin", "biometric"] {
            for field in ["payload", "duress_seal"] {
                for text in [
                    String(repeating: "x", count: NativeRefreshFixtures.FIELD_LIMIT), String(repeating: "é", count: NativeRefreshFixtures.FIELD_LIMIT / 2),
                    String(repeating: "€", count: NativeRefreshFixtures.FIELD_LIMIT / 3) + "xx", String(repeating: "🙂", count: NativeRefreshFixtures.FIELD_LIMIT / 4)
                ] {
                    let valid = StoredCredentials(mode: mode, payload: field == "payload" ? text : "x",
                                                  duress_seal: field == "duress_seal" ? text : "x")
                    let json = NativeRefreshFixtures.storedJson(mode: mode, payload: valid.payload, seal: try XCTUnwrap(valid.duress_seal))
                    XCTAssertFalse(try StoredCredentials.decode(json).encode().isEmpty)
                    XCTAssertFalse(try valid.encode().isEmpty)
                    var oversized = valid
                    if field == "payload" { oversized.payload = text + "x" }
                    else { oversized.duress_seal = text + "x" }
                    let nested = NativeRefreshFixtures.storedJson(mode: mode, payload: oversized.payload, seal: try XCTUnwrap(oversized.duress_seal))
                    XCTAssertLessThan(nested.utf8.count, NativeRefreshFixtures.ITEM_LIMIT)
                    assertUnavailable { _ = try StoredCredentials.decode(nested) }
                    assertUnavailable { _ = try oversized.encode() }
                    // Rejection leaves the original value usable, with no storage/session side effects.
                    XCTAssertTrue(try StoredCredentials.decode(json).payload == valid.payload)
                }
            }
        }
    }

    func testTokenTypeDefaultsOnlyWhenMissingOrNull() throws {
        let defaults: [String?] = [nil, "null", "\"bearer\""]
        for value in defaults {
            let data = NativeRefreshFixtures.tokenTypeJson(value)
            XCTAssertNil(try JSONDecoder().decode(TokenPair.self, from: data).sessionMetadata())
            XCTAssertNil(try JSONDecoder().decode(LoginResult.self, from: data).tokenPair().sessionMetadata())
        }
        for value in NativeRefreshFixtures.MALFORMED_TOKEN_TYPES {
            let data = NativeRefreshFixtures.tokenTypeJson(value)
            // Do not capture parser diagnostics, which could include credential values.
            XCTAssertTrue(rejects { _ = try JSONDecoder().decode(TokenPair.self, from: data).sessionMetadata() })
            XCTAssertTrue(rejects { _ = try JSONDecoder().decode(LoginResult.self, from: data).tokenPair().sessionMetadata() })
        }
    }

    private func rejects(_ operation: () throws -> Void) -> Bool {
        do { try operation(); return false }
        catch { return true }
    }

    private func assertUnavailable(_ operation: () throws -> Void, file: StaticString = #filePath, line: UInt = #line) {
        do {
            try operation()
            XCTFail("oversized credentials accepted", file: file, line: line)
        } catch {
            XCTAssertTrue(error is CredentialStorageError, file: file, line: line)
            XCTAssertTrue(error.localizedDescription == "Credentials unavailable", file: file, line: line)
        }
    }

    func testOpaqueAndPendingRoundTripWithoutAccessInLockMode() throws {
        let record = try NativeRefreshFixtures.record(pendingRequestId: NativeRefreshFixtures.RID)
        let encoded = try record.encode(includeAccess: false)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(encoded.utf8)) as? [String: Any])
        XCTAssertNil(json["access_token"])
        let decoded = try CredentialRecord.decode(encoded, apiBase: base)
        XCTAssertTrue(decoded.refresh_token == NativeRefreshFixtures.R0)
        XCTAssertTrue(decoded.pending_request_id == NativeRefreshFixtures.RID)
        XCTAssertEqual(decoded.refresh_generation, 7)
        XCTAssertNil(decoded.access_token)
        XCTAssertNil(try NativeRefreshFixtures.legacyPair().sessionMetadata())
        let unlocked = try CredentialRecord.decode(record.encode(includeAccess: true), apiBase: base)
        XCTAssertTrue(unlocked.access_token == "fixture-access-0")
        XCTAssertEqual(unlocked.session_id, NativeRefreshFixtures.SID)
        XCTAssertEqual(unlocked.session_expires_at, NativeRefreshFixtures.ABSOLUTE)
        XCTAssertEqual(unlocked.idle_expires_at, NativeRefreshFixtures.IDLE)
        XCTAssertFalse(unlocked.refresh_superseded)
    }

    func testMissingNativeMetadataIsNotLegacy() {
        var pair = NativeRefreshFixtures.pair()
        pair.idle_expires_at = nil
        XCTAssertThrowsError(try pair.sessionMetadata())
    }

    func testInvalidNativePair() throws {
        let pair = NativeRefreshFixtures.pair()
        let cases: [(String, (inout TokenPair) -> Void)] = [
            ("empty access", { $0.access_token = "" }),
            ("empty refresh", { $0.refresh_token = " " }),
            ("partial metadata", { $0.session_id = nil }),
            ("negative generation", { $0.refresh_generation = -1 }),
            ("invalid UUID", { $0.session_id = "1-1-1-1-1" }),
            ("UUID trailing control", { $0.session_id = NativeRefreshFixtures.SID + "\n" }),
            ("invalid date", { $0.idle_expires_at = "2026-02-30T12:00:00Z" }),
            ("date without zone", { $0.session_expires_at = "2027-01-16T12:00:00" }),
            ("date trailing control", { $0.session_expires_at = NativeRefreshFixtures.ABSOLUTE + "\n" }),
            ("invalid clock", { $0.session_expires_at = "2027-01-16T24:00:00Z" }),
            ("invalid zone", { $0.session_expires_at = "2027-01-16T12:00:00+18:01" }),
            ("browser transport", { $0.transport = "browser" }),
            ("wrong token type", { $0.token_type = "cookie" })
        ]
        for (name, mutate) in cases {
            var invalid = pair
            mutate(&invalid)
            XCTAssertThrowsError(try invalid.sessionMetadata(), name)
            let data = try JSONEncoder().encode(invalid)
            XCTAssertThrowsError(try JSONDecoder().decode(LoginResult.self, from: data).tokenPair().sessionMetadata(), name)
        }
    }

    func testGenerationJsonMustBeAnInt64() throws {
        for number in ["7.5", "-0.5", "9223372036854775808", "true", "\"7\""] {
            let data = NativeRefreshFixtures.pairJson(generation: number)
            XCTAssertThrowsError(try JSONDecoder().decode(TokenPair.self, from: data).sessionMetadata())
            XCTAssertThrowsError(try JSONDecoder().decode(LoginResult.self, from: data).tokenPair().sessionMetadata())
        }
        let pair = try JSONDecoder().decode(TokenPair.self, from: NativeRefreshFixtures.pairJson(generation: "1099511627776"))
        XCTAssertEqual(try pair.sessionMetadata()?.refresh_generation, 1_099_511_627_776)
        let large = try CredentialRecord.fromPair(pair, apiBase: base)
        XCTAssertEqual(try CredentialRecord.decode(large.encode(includeAccess: false), apiBase: base).refresh_generation, 1_099_511_627_776)
        let native = try JSONDecoder().decode(NativeSessionOut.self, from: NativeRefreshFixtures.pairJson())
        XCTAssertEqual(native.refresh_generation, 7)
        let bridged = try JSONDecoder().decode(TokenPair.self, from: NativeRefreshFixtures.pairJson())
        XCTAssertEqual(try bridged.sessionMetadata()?.refresh_generation, 7)
    }

    func testLoginConversionPreservesNativeFieldsAndLegacyTotpStillDecodes() throws {
        let login = try JSONDecoder().decode(LoginResult.self, from: NativeRefreshFixtures.pairJson())
        let pair = try login.tokenPair()
        XCTAssertTrue(pair.access_token == "fixture-access-0")
        XCTAssertTrue(pair.refresh_token == NativeRefreshFixtures.R0)
        XCTAssertEqual(pair.session_id, NativeRefreshFixtures.SID)
        XCTAssertEqual(pair.refresh_generation, 7)
        XCTAssertEqual(pair.session_expires_at, NativeRefreshFixtures.ABSOLUTE)
        XCTAssertEqual(pair.idle_expires_at, NativeRefreshFixtures.IDLE)
        XCTAssertEqual(pair.transport, "native")
        XCTAssertEqual(pair.token_type, "bearer")
        let legacy = try JSONDecoder().decode(LoginResult.self, from: Data(#"{"access_token":"a","refresh_token":"r"}"#.utf8)).tokenPair()
        XCTAssertNil(try legacy.sessionMetadata())
        let challenge = try JSONDecoder().decode(LoginResult.self, from: Data(#"{"totp_required":true,"challenge":"fictional-challenge"}"#.utf8))
        XCTAssertTrue(challenge.totp_required)
        XCTAssertTrue(challenge.challenge == "fictional-challenge")
        XCTAssertThrowsError(try challenge.tokenPair())
    }

    /// The unlock compares two encodings of one record: a varying key order refused a right PIN.
    func testOneRecordAlwaysEncodesTheSame() throws {
        let record = try NativeRefreshFixtures.record()
        let encodings = try (0..<200).map { _ in try record.encode(includeAccess: false) }
        XCTAssertEqual(1, Set(encodings).count)
    }

    func testDeadlinesAreInformationalAndLegacyRecordsRoundTrip() throws {
        var old = NativeRefreshFixtures.pair()
        old.session_expires_at = "2000-01-01T00:00:00Z"
        old.idle_expires_at = "1999-12-31T23:59:59Z"
        XCTAssertNotNil(try old.sessionMetadata())
        old.session_expires_at = "2027-01-16T12:00:00.123456+05:45"
        XCTAssertNotNil(try old.sessionMetadata())
        let legacy = try CredentialRecord.fromPair(NativeRefreshFixtures.legacyPair(), apiBase: base)
        let decoded = try CredentialRecord.decode(legacy.encode(includeAccess: true), apiBase: base)
        XCTAssertTrue(decoded.refresh_token == "fictional.legacy.refresh")
        XCTAssertNil(decoded.session_id)
        XCTAssertNil(decoded.refresh_generation)
        XCTAssertNil(decoded.pending_request_id)
    }

    func testLegacyUnlockedTextIsBoundedAndCanonicalDecodeNeverFallsBack() throws {
        for text in [NativeRefreshFixtures.R0, "fictional.legacy.refresh", "no-dots", String(repeating: "é", count: 8192)] {
            let record = try CredentialRecord.decodeUnlocked(text, apiBase: base)
            XCTAssertTrue(record.refresh_token == text)
            XCTAssertNil(record.session_id)
        }
        // Swift String is always valid Unicode; the Android twin additionally rejects an unpaired surrogate.
        for text in ["", " ", "bad\ntext", "bad\u{7f}text", String(repeating: "x", count: 16385), String(repeating: "é", count: 8193), "{}", "{broken", "[]"] {
            XCTAssertThrowsError(try CredentialRecord.decodeUnlocked(text, apiBase: base))
        }
        XCTAssertThrowsError(try CredentialRecord.decode(NativeRefreshFixtures.R0, apiBase: base))
    }

    func testInvalidCanonicalRecordIsUnavailableRatherThanLegacy() throws {
        let encoded = try NativeRefreshFixtures.record().encode(includeAccess: true)
        XCTAssertThrowsError(try CredentialRecord.decode(encoded.replacingOccurrences(of: "\"version\"", with: "'version'"), apiBase: base))
        let original = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(encoded.utf8)) as? [String: Any])
        let cases: [(String, Any)] = [
            ("version", 2), ("version", 1.5), ("version", NSNull()),
            ("api_base", "https://other.example.com/"),
            ("refresh_generation", 7.5), ("idle_expires_at", NSNull()),
            ("pending_request_id", String(NativeRefreshFixtures.RID.dropLast()) + "9"),
            ("refresh_superseded", "false"), ("refresh_superseded", NSNull()), ("refresh_token", NSNull())
        ]
        for (key, value) in cases {
            var json = original
            json[key] = value
            let data = try JSONSerialization.data(withJSONObject: json)
            XCTAssertThrowsError(try CredentialRecord.decode(String(decoding: data, as: UTF8.self), apiBase: base))
        }
        var pending = try NativeRefreshFixtures.record(pendingRequestId: NativeRefreshFixtures.RID)
        pending.refresh_superseded = true
        XCTAssertTrue(try CredentialRecord.decode(pending.encode(includeAccess: false), apiBase: base).refresh_superseded)
        XCTAssertEqual(try CredentialRecord.fromPair(NativeRefreshFixtures.pair(), apiBase: String(base.dropLast())).api_base, base)
    }

    func testRequestIdsAreCanonical32ByteValues() throws {
        for _ in 0..<8 {
            let id = try newRefreshRequestId()
            XCTAssertEqual(id.count, 43)
            XCTAssertNotNil(id.range(of: "^[A-Za-z0-9_-]{43}$", options: .regularExpression))
            let padded = id.replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/") + "="
            let bytes = try XCTUnwrap(Data(base64Encoded: padded))
            XCTAssertEqual(bytes.count, 32)
            let canonical = bytes.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_").replacingOccurrences(of: "=", with: "")
            XCTAssertTrue(canonical == id)
        }
    }

    func testStoredContainersRoundTripAndDiagnosticsAreRedacted() throws {
        for mode in ["none", "pin", "biometric"] {
            let payload: String
            if mode == "none" { payload = try NativeRefreshFixtures.record().encode(includeAccess: true) }
            else { payload = "fictional-sealed-payload" }
            let stored = StoredCredentials(mode: mode, payload: payload, duress_seal: "fictional-duress")
            XCTAssertTrue(try StoredCredentials.decode(stored.encode()).payload == payload)
            XCTAssertFalse(String(describing: stored).contains(payload))
        }
        XCTAssertThrowsError(try StoredCredentials.decode(#"{"version":2,"mode":"none","payload":"x"}"#))
        XCTAssertThrowsError(try StoredCredentials.decode(#"{"version":1,"mode":"other","payload":"x"}"#))
        let record = try NativeRefreshFixtures.record(pendingRequestId: NativeRefreshFixtures.RID)
        let login = try JSONDecoder().decode(LoginResult.self, from: NativeRefreshFixtures.pairJson())
        for diagnostic in [String(describing: record), String(reflecting: record), String(describing: NativeRefreshFixtures.pair()), String(describing: login)] {
            XCTAssertFalse(diagnostic.contains(NativeRefreshFixtures.R0))
            XCTAssertFalse(diagnostic.contains("fixture-access-0"))
            XCTAssertFalse(diagnostic.contains(NativeRefreshFixtures.RID))
        }
    }
}
