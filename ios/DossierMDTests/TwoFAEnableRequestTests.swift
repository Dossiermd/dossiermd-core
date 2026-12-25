import XCTest
@testable import DossierMD

// TWIN: Android TwoFAEnableRequestTest.kt.
final class TwoFAEnableRequestTests: XCTestCase {
    func testEnableSendsTheCurrentPasswordWithoutTrimming() throws {
        let data = try JSONEncoder().encode(TwoFAEnableRequest(code: "123456", current_password: " password "))
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: String])
        XCTAssertEqual(body["code"], "123456")
        XCTAssertEqual(body["current_password"], " password ")
    }

    func testValidationUsesPlainCopy() {
        XCTAssertEqual(
            twofaEnableError(ApiError.http(status: 422, body: #"{"detail":[{"msg":"Field required"}]}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)),
            "Enter your current password and the 6-digit code from your app."
        )
    }

    func testDisableValidationUsesPlainCopy() {
        XCTAssertEqual(
            twofaDisableError(ApiError.http(status: 422, body: #"{"detail":[{"msg":"String too short"}]}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)),
            "Enter the 6-digit code from your app or a recovery code."
        )
    }

    func testRefusalsAndThrottlesPreserveTheServerDetail() {
        for (status, detail) in [(400, "current password is incorrect"), (400, "invalid code"),
                                 (429, "Too many attempts. Please wait a moment and try again.")] {
            let expected = status == 429 ? "Too many attempts. Try again in 1 minute." : detail
            XCTAssertEqual(
                twofaEnableError(ApiError.http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)), expected
            )
            XCTAssertEqual(
                twofaDisableError(ApiError.http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: nil, requestId: nil, retryAfterSeconds: nil)), expected
            )
        }
    }

    func testUnknownWritesUseHouseCopyAndKnownOfflineStaysDefinite() {
        for failure in [URLError(.networkConnectionLost) as Error, URLError(.notConnectedToInternet), URLError(.timedOut), CancellationError(),
                        ApiError.http(status: 503, body: "{}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)] {
            XCTAssertTrue(formWriteOutcomeUnknown(failure))
            XCTAssertEqual(twofaEnableError(failure), UNCONFIRMED_WRITE_MESSAGE)
            XCTAssertEqual(twofaDisableError(failure), UNCONFIRMED_WRITE_MESSAGE)
        }
        let offline = KnownOfflineError()
        XCTAssertFalse(formWriteOutcomeUnknown(offline))
        XCTAssertEqual(twofaEnableError(offline), OFFLINE_WRITE_MESSAGE)
        XCTAssertEqual(twofaDisableError(offline), OFFLINE_WRITE_MESSAGE)
    }

    func testUnknownEnableRetainsRecoveryPathWithTruthfulStatus() throws {
        XCTAssertEqual(twofaEnableRecoveryNote(true), "Two-factor authentication is on, but the recovery codes weren't received. Press Get recovery codes to replace them and see the codes that work.")
        XCTAssertEqual(twofaEnableRecoveryNote(false), "Two-factor authentication is off. Press Confirm & enable to try again.")
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/TwoFactorSettings.swift"), encoding: .utf8)
        XCTAssertTrue(source.contains("formWriteOutcomeUnknown(error) { enableUnknown = true; checkEnableStatus() }"))
        XCTAssertTrue(source.contains("enableUnknown && checkedEnableStatus.value == true ? \"Get recovery codes\" : \"Confirm & enable\""))
        XCTAssertTrue(source.contains("busy: busy || enableUnknown"), "unknown enable retains its recovery-code path")
        XCTAssertEqual(source.components(separatedBy: "try await boundedFormWrite").count - 1, 3, "setup, enable and disable share the canonical write deadline")
        XCTAssertTrue(source.contains(".loadTask(id: refresh, into: $status) { try await repo.api.twofaStatus() }"), "the ordinary status read keeps the usual platform deadline")
        XCTAssertTrue(source.contains("LoadState<Bool>.bounded(within: OfflinePolicy.sessionDeadline"), "only the unknown-enable proof uses the four-second twin budget")
        XCTAssertTrue(source.contains("try await repo.rawApi.twofaStatus().enabled"))
        XCTAssertTrue(source.contains("switch checkedEnableStatus"), "a failed or pending proof does not replace the setup form")
        XCTAssertEqual(OfflinePolicy.formWriteDeadline, 20)
        XCTAssertEqual(OfflinePolicy.sessionDeadline, 4)
        XCTAssertEqual(OfflinePolicy.readDeadline, 20)
    }

    func testOnlyAnAuthenticatorLinkIsOpened() {
        XCTAssertNotNil(authenticatorURL("otpauth://totp/DossierMD?secret=example"))
        for uri in ["https://example.com", "otpauth://hotp/x", "tel:1", ""] { XCTAssertNil(authenticatorURL(uri)) }
    }

    func testPasskeysAreOfferedOnlyWhereTheServersDomainNamesTheApp() {
        for env in ApiEnv.regions { XCTAssertNil(passkeyBlockedReason(env)) }
        XCTAssertEqual(passkeyBlockedReason(.custom), PASSKEY_OWN_SERVER)
        XCTAssertEqual(passkeyBlockedReason(.dev), PASSKEY_OWN_SERVER)
    }

    func testARegistrationIsSentAsWebAuthnJSON() throws {
        let made = StepUpPasskeys.registrationJSON(id: Data([0xfb, 0xff]), clientData: Data("a".utf8), attestation: Data("b".utf8))
        XCTAssertEqual(made["id"] as? String, "-_8")
        XCTAssertEqual(made["rawId"] as? String, "-_8")
        XCTAssertEqual(made["type"] as? String, "public-key")
        XCTAssertEqual(made["response"] as? [String: String], ["clientDataJSON": "YQ", "attestationObject": "Yg"])
    }

    func testAPasskeyRefusalIsShownInItsOwnWords() {
        XCTAssertEqual(passkeyChangeError(PasskeyCreateRefused(message: PASSKEY_ALREADY_ADDED), "x"), PASSKEY_ALREADY_ADDED)
        XCTAssertEqual(passkeyChangeError(URLError(.timedOut), "x"), UNCONFIRMED_WRITE_MESSAGE)
    }
}
