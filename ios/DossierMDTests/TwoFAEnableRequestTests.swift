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
        XCTAssertTrue(source.contains("else if enabled && !enableUnknown && setup == nil"))
        XCTAssertTrue(source.contains("if formWriteOutcomeUnknown(error) { enableUnknown = true; checkEnableStatus() }"))
        XCTAssertTrue(source.contains("Text(retries.label(\"enable\", enableUnknown && checkedEnableStatus.value == true ? \"Get recovery codes\" : \"Confirm & enable\"))"))
        XCTAssertTrue(source.contains(".disabled(busy || enableUnknown)"), "unknown enable retains its recovery-code path")
        XCTAssertEqual(source.components(separatedBy: "try await boundedFormWrite").count - 1, 4, "setup, both enable paths and disable share the canonical write deadline")
        XCTAssertTrue(source.contains(".loadTask(id: refresh, into: $status) { try await repo.api.twofaStatus() }"), "the ordinary status read keeps the usual platform deadline")
        XCTAssertTrue(source.contains("LoadState<Bool>.bounded(within: OfflinePolicy.sessionDeadline"), "only the unknown-enable proof uses the four-second twin budget")
        XCTAssertTrue(source.contains("try await repo.rawApi.twofaStatus().enabled"))
        XCTAssertTrue(source.contains("if status.isLoading && setup == nil"), "retained setup stays visible while ordinary status is pending")
        XCTAssertTrue(source.contains("status.error != nil && setup == nil"), "retained setup stays visible if ordinary status fails")
        XCTAssertTrue(source.contains("switch checkedEnableStatus"), "a failed or pending proof does not replace the setup form")
        XCTAssertEqual(OfflinePolicy.formWriteDeadline, 20)
        XCTAssertEqual(OfflinePolicy.sessionDeadline, 4)
        XCTAssertEqual(OfflinePolicy.readDeadline, 20)
    }

    func testRecoveryRegenerationIsOnlyOfferedForAnUnknownEnable() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/TwoFactorSettings.swift"), encoding: .utf8)
        let enabled = try XCTUnwrap(source.range(of: "else if enabled && !enableUnknown && setup == nil {"))
        let setup = try XCTUnwrap(source.range(of: "} else if let setup {"))
        let ordinaryEnabled = source[enabled.lowerBound..<setup.lowerBound]
        XCTAssertTrue(ordinaryEnabled.contains("Text(retries.label(\"disable\", \"Disable\"))"))
        XCTAssertFalse(ordinaryEnabled.contains("Get recovery codes"))
        XCTAssertEqual(source.components(separatedBy: "\"Get recovery codes\"").count - 1, 1)
        XCTAssertTrue(source.contains("enableUnknown && checkedEnableStatus.value == true ? \"Get recovery codes\""))
        XCTAssertTrue(source.contains("@State private var enableUnknown = false"), "a reopened ordinary screen has no unconfirmed-enable state")
    }
}
